"""What is different about each CLI: how to launch it, and how to read what it records.

Everything here is passed per launch. Nothing writes to a CLI's own configuration.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import shlex
import shutil
import signal
import sqlite3
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote, urlparse

from .arguments import UUID, Arguments

MAX_MESSAGE = 30_000
NAMELESS = "Untitled"
HOME = Path.home()
CLAUDE_DIR = Path(os.environ.get("CLAUDE_CONFIG_DIR", HOME / ".claude"))
CODEX_DIR = Path(os.environ.get("CODEX_HOME", HOME / ".codex"))
AGY_DIR = HOME / ".gemini/antigravity-cli"

CALL_RULES = """\
The dashboard MCP server lets you use the other coding CLIs on this machine as separate agents:
`call_agent`, `wait_for_call`, `check_call`, `send_to_call`, `stop_call`, `list_calls` and
`list_agents`.
Use these tools only when the user asks for another CLI or for one of its models by name.
For ordinary helpers, use your own built-in subagents.
A called agent works in this same folder. Split the work by file so agents do not collide."""
HANDOFF_RULES = """\
When a message asks you to hand off this session, finish by calling the dashboard MCP tool \
`complete_handoff`."""
PROCESS_RULES = """\
Stop a process only by its own id, after looking at what it is, and never by looking up its parent.
Once the shell that started a process is gone, its parent is the user's `systemd --user`, not
process 1. Stopping that ends every session and service of the user on this machine, also yours."""
FILE_RULES = """\
Files that the user adds to this session in the browser are kept in `{folder}`. After a handoff it \
is still the same folder. Look there when the user mentions a file they gave you and you do not \
have it."""


@dataclass
class Spec:
    """Everything a launch needs to know."""

    cwd: str
    model: str
    effort: str
    permission: str
    native_id: str | None
    resume: bool
    prompt: str | None
    url: str
    token: str
    bundle: Path
    files: Path  # where files from the browser go
    memory_dir: Path | None = None
    can_call: bool = True
    microphone: str = ""  # a local address that offers the browser's microphone

    @property
    def asks_for_files(self) -> bool:
        """Whether it would ask before it opens a file from the browser."""
        return self.permission != "bypass" and not self.typed

    typed: Arguments | None = None  # typed in a terminal, and passed on as it is


@dataclass
class Reading:
    """What a CLI reports about a running session. None means nothing new was said."""

    native_id: str | None = None
    cwd: str | None = None
    status: str | None = None
    model: str | None = None
    effort: str | None = None
    title: str | None = None
    context_tokens: int | None = None
    context_limit: int | None = None
    limits: list[dict] | None = None
    reply: str | None = None
    turn: str | None = None
    away: bool = False  # the terminal shows something else, such as a list of all agents
    job: str | None = None  # the CLI's own background session that the conversation moved to
    subagents: int | None = None  # how many helpers of its own still run
    command: bool = False  # it is idle, but goes on when a command in the background ends


@dataclass
class Past:
    """A session found in a CLI's own history."""

    cli: str
    native_id: str
    cwd: str
    title: str
    updated: float
    model: str = ""
    pid: int | None = None
    status: str = "ended"
    archived: bool = False


@dataclass
class Model:
    id: str
    name: str
    efforts: list[str] = field(default_factory=list)
    default_effort: str = ""


LEVELS = ("none", "low", "medium", "high", "xhigh", "max")


def split_effort(text: str) -> tuple[str, str]:
    """The model and the effort in a name such as "Gemini Neon (High)" or gemini-4-neon-high."""
    found = re.fullmatch(rf"(.+?)[\s(-]+({'|'.join(LEVELS)})\)?", text.strip(), re.IGNORECASE)
    return (found[1], found[2].lower()) if found else (text, "")


def write_private(path: Path, text: str, mode: int = 0o600) -> Path:
    missing = [folder for folder in path.parents if not folder.exists()]
    for folder in reversed(missing):  # mkdir gives its mode to the last folder only
        folder.mkdir(mode=0o700, exist_ok=True)
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode), "w") as file:
        file.write(text)
    path.chmod(mode)
    return path


def reporter(spec: Spec, also_run: str = "") -> Path:
    """A status line command that passes its input on to the dashboard."""
    header = write_private(spec.bundle / "header", f"Authorization: Bearer {spec.token}\n")
    extra = f'printf %s "$input" | {{ {also_run}\n}}\n' if also_run else ""
    return write_private(
        spec.bundle / "status.sh",
        "#!/bin/sh\ninput=$(cat)\n"
        'printf %s "$input" | curl -s --max-time 3 -o /dev/null --data-binary @- '
        "-H 'Content-Type: application/json' "
        f"-H @{shlex.quote(str(header))} {shlex.quote(spec.url + '/internal/status')} "
        ">/dev/null 2>&1 &\n" + extra,
        0o700,
    )


def rules(can_call: bool, files: Path) -> str:
    """What every session is told about the dashboard."""
    parts = [HANDOFF_RULES, PROCESS_RULES, FILE_RULES.format(folder=files)]
    return "\n\n".join([CALL_RULES, *parts] if can_call else parts)


def flatten(text: str, limit: int = 120) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def json_lines(path: Path, start: int = 0, end: int | None = None) -> Iterator[dict]:
    with open(path, "rb") as file:
        file.seek(start)
        data = file.read() if end is None else file.read(end - start)
    for line in data.splitlines():
        with contextlib.suppress(ValueError):
            value = json.loads(line)
            if isinstance(value, dict):
                yield value


def changed(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0


def tail_lines(path: Path, size: int = 512 * 1024) -> Iterator[dict]:
    """Records near the end of a file. The first line may be cut off and is then skipped."""
    yield from json_lines(path, max(0, path.stat().st_size - size))


def rows(path: Path, query: str, args: tuple = ()) -> list[dict]:
    if not path.exists():
        return []
    db = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=2)
    try:
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute(query, args)]
    except sqlite3.Error:
        return []
    finally:
        db.close()


def process_tree(pid: int) -> Iterator[int]:
    yield pid
    with contextlib.suppress(OSError):
        for task in os.listdir(f"/proc/{pid}/task"):
            children = Path(f"/proc/{pid}/task/{task}/children").read_text().split()
            for child in children:
                yield from process_tree(int(child))


def started(pid: int) -> str | None:
    """When a process began. With its id this names one process, as ids are used again."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
        return stat[stat.rindex(")") + 2 :].split()[19]
    except (OSError, IndexError):
        return None


async def end_leftovers(processes: dict[int, str | None]) -> None:
    """End what is still there of these processes, asking first."""
    for number in (signal.SIGTERM, signal.SIGKILL):
        left = [pid for pid, begun in processes.items() if begun and started(pid) == begun]
        for pid in left:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(pid, number)
        for _ in range(20):
            if not any(started(pid) == processes[pid] for pid in left):
                return
            await asyncio.sleep(0.1)


def launched(pid: int) -> float:
    """When a process began, as a time of day. A little early rather than late."""
    with contextlib.suppress(OSError, ValueError, TypeError, StopIteration):
        lines = Path("/proc/stat").read_text().splitlines()
        booted = next(int(line.split()[1]) for line in lines if line.startswith("btime"))
        return booted + int(started(pid)) / os.sysconf("SC_CLK_TCK") - 2
    return 0


def family(pid: int | None) -> dict[int, str | None]:
    """A process and everything below it, each with when it began."""
    return {member: started(member) for member in process_tree(pid)} if pid else {}


def open_files(pid: int) -> Iterator[str]:
    with contextlib.suppress(OSError):
        for number in os.listdir(f"/proc/{pid}/fd"):
            with contextlib.suppress(OSError):
                yield os.readlink(f"/proc/{pid}/fd/{number}")


def processes(name: str) -> Iterator[int]:
    """Interactive processes of the current user with this program name."""
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        with contextlib.suppress(OSError, ValueError, IndexError):
            if os.stat(f"/proc/{entry}").st_uid != os.getuid():
                continue
            stat = Path(f"/proc/{entry}/stat").read_text()
            comm = stat[stat.index("(") + 1 : stat.rindex(")")]
            tty = int(stat[stat.rindex(")") + 2 :].split()[4])
            if comm == name and tty:
                yield int(entry)


def tool_environment(program: str) -> dict[str, str]:
    """The environment for a program the dashboard itself runs."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE")}
    env["PATH"] = f"{HOME / '.local/bin'}:{env.get('PATH', '/usr/bin:/bin')}"
    if program == "gh":
        # gh asks the desktop keyring first. Without anyone at the screen, a locked keyring
        # waits for its password for ever. This skips it, and gh reads its own file.
        env["DBUS_SESSION_BUS_ADDRESS"] = "/dev/null"
    if program == "agy":
        env |= agy_sign_in()
    return env


def agy_sign_in() -> dict[str, str]:
    """Help Antigravity find a sign-in that was made over SSH.

    It keeps that one in a file, and looks for the file only when it seems to run over SSH.
    A background service does not, so it would ask the desktop keyring and find nothing.
    """
    if (AGY_DIR / "antigravity-oauth-token-unified").exists():
        return {"SSH_CONNECTION": "127.0.0.1 0 127.0.0.1 22"}
    return {}


async def output(*argv: str, stdin: bytes | None = None, timeout: float = 30) -> str:
    process = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        cwd="/",
        env=tool_environment(argv[0]),
    )
    try:
        out, _ = await asyncio.wait_for(process.communicate(stdin), timeout)
    except TimeoutError:
        process.kill()
        await process.wait()
        raise
    return out.decode(errors="replace")


def message(role: str, text: str, at: str | None = None) -> dict:
    return {"role": role, "text": text.strip()[:MAX_MESSAGE], "at": timestamp(at)}


def new_lines(path: Path, offsets: dict[Path, int]) -> list[bytes]:
    """The whole lines that were added since the last look."""
    with open(path, "rb") as file:
        file.seek(offsets.get(path, 0))
        data = file.read()
    complete = data.rfind(b"\n") + 1
    offsets[path] = offsets.get(path, 0) + complete
    return data[:complete].splitlines()


def only_for(memo: dict, native_id: str | None) -> None:
    """Forget what was read from another conversation in the same terminal."""
    if memo.get("id") != native_id:
        for name in ("size", "reply", "turn", "read", "helpers"):
            memo.pop(name, None)
        memo["id"] = native_id


def folder_name(path: str) -> str:
    """What Claude Code calls the folder that holds a project's sessions."""
    return re.sub(r"[^A-Za-z0-9]", "-", path)


class Claude:
    id, name = "claude", "Claude Code"
    can_move = True
    send_now = b"\r"  # sends a message into the turn that runs. It is read after the current step
    permissions = {
        "bypass": "Full bypass",
        "edits": "Accept edits",
        "ask": "Ask first",
        "plan": "Plan only",
        "own": "Claude Code's own setting",
    }

    def __init__(self) -> None:
        self.seen: dict[str, tuple[float, Past | None]] = {}
        self.continued: dict[str, str] = {}  # conversations that went on under another id

    def launch(self, spec: Spec) -> tuple[list[str], dict[str, str]]:
        own = read_json(CLAUDE_DIR / "settings.json").get("statusLine", {})
        settings: dict = {
            "statusLine": {
                "type": "command",
                "command": shlex.quote(str(reporter(spec, own.get("command", "")))),
            },
            "autoCompactEnabled": False,
            "voice": self.voice(),
        }
        if spec.memory_dir:
            settings["autoMemoryDirectory"] = str(spec.memory_dir)
        if (
            spec.asks_for_files
        ):  # with --add-dir it would ask at every start whether the folder is trusted
            settings["permissions"] = {"allow": [f"Read(/{spec.files}/**)"]}
        server = {
            "type": "http",
            "url": f"{spec.url}/mcp",
            "headers": {"Authorization": f"Bearer {spec.token}"},
            "timeout": 300_000,
        }
        mcp = write_private(
            spec.bundle / "mcp.json", json.dumps({"mcpServers": {"dashboard": server}})
        )
        config = write_private(spec.bundle / "settings.json", json.dumps(settings))
        argv = ["claude", "--mcp-config", str(mcp), "--settings", str(config)]
        if spec.typed:
            new = ["--session-id", spec.native_id or ""] if spec.typed.fresh else []
            return [*argv, *new, *spec.typed.rest], {}
        argv += ["--resume" if spec.resume else "--session-id", spec.native_id or ""]
        if spec.model:
            argv += ["--model", spec.model]
        if spec.effort:
            argv += ["--effort", spec.effort]
        argv += {
            "bypass": ["--dangerously-skip-permissions"],
            "edits": ["--permission-mode", "acceptEdits"],
            "ask": ["--permission-mode", "default"],
            "plan": ["--permission-mode", "plan"],
            "own": [],
        }[spec.permission]
        if spec.prompt:
            argv += ["--", spec.prompt]
        return argv, {}

    @staticmethod
    def voice() -> dict:
        """The user's own voice settings, or dictation by holding Space."""
        own = read_json(CLAUDE_DIR / "settings.json").get("voice")
        return {"enabled": True, "mode": "hold"} | (own if isinstance(own, dict) else {})

    def messages(self, native_id: str) -> list[dict]:
        path = self.transcript(native_id)
        found = []
        for item in json_lines(path) if path else ():
            content = (item.get("message") or {}).get("content")
            if item.get("isSidechain") or item.get("isMeta") or not content:
                continue
            if item.get("type") == "user":
                if isinstance(content, list):
                    if any(part.get("type") == "tool_result" for part in content):
                        continue
                    content = "\n".join(part.get("text", "") for part in content)
                if content.strip() and not content.lstrip().startswith("<"):
                    found.append(message("user", content, item.get("timestamp")))
            elif item.get("type") == "assistant" and isinstance(content, list):
                for part in content:
                    if part.get("type") == "text" and part["text"].strip():
                        found.append(message("agent", part["text"], item.get("timestamp")))
        return found

    async def delete(self, native_id: str) -> bool:
        """Claude Code has no command for this, so remove what it keeps for this one session. It
        has one for the note it makes of a background session, which holds some of the text."""
        for note in (CLAUDE_DIR / "jobs").glob("*/state.json"):
            if read_json(note).get("sessionId") == native_id:
                await output("claude", "rm", note.parent.name, timeout=10)
        return await asyncio.to_thread(self.remove_files, native_id)

    def remove_files(self, native_id: str) -> bool:
        # The part from before it moved to the background is the same conversation.
        for older in [old for old, new in self.continued.items() if new == native_id]:
            self.remove_files(older)
        projects = CLAUDE_DIR / "projects"
        for path in projects.glob(f"*/{native_id}.jsonl"):
            path.unlink()
        folders = [*projects.glob(f"*/{native_id}")]
        kept = ("file-history", "session-env", "tasks", "todos")
        folders += [CLAUDE_DIR / name / native_id for name in kept]
        for folder in folders:
            if folder.is_dir() and not folder.is_symlink():
                shutil.rmtree(folder)
        self.seen.pop(native_id, None)
        self.continued.pop(native_id, None)
        return self.transcript(native_id) is None

    def transcript(self, native_id: str) -> Path | None:
        return next((CLAUDE_DIR / "projects").glob(f"*/{native_id}.jsonl"), None)

    def background_job(self, job: str | None, native_id: str | None) -> dict | None:
        """What Claude Code notes about the background session of a conversation, if it runs."""
        ids = [native_id, self.continues_in(native_id, written=False)] if native_id else []
        for state in self.running():
            if state.get("jobId") and (state["jobId"] == job or state.get("sessionId") in ids):
                return state
        return None

    def continues_in(self, native_id: str, written: bool = True) -> str | None:
        """The new id of a conversation that moved to the background, as its old file tells. The
        terminal may be closed in the same moment, so there is not always another way to know.
        The new id is of no use before something was said there and its own file is written."""
        path, found = self.transcript(native_id), None
        for item in tail_lines(path, 128 * 1024) if path else ():
            if item.get("type") == "continued-in":
                found = item.get("continuedInSessionId")
            elif item.get("type") in ("user", "assistant"):
                found = None  # it was taken up again here
        return found if found and (not written or self.transcript(found)) else None

    async def stop_job(self, job: str) -> None:
        await output("claude", "stop", job, timeout=10)
        for _ in range(30):
            if not self.background_job(job, None):
                return
            await asyncio.sleep(0.1)
        raise RuntimeError(f"Claude Code's background session {job} is still running")

    @staticmethod
    def running() -> Iterator[dict]:
        """What Claude Code notes about each of its running sessions, except its empty spare."""
        for path in (CLAUDE_DIR / "sessions").glob("*.json"):
            state = read_json(path)
            real = state.get("kind") in ("interactive", "bg") and not state.get("spare")
            if real and state.get("pid") and Path(f"/proc/{state['pid']}").exists():
                yield state

    def poll(self, pid: int, native_id: str | None, memo: dict) -> Reading:
        state = read_json(CLAUDE_DIR / f"sessions/{pid}.json")
        if not state:
            return Reading()
        if job := state.get("parkedJobId"):
            # The terminal now only shows a background session, which has an id of its own. That id
            # leads nowhere until something is said there, as its file is written only then.
            own, state = state, state | {"sessionId": native_id}
            state = next((s for s in self.running() if s.get("jobId") == job), state)
            if not self.transcript(state.get("sessionId") or ""):
                state = state | {"sessionId": own.get("sessionId")}
        native_id = state.get("sessionId") or native_id
        # "shell" is idle too, with a command that still runs in the background.
        known = {"busy": "working", "idle": "idle", "shell": "idle"}
        status = known.get(state.get("status", ""), "waiting")
        if away := bool(state.get("unwatched")):
            status = "waiting" if status == "idle" else status
        reading = Reading(native_id, state.get("cwd"), status, title=state.get("name"), away=away)
        reading.job, reading.command = job, state.get("status") == "shell"
        only_for(memo, native_id)
        path = self.transcript(native_id) if native_id else None
        if path and memo.get("size") != (size := path.stat().st_size):
            memo["size"] = size
            for item in tail_lines(path):
                if item.get("type") != "assistant" or item.get("isSidechain"):
                    continue
                text = "\n".join(
                    part["text"]
                    for part in item.get("message", {}).get("content", [])
                    if isinstance(part, dict) and part.get("type") == "text"
                )
                if text:
                    memo["reply"] = text
                    memo["turn"] = item.get("uuid")
            self.follow_subagents(path, (state.get("startedAt") or 0) / 1000, memo)
        reading.reply, reading.turn = memo.get("reply"), memo.get("turn")
        reading.subagents = len(memo.get("helpers", ()))
        return reading

    @staticmethod
    def follow_subagents(path: Path, launched: float, memo: dict) -> None:
        """The log notes when a subagent starts in the background, goes on after a message, and
        ends, also when it was stopped. Those of an earlier process are gone. One that is not in the
        background holds up the turn anyway."""
        running = memo.setdefault("helpers", set())
        marks = rb'"async_launched"|"resumedAgentId"|"task_id"|<task-notification>'
        for line in new_lines(path, memo.setdefault("read", {})):
            if not re.search(marks, line):
                continue
            with contextlib.suppress(ValueError):
                item = json.loads(line)
                if (timestamp(item.get("timestamp")) or 0) < launched:
                    continue
                result = item.get("toolUseResult")
                if isinstance(result, dict):
                    helper = result.get("resumedAgentId")
                    if result.get("status") == "async_launched":  # a workflow has a task id
                        helper = result.get("agentId") or result.get("taskId")
                    if helper:
                        running.add(helper)
                    elif str(result.get("message")).startswith("Successfully stopped"):
                        running.discard(result.get("task_id"))
                # The same notice is noted again when it is read, and the subagent may be at work
                # again by then.
                elif (item.get("type"), item.get("operation")) == ("queue-operation", "enqueue"):
                    said = str(item.get("content")).split("<result>")[0]
                    if not (about := re.search(r"<task-id>([^<]+)</task-id>", said)):
                        continue
                    if '" was resumed by the user</summary>' in said:
                        running.add(about[1])
                    # One with a command of its own in the background tells what it has so far, and
                    # comes back when that ends.
                    elif "<status>" in said and "waiting on its own background work" not in said:
                        running.discard(about[1])

    def status_line(self, data: dict) -> Reading:
        window = data.get("context_window") or {}
        usage = window.get("current_usage") or {}
        used = sum(v for k, v in usage.items() if k.endswith("input_tokens") and v)
        limits = [
            {
                "group": "Claude",
                "window": label,
                "used": item["used_percentage"],
                "resets_at": item.get("resets_at"),
            }
            for key, label in (("five_hour", "5-hour"), ("seven_day", "Weekly"))
            if (item := (data.get("rate_limits") or {}).get(key))
        ]
        return Reading(
            native_id=data.get("session_id"),
            model=(data.get("model") or {}).get("id"),
            effort=(data.get("effort") or {}).get("level"),
            context_tokens=used or None,
            context_limit=window.get("context_window_size"),
            limits=limits or None,
        )

    async def models(self) -> list[Model]:
        request = {"type": "control_request", "request_id": "1"}
        request["request"] = {"subtype": "initialize"}
        out = await output(
            *("claude", "-p", "--verbose", "--no-session-persistence"),
            *("--input-format", "stream-json", "--output-format", "stream-json"),
            stdin=json.dumps(request).encode() + b"\n",
        )
        for line in out.splitlines():
            with contextlib.suppress(ValueError, KeyError):
                response = json.loads(line)["response"]["response"]
                return [
                    Model(
                        item["value"],
                        item["displayName"],
                        item.get("supportedEffortLevels", []),
                        "",
                    )
                    for item in response["models"]
                    if item["value"] != "default"
                ]
        return []

    def history(self) -> list[Past]:
        states = list(self.running())
        live = {state.get("sessionId"): state["pid"] for state in states}
        # A background session belongs to the terminal that shows it.
        shows = {state["parkedJobId"]: state["pid"] for state in states if state.get("parkedJobId")}
        for state in states:
            if state.get("jobId") in shows:
                live[state.get("sessionId")] = shows[state["jobId"]]
        found = []
        paths = list((CLAUDE_DIR / "projects").glob("*/*.jsonl"))
        ids = {path.stem for path in paths}
        for path in paths:
            with contextlib.suppress(OSError):
                changed = path.stat().st_mtime
                known = self.seen.get(path.stem)
                if not known or known[0] != changed:
                    known = self.seen[path.stem] = (changed, self.describe(path, changed))
                if (past := known[1]) and self.continued.get(path.stem) not in ids:
                    pid = live.get(past.native_id)
                    found.append(replace(past, pid=pid, status="running" if pid else "ended"))
        return found

    def describe(self, path: Path, changed: float) -> Past | None:
        cwd, first, title, entry, later = "", "", "", "", ""
        for item in json_lines(path, 0, 256 * 1024):
            cwd = cwd or item.get("cwd", "")
            entry = entry or item.get("entrypoint", "")
            if not first and item.get("type") == "user" and not item.get("isMeta"):
                content = item.get("message", {}).get("content")
                if isinstance(content, list):
                    content = " ".join(p.get("text", "") for p in content if isinstance(p, dict))
                if content and not content.lstrip().startswith("<"):
                    first = content
            if cwd and first and entry:
                break
        self.continued.pop(path.stem, None)
        for item in tail_lines(path, 128 * 1024):
            if item.get("type") == "continued-in":
                self.continued[path.stem] = item.get("continuedInSessionId")
            elif item.get("type") in ("user", "assistant"):
                self.continued.pop(path.stem, None)  # it was taken up again here
            title = item.get("customTitle") or item.get("aiTitle") or title
            place = item.get("relocatedCwd") or item.get("cwd") or ""
            if folder_name(place) == path.parent.name:
                later = place  # /cd moved the session, and its file, to another folder
        cwd = later or cwd
        if not cwd or not (first or title) or entry not in ("", "cli"):
            return None
        return Past(self.id, path.stem, cwd, flatten(title or first), changed)


class Codex:
    id, name = "codex", "Codex"
    can_move = False
    send_now = b"\r"
    permissions = {
        "bypass": "Full bypass",
        "edits": "Workspace edits",
        "ask": "Read only",
        "own": "Codex's own setting",
    }

    def __init__(self) -> None:
        self.windows: dict[str, int] = {}
        # The conversation that a log belongs to when it is a subagent's, or nothing.
        self.owners: dict[Path, str] = {}

    def full_window(self, model: str) -> int:
        if not self.windows:
            for item in read_json(CODEX_DIR / "models_cache.json").get("models", []):
                size = item.get("max_context_window") or item.get("context_window")
                if size:
                    self.windows[item["slug"]] = size
        return self.windows.get(model) or max(self.windows.values(), default=272_000)

    def launch(self, spec: Spec) -> tuple[list[str], dict[str, str]]:
        # The largest window pushes Codex's own compaction, at 90% of it, past the handoff point.
        window = self.full_window(spec.model)
        command = "resume" if spec.resume else ""
        if spec.typed:
            command = spec.typed.command
        argv = ["codex", *([command] if command else []), "--no-daemon"]
        if spec.permission == "bypass":
            # Full bypass already allows more than trusting the folder does.
            argv += ["-c", f'projects={{{json.dumps(spec.cwd)}={{trust_level="trusted"}}}}']
        for key, value in {
            "model_context_window": window,
            "developer_instructions": self.instructions(spec),
            "mcp_servers.dashboard.url": f"{spec.url}/mcp",
            "mcp_servers.dashboard.bearer_token_env_var": "COUNTERTOP_TOKEN",
            "mcp_servers.dashboard.tool_timeout_sec": 300,
            "tui.notifications": ["approval-requested"],
            "tui.notification_method": "osc9",
            "tui.notification_condition": "always",
        }.items():
            argv += ["-c", f"{key}={json.dumps(value, ensure_ascii=False)}"]
        if spec.typed:
            rest = [item for item in spec.typed.rest if item != "--no-daemon"]
            return [*argv, *rest], {"COUNTERTOP_TOKEN": spec.token}
        if spec.model:
            argv += ["-m", spec.model]
        if spec.effort:
            argv += ["-c", f"model_reasoning_effort={json.dumps(spec.effort)}"]
        argv += {
            "bypass": ["--dangerously-bypass-approvals-and-sandbox"],
            "edits": ["-s", "workspace-write", "-a", "on-request"],
            "ask": ["-s", "read-only", "-a", "on-request"],
            "own": [],
        }[spec.permission]
        if spec.resume or spec.prompt:
            argv.append("--")
        if spec.resume:
            argv.append(spec.native_id or "")
        if spec.prompt:
            argv.append(spec.prompt)
        return argv, {"COUNTERTOP_TOKEN": spec.token}

    @staticmethod
    def instructions(spec: Spec) -> str:
        """Codex tells its model only the first line of what an MCP server says about itself. This
        replaces the user's own setting, so that one is put in front."""
        own = ""
        with contextlib.suppress(OSError, ValueError):
            config = tomllib.loads((CODEX_DIR / "config.toml").read_text())
            own = str(config.get("developer_instructions") or "")
        return f"{own}\n\n{rules(spec.can_call, spec.files)}".strip()

    def open_logs(self, pid: int) -> dict[Path, str]:
        """The logs this process has open, with the conversation each one is a subagent of."""
        paths = {
            Path(name)
            for member in process_tree(pid)
            for name in open_files(member)
            if "/rollout-" in name and name.endswith(".jsonl")
        }
        return {path: owner for path in paths if (owner := self.owner(path)) is not None}

    def logs(self, pid: int) -> set[Path]:
        """The conversations this process has open, without those of its own subagents."""
        return {path for path, owner in self.open_logs(pid).items() if not owner}

    def owner(self, path: Path) -> str | None:
        if path not in self.owners:
            try:
                with open(path, "rb") as file:
                    about = json.loads(file.readline()).get("payload") or {}
            except (OSError, ValueError):
                return None  # gone, or still being written. In that case it is read again
            parent = about.get("parent_thread_id")
            self.owners[path] = (about.get("session_id") or parent) if parent else ""
        return self.owners[path]

    def poll(self, pid: int, native_id: str | None, memo: dict) -> Reading:
        ticks = memo["ticks"] = memo.get("ticks", 0) + 1
        path = memo.get("path")
        if path is None or ticks % 5 == 0:
            opened = memo["open"] = self.open_logs(pid)
            # The one on screen was written last. A /new inside Codex opens another one.
            path = max((p for p, owner in opened.items() if not owner), key=changed, default=path)
        if path is None:
            return Reading()  # Codex writes nothing until the first prompt
        if path != memo.get("path"):
            memo |= {"path": path, "offset": 0, "status": "idle"}
        reading = Reading(native_id=str(path.stem)[-36:])
        size = path.stat().st_size
        if size > memo["offset"]:
            with open(path, "rb") as file:
                file.seek(memo["offset"])
                data = file.read(size - memo["offset"])
            complete = data.rfind(b"\n") + 1
            memo["offset"] += complete
            for line in data[:complete].splitlines():
                with contextlib.suppress(ValueError):
                    self.apply(json.loads(line), reading, memo)
        # A session stopped in the middle of a turn never logs its end. That turn is not running
        # now if it began before this process did.
        if memo["status"] == "working" and memo.get("began", 0) < memo.get("launched", 0):
            memo["status"] = "idle"
        reading.status = memo["status"]
        reading.subagents = sum(
            self.goes_on(log, memo)
            for log, owner in memo.get("open", {}).items()
            if owner == reading.native_id
        )
        return reading

    @staticmethod
    def goes_on(path: Path, memo: dict) -> bool:
        """Whether a subagent still works. Its log has the start and the end of each turn."""
        began = memo.setdefault("helpers", {})
        with contextlib.suppress(OSError):
            for line in new_lines(path, memo.setdefault("read", {})):
                if not re.search(rb'"(task_started|task_complete|turn_aborted)"', line):
                    continue
                with contextlib.suppress(ValueError):
                    item = json.loads(line)
                    kind = (item.get("payload") or {}).get("type")
                    if kind == "task_started":
                        began[path] = timestamp(item.get("timestamp")) or 0
                    elif kind in ("task_complete", "turn_aborted"):
                        began[path] = None
        # As above, one from before this process started is not running now.
        begun = began.get(path)
        return begun is not None and begun >= memo.get("launched", 0)

    def apply(self, item: dict, reading: Reading, memo: dict) -> None:
        payload = item.get("payload") or {}
        if item.get("type") == "turn_context":
            reading.model = payload.get("model") or reading.model
            reading.effort = payload.get("effort") or reading.effort
            memo["model"] = reading.model or memo.get("model", "")
        if item.get("type") != "event_msg":
            return
        kind = payload.get("type")
        if kind == "task_started":
            memo["status"] = "working"
            memo["began"] = timestamp(item.get("timestamp")) or 0
        elif kind in ("task_complete", "turn_aborted"):
            memo["status"] = "idle"
            reading.reply = payload.get("last_agent_message") or ""
            reading.turn = payload.get("turn_id") or item.get("timestamp")
        elif kind == "token_count":
            usage = (payload.get("info") or {}).get("last_token_usage") or {}
            if usage.get("total_tokens"):
                reading.context_tokens = usage["total_tokens"]
                reading.context_limit = self.full_window(memo.get("model", ""))
            limits = payload.get("rate_limits") or {}
            reading.limits = (
                self.limits(limits.get("primary"), limits.get("secondary")) or reading.limits
            )

    @staticmethod
    def limits(*windows: dict | None) -> list[dict]:
        found = []
        for item in windows:
            if not item:
                continue
            minutes = item.get("windowDurationMins") or item.get("window_minutes") or 0
            found.append(
                {
                    "group": "Codex",
                    "window": "Weekly" if minutes > 1440 else f"{round(minutes / 60)}-hour",
                    "used": item.get("usedPercent", item.get("used_percent", 0)),
                    "resets_at": item.get("resetsAt") or item.get("resets_at"),
                }
            )
        return found

    async def models(self) -> list[Model]:
        catalog = json.loads(await output("codex", "debug", "models"))
        found = []
        for item in catalog["models"]:
            if item.get("max_context_window"):
                self.windows[item["slug"]] = item["max_context_window"]
            if item.get("visibility") == "list":
                levels = [level["effort"] for level in item.get("supported_reasoning_levels", [])]
                default = item.get("default_reasoning_level", "")
                found.append(Model(item["slug"], item["display_name"], levels, default))
        return found

    def history(self) -> list[Past]:
        live = {}
        for pid in processes("codex"):
            live |= {path.stem[-36:]: pid for path in self.logs(pid)}
        query = (
            "select id, cwd, title, first_user_message, updated_at, model, archived from threads"
            " where source in ('cli', 'vscode') order by updated_at desc limit 1000"
        )
        return [
            Past(
                self.id,
                row["id"],
                row["cwd"],
                flatten(row["title"] or row["first_user_message"] or NAMELESS),
                row["updated_at"],
                row["model"] or "",
                live.get(row["id"]),
                "running" if row["id"] in live else "ended",
                bool(row["archived"]),
            )
            for row in self.threads(query)
        ]

    @staticmethod
    def threads(query: str, args: tuple = ()) -> list[dict]:
        databases = CODEX_DIR.glob("state_*.sqlite")
        database = max(databases, key=lambda p: p.stat().st_mtime, default=None)
        return rows(database, query, args) if database else []

    async def archive(self, native_id: str, archived: bool) -> None:
        """Codex keeps an archive of its own, so its session picker agrees with the dashboard."""
        await output("codex", "archive" if archived else "unarchive", native_id)

    async def delete(self, native_id: str) -> bool:
        await output("codex", "delete", "--force", native_id)
        return not self.threads("select id from threads where id = ?", (native_id,))

    def messages(self, native_id: str) -> list[dict]:
        found = []
        for row in self.threads("select rollout_path from threads where id = ?", (native_id,)):
            for item in json_lines(Path(row["rollout_path"])):
                body = (item.get("payload") or {}).get("item") or {}
                role = {"UserMessage": "user", "AgentMessage": "agent"}.get(body.get("type"))
                if role:
                    parts = (part.get("text", "") for part in body.get("content", []))
                    if text := "\n".join(parts).strip():
                        found.append(message(role, text, item.get("timestamp")))
        return found


class Antigravity:
    id, name = "agy", "Antigravity"
    can_move = False
    permissions = {
        "bypass": "Full bypass",
        "edits": "Accept edits",
        "ask": "Ask first",
        "plan": "Plan only",
        "own": "Antigravity's own setting",
    }

    def launch(self, spec: Spec) -> tuple[list[str], dict[str, str]]:
        # Antigravity has no launch flag for MCP servers. It does read them, and rules, from
        # any folder added to the session, so a private folder outside the project carries both.
        root = spec.bundle / "agy"
        server = {"url": f"{spec.url}/mcp", "headers": {"Authorization": f"Bearer {spec.token}"}}
        write_private(
            root / ".agents/mcp_config.json", json.dumps({"mcpServers": {"dashboard": server}})
        )
        write_private(
            root / ".agents/rules/dashboard.md",
            "---\ntrigger: always_on\n---\n# Countertop\n\n"
            + f"{rules(spec.can_call, spec.files)}\n",
        )
        own = read_json(AGY_DIR / "settings.json")
        command = (own.get("statusLine") or {}).get("command", "")
        settings = {
            "statusLine": {
                "type": "command",
                "command": shlex.quote(str(reporter(spec, command))),
                "stack_with_default": True,
            },
            "trustedWorkspaces": [
                *own.get("trustedWorkspaces", []),
                str(root),
                *([spec.cwd] if spec.permission == "bypass" else []),
            ],
        }
        config = write_private(spec.bundle / "agy-settings.json", json.dumps(settings))
        argv = ["agy", "--no-server", "--add-dir", str(root), "--settings", str(config)]
        if spec.asks_for_files:
            argv += ["--add-dir", str(spec.files)]
        if spec.typed:
            rest = [item for item in spec.typed.rest if item != "--no-server"]
            return [*argv, *rest], self.environment(spec)
        if spec.model:
            argv += ["--model", spec.model]
        if spec.effort:
            argv += ["--effort", spec.effort]
        argv += {
            "bypass": ["--dangerously-skip-permissions"],
            "edits": ["--mode", "accept-edits"],
            "ask": [],
            "plan": ["--mode", "plan"],
            "own": [],
        }[spec.permission]
        if spec.resume:
            argv += ["--conversation", spec.native_id or ""]
        if spec.prompt:
            argv.append(f"--prompt-interactive={spec.prompt}")
        return argv, self.environment(spec)

    async def delete(self, native_id: str) -> bool:
        # Without an id this command would match every conversation.
        if not UUID.fullmatch(native_id):
            return False
        await output("agy", "conversations", "clean", "--yes", native_id)
        return not (AGY_DIR / "conversations" / f"{native_id}.db").exists()

    @property
    def send_now(self) -> bytes:
        """Enter keeps a message until the turn is over, unless the user set it to send at once.
        Alt+M does the opposite of that setting. With no turn running, both just send."""
        at_once = read_json(AGY_DIR / "settings.json").get("queuedMessages") == "send-immediately"
        return b"\r" if at_once else b"\x1bm"

    @staticmethod
    def environment(spec: Spec) -> dict[str, str]:
        microphone = {"ANTIGRAVITY_MIC": spec.microphone} if spec.microphone else {}
        return agy_sign_in() | microphone

    def messages(self, native_id: str) -> list[dict]:
        path, found = self.transcript(native_id), []
        for item in json_lines(path) if path.exists() else ():
            text, kind = item.get("content") or "", item.get("type")
            if kind == "USER_INPUT":
                asked = re.search(r"<USER_REQUEST>(.*?)</USER_REQUEST>", text, re.DOTALL)
                text = asked[1] if asked else text
            elif kind != "PLANNER_RESPONSE":
                continue
            if text.strip():
                role = "user" if kind == "USER_INPUT" else "agent"
                found.append(message(role, text, item.get("created_at")))
        return found

    def transcript(self, native_id: str) -> Path:
        """The other log, transcript.jsonl, leaves out the middle of long texts."""
        return AGY_DIR / "brain" / native_id / ".system_generated/logs/transcript_full.jsonl"

    def poll(self, pid: int, native_id: str | None, memo: dict) -> Reading:
        if not native_id:
            return Reading()
        only_for(memo, native_id)
        path = self.transcript(native_id)
        if path.exists() and memo.get("size") != (size := path.stat().st_size):
            memo["size"] = size
            for item in tail_lines(path):
                if item.get("type") == "PLANNER_RESPONSE" and item.get("content"):
                    memo["reply"], memo["turn"] = item["content"], str(item.get("step_index"))
        return Reading(reply=memo.get("reply"), turn=memo.get("turn"))

    def status_line(self, data: dict) -> Reading:
        window = data.get("context_window") or {}
        percent = window.get("used_percentage") or 0
        used = window.get("total_input_tokens") or 0
        # The percentage is measured against the size where Antigravity compacts by itself,
        # which is smaller than the model's window. That is the limit that matters here.
        limit = round(used / percent * 100) if used and percent else None
        limits = []
        for key, item in (data.get("quota") or {}).items():
            family, _, span = key.rpartition("-")
            limits.append(
                {
                    "group": "Gemini models" if family == "gemini" else "Other models",
                    "window": {"5h": "5-hour", "weekly": "Weekly"}.get(span, span),
                    "used": round(100 * (1 - item.get("remaining_fraction", 1)), 1),
                    "resets_at": timestamp(item.get("reset_time")),
                }
            )
        state = data.get("agent_state", "")
        status = {"idle": "idle", "working": "working", "authenticating": "starting"}
        name, level = split_effort((data.get("model") or {}).get("id") or "")
        helpers = [helper.get("status") for helper in data.get("subagents") or []]
        return Reading(
            native_id=data.get("conversation_id") or None,
            status=status.get(state, "waiting") if state else None,
            model=name or None,
            # A model without levels reports none. That clears the one before, as passing it on
            # when the session is started again would silently start another model.
            effort=level if name else None,
            context_tokens=used or None,
            context_limit=limit,
            limits=limits or None,
            subagents=sum(status in ("running", "waiting") for status in helpers),
        )

    async def models(self) -> list[Model]:
        """It lists each effort as a model of its own, unlike its menu and its options."""
        found: dict[str, Model] = {}
        for line in (await output("agy", "models")).splitlines():
            key, _, label = line.partition("\t")
            if not label or " " in key.strip():
                continue
            model, effort = split_effort(key)
            name, same = split_effort(label)
            if not effort or effort != same:
                model, name, effort = key.strip(), label.strip(), ""
            efforts = found.setdefault(model, Model(model, name)).efforts
            if effort:
                efforts.append(effort)
                efforts.sort(key=LEVELS.index)
        return list(found.values())

    def history(self) -> list[Past]:
        live = {}
        for pid in processes("agy"):
            for name in open_files(pid):
                if match := re.search(r"/conversations/([0-9a-f-]{36})\.db$", name):
                    live[match[1]] = pid
        query = (
            "select conversation_id, title, preview, last_modified_time, workspace_uris"
            " from conversation_summaries where parent_conversation_id = ''"
            " order by last_modified_time desc limit 1000"
        )
        found = []
        for row in rows(AGY_DIR / "conversation_summaries.db", query):
            try:
                uris = json.loads(row["workspace_uris"])
            except ValueError:
                continue
            if not uris:
                continue
            key = row["conversation_id"]
            found.append(
                Past(
                    self.id,
                    key,
                    unquote(urlparse(uris[0]).path),
                    flatten(row["title"] or row["preview"] or NAMELESS),
                    timestamp(row["last_modified_time"]) or 0,
                    "",
                    live.get(key),
                    "running" if key in live else "ended",
                )
            )
        return found


def timestamp(text: str | None) -> float | None:
    if not text:
        return None
    text = re.sub(r"(\.\d{6})\d+", r"\1", text.replace("Z", "+00:00"))
    try:
        return datetime.fromisoformat(text).timestamp()
    except ValueError:
        return None


CLIS = {cli.id: cli for cli in (Claude(), Codex(), Antigravity())}
