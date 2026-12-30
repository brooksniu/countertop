"""Use a dashboard session from an ordinary terminal, side by side with the browser."""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import json
import os
import re
import signal
import struct
import sys
import termios
import tty

import aiohttp

from .arguments import understand
from .config import PORT, STATE_DIR
from .wire import FOCUS, Focus

URL = f"http://127.0.0.1:{PORT}"
LEAVE = (b"\x1d", b"\x1b[93;5u")  # Ctrl+], in both ways terminals send it
REPLAY = 256 * 1024
# Put back everything a full-screen program may have switched on.
RESET = (
    b"\x1b[?1000l\x1b[?1002l\x1b[?1003l\x1b[?1006l\x1b[?1004l\x1b[?2004l\x1b[?2026l"
    b"\x1b[?1049l\x1b[?25h\x1b[<u\x1b[=0;1u\x1b[>4;0m\x1b[0m"
)
CLEAR = b"\x1b[0m\x1b[2J\x1b[H"
# What still has to reach this terminal while the session is drawn for a larger screen.
MODES = re.compile(
    rb"\x1b\[\?[\d;]+[hl]|\x1b\[[<>=][\d;]*[um]|\x1b\][02];[^\x07\x1b]*(?:\x07|\x1b\\)"
)
COVER = (
    CLEAR + b"[Countertop] This session is being used on a larger screen.\r\n"
    b"Press any key to continue here.\r\n"
)
# Questions to the terminal. The terminal host has answered them already, so this terminal must
# not see them, or its own answers would arrive as typed text.
QUESTION = re.compile(
    rb"\x1b\[[>=]?0?c|\x1b\[\??[56]n|\x1b\[>0?q|\x1b\[\?u|\x1b\[\??[\d;]*\$p|\x1b\[1[4-9]t"
    rb"|\x1b\](?:4;\d+|1[0-9]);\?(?:\x07|\x1b\\)|\x1bP[+$]q[^\x1b]*\x1b\\"
)
UNFINISHED = re.compile(rb"\x1b(?:\[[?>=]?[\d;]*\$?|\][\d;?]{0,12}\x1b?|P[^\x1b]{0,64}\x1b?)?$")
# These describe the terminal window itself. The session is shown on other screens too.
WINDOW_VARIABLES = re.compile(
    r"TERM|TERM_PROGRAM.*|TERMINFO.*|COLORTERM|COLUMNS|LINES|VTE_VERSION|WT_.*|KITTY_.*|GHOSTTY_.*"
    r"|ITERM_.*|LC_TERMINAL.*|WEZTERM_.*|ALACRITTY_.*|KONSOLE_.*|TMUX.*|STY|CLAUDE.*|AI_AGENT"
    r"|COUNTERTOP.*|_|SHLVL|PWD|OLDPWD"
)


class Quiet:
    """Takes the questions out of a program's output, across chunk borders."""

    def __init__(self) -> None:
        self.held = b""

    def feed(self, data: bytes) -> bytes:
        data = QUESTION.sub(b"", self.held + data)
        tail = UNFINISHED.search(data)
        self.held = tail.group() if tail else b""
        return data[: len(data) - len(self.held)]


def say(text: str) -> None:
    print(f"[Countertop] {text}", file=sys.stderr)


def window() -> dict:
    rows, cols, _, _ = struct.unpack("HHHH", fcntl.ioctl(1, termios.TIOCGWINSZ, b"\0" * 8))
    return {"type": "resize", "rows": rows or 40, "cols": cols or 120, "claim": True}


class Screen:
    """This terminal, attached to one session."""

    def __init__(self, http: aiohttp.ClientSession, key: str):
        self.http, self.key = http, key
        self.socket: aiohttp.ClientWebSocketResponse | None = None
        self.over = asyncio.Event()
        self.code, self.left = 0, False
        self.covered = False  # drawn for a larger screen, so a note is shown instead
        self.focus = Focus()
        self.sends: set[asyncio.Task] = set()

    def post(self, work) -> None:
        async def quietly() -> None:
            with contextlib.suppress(ConnectionError, aiohttp.ClientError):
                await work

        task = asyncio.ensure_future(quietly())
        self.sends.add(task)
        task.add_done_callback(self.sends.discard)

    def leave(self) -> None:
        self.left = True
        self.over.set()

    def typed(self) -> None:
        try:
            data = os.read(0, 65536)
        except OSError:
            data = b""
        if not data or data in LEAVE:
            self.leave()
        elif self.socket and not self.socket.closed:
            used = self.focus.used(data)
            if self.covered and used:  # this key only brings the session back
                self.post(self.socket.send_json(window()))
            elif self.covered:  # the mouse means nothing on the note that is shown now
                if reports := b"".join(b"\x1b[" + state for state in FOCUS.findall(data)):
                    self.post(self.socket.send_bytes(reports))
            else:
                self.post(self.socket.send_bytes(data))
        elif data == b"\x03":  # nobody is listening, so Ctrl+C is for us
            self.leave()

    def resized(self) -> None:
        if self.socket and not self.socket.closed:
            self.post(self.socket.send_json(window()))

    def print(self, data: bytes) -> None:
        if self.covered:
            modes = b"".join(MODES.findall(data))
            data = modes + COVER if b"[?1049" in modes else modes
        if data:
            os.write(1, data)

    def fit(self, shape: dict) -> bool:
        """Note the session's size. Returns whether it has to be drawn again."""
        mine, before = window(), self.covered
        self.covered = shape["rows"] > mine["rows"] or shape["cols"] > mine["cols"]
        if self.covered and not before:
            os.write(1, COVER)
        elif before and not self.covered:
            os.write(1, CLEAR)
            return True
        return False

    async def run(self) -> int:
        loop = asyncio.get_running_loop()
        before = termios.tcgetattr(0)
        tty.setraw(0)
        loop.add_reader(0, self.typed)
        loop.add_signal_handler(signal.SIGWINCH, self.resized)
        for number in (signal.SIGHUP, signal.SIGTERM):
            loop.add_signal_handler(number, self.leave)
        follow = asyncio.create_task(self.follow())
        try:
            await self.over.wait()
        finally:
            follow.cancel()
            loop.remove_reader(0)
            with contextlib.suppress(OSError, termios.error):
                os.write(1, RESET)
                termios.tcsetattr(0, termios.TCSADRAIN, before)
        return self.code

    async def follow(self) -> None:
        first, failures = True, 0
        while not self.over.is_set():
            with contextlib.suppress(aiohttp.ClientError, ConnectionError, TimeoutError):
                url = f"{URL}/ws/terminal/{self.key}"
                if first:  # it is opened now, which counts as use. Connecting again does not
                    size = window()
                    url += f"?rows={size['rows']}&cols={size['cols']}"
                async with self.http.ws_connect(url, heartbeat=25, max_msg_size=0) as self.socket:
                    failures = 0
                    first = await self.show(first)
            failures += 1
            if failures == 6:
                os.write(1, b"\r\n[Countertop] Reconnecting. Ctrl+] leaves.\r\n")
            await asyncio.sleep(0.4)

    async def show(self, first: bool) -> bool:
        """Print one connection's output. Returns whether the next one starts from nothing."""
        quiet, live = Quiet(), False
        async for message in self.socket:
            if message.type == aiohttp.WSMsgType.BINARY:
                data = message.data
                if not live:
                    if not first:
                        continue  # this terminal has it already
                    if len(data) > REPLAY:
                        data = data[data.find(b"\n", len(data) - REPLAY) + 1 :]
                self.print(quiet.feed(data))
                continue
            event = json.loads(message.data)
            if event["type"] == "replay" and not event["alive"]:
                self.over.set()
            elif event["type"] == "live":
                if not first:
                    await self.socket.send_json(window() | {"claim": False})
                if not first or event.get("printed"):
                    await self.socket.send_json({"type": "redraw"})
                live, first = True, False
            elif event["type"] == "shape":
                if self.fit(event):
                    await self.socket.send_json({"type": "redraw"})
            elif event["type"] == "ended":
                self.code = event.get("code") or 0
                self.over.set()
            elif event["type"] == "gone":
                self.over.set()
            elif event["type"] == "handoff":
                self.key, self.covered = event["to"], False
                os.write(1, RESET + CLEAR)
                return True
        return False


async def attach(http: aiohttp.ClientSession, key: str) -> int:
    screen = Screen(http, key)
    code = await screen.run()
    if screen.left:
        with contextlib.suppress(OSError):
            os.write(1, b"\r\n\x1b[J")  # clear what is left of the picture below
        say("Disconnected. The session keeps running. To come back:")
        print(f"  countertop attach {screen.key}", file=sys.stderr)
    return code


async def ask(
    http: aiohttp.ClientSession, method: str, path: str, body: dict | None = None
) -> dict:
    async with http.request(method, URL + path, json=body) as response:
        data = await response.json()
        if response.status != 200:
            raise ValueError(data.get("error", "Something went wrong."))
        return data


async def start(cli: str, args: list[str]) -> int | None:
    """Start a session in the dashboard and show it here. None means the CLI should run alone."""
    env = {k: v for k, v in os.environ.items() if not WINDOW_VARIABLES.fullmatch(k)}
    body = {"cli": cli, "args": args, "cwd": os.getcwd(), "env": env}
    timeout = aiohttp.ClientTimeout(total=None, connect=3)
    async with aiohttp.ClientSession(timeout=timeout) as http:
        try:
            session = await ask(http, "POST", "/internal/run", body)
        except (aiohttp.ClientError, TimeoutError):
            say("Not running, so this session will not show up in it.")
            return None
        except ValueError as error:
            say(f"This session will not show up here: {error}")
            return None
        return await attach(http, session["id"])


def run(cli: str, args: list[str]) -> int:
    if os.isatty(0) and os.isatty(1) and understand(cli, args) is not None:
        code = asyncio.run(start(cli, args))
        if code is not None:
            return code
    try:
        os.execvp(cli, [cli, *args])
    except FileNotFoundError:
        say(f"{cli} is not installed.")
        return 127


async def pick(wanted: str) -> int:
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None, connect=3)) as http:
        try:
            state = await ask(http, "GET", "/api/state")
        except (aiohttp.ClientError, TimeoutError):
            say("Not running. Start it with: systemctl --user start countertop")
            return 1
        running = [item for item in state["sessions"] if item["running"]]
        if wanted:
            running = [
                item
                for item in running
                if item["id"] == wanted or wanted.lower() in item["title"].lower()
            ]
        if not running:
            say("No running session matches." if wanted else "No sessions are running.")
            return 1
        choice = 0
        if len(running) > 1:
            for number, item in enumerate(running, 1):
                project = os.path.basename(item["project"])
                print(
                    f"{number:3}  {item['title']}  ({item['cli']} in {project}, {item['status']})"
                )
            try:
                choice = int(input("Number: ")) - 1
                if not 0 <= choice < len(running):
                    raise ValueError
            except (ValueError, EOFError, KeyboardInterrupt):
                say("Nothing chosen.")
                return 1
        return await attach(http, running[choice]["id"])


# Each function stands alone. Claude Code copies a shell's functions for its own commands, but not
# those with a name that starts with an underscore, so a shared helper would be missing there.
SHELL = """\
# Countertop: sessions started in this terminal are shared with the dashboard.
# To run a CLI on its own instead, put `command` in front, as in: command claude
""" + "".join(
    f"""{cli}() {{
  if [ -t 0 ] && [ -t 1 ] && [ -x "@PROGRAM@" ]; then "@PROGRAM@" run {cli} "$@"
  else command {cli} "$@"; fi
}}
"""
    for cli in ("claude", "codex", "agy")
)
SHELL_FILE = STATE_DIR / "shell.sh"
