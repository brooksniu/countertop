"""Sound between the browser and the CLIs' own voice features.

The CLIs record from, and speak through, the machine they run on. Nobody sits there, so this adds
a microphone and a speaker made of two pipes (PipeWire's pipe-tunnel module) and connects them to
a browser. Antigravity can also read a microphone from a local port, which it calls mic-serve.

A browser sends sound only while one of the dashboard's own sessions is recording.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import shutil
from collections.abc import Callable
from pathlib import Path

from aiohttp import WSMsgType, web

from .clis import open_files, process_tree

log = logging.getLogger("countertop.voice")

MICROPHONE, SPEAKER = "countertop-microphone", "countertop-speaker"
MICROPHONE_RATE, SPEAKER_RATE = 16_000, 24_000  # what the CLIs' voice services work with
CONFIG = """\
context.properties = {{ log.level = 1 }}
context.spa-libs = {{
  audio.convert.* = audioconvert/libspa-audioconvert
  support.* = support/libspa-support
}}
context.modules = [
  {{ name = libpipewire-module-rt args = {{ }} flags = [ ifexists nofail ] }}
  {{ name = libpipewire-module-protocol-native }}
  {{ name = libpipewire-module-client-node }}
  {{ name = libpipewire-module-adapter }}
  {{ name = libpipewire-module-pipe-tunnel args = {{
      tunnel.mode = source pipe.filename = "{microphone}"
      audio.format = S16LE audio.rate = {microphone_rate}
      audio.channels = 1 audio.position = [ MONO ]
      stream.props = {{
        node.name = {microphone_name} node.description = "Browser microphone"
      }} }} }}
  {{ name = libpipewire-module-pipe-tunnel args = {{
      tunnel.mode = sink pipe.filename = "{speaker}"
      audio.format = S16LE audio.rate = {speaker_rate}
      audio.channels = 1 audio.position = [ MONO ]
      stream.props = {{
        node.name = {speaker_name} node.description = "Browser speaker"
      }} }} }}
]
"""


class Graph:
    """Who is connected to the microphone and the speaker, from `pw-dump --monitor`."""

    def __init__(self) -> None:
        self.nodes: dict[int, tuple[str, int | None]] = {}  # name, and the client it belongs to
        self.clients: dict[int, int] = {}  # client to process
        self.links: dict[int, tuple[int, int]] = {}

    def update(self, objects: list[dict]) -> None:
        for item in objects:
            key, info, kind = item["id"], item.get("info"), item.get("type", "")
            if info is None:
                for known in (self.nodes, self.clients, self.links):
                    known.pop(key, None)
            elif kind.endswith(":Node"):
                props = info.get("props") or {}
                self.nodes[key] = (props.get("node.name", ""), props.get("client.id"))
            elif kind.endswith(":Client"):
                props = info.get("props") or {}
                pid = props.get("application.process.id") or props.get("pipewire.sec.pid")
                if pid:
                    self.clients[key] = int(pid)
            elif kind.endswith(":Link"):
                self.links[key] = (info["output-node-id"], info["input-node-id"])

    def users(self) -> tuple[set[int], set[int]]:
        """The processes that are recording, and those that are playing."""
        recording, playing = set(), set()
        for source, target in self.links.values():
            if self.nodes.get(source, ("",))[0] == MICROPHONE:
                recording.add(self.process(target))
            if self.nodes.get(target, ("",))[0] == SPEAKER:
                playing.add(self.process(source))
        return recording - {None}, playing - {None}

    def process(self, node: int) -> int | None:
        return self.clients.get(self.nodes.get(node, ("", None))[1])


class Voice:
    def __init__(self, folder: Path, port: int, pids: dict[str, int]):
        self.folder, self.port, self.pids = folder, port, pids
        self.microphone, self.speaker = folder / "microphone", folder / "speaker"
        self.browsers: list[web.WebSocketResponse] = []  # the one used last comes last
        self.recording: set[str] = set()  # sessions, by way of the sound system
        self.playing: set[str] = set()
        self.lines: dict[asyncio.StreamWriter, str] = {}  # Antigravity's connections
        self.wanted, self.ready = asyncio.Event(), asyncio.Event()
        self.possible = bool(shutil.which("pipewire") and shutil.which("pw-dump"))
        self.pipe: int | None = None
        self.publish: Callable[[dict], None] = lambda event: None
        self.reported: tuple[set[str], set[str]] = (set(), set())
        self.sends: set[asyncio.Task] = set()

    @property
    def listening(self) -> set[str]:
        return self.recording | set(self.lines.values())

    def owner(self, pid: int) -> str | None:
        """The session a process belongs to, by its parents."""
        sessions = {pid: key for key, pid in self.pids.items()}
        while pid > 1:
            if pid in sessions:
                return sessions[pid]
            try:
                pid = int(Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[1])
            except (OSError, ValueError, IndexError):
                return None
        return None

    # The sound system

    async def run(self) -> None:
        """Offer the microphone and speaker once a browser first turns its own on."""
        await self.wanted.wait()
        if not self.possible:
            log.warning("PipeWire is not installed, so only Antigravity can hear the browser")
            return
        while True:
            try:
                await self.offer()
            except OSError as error:
                log.warning("the microphone and speaker stopped: %s", error)
            self.ready.clear()
            self.recording, self.playing = set(), set()
            self.changed()
            await asyncio.sleep(3)

    async def prepare(self) -> None:
        """Wait for the microphone to exist. The first use since the server started creates it."""
        self.wanted.set()
        if self.possible:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self.ready.wait(), 4)

    async def offer(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        for path in (self.microphone, self.speaker):
            path.unlink(missing_ok=True)
            os.mkfifo(path, 0o600)
        config = self.folder / "pipewire.conf"
        config.write_text(
            CONFIG.format(
                microphone=self.microphone,
                speaker=self.speaker,
                microphone_name=MICROPHONE,
                speaker_name=SPEAKER,
                microphone_rate=MICROPHONE_RATE,
                speaker_rate=SPEAKER_RATE,
            )
        )
        loop = asyncio.get_running_loop()
        # Opened for both directions, so that neither end sees the other one leave.
        self.pipe = os.open(self.microphone, os.O_RDWR | os.O_NONBLOCK)
        spoken = os.open(self.speaker, os.O_RDWR | os.O_NONBLOCK)
        quiet = {"stdin": asyncio.subprocess.DEVNULL, "stderr": asyncio.subprocess.DEVNULL}
        devices = await asyncio.create_subprocess_exec(
            "pipewire", "-c", str(config), stdout=asyncio.subprocess.DEVNULL, **quiet
        )
        monitor = await asyncio.create_subprocess_exec(
            "pw-dump", "--monitor", "--no-colors", stdout=asyncio.subprocess.PIPE, **quiet
        )
        loop.add_reader(spoken, self.spoken, spoken)
        try:
            follow = asyncio.create_task(self.follow(monitor.stdout))
            ends = asyncio.create_task(devices.wait())
            await asyncio.wait({follow, ends}, return_when=asyncio.FIRST_COMPLETED)
            follow.cancel()
            ends.cancel()
        finally:
            loop.remove_reader(spoken)
            pipe, self.pipe = self.pipe, None
            os.close(pipe)
            os.close(spoken)
            for process in (devices, monitor):
                with contextlib.suppress(ProcessLookupError):
                    process.terminate()

    async def follow(self, stream: asyncio.StreamReader) -> None:
        graph, lines = Graph(), []
        while line := await stream.readline():
            lines.append(line)
            if line.rstrip() != b"]":  # only a list that is complete ends at the left edge
                continue
            with contextlib.suppress(ValueError):
                graph.update(json.loads(b"".join(lines)))
            lines.clear()
            if {MICROPHONE, SPEAKER} <= {name for name, _ in graph.nodes.values()}:
                self.ready.set()
            recording, playing = graph.users()
            self.recording = {key for pid in recording if (key := self.owner(pid))}
            self.playing = {key for pid in playing if (key := self.owner(pid))}
            self.changed()

    def changed(self) -> None:
        now = (self.listening, set(self.playing))
        if now == self.reported:
            return
        started = bool(self.recording) and not self.reported[0]
        self.reported = now
        if started:
            self.drain()
        for browser in self.browsers:
            self.send(browser.send_json({"type": "listen", "on": self.hears(browser)}))
        self.publish({"type": "voice"} | self.state())

    def state(self) -> dict:
        return {
            "listening": sorted(self.listening),
            "speaking": sorted(self.playing),
            "heard": bool(self.browsers),
        }

    def drain(self) -> None:
        """Forget sound nobody recorded, or it would be heard now."""
        with contextlib.suppress(OSError):
            while self.pipe is not None and os.read(self.pipe, 65536):
                pass

    def hears(self, browser: web.WebSocketResponse) -> bool:
        return bool(self.listening) and bool(self.browsers) and self.browsers[-1] is browser

    def spoken(self, pipe: int) -> None:
        with contextlib.suppress(OSError):
            data = os.read(pipe, 65536)
            if self.playing and self.browsers:
                self.send(self.browsers[-1].send_bytes(data))

    def heard(self, data: bytes) -> None:
        if self.recording and self.pipe is not None:
            with contextlib.suppress(OSError):  # a full pipe means nobody is listening
                os.write(self.pipe, data)
        for line in self.lines:
            if line.transport.get_write_buffer_size() < 64_000:
                line.write(data)

    def send(self, work) -> None:
        async def quietly() -> None:
            with contextlib.suppress(ConnectionError, RuntimeError):
                await work

        task = asyncio.ensure_future(quietly())
        self.sends.add(task)
        task.add_done_callback(self.sends.discard)

    # The browser

    async def browser(self, request: web.Request) -> web.WebSocketResponse:
        socket = web.WebSocketResponse(heartbeat=25, max_msg_size=1024 * 1024)
        await socket.prepare(request)
        self.browsers.append(socket)
        self.wanted.set()
        self.refresh()
        try:
            async for message in socket:
                if message.type == WSMsgType.BINARY and self.hears(socket):
                    self.heard(message.data)
                elif message.type == WSMsgType.TEXT:  # this browser is being used
                    self.browsers.remove(socket)
                    self.browsers.append(socket)
                    self.refresh()
        finally:
            self.browsers.remove(socket)
            self.refresh()
        return socket

    def refresh(self) -> None:
        for browser in self.browsers:
            self.send(browser.send_json({"type": "listen", "on": self.hears(browser)}))

    # Antigravity's own way

    async def serve_line(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """Antigravity connects here when it starts to record, and leaves when it stops."""
        port = writer.get_extra_info("peername")[1]
        key = await asyncio.to_thread(self.caller, port)
        try:
            if key is None:
                return
            self.lines[writer] = key
            self.changed()
            while await reader.read(4096):
                pass
        except ConnectionError:
            pass
        finally:
            self.lines.pop(writer, None)
            self.changed()
            writer.close()

    def caller(self, port: int) -> str | None:
        """The session whose process opened this local connection."""
        wanted = f"0100007F:{port:04X}"
        for line in Path("/proc/net/tcp").read_text().splitlines()[1:]:
            cells = line.split()
            if cells[1] == wanted:
                name = f"socket:[{cells[9]}]"
                for key, pid in list(self.pids.items()):
                    if any(name in open_files(member) for member in process_tree(pid)):
                        return key
        return None
