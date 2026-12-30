import asyncio
import time

import pytest

from countertop import clis
from countertop.clis import Antigravity, Claude, Codex, Past

ONE, TWO = "00000000-0000-7000-8000-00000000000a", "00000000-0000-4000-8000-00000000000b"


async def until(check, seconds=10):
    async with asyncio.timeout(seconds):
        while not check():
            await asyncio.sleep(0.02)


async def test_deleting_removes_a_session_everywhere(dashboard):
    sessions, delete = dashboard.sessions, dashboard.client.delete
    caller = await sessions.start(project=dashboard.shop, cli="claude", prompt="hi there")
    await until(lambda: caller.reply)
    call = await sessions.call(caller, "codex", "do it")
    called = sessions.get(call.session)
    await until(lambda: call.answer)
    called.native_id = ONE
    assert (await delete(f"/api/sessions/{called.id}")).status == 200
    assert sessions.clis["codex"].deleted == [ONE]
    assert called.id not in sessions.items and not sessions.calls
    assert dashboard.store.get("session", called.id) is None
    assert caller.running


async def test_a_session_stays_when_its_cli_does_not_delete_it(dashboard):
    sessions = dashboard.sessions
    session = await sessions.start(project=dashboard.shop, cli="codex", prompt="hi there")
    await until(lambda: session.reply)
    session.native_id, sessions.clis["codex"].stubborn = ONE, True
    response = await dashboard.client.delete(f"/api/sessions/{session.id}")
    assert response.status == 400 and "did not delete" in (await response.json())["error"]
    assert session.id in sessions.items


async def test_the_link_between_handed_off_sessions_is_cleaned_up(dashboard):
    sessions = dashboard.sessions
    old = await sessions.start(project=dashboard.shop, cli="claude", prompt="hi there")
    await until(lambda: old.reply)
    old.handoff = "asked"
    new = await sessions.complete_handoff(old, "carry on please")
    await until(lambda: old.archived, 14)
    old.native_id = ONE
    await sessions.delete(old.id)
    assert new.predecessor is None and new.running


async def test_sessions_from_elsewhere_can_be_renamed_and_deleted(dashboard):
    cli, now = dashboard.sessions.clis["claude"], time.time()
    cli.past = [
        Past("claude", ONE, dashboard.shop, "Old", now),
        Past("claude", TWO, dashboard.shop, "Live", now, pid=1, status="running"),
    ]
    await dashboard.sessions.scan()

    async def titles():
        state = await (await dashboard.client.get("/api/state")).json()
        return {item["native_id"]: item["title"] for item in state["external"]}

    name = {"cli": "claude", "native_id": ONE, "title": "Better name"}
    assert (await dashboard.client.patch("/api/past", json=name)).status == 200
    assert await titles() == {ONE: "Better name", TWO: "Live"}
    delete = dashboard.client.delete
    assert (await delete("/api/past", json={"cli": "claude", "native_id": TWO})).status == 400
    assert (await delete("/api/past", json={"cli": "claude", "native_id": ONE})).status == 200
    assert await titles() == {TWO: "Live"} and cli.deleted == [ONE]


async def test_only_a_full_id_is_ever_deleted(dashboard):
    cli = dashboard.sessions.clis["agy"]
    for bad in ("", "*", "../x", "n1"):
        cli.past = [Past("agy", bad, dashboard.shop, "Odd", 1.0)]
        await dashboard.sessions.scan()
        await dashboard.client.delete("/api/past", json={"cli": "agy", "native_id": bad})
    assert cli.deleted == []


def test_claude_files_of_one_session_are_removed_and_no_others(tmp_path, monkeypatch):
    monkeypatch.setattr(clis, "CLAUDE_DIR", tmp_path)
    for name in (ONE, TWO):
        (tmp_path / f"projects/-work/{name}/tool-results").mkdir(parents=True)
        (tmp_path / f"projects/-work/{name}.jsonl").write_text("{}\n")
        (tmp_path / f"file-history/{name}").mkdir(parents=True)
    (tmp_path / "projects/-work/memory").mkdir()
    assert Claude().remove_files(ONE)
    left = {str(path.relative_to(tmp_path)) for path in tmp_path.rglob("*")}
    assert not any(ONE in path for path in left)
    assert {f"projects/-work/{TWO}.jsonl", f"file-history/{TWO}", "projects/-work/memory"} <= left


@pytest.mark.parametrize("cli", [Codex(), Antigravity()], ids=lambda c: c.id)
async def test_the_clis_are_told_exactly_which_session(cli, monkeypatch, tmp_path):
    ran = []

    async def output(*argv, **more):
        ran.append(argv)
        return ""

    monkeypatch.setattr(clis, "output", output)
    monkeypatch.setattr(clis, "AGY_DIR", tmp_path)
    monkeypatch.setattr(clis, "CODEX_DIR", tmp_path)
    assert await cli.delete(ONE)
    assert ran[0][-1] == ONE
    assert not await Antigravity().delete("") and len(ran) == 1
