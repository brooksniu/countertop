"""The terminal host: owns every pseudo-terminal, separately from the web server.

Restarting or updating the web server leaves this process, and so the agents, alone.
The host is also the only one that answers terminal queries. Browsers come and go, and
two of them attached to one terminal would both answer.
"""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import logging
import os
import pwd
import re
import signal
import struct
import subprocess
import termios
from pathlib import Path

from . import wire
from .config import HOST_SOCKET

log = logging.getLogger("countertop.host")

BUFFER_LIMIT = 2 * 1024 * 1024
FOREGROUND, BACKGROUND = "e6e6/e8e8/eded", "1010/1212/1717"

SEQUENCE = re.compile(
    rb"\x1b\[(?P<mark>[?>=]?)(?P<args>[\d;]*)(?P<mid>\$?)(?P<final>[a-zA-Z])"
    rb"|\x1b\](?P<osc>\d+);(?P<text>[^\x07\x1b]*)(?:\x07|\x1b\\)"
)
UNFINISHED = re.compile(rb"\x1b(?:\[[?>=]?[\d;]*\$?|\][^\x07\x1b]{0,4000}\x1b?)?$")


class Scanner:
    """Finds terminal queries, titles and notifications in output, across chunk borders."""

    def __init__(self) -> None:
        self.carry = b""

    def feed(self, chunk: bytes) -> tuple[bytes, list[tuple[str, str]]]:
        data = self.carry + chunk
        reply, events, end = b"", [], 0
        for match in SEQUENCE.finditer(data):
            end = match.end()
            if match["osc"]:
                code, text = match["osc"], match["text"].decode(errors="replace")
                if code in (b"0", b"2"):
                    events.append(("title", text))
                elif code == b"9" and not text.startswith("4;"):
                    events.append(("notify", text))
                elif code in (b"10", b"11") and text == "?":
                    colour = FOREGROUND if code == b"10" else BACKGROUND
                    reply += f"\x1b]{code.decode()};rgb:{colour}\x1b\\".encode()
            else:
                reply += self.answer(match["mark"], match["args"], match["mid"], match["final"])
        tail = UNFINISHED.search(data, end)
        self.carry = tail.group() if tail else b""
        return reply, events

    @staticmethod
    def answer(mark: bytes, args: bytes, mid: bytes, final: bytes) -> bytes:
        if final == b"c" and args in (b"", b"0"):
            return {b"": b"\x1b[?62;22c", b">": b"\x1b[>0;276;0c"}.get(mark, b"")
        if final == b"n" and not mark:
            return {b"6": b"\x1b[1;1R", b"5": b"\x1b[0n"}.get(args, b"")
        if final == b"q" and mark == b">":
            return b"\x1bP>|xterm.js(6.0.0)\x1b\\"
        if final == b"p" and mark == b"?" and mid:
            known = b"2" if args == b"2026" else b"0"
            return b"\x1b[?" + args + b";" + known + b"$y"
        return b""


class Terminal:
    def __init__(self, host: Host, key: str, header: dict):
        self.host, self.key = host, key
        self.rows, self.cols = header.get("rows", 40), header.get("cols", 120)
        self.buffer, self.pending = bytearray(), bytearray()
        self.scanner, self.title, self.exit_code = Scanner(), "", None
        self.total = 0  # bytes printed so far, so a client can line up a replay with live output
        self.fd, child = os.openpty()
        self.set_size()
        os.set_blocking(self.fd, False)
        try:
            self.process = subprocess.Popen(
                header["argv"],
                cwd=header["cwd"],
                env=host.env | header.get("env", {}),
                stdin=child,
                stdout=child,
                stderr=child,
                start_new_session=True,
                preexec_fn=lambda: fcntl.ioctl(0, termios.TIOCSCTTY, 0),
            )
        except OSError:
            os.close(self.fd)
            raise
        finally:
            os.close(child)
        loop = asyncio.get_running_loop()
        loop.add_reader(self.fd, self.on_output)
        self.pidfd = os.pidfd_open(self.process.pid)
        loop.add_reader(self.pidfd, self.on_exit)

    @property
    def pid(self) -> int:
        return self.process.pid

    def info(self) -> dict:
        return {
            "id": self.key,
            "pid": self.pid,
            "title": self.title,
            "exit_code": self.exit_code,
            "alive": self.exit_code is None,
            "end": self.total,
        }

    def set_size(self) -> None:
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", self.rows, self.cols, 0, 0))

    def resize(self, rows: int, cols: int) -> None:
        self.rows, self.cols = max(2, min(rows, 500)), max(10, min(cols, 1000))
        if self.exit_code is None:
            self.set_size()

    def redraw(self) -> None:
        """Make a full-screen program paint again, by changing the size for a moment."""
        if self.exit_code is not None:
            return
        self.rows -= 1
        self.set_size()
        self.rows += 1
        asyncio.get_running_loop().call_later(0.08, self.resize, self.rows, self.cols)

    def on_output(self) -> None:
        if self.exit_code is not None:
            return
        try:
            chunk = os.read(self.fd, 65536)
        except BlockingIOError:
            return
        except OSError:
            chunk = b""
        if not chunk:
            asyncio.get_running_loop().remove_reader(self.fd)
            return
        self.buffer += chunk
        self.total += len(chunk)
        if len(self.buffer) > BUFFER_LIMIT + 65536:
            del self.buffer[: len(self.buffer) - BUFFER_LIMIT]
        reply, events = self.scanner.feed(chunk)
        if reply:
            self.write(reply)
        self.host.broadcast({"op": "output", "id": self.key, "end": self.total}, chunk)
        for kind, text in events:
            if kind == "title":
                if text == self.title:
                    continue
                self.title = text
            self.host.broadcast({"op": kind, "id": self.key, "text": text})

    def write(self, data: bytes) -> None:
        if self.exit_code is not None:
            return
        self.pending += data
        self.flush()

    def flush(self) -> None:
        loop = asyncio.get_running_loop()
        while self.pending:
            try:
                sent = os.write(self.fd, self.pending[:4096])
            except BlockingIOError:
                loop.add_writer(self.fd, self.flush)
                return
            except OSError:
                self.pending.clear()
                break
            del self.pending[:sent]
        loop.remove_writer(self.fd)

    def signal(self, number: int) -> None:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(self.pid, number)

    async def stop(self, grace: float = 6.0) -> None:
        for number, wait in ((signal.SIGTERM, grace), (signal.SIGHUP, 1.0), (signal.SIGKILL, 1.0)):
            if self.exit_code is not None:
                return
            self.signal(number)
            deadline = asyncio.get_running_loop().time() + wait
            while self.exit_code is None and asyncio.get_running_loop().time() < deadline:
                await asyncio.sleep(0.05)

    def on_exit(self) -> None:
        loop = asyncio.get_running_loop()
        loop.remove_reader(self.pidfd)
        os.close(self.pidfd)
        code = self.process.wait()
        for _ in range(64):  # collect what the program printed last
            before = len(self.buffer)
            self.on_output()
            if len(self.buffer) == before:
                break
        self.exit_code = code
        loop.remove_reader(self.fd)
        loop.remove_writer(self.fd)
        os.close(self.fd)
        self.host.broadcast({"op": "exit", "id": self.key, "code": code})


class Host:
    def __init__(self) -> None:
        self.env = login_environment()
        self.terminals: dict[str, Terminal] = {}
        self.clients: set[asyncio.StreamWriter] = set()
        self.tasks: set[asyncio.Task] = set()

    def broadcast(self, header: dict, data: bytes = b"") -> None:
        frame = wire.pack(header, data)
        for writer in list(self.clients):
            if writer.transport.get_write_buffer_size() > 64 * 1024 * 1024:
                log.warning("dropping a client that stopped reading")
                self.clients.discard(writer)
                writer.transport.abort()
            else:
                writer.write(frame)

    async def serve_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        self.clients.add(writer)
        try:
            while True:
                header, data = await wire.read(reader)
                try:
                    result, payload = self.handle(header, data)
                except (KeyError, OSError, ValueError) as error:
                    result, payload = {"error": str(error) or repr(error)}, b""
                if "req" in header:
                    writer.write(
                        wire.pack({"op": "reply", "req": header["req"], **result}, payload)
                    )
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            self.clients.discard(writer)
            writer.close()

    def handle(self, header: dict, data: bytes) -> tuple[dict, bytes]:
        op, key = header["op"], header.get("id", "")
        if op == "list":
            return {"terminals": [t.info() for t in self.terminals.values()]}, b""
        if op == "spawn":
            old = self.terminals.get(key)
            if old and old.exit_code is None:
                raise ValueError("this terminal is already running")
            self.terminals[key] = Terminal(self, key, header)
            ended = [k for k, t in self.terminals.items() if t.exit_code is not None]
            for old_key in ended[:-20]:  # keep only the latest final screens
                del self.terminals[old_key]
            return self.terminals[key].info(), b""
        terminal = self.terminals.get(key)
        if terminal is None:
            raise ValueError("no such terminal")
        if op == "input":
            terminal.write(data)
        elif op == "resize":
            terminal.resize(header["rows"], header["cols"])
        elif op == "redraw":
            terminal.redraw()
        elif op == "buffer":
            return terminal.info(), bytes(terminal.buffer)
        elif op == "stop":
            task = asyncio.ensure_future(terminal.stop())
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)
        elif op == "forget":
            if terminal.exit_code is None:
                raise ValueError("this terminal is still running")
            del self.terminals[key]
        else:
            raise ValueError(f"unknown operation {op}")
        return {"ok": True}, b""


def login_environment() -> dict[str, str]:
    """The environment a login shell would give, so CLIs see the user's usual PATH."""
    base = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "COUNTERTOP"))}
    shell = base.get("SHELL") or pwd.getpwuid(os.getuid()).pw_shell or "/bin/sh"
    marker = b"__countertop_env__"
    try:
        result = subprocess.run(
            [shell, "-lic", f"printf %s {marker.decode()}; env -0"],
            env=base,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=15,
            start_new_session=True,
        )
        _, found, dump = result.stdout.partition(marker)
        pairs = (item.partition(b"=") for item in dump.split(b"\0") if b"=" in item)
        shell_env = {k.decode(errors="replace"): v.decode(errors="replace") for k, _, v in pairs}
        env = shell_env if found and "PATH" in shell_env else base
    except (OSError, subprocess.TimeoutExpired):
        log.warning("could not read the login environment, using the service's own")
        env = base
    local_bin = str(Path.home() / ".local/bin")
    if local_bin not in env.get("PATH", "").split(":"):
        env["PATH"] = f"{local_bin}:{env.get('PATH', '/usr/bin:/bin')}"
    for name in ("TMUX", "TMUX_PANE", "NO_COLOR", "_", "SHLVL", "PWD", "OLDPWD"):
        env.pop(name, None)
    return env | {"TERM": "xterm-256color", "COLORTERM": "truecolor"}


async def run(socket_path: Path = HOST_SOCKET) -> None:
    socket_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if socket_path.exists():
        try:
            _, writer = await asyncio.open_unix_connection(str(socket_path))
        except OSError:
            socket_path.unlink()
        else:
            writer.close()
            raise SystemExit("the terminal host is already running")
    host = Host()
    server = await asyncio.start_unix_server(host.serve_client, str(socket_path))
    os.chmod(socket_path, 0o600)
    own = socket_path.stat().st_ino
    stop = asyncio.Event()
    for number in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(number, stop.set)
    log.info("terminal host ready on %s", socket_path)
    async with server:
        await stop.wait()
        await asyncio.gather(*(t.stop() for t in host.terminals.values()))
    with contextlib.suppress(FileNotFoundError):
        if socket_path.stat().st_ino == own:  # a new host may have started meanwhile
            socket_path.unlink()
