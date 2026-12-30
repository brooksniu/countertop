"""The web server's connection to the terminal host."""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import logging
from collections.abc import Awaitable, Callable
from pathlib import Path

from . import wire

log = logging.getLogger("countertop.hostlink")


class HostError(Exception):
    pass


class HostLink:
    def __init__(self, socket_path: Path):
        self.socket_path = socket_path
        self.writer: asyncio.StreamWriter | None = None
        self.replies: dict[int, asyncio.Future] = {}
        self.numbers = itertools.count(1)
        self.on_event: Callable[[dict, bytes], None] = lambda header, data: None
        self.on_connect: Callable[[], Awaitable[None]] | None = None
        self.on_disconnect: Callable[[], None] = lambda: None

    @property
    def connected(self) -> bool:
        return self.writer is not None

    async def run(self) -> None:
        """Stay connected, reconnecting when the host restarts."""
        while True:
            try:
                reader, self.writer = await asyncio.open_unix_connection(str(self.socket_path))
            except OSError:
                await asyncio.sleep(0.5)
                continue
            pump = asyncio.create_task(self.pump(reader))
            try:
                if self.on_connect:
                    await self.on_connect()
                await pump
            except HostError as error:
                log.warning("host: %s", error)
            finally:
                pump.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await pump
                self.writer.close()
                self.writer = None
                for future in self.replies.values():
                    if not future.done():
                        future.set_exception(HostError("the terminal host went away"))
                self.replies.clear()
                self.on_disconnect()
            await asyncio.sleep(0.5)

    async def pump(self, reader: asyncio.StreamReader) -> None:
        while True:
            try:
                header, data = await wire.read(reader)
            except (asyncio.IncompleteReadError, ConnectionError):
                return
            if header["op"] == "reply":
                future = self.replies.pop(header["req"], None)
                if future and not future.done():
                    future.set_result((header, data))
                continue
            try:
                self.on_event(header, data)
            except Exception:
                log.exception("handling a host event failed")

    def send(self, header: dict, data: bytes = b"") -> None:
        if self.writer is None:
            raise HostError("the terminal host is not running")
        self.writer.write(wire.pack(header, data))

    async def ask(self, header: dict, data: bytes = b"") -> tuple[dict, bytes]:
        number = next(self.numbers)
        future = asyncio.get_running_loop().create_future()
        self.replies[number] = future
        try:
            self.send({**header, "req": number}, data)
            reply, payload = await asyncio.wait_for(future, 20)
        finally:
            self.replies.pop(number, None)
        if "error" in reply:
            raise HostError(reply["error"])
        return reply, payload
