"""Sharing a session between an ordinary terminal and the browser."""

import asyncio
import fcntl
import json
import os
import pty
import struct
import subprocess
import sys
import termios

import pytest

from countertop import clis
from countertop.arguments import understand
from countertop.clis import Antigravity, Claude, Codex, Spec
from countertop.local import SHELL, WINDOW_VARIABLES, Quiet

ID = "00000000-0000-7000-8000-00000000000a"


@pytest.mark.parametrize(
    "line",
    [
        "claude mcp list",
        "claude doctor",
        "claude update",
        "claude -p hello",
        "claude --print hello",
        "claude --help",
        "claude --settings x.json",
        "claude --model",
        "claude --bg --model opus",
        "codex exec do-it",
        "codex login",
        "codex --version",
        "codex -C /tmp",
        "agy models",
        "agy -p hello",
        "agy --hub",
    ],
)
def test_anything_but_a_plain_session_is_left_alone(line):
    cli, *args = line.split()
    assert understand(cli, args) is None


def test_plain_sessions_are_understood():
    found = understand("claude", ["--dangerously-skip-permissions"])
    assert (found.permission, found.fresh, found.prompt) == ("bypass", True, "")
    found = understand("claude", ["--model", "opus", "--effort=high", "fix the bug"])
    assert (found.model, found.effort, found.prompt) == ("opus", "high", "fix the bug")
    assert found.permission == "own"
    assert not understand("claude", ["-c"]).fresh
    assert understand("claude", ["--resume", ID]).native_id == ID
    assert understand("claude", ["-r"]).native_id is None
    found = understand("codex", ["resume", ID, "go on then", "-s", "read-only"])
    assert (found.command, found.native_id, found.prompt) == ("resume", ID, "go on then")
    assert found.permission == "ask" and not found.fresh
    found = understand("codex", ["-c", 'model_reasoning_effort="low"', "-m", "gpt-5.6-luna"])
    assert (found.model, found.effort, found.fresh) == ("gpt-5.6-luna", "low", True)
    assert understand("agy", ["-i", "do this", "--mode", "plan"]).prompt == "do this"
    assert understand("agy", ["--conversation", ID]).native_id == ID


def launch(cli, args, tmp_path):
    typed = understand(cli.id, args)
    spec = Spec(
        cwd="/work",
        model=typed.model,
        effort=typed.effort,
        permission=typed.permission,
        native_id="new-id",
        resume=False,
        prompt=typed.prompt,
        url="http://x",
        token="t",
        bundle=tmp_path / "bundle",
        files=tmp_path / "files",
        typed=typed,
    )
    return cli.launch(spec)[0]


def test_what_was_typed_is_passed_on_unchanged(tmp_path, monkeypatch):
    monkeypatch.setattr(clis, "AGY_DIR", tmp_path)
    (tmp_path / "settings.json").write_text(json.dumps({"trustedWorkspaces": ["/mine"]}))
    argv = launch(Claude(), ["--model", "opus", "fix the bug"], tmp_path)
    assert argv[-5:] == ["--session-id", "new-id", "--model", "opus", "fix the bug"]
    assert "--dangerously-skip-permissions" not in argv
    assert "--session-id" not in launch(Claude(), ["--resume"], tmp_path)
    argv = launch(Codex(), ["resume", "--last"], tmp_path)
    assert argv[1] == "resume" and argv[-1] == "--last" and "trust_level" not in " ".join(argv)
    assert launch(Antigravity(), ["-c"], tmp_path)[-1] == "-c"
    trusted = json.loads((tmp_path / "bundle/agy-settings.json").read_text())["trustedWorkspaces"]
    assert "/mine" in trusted and "/work" not in trusted


def test_questions_to_the_terminal_are_taken_out_across_chunks():
    quiet = Quiet()
    seen = (
        quiet.feed(b"a\x1b[") + quiet.feed(b"6nb\x1b]11;?\x1b") + quiet.feed(b"\\c\x1b[c\x1b[1md")
    )
    assert seen == b"abc\x1b[1md"
    assert quiet.feed(b"\x1b[?2026$p\x1b[>0q\x1b[?u\x1b[2J") == b"\x1b[2J"
    assert quiet.feed(b"\x1b]0;title\x07") == b"\x1b]0;title\x07"


def test_only_variables_about_the_window_are_held_back():
    held = {"TERM", "TERM_PROGRAM", "KITTY_PID", "TMUX", "CLAUDECODE", "PWD"}
    kept = {"PATH", "VIRTUAL_ENV", "OPENAI_API_KEY", "SSH_CONNECTION", "TERMINAL_THEME"}
    assert {n for n in held | kept if WINDOW_VARIABLES.fullmatch(n)} == held


class Window:
    """An ordinary terminal window running the `countertop` command."""

    def __init__(self, port, cwd, *argv, rows=30, cols=100, path="/usr/bin:/bin"):
        self.fd, child = pty.openpty()
        self.size(rows, cols)
        env = os.environ | {"COUNTERTOP_PORT": str(port), "TERM": "xterm-256color"}
        env["PATH"] = path  # without the real CLIs, which must never be started by a test
        code = "from countertop.main import main; main()"
        self.process = subprocess.Popen(
            [sys.executable, "-c", code, *argv],
            cwd=cwd,
            env=env,
            stdin=child,
            stdout=child,
            stderr=child,
            start_new_session=True,
            preexec_fn=lambda: fcntl.ioctl(0, termios.TIOCSCTTY, 0),
        )
        os.close(child)
        self.seen = b""
        asyncio.get_running_loop().add_reader(self.fd, self.read)

    def size(self, rows, cols):
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

    def read(self):
        try:
            data = os.read(self.fd, 65536)
        except OSError:
            data = b""
        if not data:
            asyncio.get_running_loop().remove_reader(self.fd)
        self.seen += data

    def type(self, data):
        os.write(self.fd, data)

    async def shows(self, text, seconds=8):
        try:
            await until(lambda: text in self.seen, seconds)
        except TimeoutError:
            raise AssertionError(f"{text!r} is not in {self.seen[-1500:]!r}") from None

    async def closed(self):
        async with asyncio.timeout(8):
            while self.process.poll() is None:
                await asyncio.sleep(0.02)
        return self.process.returncode


async def until(check, seconds=8):
    async with asyncio.timeout(seconds):
        while not check():
            await asyncio.sleep(0.02)


async def test_one_session_on_a_terminal_and_a_browser(dashboard):
    port = dashboard.access.port
    window = Window(port, dashboard.shop, "run", "claude", "first question here")
    await window.shows(b"ready")
    (session,) = dashboard.sessions.items.values()
    await until(lambda: session.reply == "echo: first question here")
    assert session.permission == "own" and session.project == dashboard.shop

    browser = await dashboard.client.ws_connect(f"/ws/terminal/{session.id}")
    await browser.send_json({"type": "resize", "rows": 20, "cols": 60})
    await until(lambda: len(dashboard.viewers[session.id]) == 2)
    await asyncio.sleep(0.2)
    assert dashboard.shapes[session.id] == (30, 100)  # looking on does not change the size
    await browser.send_bytes(b"from the browser\r")
    await until(lambda: session.reply == "echo: from the browser")
    assert dashboard.shapes[session.id] == (20, 60)  # using it does
    window.type(b"from the terminal\r")
    await until(lambda: session.reply == "echo: from the terminal")
    assert dashboard.shapes[session.id] == (30, 100)
    await browser.close()

    window.type(b"\x1d")
    assert await window.closed() == 0
    await window.shows(b"keeps running")
    assert session.running

    again = Window(port, dashboard.shop, "attach", "first question")
    await again.shows(b"ready")  # from here on it takes keys
    again.type(b"back again\r")
    await until(lambda: session.reply == "echo: back again")
    again.type(b"quit\r")
    assert await again.closed() == 0
    assert not session.running


async def test_a_terminal_steps_aside_for_a_larger_screen(dashboard):
    window = Window(dashboard.access.port, dashboard.shop, "run", "claude", rows=24, cols=80)
    await window.shows(b"ready")
    (session,) = dashboard.sessions.items.values()
    await asyncio.sleep(0.3)
    assert b"larger screen" not in window.seen  # it starts at its own size, without a flash
    browser = await dashboard.client.ws_connect(f"/ws/terminal/{session.id}")
    await browser.send_json({"type": "resize", "rows": 50, "cols": 200, "claim": True})
    await window.shows(b"used on a larger screen")
    window.type(
        b"\x1b[I\x1b[I"
    )  # its window has the focus and is asked twice, which is no use of it
    await asyncio.sleep(0.2)
    window.type(b"\x1b[<35;10;20M")  # the mouse passes over it
    await asyncio.sleep(0.2)
    window.type(b"\x1b[O")  # it loses the focus
    await asyncio.sleep(0.2)
    assert dashboard.shapes[session.id] == (50, 200)
    window.type(b"x")  # brings it back, and is not typed into the session
    await until(lambda: dashboard.shapes[session.id] == (24, 80))
    await asyncio.sleep(0.2)
    window.type(b"hello\r")
    await until(lambda: session.reply.endswith("hello"))  # after the reports of its focus
    await browser.send_json({"type": "resize", "rows": 20, "cols": 60, "claim": True})
    await asyncio.sleep(0.3)
    assert window.seen.count(b"used on a larger screen") == 1  # a smaller one fits as it is
    window.type(b"\x1d")
    await window.closed()


async def test_closing_the_window_or_restarting_the_server_keeps_the_session(dashboard):
    window = Window(dashboard.access.port, dashboard.shop, "run", "codex")
    await window.shows(b"ready")
    (session,) = dashboard.sessions.items.values()
    for viewer in list(dashboard.viewers[session.id]):
        viewer.queue.put_nowait(None)  # the server drops the connection
    await asyncio.sleep(1)
    window.type(b"still here\r")
    await until(lambda: session.reply == "echo: still here")
    os.close(window.fd)
    asyncio.get_running_loop().remove_reader(window.fd)
    await window.closed()
    assert session.running


async def test_a_restarted_session_keeps_the_size_of_its_screen(dashboard):
    sessions, sizes = dashboard.sessions, []
    session = await sessions.start(project=dashboard.shop, cli="claude")
    await until(lambda: session.status == "idle")
    ask = dashboard.link.ask

    async def watch(header, data=b""):
        if header["op"] == "spawn":
            sizes.append((header["rows"], header["cols"]))
        return await ask(header, data)

    dashboard.link.ask = watch
    screen = {"type": "resize", "rows": 50, "cols": 200, "claim": True}
    browser = await dashboard.client.ws_connect(f"/ws/terminal/{session.id}")
    await browser.send_json(screen)
    await until(lambda: dashboard.shapes[session.id] == (50, 200))
    sessions.stop(session.id)
    await until(lambda: not session.running)
    await sessions.resume(session.id)
    assert sizes == [(50, 200)]
    # Another screen that opens it now has the right size without having to change anything.
    again = await dashboard.client.ws_connect(f"/ws/terminal/{session.id}")
    async with asyncio.timeout(5):
        while (message := await again.receive()).type.name != "TEXT" or "shape" not in message.data:
            pass
    assert json.loads(message.data) == {"type": "shape", "rows": 50, "cols": 200}
    await browser.close()
    await again.close()


async def test_the_terminal_follows_a_handoff(dashboard):
    window = Window(dashboard.access.port, dashboard.shop, "run", "claude")
    await window.shows(b"ready")
    (old,) = dashboard.sessions.items.values()
    await until(lambda: old.status == "idle")
    old.handoff = "asked"
    new = await dashboard.sessions.complete_handoff(old, "carry on please")
    await until(lambda: dashboard.viewers[new.id])
    await until(lambda: not old.running, 12)
    window.type(b"to the new one\r")
    await until(lambda: new.reply == "echo: to the new one")
    window.type(b"\x1d")
    await window.closed()


async def test_resuming_a_session_that_is_open_joins_it(dashboard):
    session = await dashboard.sessions.start(project=dashboard.shop, cli="claude")
    session.native_id = ID
    run = dashboard.sessions.start_typed
    assert await run("claude", ["--resume", ID], dashboard.shop, {}) is session
    dashboard.sessions.stop(session.id)
    await until(lambda: not session.running)
    assert await run("claude", ["--resume", ID], dashboard.shop, {}) is session
    assert session.running


def test_each_shell_function_works_alone(tmp_path):
    """Agents' own shells keep only some of the functions, and are not terminals."""
    fake = tmp_path / "codex"
    fake.write_text('#!/bin/sh\necho "plain codex: $@"\n')
    fake.chmod(0o755)
    text = SHELL.replace("@PROGRAM@", "/bin/true")
    only = text[text.index("codex()") : text.index("agy()")]
    env = {"PATH": f"{tmp_path}:/usr/bin:/bin"}
    for shell in ("bash", "sh"):
        command = [shell, "-c", f"{only}\ncodex exec 'a b'"]
        result = subprocess.run(command, env=env, capture_output=True, text=True, check=True)
        assert result.stdout == "plain codex: exec a b\n"


async def test_without_the_dashboard_the_cli_runs_by_itself(tmp_path):
    fake = tmp_path / "claude"
    fake.write_text('#!/bin/sh\necho "plain claude: $@"\n')
    fake.chmod(0o755)
    window = Window(1, tmp_path, "run", "claude", "-c", path=f"{tmp_path}:/usr/bin:/bin")
    await window.shows(b"plain claude: -c")
    assert b"Not running" in window.seen
    await window.closed()
