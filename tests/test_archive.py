import asyncio
import json
import time

from countertop import clis
from countertop.clis import Antigravity, Claude, Past


async def until(check, seconds=10):
    async with asyncio.timeout(seconds):
        while not check():
            await asyncio.sleep(0.02)


async def test_archiving_stops_a_session_and_takes_its_calls_along(dashboard):
    sessions, codex = dashboard.sessions, dashboard.sessions.clis["codex"]
    told = []

    async def archive(native_id, archived):
        told.append((native_id, archived))

    codex.archive = archive
    caller = await sessions.start(project=dashboard.shop, cli="claude", prompt="hi there")
    await until(lambda: caller.reply)
    call = await sessions.call(caller, "codex", "do it")
    called = sessions.get(call.session)
    await until(lambda: call.answer)
    post = dashboard.client.post
    assert (await post(f"/api/sessions/{caller.id}/archive", json={})).status == 200
    assert caller.archived and called.archived and not caller.running and not called.running
    assert told == [(called.native_id, True)]

    assert (await post(f"/api/sessions/{called.id}/unarchive", json={})).status == 200
    assert not called.archived and told[-1] == (called.native_id, False)
    await sessions.resume(caller.id)
    assert caller.running and not caller.archived


async def test_a_handed_off_session_goes_to_the_archive_by_itself(dashboard):
    sessions = dashboard.sessions
    old = await sessions.start(project=dashboard.shop, cli="claude", prompt="hi there")
    await until(lambda: old.reply)
    old.handoff = "asked"
    new = await sessions.complete_handoff(old, "carry on please")
    assert not old.archived
    await until(lambda: old.archived, 14)
    assert old.successor == new.id and new.running and not new.archived


async def test_sessions_from_elsewhere_can_be_archived(dashboard):
    cli = dashboard.sessions.clis["claude"]
    cli.past = [
        Past("claude", "n1", dashboard.shop, "Old", time.time()),
        Past("claude", "n2", dashboard.shop, "Live", time.time(), pid=1, status="running"),
        Past("claude", "n3", dashboard.shop, "Archived in the CLI", 5.0, archived=True),
    ]
    await dashboard.sessions.scan()
    patch = dashboard.client.patch

    async def archived():
        state = await (await dashboard.client.get("/api/state")).json()
        return {item["native_id"]: bool(item["archived"]) for item in state["external"]}

    assert await archived() == {"n1": False, "n2": False, "n3": True}
    put_away = {"cli": "claude", "archived": True}
    assert (await patch("/api/past", json=put_away | {"native_id": "n1"})).status == 200
    assert (await patch("/api/past", json=put_away | {"native_id": "n2"})).status == 400
    assert await archived() == {"n1": True, "n2": False, "n3": True}
    back = {"cli": "claude", "native_id": "n1", "archived": False}
    assert (await patch("/api/past", json=back)).status == 200
    assert (await archived())["n1"] is False


async def test_only_real_session_ids_reach_the_file_system(dashboard):
    get = dashboard.client.get
    for bad in ("../../etc/passwd", "*", ""):
        response = await get("/api/transcript", params={"cli": "claude", "id": bad})
        assert response.status == 400


def test_claude_conversations_are_read_without_the_machinery(tmp_path, monkeypatch):
    monkeypatch.setattr(clis, "CLAUDE_DIR", tmp_path)
    path = tmp_path / "projects/-work/abc.jsonl"
    path.parent.mkdir(parents=True)

    def user(content, **more):
        return {"type": "user", "message": {"content": content}} | more

    def agent(*parts, **more):
        return {"type": "assistant", "message": {"content": list(parts)}} | more

    lines = [
        user("<command-name>/clear</command-name>"),
        user("injected", isMeta=True),
        user("Fix the build"),
        agent({"type": "thinking", "thinking": "hm"}, {"type": "text", "text": "On it."}),
        agent({"type": "tool_use", "name": "Bash"}),
        user([{"type": "tool_result", "content": "ok"}]),
        agent({"type": "text", "text": "from a helper"}, isSidechain=True),
        user([{"type": "text", "text": "Thanks"}]),
    ]
    path.write_text("".join(json.dumps(line) + "\n" for line in lines))
    found = [(item["role"], item["text"]) for item in Claude().messages("abc")]
    assert found == [("user", "Fix the build"), ("agent", "On it."), ("user", "Thanks")]


def test_antigravity_conversations_show_what_was_asked(tmp_path, monkeypatch):
    monkeypatch.setattr(clis, "AGY_DIR", tmp_path)
    path = Antigravity().transcript("abc")
    path.parent.mkdir(parents=True)
    asked = (
        "<USER_REQUEST>\nSay hi\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\nx\n</ADDITIONAL_METADATA>"
    )
    lines = [
        {"type": "USER_INPUT", "content": asked, "created_at": "2026-12-28T20:29:39Z"},
        {"type": "RUN_COMMAND", "content": "ls"},
        {"type": "PLANNER_RESPONSE", "content": "Hi"},
    ]
    path.write_text("".join(json.dumps(line) + "\n" for line in lines))
    found = [(item["role"], item["text"]) for item in Antigravity().messages("abc")]
    assert found == [("user", "Say hi"), ("agent", "Hi")]
