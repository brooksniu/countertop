import asyncio

import pytest

from countertop import host as host_module
from countertop.host import Scanner
from countertop.hostlink import HostError, HostLink


def test_scanner_answers_queries_split_across_chunks():
    scanner = Scanner()
    assert scanner.feed(b"hello\x1b[") == (b"", [])
    reply, events = scanner.feed(b"6n and \x1b]11;?\x1b")
    assert reply == b"\x1b[1;1R" and events == []
    reply, _ = scanner.feed(b"\\")
    assert reply.startswith(b"\x1b]11;rgb:")
    assert scanner.feed(b"plain") == (b"", [])


def test_scanner_reports_titles_and_notifications_once():
    scanner = Scanner()
    _, events = scanner.feed(b"\x1b]0;Working\x07\x1b]9;Approval requested\x07\x1b]9;4;1;50\x07")
    assert events == [("title", "Working"), ("notify", "Approval requested")]
    assert scanner.feed(b"x")[1] == []


@pytest.fixture
async def link(tmp_path, monkeypatch):
    monkeypatch.setattr(host_module, "login_environment", lambda: {"PATH": "/usr/bin:/bin"})
    socket = tmp_path / "host.sock"
    server = asyncio.create_task(host_module.run(socket))
    link = HostLink(socket)
    events = []
    link.on_event = lambda header, data: events.append((header, data))
    link.events = events
    runner = asyncio.create_task(link.run())
    async with asyncio.timeout(5):
        while not link.connected:
            await asyncio.sleep(0.01)
    yield link
    runner.cancel()
    server.cancel()


async def until(check, timeout=5):
    async with asyncio.timeout(timeout):
        while not check():
            await asyncio.sleep(0.01)


async def test_terminal_runs_echoes_and_reports_exit(link):
    argv = ["sh", "-c", "read line; echo got-$line; stty size; exit 3"]
    spawn = {"op": "spawn", "id": "a", "argv": argv, "cwd": "/", "rows": 30, "cols": 90}
    info, _ = await link.ask(spawn)
    assert info["alive"]
    link.send({"op": "input", "id": "a"}, b"hi\r")
    await until(lambda: any(h["op"] == "exit" for h, _ in link.events))
    info, buffer = await link.ask({"op": "buffer", "id": "a"})
    assert b"got-hi" in buffer and b"30 90" in buffer
    assert info["exit_code"] == 3 and not info["alive"]
    await link.ask({"op": "forget", "id": "a"})
    assert (await link.ask({"op": "list"}))[0]["terminals"] == []


async def test_large_paste_arrives_whole(link):
    argv = ["sh", "-c", "stty raw -echo; echo ready; head -c 300000 | wc -c"]
    await link.ask({"op": "spawn", "id": "p", "argv": argv, "cwd": "/"})
    await until(lambda: any(b"ready" in d for _, d in link.events))
    link.send({"op": "input", "id": "p"}, b"x" * 300_000)
    await until(lambda: any(h["op"] == "exit" for h, _ in link.events))
    assert b"300000" in (await link.ask({"op": "buffer", "id": "p"}))[1]


async def test_stop_ends_a_program_that_ignores_sigterm(link, monkeypatch):
    argv = ["sh", "-c", "trap '' TERM; echo up; while :; do sleep 0.1; done"]
    await link.ask({"op": "spawn", "id": "s", "argv": argv, "cwd": "/"})
    await until(lambda: any(b"up" in d for _, d in link.events))
    link.send({"op": "stop", "id": "s"})
    await until(lambda: any(h["op"] == "exit" for h, _ in link.events), timeout=10)


async def test_bad_requests_are_reported(link):
    with pytest.raises(HostError, match="no such terminal"):
        await link.ask({"op": "buffer", "id": "missing"})
    with pytest.raises(HostError):
        await link.ask({"op": "spawn", "id": "b", "argv": ["no-such-program"], "cwd": "/"})
