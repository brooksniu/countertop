import asyncio
import os
import time

import pytest

from countertop import files
from countertop.clis import Reading
from countertop.config import Store
from countertop.files import Uploads, WrongPlace, clean_name
from countertop.sessions import SessionError


async def until(check, seconds=8):
    async with asyncio.timeout(seconds):
        while not check():
            await asyncio.sleep(0.02)


async def begin(board, name, size, **more):
    answer = await board.client.post("/api/uploads", json={"name": name, "size": size} | more)
    return answer.status, await answer.json()


async def send(board, key, at, data):
    answer = await board.client.put(f"/api/uploads/{key}?at={at}", data=data)
    return answer.status, (await answer.json() if answer.status != 404 else None)


@pytest.mark.parametrize(
    ("given", "name"),
    [
        ("Screenshot 2026-12-29 at 9.41.12 AM.png", "Screenshot-2026-12-29-at-9.41.12-AM.png"),
        ("../../etc/passwd", "passwd"),
        ("..\\..\\boot.ini", "boot.ini"),
        ("a'b\"c`$(rm -rf ~)\x1b[201~\r.pdf", "a-b-c-rm-rf-201.pdf"),
        (".env", "env"),
        ("--help", "help"),
        ("报告 最终.pdf", "报告-最终.pdf"),
        ("???", "file"),
        ("", "file"),
        ("x" * 300 + ".png", "x" * 120 + ".png"),
        ("𠀀" * 100 + ".png", "𠀀" * 30 + ".png"),  # a file system counts bytes
    ],
)
def test_names_are_one_plain_word(given, name):
    assert clean_name(given) == name


async def test_a_file_arrives_in_pieces_and_lands_in_the_prompt(dashboard):
    session = await dashboard.sessions.start(project=dashboard.shop, cli="claude", prompt="hi")
    await until(lambda: session.status == "idle" and session.reply)
    _, upload = await begin(dashboard, "my notes.txt", 10, session=session.id)
    key = upload["id"]
    assert await send(dashboard, key, 0, b"01234") == (200, upload | {"at": 5})
    # The line broke, and the page does not know how much arrived.
    assert (await send(dashboard, key, 0, b"01234"))[0] == 409
    assert (await (await dashboard.client.get(f"/api/uploads/{key}")).json())["at"] == 5
    add = f"/api/uploads/{key}/add"
    assert (await dashboard.client.post(add)).status == 400  # it is not complete
    assert (await send(dashboard, key, 5, b"56789"))[0] == 200
    folder = dashboard.sessions.files_of(session)
    path = folder / "my-notes.txt"
    assert path.read_bytes() == b"0123456789"
    assert (path.stat().st_mode & 0o777, folder.stat().st_mode & 0o777) == (0o600, 0o700)
    assert str(dashboard.projects.root) not in str(path)
    assert (await dashboard.client.post(add)).status == 200
    assert dashboard.sessions.typed[session.id] > 10  # so nothing else types over it
    dashboard.sessions.terminal_input(session.id, b"what is this?\r")
    await until(lambda: session.reply == f"echo: {path} what is this?")
    # The same name again does not replace the first one.
    _, second = await begin(dashboard, "my notes.txt", 1, session=session.id)
    await send(dashboard, second["id"], 0, b"x")
    assert sorted(item.name for item in folder.iterdir()) == ["my-notes-2.txt", "my-notes.txt"]
    # Taking a character away again does not make the prompt count as empty.
    await dashboard.client.post(f"/api/uploads/{second['id']}/add")
    dashboard.sessions.terminal_input(session.id, b"\x7f\x7f")
    assert dashboard.sessions.typed[session.id] > 10
    await dashboard.sessions.delete(session.id)
    assert not folder.exists()


async def test_limits_and_unknown_uploads(dashboard, monkeypatch):
    assert (await begin(dashboard, "big", files.LARGEST + 1))[0] == 400
    assert (await begin(dashboard, "minus", -1))[0] == 400
    _, upload = await begin(dashboard, "small", 3)
    status, answer = await send(dashboard, upload["id"], 0, b"too much")
    assert status == 400 and "larger" in answer["error"]
    assert (await send(dashboard, "nope", 0, b"x"))[0] == 404
    monkeypatch.setattr(files, "SPARE", 10**18)
    status, answer = await begin(dashboard, "any", 3)
    assert status == 400 and "space" in answer["error"]
    # Everything else about the size of a request stays as strict as it was.
    huge = {"name": "x" * 5 * 1024 * 1024}
    assert (await dashboard.client.post("/api/projects", json=huge)).status == 413


async def test_files_need_the_same_sign_in_as_everything_else(dashboard):
    evil = {"Origin": "https://evil.example"}
    client, body = dashboard.client, {"name": "a", "size": 1}
    assert (await client.post("/api/uploads", json=body, headers=evil)).status == 403
    remote = {"Host": "agents.example.com", "Cf-Ray": "1"}
    for method in ("GET", "PUT", "DELETE"):
        assert (await client.request(method, "/api/uploads/x?at=0", headers=remote)).status == 403


async def test_a_new_session_starts_with_its_files(dashboard):
    _, first = await begin(dashboard, "plan.pdf", 2)
    _, second = await begin(dashboard, "photo.jpg", 2)
    for key in (first["id"], second["id"]):
        await send(dashboard, key, 0, b"ab")
    _, stray = await begin(dashboard, "other.txt", 2)  # not complete
    body = {"project": dashboard.shop, "cli": "codex", "prompt": "compare", "permission": "ask"}
    post = dashboard.client.post
    for wrong in ([stray["id"]], [first["id"], "gone"]):
        assert (await post("/api/sessions", json=body | {"uploads": wrong})).status == 400
    keys = [first["id"], second["id"]]
    answer = await (await post("/api/sessions", json=body | {"uploads": keys})).json()
    session = dashboard.sessions.get(answer["id"])
    folder = dashboard.sessions.files_of(session)
    spec = dashboard.clis_spec("codex")
    assert spec.prompt == f"{folder}/plan.pdf {folder}/photo.jpg compare"
    assert spec.files == folder and session.title == "compare"
    assert not dashboard.sessions.uploads.items.keys() & set(keys)
    # Its successor may need them, so they stay until both are gone.
    await until(lambda: session.status == "idle" and session.reply)
    session.handoff = "asked"
    successor = await dashboard.sessions.complete_handoff(session, "go on with plan.pdf")
    assert dashboard.sessions.files_of(successor) == folder
    for each, stays in ((session, True), (successor, False)):
        await dashboard.sessions.stop_and_wait(each)
        dashboard.sessions.forget(each)  # what deleting does here
        assert (folder / "plan.pdf").exists() == stays


async def test_a_restart_forgets_no_upload(dashboard):
    session = await dashboard.sessions.start(project=dashboard.shop, cli="claude", prompt="hi")
    _, half = await begin(dashboard, "half.txt", 4, session=session.id)
    await send(dashboard, half["id"], 0, b"ab")
    _, whole = await begin(dashboard, "whole.txt", 2)
    await send(dashboard, whole["id"], 0, b"ab")
    _, gone = await begin(dashboard, "gone.txt", 2)
    dashboard.sessions.uploads.items[gone["id"]].part.unlink()
    before = dashboard.sessions.uploads
    after = dashboard.sessions.uploads = Uploads(before.folder, before.store)
    assert {key: item.at for key, item in after.items.items()} == {half["id"]: 2, whole["id"]: 2}
    assert after.store.all("upload").keys() == after.items.keys()
    assert (await send(dashboard, half["id"], 2, b"cd"))[0] == 200
    assert after.items[half["id"]].path.read_bytes() == b"abcd"
    body = {"project": dashboard.shop, "cli": "codex", "uploads": [whole["id"]]}
    assert (await dashboard.client.post("/api/sessions", json=body)).status == 200
    assert "/whole.txt" in dashboard.clis_spec("codex").prompt


async def arrive(board, name, session, data=b"x"):
    """Upload a small file, and return what puts it into the prompt."""
    _, upload = await begin(board, name, len(data), session=session.id)
    await send(board, upload["id"], 0, data)

    async def add():
        answer = await board.client.post(f"/api/uploads/{upload['id']}/add")
        return answer.status, (await answer.json()).get("wait") if answer.status == 200 else None

    return upload["id"], add


async def test_a_file_waits_until_it_can_go_into_the_prompt(dashboard):
    now = Reading()
    dashboard.sessions.clis["claude"].poll = lambda *_: now
    session = await dashboard.sessions.start(project=dashboard.shop, cli="claude")
    _, add = await arrive(dashboard, "a.txt", session)
    typed = dashboard.sessions.typed
    assert "is ready" in (await add())[1]
    for reading, why in (
        (Reading(status="waiting"), "question on screen"),
        (Reading(status="idle", away=True), "list of agents"),
    ):
        now = reading
        await until(lambda r=reading: session.status == r.status)
        await until(lambda r=reading: dashboard.sessions.memos[session.id].get("away") == r.away)
        assert why in (await add())[1]
    now = Reading(status="idle")
    await until(lambda: not dashboard.sessions.memos[session.id]["away"])
    session.handoff = "asked"
    assert "handoff" in (await add())[1] and not typed[session.id]
    session.handoff = ""
    assert await add() == (200, "") and typed[session.id]
    assert (await add())[0] == 404


async def test_two_requests_add_a_file_once_and_removing_it_wins(dashboard):
    session = await dashboard.sessions.start(project=dashboard.shop, cli="claude", prompt="hi")
    await until(lambda: session.status == "idle" and session.reply)
    pasted, paste = [], dashboard.sessions.paste

    async def watch(session, text):
        pasted.append(text)
        await paste(session, text)

    dashboard.sessions.paste = watch
    _, add = await arrive(dashboard, "a.txt", session)
    key, late = await arrive(dashboard, "b.txt", session)
    # The line broke while the first request still waited, so the page asked again.
    both = [asyncio.create_task(add()), asyncio.create_task(add()), asyncio.create_task(late())]
    await asyncio.sleep(0.1)
    await dashboard.client.delete(f"/api/uploads/{key}")
    await asyncio.gather(*both)
    assert [text.rsplit("/", 1)[-1] for text in pasted] == ["a.txt "]


async def test_a_file_follows_a_handoff(dashboard):
    session = await dashboard.sessions.start(project=dashboard.shop, cli="claude", prompt="hi")
    await until(lambda: session.status == "idle" and session.reply)
    _, add = await arrive(dashboard, "a.txt", session)
    session.handoff = "asked"
    successor = await dashboard.sessions.complete_handoff(session, "go on")
    await until(lambda: successor.status == "idle" and successor.reply)
    assert await add() == (200, "")
    typed = dashboard.sessions.typed
    assert typed[successor.id] and not typed.get(session.id)
    _, upload = await begin(dashboard, "b.txt", 1, session=session.id)  # a page that is behind
    assert dashboard.sessions.uploads.items[upload["id"]].session == successor.id


async def test_a_reminder_waits_for_what_is_being_written(dashboard):
    session = await dashboard.sessions.start(project=dashboard.shop, cli="claude", prompt="hi")
    await until(lambda: session.status == "idle" and session.reply)
    session.handoff, turn = "asked", session.turn
    dashboard.sessions.terminal_input(session.id, b"half")
    await asyncio.sleep(2.5)
    assert (session.handoff, session.turn) == ("asked", turn)  # and it can still be completed
    dashboard.sessions.terminal_input(session.id, b"\x7f" * 4)  # they thought better of it
    dashboard.sessions.check_handoffs()
    await asyncio.sleep(0.05)
    assert not dashboard.sessions.memos[session.id].get(
        "requesting"
    )  # had it been sent, a turn would start about now
    await until(lambda: "not finished yet" in session.reply)
    assert session.handoff in ("reminded", "failed")


async def test_nothing_sends_what_someone_else_wrote(dashboard):
    sessions = dashboard.sessions
    session = await sessions.start(project=dashboard.shop, cli="claude", prompt="hi")
    await until(lambda: session.status == "idle" and session.reply)
    call = await sessions.call(session, "codex", "do it")
    called = sessions.get(call.session)
    await until(lambda: call.answer)
    _, add = await arrive(dashboard, "a.txt", called)
    await add()
    with pytest.raises(SessionError, match="writing in that session"):
        await sessions.send_to_call(session, call.id, "and now this")
    sessions.clis["codex"].poll = lambda *_: Reading()  # its state is only said here from now on
    # Enter on a question does not send the prompt behind it.
    called.status = "waiting"
    sessions.terminal_input(called.id, b"1\r")
    called.status = "idle"
    assert sessions.typed[called.id]
    with pytest.raises(SessionError, match="unsent text"):
        await sessions.send_prompt(called, "a notice that was already on its way")
    # Nor does a restart make it look empty.
    sessions.typed.clear()
    sessions.memos.clear()
    called.status = "waiting"
    await sessions.reconcile()
    assert sessions.typed[called.id] and sessions.memos[called.id]["asking"]


async def test_a_picture_is_gone_after_two_backspaces(dashboard):
    session = await dashboard.sessions.start(project=dashboard.shop, cli="claude", prompt="hi")
    await until(lambda: session.status == "idle" and session.reply)
    _, add = await arrive(dashboard, "a.PNG", session)
    await add()
    assert dashboard.sessions.typed[session.id] and session.unsent
    dashboard.sessions.terminal_input(session.id, b"\x7f\x7f")
    assert not dashboard.sessions.typed[session.id] and not session.unsent


async def test_a_failed_start_keeps_the_files(dashboard, monkeypatch):
    keys = []
    for name in ("a.txt", "b.txt"):  # each has a folder of its own until the session starts
        _, upload = await begin(dashboard, name, 1)
        await send(dashboard, upload["id"], 0, b"x")
        keys.append(upload["id"])
    body = {"project": dashboard.shop, "cli": "codex", "uploads": keys}
    launch = dashboard.sessions.clis["codex"].launch

    def fail(spec):
        raise OSError("not installed")

    monkeypatch.setattr(dashboard.sessions.clis["codex"], "launch", fail)
    assert (await dashboard.client.post("/api/sessions", json=body)).status == 400
    monkeypatch.setattr(dashboard.sessions.clis["codex"], "launch", launch)
    answer = await (await dashboard.client.post("/api/sessions", json=body)).json()
    folder = dashboard.sessions.files_of(dashboard.sessions.get(answer["id"]))
    assert sorted(item.name for item in folder.iterdir()) == ["a.txt", "b.txt"]
    assert [item.name for item in folder.parent.iterdir()] == [folder.name]


async def test_cancelling_and_tidying(dashboard, tmp_path):
    _, upload = await begin(dashboard, "a.txt", 4)
    await send(dashboard, upload["id"], 0, b"ab")
    folder = dashboard.sessions.uploads.items[upload["id"]].folder
    assert (await dashboard.client.delete(f"/api/uploads/{upload['id']}")).status == 200
    assert not folder.exists()

    session = await dashboard.sessions.start(project=dashboard.shop, cli="claude")
    key, _ = await arrive(dashboard, "never-used.txt", session)
    path = dashboard.sessions.uploads.items[key].path
    old = time.time() - files.KEEP_UNUSED - 60
    os.utime(path, (old, old))
    dashboard.sessions.tidy_files()
    assert not path.exists() and key not in dashboard.store.all("upload")

    uploads = Uploads(tmp_path / "uploads", dashboard.store)
    old = time.time() - files.KEEP_UNUSED - 60
    kept, left, fresh = (uploads.folder_of(name) for name in ("kept", "left", "fresh"))
    for place in (kept, left, fresh):
        (place / "file.txt").write_text("x")
    unfinished = kept / ".abc.part"
    unfinished.write_text("x")
    for path in (unfinished, kept, left):
        os.utime(path, (old, old))
    busy = uploads.folder_of("busy")  # begun long ago, and still being written
    (busy / ".x.part").write_text("x")
    os.utime(busy, (old, old))
    os.utime(left / "file.txt", (old, old))
    os.utime(left, (old, old))
    uploads.tidy({"kept"})
    assert (busy / ".x.part").exists()
    assert (kept / "file.txt").exists() and not unfinished.exists()
    assert fresh.exists() and not left.exists()


async def test_the_files_of_a_session_are_never_tidied_away(dashboard):
    session = await dashboard.sessions.start(project=dashboard.shop, cli="claude")
    path = dashboard.sessions.files_of(session) / "a.txt"
    path.write_text("x")
    old = time.time() - files.KEEP_UNUSED - 60
    for item in (path, path.parent):
        os.utime(item, (old, old))
    dashboard.sessions.tidy_files()
    assert path.exists()


async def test_an_older_request_does_not_write_into_a_newer_one(tmp_path):
    uploads = Uploads(tmp_path / "uploads", Store(tmp_path / "test.db"))
    upload = uploads.begin("a.bin", 6, session=None, folder=None)
    hold = asyncio.Event()

    async def slow():
        yield b"ab"
        await hold.wait()  # the line is dead, but nobody has noticed yet
        yield b"XX"

    async def quick():
        yield b"cdef"

    lingering = asyncio.create_task(uploads.receive(upload, 0, slow()))
    await until(lambda: upload.at == 2)
    await uploads.receive(upload, 2, quick())
    hold.set()
    with pytest.raises(WrongPlace):
        await lingering
    assert upload.path.read_bytes() == b"abcdef"


async def test_a_session_and_its_successor_know_where_the_files_are(dashboard):
    async def told(session):
        message = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
        headers = {"Authorization": f"Bearer {session.token}"}
        answer = await dashboard.client.post("/mcp", json=message, headers=headers)
        return (await answer.json())["result"]["instructions"]

    session = await dashboard.sessions.start(project=dashboard.shop, cli="claude", prompt="hi")
    await until(lambda: session.status == "idle" and session.reply)
    folder = dashboard.sessions.files_of(session)
    assert f"`{folder}`" in await told(session) and folder.is_dir()
    session.handoff = "asked"
    successor = await dashboard.sessions.complete_handoff(session, "go on")
    assert f"`{folder}`" in await told(successor)
