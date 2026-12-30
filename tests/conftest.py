"""A dashboard with two pretend CLIs, so tests run the real code without using any quota."""

import asyncio
import contextlib
import itertools
import json
import os
import socket
import sys
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from countertop import clis as clis_module
from countertop import host as host_module
from countertop import projects as projects_module
from countertop import sessions as sessions_module
from countertop import usage as usage_module
from countertop.clis import Model, Reading
from countertop.server import Dashboard

# Reads prompts the way a CLI does, and records its state in a file the way Claude Code does.
PROGRAM = r"""
import json, os, re, signal, subprocess, sys, time, tty
state, prompt = sys.argv[1], sys.argv[2]
turn = 0
def record(status, reply=None):
    global last
    last = reply if reply is not None else last
    with open(state + ".new", "w") as file:
        json.dump({"status": status, "reply": last, "turn": str(turn), "cwd": cwd}, file)
    os.replace(state + ".new", state)
last, cwd = "", os.getcwd()
def full_screen(*_):  # like Claude Code, which asks for the focus again after a new size
    print("\x1b[?1049h\x1b[?1003h\x1b[?1006h\x1b[?1004h", end="", flush=True)
def prompt_box(lined, split, slow):  # changed like those of the CLIs. Every item is one step
    items, at, seen = [], 0, b""
    def lines(width):
        rows, places, col = [""], [], 0
        parts = [(n, part) for n, item in enumerate(items) for part in (item if split else [item])]
        words = "".join(part if len(part) == 1 else "x" for _, part in parts)
        for k, (n, item) in enumerate(parts):
            wide = 2 if len(item) == 1 and ord(item) > 0x2e80 else len(item)
            rest = 0 if words[k] in " \n" else len(re.match(r"[^ \n]*", words[k:]).group())
            fresh = k == 0 or words[k - 1] in " \n"
            word = fresh and rest <= width and col + rest > width
            if col and (word or col + wide > width and item != " "):
                rows.append("")
                col = 0
            if len(places) == n:
                places.append((len(rows) - 1, col))
            if item == "\n":
                rows.append("")
                col = 0
            else:
                rows[-1] += item
                col += wide
        return rows, [*places, (len(rows) - 1, col)]
    while True:
        cols = os.get_terminal_size(1).columns
        rows, places = lines(cols - 4)
        body = [("❯ " if n == 0 else "  ") + row.rstrip() for n, row in enumerate(rows)]
        if not items:
            body = ["❯ \x1b[2mTry something\x1b[22m"]
        if lined:  # between two lines, as Claude Code and Antigravity have it
            rule = "─" * (cols - 1)
            above, below = rule, rule
        else:  # on a background of its own, as Codex has it
            above = below = "\x1b[48;5;236m\x1b[K\x1b[0m"
            body = [f"\x1b[48;5;236m\x1b[K{line}\x1b[0m" for line in body]
        body = "\r\n".join(body)
        row, col = places[at]
        print(f"\x1b[2J\x1b[Han answer above\r\n{above}\r\n{body}\r\n{below}\r\n  a hint below"
              f"\x1b[{row + 3};{min(col, cols - 4) + 3}H", end="", flush=True)
        if seen:
            time.sleep(0.1)
        else:
            seen = os.read(0, 65536)
        for _ in range(9 if slow and len(seen) < 200 else len(seen)):  # or drawn in several steps
            if not seen:
                break
            for key in (b"\x1b[D", b"\x1b[C", b"\x7f", b"\x04"):
                if seen.startswith(key):
                    break
            else:
                key = re.match(rb"\[Image #\d\]|[\x00-\x7f]|[\xc0-\xff][\x80-\xbf]*", seen).group()
            seen = seen[len(key):]
            if key == b"\x04":
                return
            if key == b"\x1b[D":
                if not items:
                    record("idle", "LEFT IN AN EMPTY PROMPT")
                at = max(0, at - 1)
            elif key == b"\x1b[C":
                at = min(len(items), at + 1)
            elif key == b"\x7f":
                if at:
                    at -= 1
                    del items[at]
            else:
                items.insert(at, key.decode())
                at += 1
        if items:
            record("idle", "".join(items))
def answer(text):
    global turn, cwd
    if text.startswith("prompt box"):
        return prompt_box("lined" in text, "split" in text, "slow" in text)
    if text.startswith("run "):
        name = text[4:]
        path = os.path.join(os.path.dirname(state), "..", name)
        sleep = "sleep 60 & echo $! >" if name == "detached" else "echo $$ >"
        subprocess.Popen(["sh", "-c", f"{sleep} {path}; [ {name} = detached ] || exec sleep 60"],
                         start_new_session=True)
        while not (os.path.exists(path) and open(path).read().strip()):
            time.sleep(0.01)
        return record("idle", "started " + name)
    if text == "full screen":
        signal.signal(signal.SIGWINCH, full_screen)
        full_screen()
    if text.startswith("/cd "):
        cwd = text[4:]
        return record("idle")
    record("working")
    if text == "work":  # a long turn, which only ends when a message arrives in it
        return
    time.sleep(0.15)
    turn += 1
    record("idle", "echo: " + text)
tty.setraw(0)
record("idle")
print("ready", flush=True)
if prompt:
    answer(prompt)
buffer = b""
while True:
    data = os.read(0, 65536)
    if not data:
        break
    buffer += data
    if buffer.endswith((b"\r", b"\x1bm")):
        now = "" if buffer.endswith(b"\r") else "now "  # Alt+M, as Antigravity has it
        text = buffer.removesuffix(b"\r").removesuffix(b"\x1bm")
        text = now + text.replace(b"\x1b[200~", b"").replace(b"\x1b[201~", b"").decode()
        buffer = b""
        if text == "quit":
            sys.exit(0)
        answer(text)
"""


PORTS = itertools.count(os.getpid() * 37)


def free_port() -> int:
    """Below the ports that the system hands out by itself. Any other program could be given one
    of those between this look and its use, which failed a test now and then."""
    for number in PORTS:
        port = 10_000 + number % 20_000
        with socket.socket() as probe, contextlib.suppress(OSError):
            probe.bind(("127.0.0.1", port))
            return port


class FakeCli:
    permissions = {"bypass": "Full bypass", "ask": "Ask first", "own": "Own setting"}

    def __init__(self, key: str, name: str, folder: Path):
        self.id, self.name, self.folder, self.specs = key, name, folder, []
        self.can_move = key == "claude"
        if key != "codex":  # like the real ones
            self.permissions = self.permissions | {"plan": "Plan only"}
        self.past, self.deleted, self.stubborn = [], [], False
        # What every session of this CLI reports.
        self.subagents, self.asking, self.command = 0, False, False
        self.send_now = b"\x1bm" if key == "agy" else b"\r"

    def launch(self, spec):
        self.specs.append(spec)
        state = self.folder / f"{spec.token[:12]}.json"
        spec.bundle.mkdir(parents=True, exist_ok=True)
        return [sys.executable, "-c", PROGRAM, str(state), spec.prompt or ""], {}

    def poll(self, pid, native_id, memo):
        argv = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
        path = Path(argv[3].decode())
        if not path.exists():
            return Reading()
        data = json.loads(path.read_text())
        return Reading(
            native_id=native_id or path.stem,
            cwd=data["cwd"],
            status="waiting" if self.asking else data["status"],
            reply=data["reply"],
            turn=data["turn"],
            subagents=self.subagents,
            command=self.command,
        )

    async def models(self):
        if self.id == "agy":
            return [
                Model("gemini-pro-orchestrator", "Orchestrator (Carbon)"),
                Model("gemini-4-neon", "Gemini Neon", ["low", "high"]),
            ]
        if self.id == "claude":
            levels = ["low", "high", "xhigh"]
            return [Model("haiku", "Haiku 4.5"), Model("opus", "Opus 5.6", levels)]
        return [
            Model("gpt-6.3-astra", "GPT-6.3-Astra", ["low", "high"], "low"),
            Model("gpt-6.1-astra", "GPT-6.1 Astra", ["low"], "low"),
        ]

    def history(self):
        return self.past

    async def delete(self, native_id):
        self.deleted.append(native_id)
        self.past = [past for past in self.past if past.native_id != native_id]
        return not self.stubborn

    def voice(self):
        return {"enabled": True, "mode": "hold"}


@pytest.fixture(autouse=True)
def nothing_of_the_user(tmp_path, monkeypatch):
    """No test reads the configuration, history or processes of the real CLIs."""
    home = tmp_path / "home"
    folders = {"CLAUDE_DIR": ".claude", "CODEX_DIR": ".codex", "AGY_DIR": ".gemini/antigravity-cli"}
    for module in (clis_module, projects_module, usage_module):
        for name, folder in folders.items():
            if hasattr(module, name):
                monkeypatch.setattr(module, name, home / folder)
        if hasattr(module, "HOME"):
            monkeypatch.setattr(module, "HOME", home)
    monkeypatch.setattr(clis_module, "processes", lambda name: iter(()))


@pytest.fixture
async def dashboard(tmp_path, monkeypatch):
    monkeypatch.setattr(host_module, "login_environment", lambda: {"PATH": "/usr/bin:/bin"})
    monkeypatch.setattr(sessions_module, "HANDOFF_PAUSE", 0)
    monkeypatch.setattr(sessions_module, "HANDOFF_QUIET", 1)
    monkeypatch.setattr(sessions_module, "SUBAGENT_LAG", 1)
    root = tmp_path / "projects"
    (root / "shop").mkdir(parents=True)
    states = tmp_path / "states"
    states.mkdir()
    names = {"claude": "Claude Code", "codex": "Codex", "agy": "Antigravity"}
    clis = {key: FakeCli(key, name, states) for key, name in names.items()}
    host = asyncio.create_task(host_module.run(tmp_path / "host.sock"))
    port = free_port()
    board = Dashboard(
        state_dir=tmp_path / "state",
        socket=tmp_path / "host.sock",
        port=port,
        clis=clis,
        projects_root=root,
        microphone_port=free_port(),
    )
    # Never ask the real CLIs, or read their logs, for the usage page.
    monkeypatch.setattr("countertop.usage.codex_requests", lambda *_: asyncio.sleep(0, {}))
    monkeypatch.setattr("countertop.usage.output", lambda *_, **__: asyncio.sleep(0, ""))
    monkeypatch.setattr("countertop.usage.Usage.count_tokens", lambda self: None)
    board.voice.possible = False
    board.voice.run = lambda: asyncio.sleep(3600)  # leave this machine's sound system alone
    board.voice_events = []
    tell = board.voice.publish
    board.voice.publish = lambda event: (board.voice_events.append(event), tell(event))
    board.projects.github_ready = lambda: asyncio.sleep(0, False)
    server = TestServer(board.app(), host="127.0.0.1", port=port)
    client = TestClient(server)
    await client.start_server()
    board.client, board.shop, board.events_seen = client, str(root / "shop"), []
    board.tmp = tmp_path
    board.clis_spec = lambda key: clis[key].specs[-1]
    publish = board.sessions.publish
    board.sessions.publish = lambda event: (board.events_seen.append(event), publish(event))
    async with asyncio.timeout(5):
        while not board.link.connected or len(board.sessions.models) < 3:
            await asyncio.sleep(0.02)
    yield board
    for terminal in (await board.link.ask({"op": "list"}))[0]["terminals"]:
        board.link.send({"op": "stop", "id": terminal["id"]})
    await client.close()
    host.cancel()
