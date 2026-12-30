import asyncio
import json

import pytest

from countertop import clis, projects
from countertop.clis import Claude
from countertop.sessions import SessionError


async def until(check, seconds=10):
    async with asyncio.timeout(seconds):
        while not check():
            await asyncio.sleep(0.02)


async def test_a_session_moves_with_its_memories(dashboard, tmp_path, monkeypatch):
    monkeypatch.setattr(projects, "CLAUDE_DIR", tmp_path / "claude")
    root, sessions = dashboard.projects.root, dashboard.sessions
    old = dashboard.projects.memory_folder(dashboard.projects.get(str(root)))
    old.mkdir(parents=True)
    (old / "likes.md").write_text("tea")
    (old / "both.md").write_text("from the old place")
    (old / "MEMORY.md").write_text("- [Likes](likes.md)\n- [Both](both.md)\n")
    new = root / "shop/.agent-memory/claude"
    new.mkdir(parents=True)
    (new / "both.md").write_text("already here")
    (new / "MEMORY.md").write_text("- [Both](both.md)\n")

    session = await sessions.start(project=str(root), cli="claude", prompt="hi there")
    await until(lambda: session.reply and session.status == "idle")
    names = await dashboard.client.get("/api/memories", params={"project": str(root)})
    assert (await names.json())["notes"] == ["both.md", "likes.md"]
    where, native_id = f"/api/sessions/{session.id}/move", session.native_id
    body = {"project": dashboard.shop, "memories": True}
    assert (await dashboard.client.post(where, json=body)).status == 200
    await until(lambda: any(event["type"] == "note" for event in dashboard.events_seen))
    assert (session.project, session.cwd) == (dashboard.shop, dashboard.shop)
    spec = dashboard.clis_spec("claude")
    assert (spec.cwd, spec.resume, spec.native_id) == (dashboard.shop, True, native_id)
    assert spec.memory_dir == new
    assert (new / "likes.md").read_text() == "tea"
    assert (new / "both.md").read_text() == "already here"
    assert (new / "MEMORY.md").read_text() == "- [Both](both.md)\n- [Likes](likes.md)\n"
    assert (old / "likes.md").exists()


async def test_a_session_moved_by_hand_is_followed(dashboard):
    (dashboard.projects.root / "notes").mkdir()
    session = await dashboard.sessions.start(project=dashboard.shop, cli="claude")
    await until(lambda: session.status == "idle")
    notes = str(dashboard.projects.root / "notes")
    dashboard.sessions.terminal_input(session.id, f"/cd {notes}\r".encode())
    await until(lambda: session.project == notes)
    assert session.cwd == notes


async def test_a_move_waits_for_an_answer_and_reports_a_refusal(dashboard, monkeypatch):
    sessions = dashboard.sessions
    session = await sessions.start(project=str(dashboard.projects.root), cli="claude")
    await until(lambda: session.status == "idle")
    dashboard.sessions.pids.clear()  # nothing is read from the session any more
    session.status = "waiting"
    target = dashboard.projects.get(dashboard.shop)
    move = asyncio.create_task(sessions.finish_move(session, None, target))
    await asyncio.sleep(0.5)
    assert not move.done()
    session.status = "ended"  # the question was answered with "No, exit"
    await move
    assert "was not moved" in dashboard.events_seen[-1]["text"]


async def test_when_a_session_cannot_move(dashboard):
    sessions = dashboard.sessions
    codex = await sessions.start(project=dashboard.shop, cli="codex")
    with pytest.raises(SessionError, match="cannot move"):
        await sessions.move(codex.id, str(dashboard.projects.root), False)
    claude = await sessions.start(project=dashboard.shop, cli="claude")
    await until(lambda: claude.status == "idle")
    with pytest.raises(SessionError, match="already"):
        await sessions.move(claude.id, dashboard.shop, False)
    sessions.terminal_input(claude.id, b"half a")
    with pytest.raises(SessionError, match="unsent"):
        await sessions.move(claude.id, str(dashboard.projects.root), False)


def test_a_moved_session_is_listed_where_it_is_now(tmp_path, monkeypatch):
    monkeypatch.setattr(clis, "CLAUDE_DIR", tmp_path)
    folder = tmp_path / "projects/-work-shop"
    folder.mkdir(parents=True)
    lines = [
        {"type": "user", "cwd": "/work", "entrypoint": "cli", "message": {"content": "Hi there"}},
        {"type": "relocated", "relocatedCwd": "/work/shop"},
        {"type": "assistant", "cwd": "/work/shop/deeper", "message": {"content": []}},
    ]
    (folder / "a.jsonl").write_text("".join(json.dumps(line) + "\n" for line in lines))
    (past,) = Claude().history()
    assert past.cwd == "/work/shop"
