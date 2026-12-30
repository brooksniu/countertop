"""The tools agents get: using another CLI, and completing a handoff.

This speaks the Model Context Protocol over HTTP. Each session has its own token, which
decides whose calls it sees and whether it may make any.
"""

from __future__ import annotations

import asyncio
import json
import logging

from aiohttp import web

from .clis import rules
from .sessions import Session, SessionError, Sessions

log = logging.getLogger("countertop.mcp")

# How long one tool call may wait, a little under what each CLI allows.
LONGEST_WAIT = {"claude": 170, "codex": 280, "agy": 170}


def tool(name: str, description: str, required: list[str], **properties) -> dict:
    schema = {"type": "object", "properties": properties, "required": required}
    return {"name": name, "description": description, "inputSchema": schema}


def text(description: str) -> dict:
    return {"type": "string", "description": description}


CALL_ID = text("The call_id that call_agent returned.")
COMPLETE_HANDOFF = tool(
    "complete_handoff",
    "Finish handing this session off to a fresh one. Use it only when a message asked you to hand"
    " off, and only after the project's docs are up to date and your own subagents have finished.",
    ["resume_prompt"],
    resume_prompt=text("The full first message for the next session, which remembers nothing."),
)
CALL_TOOLS = [
    tool(
        "call_agent",
        "Start another coding CLI on this machine as a separate agent in this folder, as if the"
        " user had typed the prompt there. Use it only when the user asks for another CLI or one of"
        " its models by name. For ordinary helpers use your own subagents. It returns at once: use"
        " wait_for_call for the result, or carry on and you will be told when it finishes.",
        ["cli", "prompt"],
        cli={
            "type": "string",
            "enum": ["claude", "codex", "agy"],
            "description": "claude is Claude Code, codex is OpenAI Codex (GPT models),"
            " agy is Google Antigravity (Gemini models).",
        },
        prompt=text("The task. The agent sees the project but none of this conversation."),
        model=text("Model id or name, such as 'Astra 6.3'. Leave out for the CLI's default."),
        effort=text("Reasoning effort, if the user asked for one. See list_agents."),
        title=text("A short name for the dashboard's list."),
    ),
    tool(
        "wait_for_call",
        "Wait for a call to finish its turn, then return its reply. If it is still working when the"
        " wait ends, call this again.",
        ["call_id"],
        call_id=CALL_ID,
    ),
    tool(
        "check_call",
        "Look at a call without waiting: whether it is working, waiting, finished or interrupted,"
        " and its latest reply.",
        ["call_id"],
        call_id=CALL_ID,
    ),
    tool(
        "send_to_call",
        "Send a follow-up prompt to a call. It keeps its whole conversation.",
        ["call_id", "prompt"],
        call_id=CALL_ID,
        prompt=text("The follow-up message."),
    ),
    tool(
        "stop_call", "Stop a call's session. It can still be resumed.", ["call_id"], call_id=CALL_ID
    ),
    tool("list_calls", "List the calls you have made in this session.", []),
    tool("list_agents", "List the other CLIs with their models and effort levels.", []),
]


class Mcp:
    def __init__(self, sessions: Sessions):
        self.sessions = sessions

    async def handle(self, request: web.Request) -> web.StreamResponse:
        kind, _, token = request.headers.get("Authorization", "").partition(" ")
        session = self.sessions.by_token(token) if kind == "Bearer" and token else None
        if session is None:
            raise web.HTTPUnauthorized(text="Unknown session.")
        if request.method != "POST":
            raise web.HTTPMethodNotAllowed(request.method, ["POST"])
        try:
            message = await request.json()
            method, number = message["method"], message.get("id")
        except (ValueError, KeyError, TypeError):
            raise web.HTTPBadRequest(text="Expected one JSON-RPC message.") from None
        if number is None:
            return web.Response(status=202)
        params = message.get("params") or {}
        if method == "tools/call":
            return await self.stream(request, number, self.run(session, params))
        if method == "initialize":
            result = {
                "protocolVersion": params.get("protocolVersion", "2025-06-18"),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "countertop", "version": "0.1.0"},
                "instructions": rules(session.call is None, self.sessions.files_of(session)),
            }
        elif method == "tools/list":
            tools = [] if session.call else CALL_TOOLS
            result = {"tools": [*tools, COMPLETE_HANDOFF]}
        elif method == "ping":
            result = {}
        else:
            error = {"code": -32601, "message": f"Unknown method {method}"}
            return web.json_response({"jsonrpc": "2.0", "id": number, "error": error})
        return web.json_response({"jsonrpc": "2.0", "id": number, "result": result})

    async def stream(self, request: web.Request, number, work) -> web.StreamResponse:
        """Answer as an event stream, so the connection stays busy during a long wait."""
        response = web.StreamResponse(
            headers={"Content-Type": "text/event-stream", "Cache-Control": "no-cache"}
        )
        await response.prepare(request)
        task = asyncio.ensure_future(work)
        try:
            while not (await asyncio.wait({task}, timeout=10))[0]:
                await response.write(b": waiting\n\n")
            body = json.dumps({"jsonrpc": "2.0", "id": number, "result": task.result()})
            await response.write(f"event: message\ndata: {body}\n\n".encode())
            await response.write_eof()
        except ConnectionError:
            pass  # the agent stopped waiting
        finally:
            task.cancel()
        return response

    async def run(self, session: Session, params: dict) -> dict:
        try:
            result = await self.dispatch(
                session, params.get("name", ""), params.get("arguments") or {}
            )
            failed = False
        except SessionError as error:
            log.info("%s: %s refused: %s", session.id, params.get("name"), error)
            result, failed = str(error), True
        except (KeyError, TypeError) as error:
            result, failed = f"Missing or wrong argument: {error}", True
        except Exception:
            log.exception("tool %s failed", params.get("name"))
            result, failed = "The dashboard had an internal error.", True
        body = (
            result if isinstance(result, str) else json.dumps(result, ensure_ascii=False, indent=1)
        )
        return {"content": [{"type": "text", "text": body}], "isError": failed}

    async def dispatch(self, session: Session, name: str, args: dict):
        sessions = self.sessions
        if name == "complete_handoff":
            await sessions.complete_handoff(session, str(args["resume_prompt"]))
            return "The next session has started. This one is about to close, so stop here."
        if session.call:
            raise SessionError("A called session cannot call other CLIs.")
        if name == "call_agent":
            call = await sessions.call(
                session,
                str(args["cli"]),
                str(args["prompt"]),
                str(args.get("model") or ""),
                str(args.get("effort") or ""),
                str(args.get("title") or ""),
            )
            return sessions.call_state(call, sessions.get(call.session))
        if name == "wait_for_call":
            return await sessions.check_call(
                session, str(args["call_id"]), LONGEST_WAIT[session.cli]
            )
        if name == "check_call":
            return await sessions.check_call(session, str(args["call_id"]))
        if name == "send_to_call":
            return await sessions.send_to_call(session, str(args["call_id"]), str(args["prompt"]))
        if name == "stop_call":
            call, called = sessions.own_call(session, str(args["call_id"]))
            sessions.stop(called.id)
            return {"call_id": call.id, "state": "ended"}
        if name == "list_calls":
            return [
                sessions.call_state(call, sessions.get(call.session))
                for call in sessions.called(session)
            ]
        if name == "list_agents":
            return [
                {
                    "cli": cli.id,
                    "name": cli.name,
                    "models": [
                        {"id": m.id, "name": m.name, "efforts": m.efforts}
                        for m in sessions.models.get(cli.id, [])
                    ],
                }
                for cli in sessions.clis.values()
                if cli.id != session.cli
            ]
        raise SessionError(f"There is no tool called {name}.")
