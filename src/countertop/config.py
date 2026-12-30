"""Paths, defaults and the small persistent store."""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Any


def around(program: Path) -> Path:
    """The folder that this was put in, as other projects are likely to be there too. In a home
    folder everything else is there as well, so that is not taken, and a repository is a project."""
    placed = (program / "pyproject.toml").is_file()
    shared = program.parent in (Path.home().resolve(), Path("/"))
    if (program.parent / ".git").exists():
        shared = True
    if placed and not shared and os.access(program.parent, os.W_OK):
        return program.parent
    return Path.home() / "projects"


PORT = int(os.environ.get("COUNTERTOP_PORT", "7420"))
MICROPHONE_PORT = PORT + 10
STATE_DIR = Path(os.environ.get("COUNTERTOP_HOME", Path.home() / ".local/share/countertop"))
PROJECTS_ROOT = Path(
    os.environ.get("COUNTERTOP_PROJECTS") or around(Path(__file__).resolve().parents[2])
)
# What it always was before it could be chosen.
EARLIER_ROOT = Path(os.environ.get("COUNTERTOP_PROJECTS") or Path.home() / "projects")
HOST_SOCKET = STATE_DIR / "host.sock"
WEB_DIR = Path(__file__).parent / "web"

HANDOFF_PROMPT = """\
This session is close to its context limit, so the work moves to a fresh session now. Please hand it off:

1. Update this project's docs and to-dos the way the project already does it, so nothing important lives only in this conversation. If the project has no such docs, create something small that fits.
2. Write a resume prompt for the next session. It starts with no memory of this one, so say which files to read first, what is done, what is in progress and what comes next.
3. If you were waiting for an answer or a decision from me, the resume prompt must tell the next session to ask me the same thing before it goes on. Otherwise it should tell the next session to continue the unfinished work.

Then call the dashboard MCP tool `complete_handoff` with that resume prompt. Do not start any other work."""

DEFAULT_SETTINGS: dict[str, Any] = {
    "projects_folder": "",  # nothing is the usual one, PROJECTS_ROOT
    "handoff_percent": 80,
    "auto_handoff": True,
    "handoff_prompt": HANDOFF_PROMPT,
    "max_called_sessions": 4,
    "public_hostname": "",
    "access_team_domain": "",
    "access_audience": "",
}


class Store:
    """JSON documents in SQLite, addressed by kind and id."""

    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.execute("pragma journal_mode=wal")
        self.db.execute(
            "create table if not exists docs"
            " (kind text, id text, body text not null, primary key (kind, id))"
        )
        os.chmod(path, 0o600)

    def empty(self) -> bool:
        return self.db.execute("select 1 from docs limit 1").fetchone() is None

    def all(self, kind: str) -> dict[str, dict]:
        rows = self.db.execute("select id, body from docs where kind = ?", (kind,))
        return {key: json.loads(body) for key, body in rows}

    def get(self, kind: str, key: str, default: Any = None) -> Any:
        row = self.db.execute(
            "select body from docs where kind = ? and id = ?", (kind, key)
        ).fetchone()
        return json.loads(row[0]) if row else default

    def put(self, kind: str, key: str, body: Any) -> None:
        self.db.execute(
            "insert into docs values (?, ?, ?)"
            " on conflict (kind, id) do update set body = excluded.body",
            (kind, key, json.dumps(body)),
        )

    def delete(self, kind: str, key: str) -> None:
        self.db.execute("delete from docs where kind = ? and id = ?", (kind, key))

    def settings(self) -> dict[str, Any]:
        return DEFAULT_SETTINGS | self.get("settings", "global", {})
