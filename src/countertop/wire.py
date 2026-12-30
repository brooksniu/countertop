"""Framing between the web server and the terminal host.

A frame is a 4-byte length, a JSON header line, then raw bytes.
"""

from __future__ import annotations

import asyncio
import json
import re
import struct

MAX_FRAME = 32 * 1024 * 1024


def pack(header: dict, data: bytes = b"") -> bytes:
    body = json.dumps(header, separators=(",", ":")).encode() + b"\n" + data
    return struct.pack(">I", len(body)) + body


async def read(reader: asyncio.StreamReader) -> tuple[dict, bytes]:
    (size,) = struct.unpack(">I", await reader.readexactly(4))
    if size > MAX_FRAME:
        raise ValueError(f"frame of {size} bytes is too large")
    header, _, data = (await reader.readexactly(size)).partition(b"\n")
    return json.loads(header), data


FOCUS = re.compile(rb"\x1b\[([IO])")
# What a screen sends without being used: a report of its focus, and the mouse moving over it.
PASSIVE = re.compile(rb"(\x1b\[[IO]|\x1b\[<3[2-9];\d+;\d+[Mm])+")


class Focus:
    """Tells a person coming back to a screen from the screen's automatic answers.

    A program may ask for the focus at any time, and every focused screen answers by itself. So
    a report that it has the focus only means something after one that it lost it.
    """

    def __init__(self) -> None:
        self.away = False

    def used(self, data: bytes) -> bool:
        """Whether someone did something on this screen."""
        back = False
        for state in FOCUS.findall(data):
            back = state == b"I" and (back or self.away)
            self.away = state == b"O"
        return back or not PASSIVE.fullmatch(data)
