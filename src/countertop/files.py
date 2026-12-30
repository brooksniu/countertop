"""Files that someone adds to a session from a browser.

A file arrives in pieces, because Cloudflare refuses requests over 100 MB, and goes on where it
stopped when the connection was lost. It ends up in a folder that belongs to one session. A file
for a session that is not started yet gets a folder of its own, which the session then takes over.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import shutil
import time
import unicodedata
import uuid
from collections.abc import AsyncIterable
from dataclasses import dataclass, field
from pathlib import Path

from .config import Store

LARGEST = 1024**3
SPARE = 2 * 1024**3  # disk space that uploads leave free
KEEP_UNUSED = 24 * 3600  # seconds that a file waits for a session, or an upload to go on
PART = ".part"


class WrongPlace(Exception):
    """A piece that does not follow what is here already."""


def clean_name(name: str) -> str:
    """A name that every program takes as one plain word, also inside a prompt."""
    name = unicodedata.normalize("NFC", name).replace("\\", "/").rsplit("/", 1)[-1]
    stem, dot, ending = name.rpartition(".")
    if not stem:
        stem, dot, ending = name, "", ""
    stem = re.sub(r"[^\w.]+", "-", stem).strip("-._")
    # A file system counts bytes, and some letters have four.
    stem = stem.encode()[:120].decode(errors="ignore") or "file"
    ending = re.sub(r"\W+", "", ending)[:12]
    return f"{stem}.{ending}" if dot and ending else stem


@dataclass
class Upload:
    id: str
    folder: Path
    name: str
    size: int
    session: str | None  # without one it waits in the New session form
    at: int = 0  # bytes that have arrived
    turn: int = 0  # the newest request that sends it. An older one may linger on a lost line
    path: Path | None = None  # where it is once it is complete
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    @property
    def part(self) -> Path:
        return self.folder / f".{self.id}{PART}"

    def public(self) -> dict:
        return {"id": self.id, "at": self.at, "name": self.path.name if self.path else self.name}


class Uploads:
    def __init__(self, folder: Path, store: Store):
        self.folder, self.store = folder, store
        self.items: dict[str, Upload] = {}
        for key, saved in store.all("upload").items():  # from before a restart
            parts = (saved["name"], saved["size"], saved["session"])
            upload = Upload(key, folder / saved["folder"], *parts)
            upload.path = upload.folder / saved["path"] if saved["path"] else None
            try:
                upload.at = (upload.path or upload.part).stat().st_size
                self.items[key] = upload
            except OSError:  # it is gone
                self.forget(key)

    def save(self, upload: Upload) -> None:
        self.items[upload.id] = upload
        saved = {name: getattr(upload, name) for name in ("name", "size", "session")}
        saved |= {"folder": upload.folder.name, "path": upload.path and upload.path.name}
        self.store.put("upload", upload.id, saved)

    def forget(self, key: str) -> None:
        self.items.pop(key, None)
        self.store.delete("upload", key)

    def folder_of(self, name: str) -> Path:
        folder = self.folder / name
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        return folder

    def begin(self, name: str, size: int, *, session: str | None, folder: str | None) -> Upload:
        if not 0 <= size <= LARGEST:
            raise ValueError(f"The largest file that can be added is {LARGEST // 1024**3} GB.")
        place = self.folder_of(folder or uuid.uuid4().hex[:12])
        if shutil.disk_usage(place).free < size + SPARE:
            raise ValueError("There is not enough space on the disk of the dashboard's machine.")
        upload = Upload(uuid.uuid4().hex, place, clean_name(name), size, session)
        upload.part.touch(mode=0o600)
        self.save(upload)
        return upload

    async def receive(self, upload: Upload, at: int, pieces: AsyncIterable[bytes]) -> None:
        """Add one piece. It counts as far as it arrived, also when the line breaks."""
        upload.turn += 1
        turn = upload.turn
        async with upload.lock:
            if at != upload.at or upload.path:
                raise WrongPlace
        with open(upload.part, "r+b") as file:
            file.seek(at)
            async for data in pieces:
                async with upload.lock:
                    if upload.turn != turn:
                        raise WrongPlace
                    if upload.at + len(data) > upload.size:
                        raise ValueError("The file is larger than it was said to be.")
                    await asyncio.to_thread(file.write, data)
                    file.flush()
                    upload.at += len(data)
        async with upload.lock:
            if upload.at == upload.size and not upload.path:
                self.place(upload, upload.part)

    def place(self, upload: Upload, here: Path) -> None:
        path = self.free_path(upload)
        here.rename(path)
        upload.path = path
        self.save(upload)

    def gather(self, ids: list[str]) -> list[Path]:
        """Bring the files of a new session together in one folder, and say where they are."""
        found = [self.items.get(key) for key in ids]
        here = [item for item in found if item and item.path and item.path.exists()]
        if len(here) < len(found) or any(item.session for item in here):
            raise ValueError("One of the files is not here any more. Remove it and add it again.")
        for item in found:
            if item.folder != found[0].folder:
                before, item.folder = item.folder, found[0].folder
                self.place(item, item.path)
                with contextlib.suppress(OSError):
                    before.rmdir()
        return [item.path for item in found]

    def taken(self, ids: list[str]) -> None:
        """A session has these files now."""
        for key in ids:
            self.forget(key)

    @staticmethod
    def free_path(upload: Upload) -> Path:
        path, number = upload.folder / upload.name, 1
        while path.exists():
            number += 1
            path = upload.folder / f"{Path(upload.name).stem}-{number}{Path(upload.name).suffix}"
        return path

    def cancel(self, upload: Upload) -> None:
        upload.turn += 1  # stops a request that is still sending
        self.forget(upload.id)
        for path in (upload.part, upload.path):
            if path:
                path.unlink(missing_ok=True)
        with contextlib.suppress(OSError):  # it is not empty, or a session needs it
            if upload.session is None:
                upload.folder.rmdir()

    def drop(self, folder: str) -> None:
        """Remove a session's files, when the session is deleted."""
        for upload in [item for item in self.items.values() if item.folder.name == folder]:
            self.forget(upload.id)
        shutil.rmtree(self.folder / folder, ignore_errors=True)

    def tidy(self, used: set[str]) -> None:
        """Remove what nobody came back for: unfinished files, files that never got into a prompt,
        and folders without a session."""
        old = time.time() - KEEP_UNUSED
        for upload in list(self.items.values()):
            with contextlib.suppress(OSError):
                if (upload.path or upload.part).stat().st_mtime > old:
                    continue
            self.cancel(upload)
        for folder in self.folder.glob("*"):
            with contextlib.suppress(OSError):
                # Writing to a file does not change the time of its folder.
                last = max(path.stat().st_mtime for path in (folder, *folder.iterdir()))
                if folder.name not in used and last < old:
                    self.drop(folder.name)
                    continue
                for part in folder.glob(f".*{PART}"):  # one that no record tells of
                    if part.stat().st_mtime < old:
                        part.unlink()
