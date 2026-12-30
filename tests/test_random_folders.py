"""Changing the projects folder in the middle of anything else, in many random orders."""

import asyncio
import random
import time
from pathlib import Path

import pytest

from countertop.config import Store
from countertop.hostlink import HostLink
from countertop.projects import Projects
from countertop.sessions import Sessions

# Three possible projects folders, one of them around another. Those with Git are repositories.
FOLDERS = ("one/shop/deep", "one/school/app", "one/school/essay", "one/.try", "two/site/deep")
FOLDERS += ("two/tool", "one/repo/api")
GIT = ("one/school/app", "one/repo", "two/tool")
ROOTS = ("one", "two", "", "one/shop", "two/site")
PLACES = ("one", "one/shop", "one/shop/deep", "one/school", "one/school/app", "one/school/essay")
PLACES += ("one/.try", "one/repo", "one/repo/api", "two", "two/site", "two/site/deep", "two/tool")

STEPS = ("choose", "choose", "type", "type", "start", "put_away", "back", "stop", "take_off")
STEPS += ("look", "restart")


class Cli:
    name, can_move, permissions = "A CLI", True, {"bypass": "", "own": ""}


class Board:
    """The list alone. Its sessions have no terminal, so that thousands of steps are fast."""

    def __init__(self, base):
        self.base, self.store = base, Store(base.parent / f"{base.name}.db")
        self.memory = {}  # where each session of Claude Code was told to keep its memory
        self.start_again()

    def start_again(self):
        self.projects = Projects(self.store, self.base / "one")
        clis = {"claude": Cli(), "codex": Cli()}
        self.sessions = Sessions(self.store, HostLink(self.base / "none"), self.projects, clis=clis)
        self.sessions.launch = self.launch
        self.sessions.stop_and_wait = lambda session: asyncio.sleep(0)

    async def launch(self, session, **_):
        session.status, session.native_id = "idle", session.id
        if session.cli == "claude":
            now = str(self.projects.memory_folder(session.home, session.cwd))
            assert self.memory.setdefault(session.id, now) == now, "its memory is somewhere else"
        self.sessions.save(session)

    def choose(self, folder):
        path = self.projects.checked(str(self.base / folder))
        self.store.put("settings", "global", {"projects_folder": path})
        self.sessions.projects_folder_changed()

    async def step(self, dice):
        sessions, items = self.sessions, list(self.sessions.items.values())
        what = dice.choice(STEPS)
        if what == "choose":
            self.choose(dice.choice(ROOTS))
        elif what == "type":
            await sessions.start_typed(
                dice.choice(("claude", "codex")), [], str(self.base / dice.choice(PLACES)), {}
            )
        elif what == "start":
            project = dice.choice([p for p in self.projects.list() if not p["group"]])
            await sessions.start(project=project["path"], cli=dice.choice(("claude", "codex")))
        elif what in ("put_away", "stop") and items:
            session = dice.choice(items)
            session.status = "ended"
            if what == "put_away":
                session.archived = time.time()
            sessions.save(session)
        elif what == "back" and items:
            session = dice.choice(items)
            if not session.running:
                await sessions.resume(session.id)
        elif what == "take_off":
            if added := [p["path"] for p in self.projects.list() if p["added"]]:
                try:
                    sessions.take_off(dice.choice(added))
                except ValueError as error:
                    assert "Archive its sessions first" in str(error)
        elif what == "restart":
            self.start_again()
        sessions.sort_again()  # as every look at the disk does
        return what

    def check(self):
        projects = self.projects.list()
        known = {item["path"]: item for item in projects}
        assert len(known) == len(projects), "listed twice"
        names = [item["name"] for item in projects]
        assert len(set(names)) == len(names), f"the same name twice: {names}"
        for item in projects:
            if item["parent"]:
                assert item["name"].startswith(known[item["parent"]]["name"] + "/")
        for session in self.sessions.items.values():
            if session.running or not session.archived:
                assert session.project in known, "it cannot be found"
            if not session.home:
                assert session.project == str(self.projects.root), "it was a quick session"

    def places(self):
        return {s.id: s.project for s in self.sessions.items.values()}


def unnamed(projects):
    return {item["path"]: item | {"name": ""} for item in projects}


@pytest.mark.parametrize("seed", range(40))
async def test_nothing_is_lost_in_any_order(tmp_path, seed):
    dice, base = random.Random(seed), tmp_path / "home"
    for folder in FOLDERS:
        (base / folder).mkdir(parents=True)
    for folder in GIT:
        (base / folder / ".git").mkdir()
    board, steps = Board(base), []
    try:
        for _ in range(60):
            steps.append(await board.step(dice))
            board.check()
        # Trying other folders and going back leaves everything as it was.
        root = str(board.projects.root.relative_to(base))
        board.choose(root)
        before, listed = board.places(), board.projects.list()
        for folder in dice.sample(ROOTS, 3):
            board.choose(folder)
            board.check()
        board.choose(root)
        # Except that a folder further down in one that was tried can be listed by itself now.
        now = board.places()
        for key in before:
            assert now[key] == before[key] or before[key] in map(str, Path(now[key]).parents)
        # A project elsewhere can have another name, as that is the way from the nearest of them.
        assert now != before or unnamed(board.projects.list()) == unnamed(listed)
    except AssertionError as error:
        raise AssertionError(f"{error}\nafter {' '.join(steps[-12:])}") from error
