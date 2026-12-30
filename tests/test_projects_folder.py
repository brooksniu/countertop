"""Choosing another projects folder. Nothing that is on the list may get lost by it."""

import asyncio
import dataclasses
import time
from pathlib import Path

import pytest
from test_page import screen, view  # noqa: F401  (the fixture is found by its name)
from test_page import start as begin
from test_sessions import tool, until

from countertop.clis import Past
from countertop.config import Store, around
from countertop.projects import Projects
from countertop.sessions import NO_DOCS, SessionError, Sessions


async def choose(board, folder):
    response = await board.client.put("/api/settings", json={"projects_folder": str(folder)})
    return response.status, await response.json()


def listed(board):
    return {item["name"]: item for item in board.projects.list()}


def at(board, path):
    found = [item for item in board.projects.list() if item["path"] == str(path)]
    assert len(found) < 2, "it is on the list twice"
    return found[0] if found else None


def from_before(board):
    """The database as the version before this setting left it."""
    board.store.delete("folders", "roots")
    for path in board.store.all("project"):
        board.store.delete("project", path)
    for key, data in board.store.all("session").items():
        del data["home"]
        board.store.put("session", key, data)


def restarted(board, usual, earlier=None):
    """A server that starts on the same database, with this usual folder."""
    projects = Projects(board.store, usual, earlier)
    return Sessions(board.store, board.link, projects, clis=board.sessions.clis)


async def memory_of(board, session):
    """Start it again, and say where Claude Code keeps its memory now, if that is in a project."""
    if session.running:
        await board.sessions.stop(session.id)
    response = await board.client.post(f"/api/sessions/{session.id}/resume")
    assert response.status == 200, await response.text()
    where = board.clis_spec("claude").memory_dir
    return where and str(where)


async def again(board, session):
    """Start it again, and say where Claude Code keeps its memory now."""
    await board.sessions.stop(session.id)
    await board.sessions.resume(session.id)
    return board.clis_spec("claude").memory_dir


@pytest.fixture
def old(dashboard):
    return dashboard.projects.root


@pytest.fixture
def new(dashboard):
    folder = dashboard.tmp / "code"
    for name in ("site", "tool"):
        (folder / name).mkdir(parents=True)
    return folder


async def test_another_projects_folder(dashboard):
    projects, sessions = dashboard.projects, dashboard.sessions
    old, new = projects.root, dashboard.tmp / "code"
    for folder in (new / "site", new / "tool", old / "empty", old / "put away"):
        folder.mkdir(parents=True)
    projects.update(str(old / "shop"), last={"cli": "codex"})
    working = await sessions.start(project=str(old / "shop"), cli="claude")
    quick = await sessions.start(project=str(old), cli="codex")
    archived = await sessions.start(project=str(old / "put away"), cli="codex")
    await sessions.archive(archived.id)

    def listed():
        return {item["name"]: item for item in projects.list()}

    before = listed()
    status, answer = await choose(dashboard, new)
    assert status == 200 and answer["settings"]["projects_folder"] == str(new)
    assert answer["defaults"]["projects_folder"] == str(old)
    # The project with a session stays, as it was. Its memory would be somewhere else otherwise.
    assert sorted(listed()) == ["Quick sessions", "shop", "site", "tool"]
    assert not listed()["shop"]["added"]  # so it cannot be taken off the list by hand
    assert not dashboard.store.get("project", str(old / "empty"))  # nothing to settle there
    assert listed()["shop"]["memory"] and listed()["shop"]["last"] == {"cli": "codex"}
    assert working.project == str(old / "shop") and working.running
    assert listed()["Quick sessions"]["path"] == quick.project == str(new)
    assert dashboard.store.get("session", quick.id)["project"] == str(new)
    # It is still so after a restart.
    later = Projects(dashboard.store, old)
    later.in_use = sessions.in_use
    assert later.root == new and later.list() == projects.list()
    path, _ = await projects.create("fresh", False)
    assert path == str(new / "fresh")
    # And back. Nothing of it is left.
    status, answer = await choose(dashboard, "")
    assert status == 200 and answer["settings"]["projects_folder"] == ""
    assert listed() == before and quick.project == str(old)
    assert not any(extra.get("added") for extra in dashboard.store.all("project").values())


async def test_a_projects_folder_around_the_old_one(dashboard):
    old = dashboard.projects.root
    (old / "shop/.git").mkdir()
    session = await dashboard.sessions.start(project=str(old / "shop"), cli="claude")
    assert (await choose(dashboard, dashboard.tmp))[0] == 200
    names = [item["name"] for item in dashboard.projects.list()]
    assert "projects/shop" in names and session.project == str(old / "shop")


async def test_a_folder_that_cannot_hold_the_projects_changes_nothing(dashboard, monkeypatch):
    old, link = dashboard.projects.root, dashboard.tmp / "link"
    monkeypatch.chdir(dashboard.tmp)  # where there is a folder of that name
    (dashboard.tmp / "file").touch()
    (dashboard.tmp / "loop").symlink_to(dashboard.tmp / "loop")
    (dashboard.tmp / "locked").mkdir(mode=0o500)
    (dashboard.tmp / "repository/.git").mkdir(parents=True)
    names = ("file", "loop", "locked", "repository")
    wrong = ("state", "/", "/nowhere/at/all", "~x/y", *[dashboard.tmp / name for name in names])
    for folder in wrong:
        status, answer = await choose(dashboard, folder)
        assert status == 400 and answer["error"], folder
    assert dashboard.projects.root == old
    assert dashboard.store.settings()["projects_folder"] == ""
    monkeypatch.setenv("HOME", str(dashboard.tmp))
    assert (await choose(dashboard, "~/state"))[0] == 200
    assert dashboard.projects.root == dashboard.tmp / "state"
    # The usual one, also by another way to it, is no choice of its own.
    link.symlink_to(old)
    status, answer = await choose(dashboard, link)
    assert status == 200 and answer["settings"]["projects_folder"] == ""
    # The system lets some users write everywhere.
    monkeypatch.setattr("countertop.projects.os.access", lambda *_: True)
    assert (await choose(dashboard, "/"))[0] == 400


async def test_the_usual_folder_is_made_when_it_is_not_there(dashboard, old, new):
    fresh = dashboard.tmp / "home/projects"
    assert Projects(dashboard.store, fresh).root == fresh and fresh.is_dir()
    await choose(dashboard, new)
    old.rename(dashboard.tmp / "gone")
    dashboard.tmp.chmod(0o500)
    status, answer = await choose(dashboard, "")
    dashboard.tmp.chmod(0o700)
    assert status == 400 and "cannot be opened" in answer["error"]
    assert dashboard.projects.root == new
    assert dashboard.store.settings()["projects_folder"] == str(new)
    assert (await choose(dashboard, ""))[0] == 200
    assert old.is_dir() and dashboard.projects.root == old


async def test_a_projects_folder_on_a_disk_that_is_away(dashboard):
    away = dashboard.tmp / "disk/code"
    dashboard.store.put("settings", "global", {"projects_folder": str(away)})
    projects = Projects(dashboard.store, dashboard.projects.usual)
    assert [item["name"] for item in projects.list()] == ["Quick sessions"]
    assert not away.exists()  # or it would hide what the disk has there
    (away / "tool").mkdir(parents=True)
    assert [item["name"] for item in projects.list()] == ["Quick sessions", "tool"]


async def test_a_project_far_down_stays_as_it_was(dashboard, old, new):
    path, _ = await dashboard.projects.create("school/app", False)
    empty, _ = await dashboard.projects.create("school/empty", False)
    before = dashboard.projects.list()
    session = await dashboard.sessions.start(project=path, cli="claude")
    group = await dashboard.sessions.start(project=str(old / "school"), cli="codex")
    memory = dashboard.clis_spec("claude").memory_dir
    await choose(dashboard, new)
    assert (session.project, group.project) == (path, str(old / "school"))
    assert at(dashboard, path)["name"] == "school/app" and not at(dashboard, empty)
    assert at(dashboard, path)["parent"] == str(old / "school")
    assert memory and await again(dashboard, session) == memory
    # Only a session holds it there.
    for item in (session, group):
        await dashboard.sessions.archive(item.id)
    assert [*listed(dashboard)] == ["Quick sessions", "site", "tool"]
    await choose(dashboard, "")
    assert dashboard.projects.list() == before


async def test_an_archived_session_can_come_back(dashboard, old, new):
    session = await dashboard.sessions.start(project=dashboard.shop, cli="claude")
    quick = await dashboard.sessions.start(project=str(old), cli="codex")
    memory = dashboard.clis_spec("claude").memory_dir
    for item in (session, quick):
        await dashboard.sessions.archive(item.id)
    await choose(dashboard, new)
    assert not at(dashboard, dashboard.shop)
    dashboard.events_seen.clear()
    await dashboard.client.post(f"/api/sessions/{session.id}/unarchive")
    assert at(dashboard, dashboard.shop) and {"type": "refresh"} in dashboard.events_seen
    await dashboard.client.post(f"/api/sessions/{session.id}/resume")
    assert dashboard.clis_spec("claude").memory_dir == memory
    await until(lambda: session.status == "idle")
    # It can do all that it could before.
    _, failed = await tool(dashboard, session, "call_agent", cli="codex", prompt="hello")
    assert not failed
    session.handoff = "asked"
    successor = await dashboard.sessions.complete_handoff(session, "go on")
    assert successor.project == dashboard.shop
    await dashboard.client.post(f"/api/sessions/{quick.id}/unarchive")
    assert quick.project == str(new)


@pytest.mark.parametrize("deep", ["projects", "work/deep/projects"])
async def test_a_folder_around_the_old_one(dashboard, deep):
    old = dashboard.tmp / deep
    (old / "app").mkdir(parents=True)
    await choose(dashboard, old)
    session = await dashboard.sessions.start(project=str(old / "app"), cli="claude")
    memory = dashboard.clis_spec("claude").memory_dir
    quick = await dashboard.sessions.start(project=str(old), cli="claude")
    await choose(dashboard, dashboard.tmp)
    await dashboard.sessions.scan()  # which sorts them again
    assert session.project == str(old / "app") and at(dashboard, session.project)
    assert memory and await again(dashboard, session) == memory
    # Also when its folder is a project now.
    assert quick.project == str(dashboard.tmp) and await again(dashboard, quick) is None
    (old / "later").mkdir()
    await dashboard.sessions.scan()
    assert quick.project == str(dashboard.tmp)


async def test_a_folder_that_was_on_the_list_already(dashboard, old, new):
    site = await dashboard.sessions.start_typed("claude", [], str(new / "site"), {})
    session = await dashboard.sessions.start_typed("claude", [], str(new), {})
    assert at(dashboard, new)["added"] and dashboard.clis_spec("claude").memory_dir is None
    await choose(dashboard, new)
    assert at(dashboard, new)["root"] and session.project == str(new)
    # What Claude Code remembers there is still used, although projects in here keep it elsewhere.
    assert await again(dashboard, site) is None and at(dashboard, new / "tool")["memory"]


async def test_a_project_becomes_the_projects_folder(dashboard, old):
    session = await dashboard.sessions.start(project=dashboard.shop, cli="claude")
    quick = await dashboard.sessions.start(project=str(old), cli="claude")
    memory = dashboard.clis_spec("claude").memory_dir
    assert memory is None
    await choose(dashboard, dashboard.shop)
    assert session.project == quick.project == dashboard.shop  # both are quick sessions now
    # What was remembered is not there for one, and for the other it is where it was.
    assert str(await again(dashboard, session)) == f"{dashboard.shop}/.agent-memory/claude"
    assert await again(dashboard, quick) is None
    # It was no project of its own there, so a handoff goes the usual way for both.
    await until(lambda: session.status == quick.status == "idle")
    asked = []
    dashboard.sessions.ask = lambda session, state, text: asked.append(text) or asyncio.sleep(0)
    for one in (session, quick):
        await dashboard.sessions.ask_for_handoff(one)
    assert [NO_DOCS in text for text in asked] == [False, True]
    # Back again, everything is where it was.
    await choose(dashboard, "")
    assert (session.project, quick.project) == (dashboard.shop, str(old))


async def test_a_session_deeper_in_a_project_that_becomes_the_projects_folder(dashboard, old, new):
    """It is listed deeper then, but its memory stays, as it does when that is a project later."""
    (old / "shop/backend").mkdir()
    await dashboard.sessions.start_typed("codex", [], str(new), {})
    mine = await dashboard.sessions.start_typed("claude", [], str(old / "shop/backend"), {})
    other = await dashboard.sessions.start_typed("claude", [], str(new / "site"), {})
    home = f"{dashboard.shop}/.agent-memory/claude"
    for folder in (old / "shop", new):
        await choose(dashboard, folder)
        assert (await memory_of(dashboard, mine), await memory_of(dashboard, other)) == (home, None)
    assert (mine.project, other.project) == (dashboard.shop, str(new / "site"))
    await choose(dashboard, "")
    assert (mine.project, other.project) == (dashboard.shop, str(new))


async def test_what_called_and_handed_off_sessions_belong_to(dashboard, old, new):
    await dashboard.sessions.start_typed("codex", [], str(new), {})
    session = await dashboard.sessions.start_typed("claude", [], str(new / "site"), {})
    await choose(dashboard, new)
    await until(lambda: session.status == "idle")
    assert (session.project, session.home) == (str(new / "site"), str(new))
    call = await dashboard.sessions.call(session, "codex", "hello")
    session.handoff = "asked"
    successor = await dashboard.sessions.complete_handoff(session, "go on")
    for one in (dashboard.sessions.items[call.session], successor):
        assert (one.project, one.home) == (session.project, session.home)


async def test_nothing_changes_with_the_update(dashboard, old, new, monkeypatch):
    """Until then it was always the same folder, wherever the program is."""
    home, program = dashboard.tmp / "home", dashboard.tmp / "home/code/dashboard"
    program.mkdir(parents=True)
    (program / "pyproject.toml").touch()
    monkeypatch.setattr("countertop.config.Path.home", lambda: home)
    (old / "empty").mkdir()
    session = await dashboard.sessions.start(project=dashboard.shop, cli="claude")
    quick = await dashboard.sessions.start(project=str(old), cli="claude")
    before = {item["path"]: (item["name"], item["memory"]) for item in dashboard.projects.list()}
    from_before(dashboard)
    later = restarted(dashboard, around(program), earlier=old)
    after = {item["path"]: (item["name"], item["memory"]) for item in later.projects.list()}
    assert after == before and dashboard.store.settings()["projects_folder"] == str(old)
    assert later.items[session.id].project == dashboard.shop
    assert later.items[quick.id].project == str(old)
    # Where nothing was used yet, there is nothing to keep.
    empty = Projects(Store(dashboard.tmp / "fresh.db"), around(program), old)
    assert empty.root == around(program)


async def test_the_folder_before_the_update_was_a_link(dashboard):
    real, link = dashboard.tmp / "disk/projects", dashboard.tmp / "link"
    (real / "notes").mkdir(parents=True)
    link.symlink_to(real)
    session = await dashboard.sessions.start(project=dashboard.shop, cli="codex")
    session.project = session.cwd = str(link / "notes")
    dashboard.sessions.save(session)
    from_before(dashboard)
    sessions = restarted(dashboard, real, earlier=link)  # config.py follows links
    projects = sessions.projects
    listed = [str(link), str(link / "notes")]
    assert [item["path"] for item in projects.list()] == listed
    # And it is still the same one after another was tried.
    for folder in (dashboard.shop, link):
        path = projects.checked(str(folder))
        dashboard.store.put("settings", "global", {"projects_folder": path})
        sessions.projects_folder_changed()
    assert [item["path"] for item in projects.list()] == listed


async def test_the_program_is_moved_right_after_the_update(dashboard, old, new):
    session = await dashboard.sessions.start(project=dashboard.shop, cli="claude")
    quick = await dashboard.sessions.start(project=str(old), cli="claude")
    from_before(dashboard)
    restarted(dashboard, old)
    later = restarted(dashboard, new)  # none of them ran in between
    assert later.projects.get(dashboard.shop)["memory"]
    assert later.items[session.id].project == dashboard.shop
    assert later.items[quick.id].project == str(new)


async def test_the_update_archives_nothing_that_is_on_the_list(dashboard, old):
    """Its project was taken off and its folder is gone, so it was listed with what is around it."""
    (old / "shop/.git").mkdir()
    (old / "shop/api").mkdir()
    session = await dashboard.sessions.start(project=dashboard.shop, cli="codex")
    await dashboard.sessions.stop(session.id)
    session.project, session.cwd = str(old / "shop/api"), str(old / "shop/api/worktrees/tables")
    dashboard.sessions.save(session)
    from_before(dashboard)
    assert not restarted(dashboard, old).items[session.id].archived


async def test_a_called_session_has_the_memory_of_its_project(dashboard, old):
    """Also when that is not on the list any more, and only Codex ran there before."""
    (old / "school/app/.git").mkdir(parents=True)
    (old / "school/essay").mkdir()
    (old / "shop/.git").mkdir()
    api, _ = await dashboard.projects.create("shop/api", False)
    for path in (str(old / "school/essay"), api):
        caller = await dashboard.sessions.start(project=path, cli="codex")
        if path == api:
            await dashboard.client.patch("/api/projects", json={"path": api, "remove": True})
        else:
            (old / "school/app").rename(old / "app")
            await dashboard.sessions.scan()
        assert caller.project == str(Path(path).parent) and not at(dashboard, path)
        await until(lambda caller=caller: caller.status == "idle")
        await dashboard.sessions.call(caller, "claude", "hello")
        assert str(dashboard.clis_spec("claude").memory_dir) == f"{path}/.agent-memory/claude"


async def test_notes_without_a_session_are_still_used_later(dashboard, old, new):
    notes = old / "shop/.agent-memory/claude"
    notes.mkdir(parents=True)
    await choose(dashboard, new)
    typed = await dashboard.sessions.start_typed("claude", [], dashboard.shop, {})
    assert dashboard.clis_spec("claude").memory_dir == notes
    await dashboard.sessions.archive(typed.id)
    await choose(dashboard, "")
    assert at(dashboard, dashboard.shop)["memory"]


async def test_a_project_that_was_taken_off_before_the_update_stays_away(dashboard, old, new):
    session = await dashboard.sessions.start_typed("codex", [], str(new / "site"), {})
    working = await dashboard.sessions.start_typed("codex", [], str(new / "tool"), {})
    await dashboard.sessions.stop(session.id)
    from_before(dashboard)
    later = restarted(dashboard, old)
    assert not later.projects.get(str(new / "site")) and later.items[session.id].archived
    assert not later.items[working.id].archived  # or nobody would see that it runs


@pytest.mark.parametrize("git", [False, True])
async def test_an_archived_session_stays_where_it_was(dashboard, git):
    root = dashboard.tmp / "work/code"
    (root / "app").mkdir(parents=True)
    if git:
        (root / "app/.git").mkdir()
    await choose(dashboard, root)
    session = await dashboard.sessions.start(project=str(root / "app"), cli="claude")
    memory = str(dashboard.clis_spec("claude").memory_dir)
    await dashboard.sessions.archive(session.id)
    await choose(dashboard, dashboard.tmp)
    await dashboard.sessions.scan()
    assert session.project == str(root / "app")
    assert await memory_of(dashboard, session) == memory
    assert at(dashboard, root / "app")


async def test_archived_sessions_do_not_go_to_what_is_around_them(dashboard, old, new):
    (old / "shop/.git").mkdir()
    path, _ = await dashboard.projects.create("shop/api", False)
    session = await dashboard.sessions.start(project=path, cli="claude")
    memory = str(dashboard.clis_spec("claude").memory_dir)
    await dashboard.sessions.start(project=dashboard.shop, cli="codex")
    await dashboard.sessions.archive(session.id)
    await choose(dashboard, new)
    await dashboard.sessions.start_typed("codex", [], str(old), {})
    await dashboard.sessions.scan()
    assert at(dashboard, old) and at(dashboard, dashboard.shop) and not at(dashboard, path)
    assert session.project == path
    assert await memory_of(dashboard, session) == memory


async def test_sessions_elsewhere_make_no_heading(dashboard):
    root = dashboard.tmp / "work/code"
    for folder in (root / "app", dashboard.tmp / "work/notes"):
        folder.mkdir(parents=True)
    await choose(dashboard, root)
    await dashboard.sessions.start(project=str(root / "app"), cli="codex")
    await choose(dashboard, dashboard.tmp)
    work = str(dashboard.tmp / "work")
    assert not at(dashboard, work)["group"] and not at(dashboard, f"{work}/notes")
    app = at(dashboard, root / "app")
    assert (app["name"], app["parent"]) == ("work/code/app", work)
    await choose(dashboard, dashboard.shop)
    assert at(dashboard, root / "app")["name"] == "app"  # as it was called in the nearest one


async def test_a_session_typed_in_a_nested_project_of_the_old_folder(dashboard, old, new):
    path, _ = await dashboard.projects.create("school/app", False)
    await choose(dashboard, new)
    body = {"cli": "claude", "args": [], "cwd": path}
    assert (await dashboard.client.post("/internal/run", json=body)).status == 200
    await choose(dashboard, "")
    assert at(dashboard, path) and at(dashboard, old / "school")["group"]


async def test_a_folder_that_a_session_was_typed_in_is_nothing_special_later(dashboard, old, new):
    deeper = old / "shop/2026"
    deeper.mkdir()
    await choose(dashboard, new)
    typed = await dashboard.sessions.start_typed("claude", [], str(deeper), {})
    assert at(dashboard, deeper)
    await choose(dashboard, "")
    assert not at(dashboard, dashboard.shop)["group"] and not at(dashboard, deeper)
    assert typed.project == dashboard.shop and await memory_of(dashboard, typed) is None


async def test_the_memory_of_a_project_that_was_taken_off(dashboard, old, new):
    shop, site = dashboard.shop, str(new / "site")
    first = await dashboard.sessions.start(project=shop, cli="claude")
    await dashboard.sessions.archive(first.id)
    await choose(dashboard, new / "tool")
    typed = [await dashboard.sessions.start_typed("claude", [], path, {}) for path in (shop, site)]
    await dashboard.client.patch("/api/projects", json={"path": site, "memory": True})
    for session in typed:
        await dashboard.sessions.archive(session.id)
        body = {"path": session.project, "remove": True}
        assert (await dashboard.client.patch("/api/projects", json=body)).status == 200
        assert not at(dashboard, session.project)
    assert await memory_of(dashboard, first) == f"{shop}/.agent-memory/claude"
    assert await memory_of(dashboard, typed[1]) == f"{site}/.agent-memory/claude"


async def test_a_quick_session_takes_its_memories_along(dashboard, old, new):
    notes = dashboard.projects.memory_folder("", str(old))
    notes.mkdir(parents=True)
    (notes / "likes.md").write_text("tea")
    quick = await dashboard.sessions.start(project=str(old), cli="claude")
    await until(lambda: quick.status == "idle")
    await choose(dashboard, new)
    answer = await dashboard.client.get("/api/memories", params={"session": quick.id})
    assert (await answer.json())["notes"] == ["likes.md"]
    body = {"project": str(new / "site"), "memories": True}
    assert (await dashboard.client.post(f"/api/sessions/{quick.id}/move", json=body)).status == 200
    await until(lambda: any(event["type"] == "note" for event in dashboard.events_seen))
    assert (new / "site/.agent-memory/claude/likes.md").exists()
    assert quick.home == quick.project == str(new / "site")
    await choose(dashboard, "")
    assert quick.project == str(new / "site")  # it is no quick session any more


async def test_a_quick_session_in_a_hidden_folder_stays_one(dashboard, old):
    (old / ".try").mkdir()
    quick = await dashboard.sessions.start_typed("claude", [], str(old / ".try"), {})
    await choose(dashboard, dashboard.tmp)
    assert quick.project == str(dashboard.tmp) and await memory_of(dashboard, quick) is None


async def test_codex_does_not_decide_about_the_memory_of_claude(dashboard, new):
    await dashboard.sessions.start_typed("codex", [], str(new / "site"), {})
    await choose(dashboard, new)
    assert at(dashboard, new / "site")["memory"]


async def test_sessions_from_before_this_setting_keep_their_memory(dashboard, old, new):
    session = await dashboard.sessions.start(project=dashboard.shop, cli="claude")
    for path in dashboard.store.all("project"):  # nothing was noted then
        dashboard.store.delete("project", path)
    await choose(dashboard, new)
    assert at(dashboard, dashboard.shop)["memory"] and await again(dashboard, session)


async def test_sessions_go_to_the_projects_that_the_change_adds(dashboard, new):
    await dashboard.sessions.start_typed("codex", [], str(new), {})
    inner = await dashboard.sessions.start_typed("codex", [], str(new / "site"), {})
    assert inner.project == str(new)
    await choose(dashboard, new)
    assert inner.project == str(new / "site")


async def test_a_session_typed_in_the_old_folder_and_back(dashboard, old, new):
    quick = await dashboard.sessions.start(project=str(old), cli="codex")
    await choose(dashboard, new)
    typed = await dashboard.sessions.start_typed("claude", [], str(old), {})
    await dashboard.sessions.scan()
    assert (quick.project, typed.project) == (str(new), str(old))
    await choose(dashboard, "")
    assert at(dashboard, old)["root"] and quick.project == typed.project == str(old)


async def test_a_disk_that_was_away_during_the_change(dashboard, new):
    disk, away = dashboard.tmp / "disk", dashboard.tmp / "unplugged"
    (disk / "code/tool").mkdir(parents=True)
    await choose(dashboard, disk / "code")
    session = await dashboard.sessions.start(project=str(disk / "code/tool"), cli="claude")
    await dashboard.sessions.stop(session.id)
    disk.rename(away)
    # Everything else can be saved meanwhile, also with the folder as it is.
    body = {"projects_folder": str(disk / "code"), "handoff_percent": 70}
    assert (await dashboard.client.put("/api/settings", json=body)).status == 200
    assert dashboard.projects.root == disk / "code"
    await choose(dashboard, new)
    assert not at(dashboard, session.project)
    away.rename(disk)
    assert at(dashboard, session.project)["memory"]


async def test_the_usual_folder_is_another_one_after_a_restart(dashboard, new):
    session = await dashboard.sessions.start(project=dashboard.shop, cli="claude")
    projects = Projects(dashboard.store, new)
    projects.in_use = dashboard.sessions.in_use
    assert projects.get(session.project)["memory"]


async def test_the_program_was_moved_with_quick_sessions(dashboard, old, new):
    quick = await dashboard.sessions.start(project=str(old), cli="codex", remember=True)
    projects = Projects(dashboard.store, new)
    later = Sessions(dashboard.store, dashboard.link, projects, clis=dashboard.sessions.clis)
    assert later.items[quick.id].project == str(new)
    assert dashboard.store.get("session", quick.id)["project"] == str(new)
    assert [item["name"] for item in projects.list()] == ["Quick sessions", "site", "tool"]
    assert projects.get(str(new))["last"]["cli"] == "codex"


async def test_projects_from_before_this_setting(dashboard, old, new):
    nested, gone = old / "school/app", old / "work/app"
    nested.mkdir(parents=True)
    gone.parent.mkdir()
    for path in (nested, gone, new / "site"):
        dashboard.projects.update(str(path), added=True)
    dashboard.store.delete("folders", "roots")
    projects = Projects(dashboard.store, old)
    names = ["Quick sessions", "school", "school/app", "shop", "site", "work"]
    assert [item["name"] for item in projects.list()] == names
    assert not projects.get(str(gone.parent))["group"]  # there is nothing in it any more
    dashboard.store.put("settings", "global", {"projects_folder": str(new)})
    projects.use()
    assert not projects.get(str(nested)) and projects.get(str(new / "site"))


async def test_two_projects_of_the_same_name(dashboard, new):
    (new / "shop").mkdir()
    (new / "school/app/.git").mkdir(parents=True)
    deep, _ = await dashboard.projects.create("school/app", False)
    for path in (dashboard.shop, deep):
        await dashboard.sessions.start(project=path, cli="claude")
    await choose(dashboard, new)
    names = {item["path"]: item["name"] for item in dashboard.projects.list()}
    assert (names[str(new / "shop")], names[dashboard.shop]) == ("shop", "projects/shop")
    assert (names[str(new / "school/app")], names[deep]) == ("school/app", "projects/school/app")


async def test_the_last_choice_for_quick_sessions_goes_along(dashboard, old, new):
    await dashboard.sessions.start(project=str(old), cli="codex", permission="ask", remember=True)
    await choose(dashboard, new)
    assert at(dashboard, new)["last"]["permission"] == "ask"
    dashboard.projects.update(str(new), last={"permission": "plan"})
    await choose(dashboard, "")
    assert at(dashboard, old)["last"]["permission"] == "ask"  # it has one of its own
    await choose(dashboard, new / "site")
    assert at(dashboard, new / "site")["last"]["permission"] == "ask"  # the latest one
    await choose(dashboard, new)
    assert not at(dashboard, new / "site")["last"]  # it was not for that project
    assert at(dashboard, new)["last"]["permission"] == "plan"


async def test_a_change_with_many_sessions_reads_the_list_a_few_times(dashboard, new, monkeypatch):
    first = await dashboard.sessions.start(project=dashboard.shop, cli="codex")
    for number in range(200):
        copy = dataclasses.replace(first, id=f"c{number}", token=f"c{number}", status="ended")
        dashboard.sessions.items[copy.id] = copy
    reads, read = [], dashboard.projects.list
    monkeypatch.setattr(dashboard.projects, "list", lambda: reads.append(1) or read())
    await choose(dashboard, new)
    assert len(reads) < 10
    for number in range(200):
        del dashboard.sessions.items[f"c{number}"]


async def test_only_sessions_of_the_dashboard_keep_a_project_elsewhere(dashboard, new):
    dashboard.sessions.clis["claude"].past = [
        Past("claude", "n1", dashboard.shop, "Not started here", time.time())
    ]
    await dashboard.sessions.scan()
    await choose(dashboard, new)
    assert not at(dashboard, dashboard.shop)
    await choose(dashboard, "")
    state = await (await dashboard.client.get("/api/state")).json()
    assert [past["title"] for past in state["external"]] == ["Not started here"]
    # Resumed here it is one of them.
    body = {"cli": "claude", "native_id": "n1"}
    assert (await dashboard.client.post("/api/sessions", json=body)).status == 200
    await choose(dashboard, new)
    (session,) = dashboard.sessions.items.values()
    assert session.project == dashboard.shop and at(dashboard, dashboard.shop)


async def test_a_project_with_sessions_cannot_leave_the_list(dashboard, new):
    session = await dashboard.sessions.start_typed("codex", [], str(new), {})
    dashboard.sessions.edit(session.id, {"title": "Paint the boat"})
    done = await dashboard.sessions.start_typed("codex", [], str(new), {})
    await dashboard.sessions.archive(done.id)
    body = {"path": str(new), "remove": True}
    response = await dashboard.client.patch("/api/projects", json=body)
    assert response.status == 400
    assert (await response.json())["error"] == "Archive its sessions first: Paint the boat."
    await dashboard.sessions.archive(session.id)
    assert (await dashboard.client.patch("/api/projects", json=body)).status == 200
    assert not at(dashboard, new)


async def test_a_project_in_a_repository_leaves_its_sessions_there(dashboard, old):
    (old / "shop/.git").mkdir()
    path, _ = await dashboard.projects.create("shop/api", False)
    session = await dashboard.sessions.start(project=path, cli="codex")
    body = {"path": path, "remove": True}
    assert (await dashboard.client.patch("/api/projects", json=body)).status == 200
    assert not at(dashboard, path) and session.project == dashboard.shop
    assert dashboard.store.get("session", session.id)["project"] == dashboard.shop


async def test_a_hidden_entry_keeps_nothing(dashboard, new):
    session = await dashboard.sessions.start(project=dashboard.shop, cli="codex")
    await choose(dashboard, new)
    session.hidden = True
    assert not at(dashboard, dashboard.shop)
    session.hidden, session.archived = False, 1.0
    assert at(dashboard, dashboard.shop)  # archived, but it runs
    with pytest.raises(SessionError):
        await dashboard.sessions.start(project=str(new.parent / "elsewhere"), cli="codex")


# The page


async def test_another_projects_folder_is_chosen_in_the_settings(dashboard, screen, new):  # noqa: F811
    page = await screen(1300, 900)
    await page.click(".side-foot [data-opens=settings]")
    field = page.locator("#set-projects_folder")
    usual = str(dashboard.projects.usual)
    assert await field.input_value() == usual
    await field.fill("/nowhere/at/all")
    await page.click("text=Save settings")
    await page.locator(".error", has_text="There is no folder at").wait_for()
    await field.fill(str(new))
    await page.click("text=Save settings")
    await page.locator("#projects .name", has_text="site").wait_for()
    assert await page.locator("#projects .name").count() == 2
    await field.fill(usual)  # changed one's mind, on the same page
    await page.click("text=Save settings")
    await page.locator("#projects .name", has_text="shop").wait_for()
    await field.fill(str(new))
    await page.click("text=Save settings")
    await page.locator("#projects .name", has_text="site").wait_for()
    await page.click("[aria-label='New session in Quick sessions']")
    assert str(new) in await page.inner_text("#view-start .lead")

    async def slow(route):
        await asyncio.sleep(0.3)
        await route.continue_()

    await page.route("**/api/settings", slow)  # what is typed here must not get lost meanwhile
    await page.click(".side-foot [data-opens=settings]")
    await field.fill("")
    await page.click("text=Save settings")
    await page.locator("#projects .name", has_text="shop").wait_for()
    assert await field.input_value() == usual


async def test_a_half_written_quick_session_goes_along(dashboard, screen, new):  # noqa: F811
    page = await screen(1300, 900)
    lead, prompt = page.locator("#view-start .lead"), page.locator("#view-start textarea")
    await page.click("[aria-label='New session in Quick sessions']")
    await prompt.fill("look this up")
    await page.click(".choice .cli-codex")
    await page.select_option("#field-permissions", "ask")
    # Changed on this screen, with the form out of sight.
    await page.click(".side-foot [data-opens=settings]")
    await page.fill("#set-projects_folder", str(new))
    await page.click("text=Save settings")
    await page.locator("#projects .name", has_text="site").wait_for()
    await page.click(".side-foot [data-opens=settings]")
    assert await view(page) == "start"
    assert (await lead.inner_text()).endswith(f"Runs in {new}")
    assert await prompt.input_value() == "look this up"
    assert await page.input_value("#field-permissions") == "ask"
    # And on another one, while someone types here.
    await prompt.press("End")
    await prompt.type(" and")
    await choose(dashboard, "")
    await lead.get_by_text(f"Runs in {dashboard.projects.usual}").wait_for()
    assert await prompt.input_value() == "look this up and"
    await page.click("text=Start session")
    await page.wait_for_selector(".pane-head")
    (session,) = dashboard.sessions.items.values()
    assert session.project == session.cwd == str(dashboard.projects.usual)
    assert (session.cli, session.permission) == ("codex", "ask")


async def test_settings_open_on_another_device_keep_the_folder(dashboard, screen, new):  # noqa: F811
    page = await screen(1300, 900)
    await page.click(".side-foot [data-opens=settings]")
    await page.locator("#set-projects_folder").wait_for()
    await choose(dashboard, new)  # elsewhere
    await page.fill("#set-handoff_percent", "70")
    await page.click("text=Save settings")
    await page.locator(".toast", has_text="Settings saved").wait_for()
    assert dashboard.store.settings()["handoff_percent"] == 70
    assert dashboard.projects.root == new
    assert await page.input_value("#set-projects_folder") == str(new)


async def test_what_comes_back_from_the_archive_is_seen(dashboard, screen, new):  # noqa: F811
    restored, resumed = await begin(dashboard, "Restored"), await begin(dashboard, "Resumed")
    page = await screen(1300, 900)
    await page.click(".row[title=Resumed]")
    for session in (restored, resumed):
        await dashboard.sessions.archive(session.id)
    await choose(dashboard, new)
    shop = page.locator("#projects .project", has=page.locator(".name >> text=shop"))
    await page.locator("#projects .name", has_text="site").wait_for()
    assert await shop.count() == 0
    await page.click(".side-foot [data-opens=archive]")
    await page.click("[aria-label='Restore Restored']")
    await shop.locator(".row[title=Restored]").wait_for()
    # From its open tab, when nothing else of its project is on the list.
    await dashboard.sessions.archive(restored.id)
    await shop.wait_for(state="detached")
    await page.click(".side-foot [data-opens=archive]")
    await page.locator(".notice >> text=Resume").press("Enter")  # a message covers it for a while
    await shop.locator(".row[title=Resumed]").wait_for()
    assert resumed.running


async def test_a_session_whose_folder_is_gone_is_a_quick_one(dashboard, screen, new):  # noqa: F811
    await begin(dashboard, "Lost")
    await choose(dashboard, new)
    page = await screen(1300, 900)
    await page.locator("#projects .row[title=Lost]").wait_for()
    away = dashboard.projects.usual.rename(dashboard.tmp / "away")
    dashboard.publish({"type": "refresh"})
    await page.locator("#quick .row[title=Lost]").wait_for()
    assert await page.locator(".row[title=Lost]").count() == 1
    away.rename(dashboard.projects.usual)
    dashboard.publish({"type": "refresh"})
    await page.locator("#projects .row[title=Lost]").wait_for()


async def test_memory_is_offered_where_it_is_not_kept(dashboard, screen, new):  # noqa: F811
    await dashboard.sessions.start_typed("claude", [], str(new / "site"), {})
    await choose(dashboard, new)
    page = await screen(1300, 900)
    offer = page.locator("#menu >> text=Store Claude’s memory in this project")
    for name, count in (("tool", 0), ("Quick sessions", 0), ("site", 1)):
        await page.click(f"[aria-label='Options for {name}']")
        assert await offer.count() == count
        await page.keyboard.press("Escape")
    await page.click("[aria-label='Options for site']")
    await offer.click()
    await until(lambda: at(dashboard, new / "site")["memory"])


async def test_projects_elsewhere_have_their_names(dashboard, screen, new):  # noqa: F811
    for folder in (new / "site", new):
        await dashboard.sessions.start_typed("codex", [], str(folder), {})
    assert at(dashboard, new / "site")["name"] == "code/site"
    page = await screen(1300, 900)
    names = page.locator("#projects .name > span:first-child")
    await names.first.wait_for()
    assert await names.all_inner_texts() == ["code", "site", "shop"]


async def test_a_prompt_for_a_project_is_not_one_for_a_quick_session(dashboard, screen, new):  # noqa: F811
    """A phone has the form open while the computer tries that project as the projects folder."""
    page = await screen(1300, 900)
    lead = page.locator("#view-start .lead")
    await page.click("[aria-label='New session in shop']")
    await page.fill("#view-start textarea", "delete the old pictures")
    await page.locator("#view-start textarea").blur()
    await choose(dashboard, dashboard.shop)
    await page.locator("#projects .name", has_text="shop").wait_for(state="detached")
    await choose(dashboard, "")
    await page.locator("#projects .name", has_text="shop").wait_for()
    assert await lead.inner_text() == f"Runs in {dashboard.shop}"
    # Chosen in the list of the form, a quick session goes along as well.
    await page.select_option("#field-project", label="Quick sessions")
    await page.locator("#field-project").blur()
    await choose(dashboard, new)
    await lead.get_by_text(f"Runs in {new}").wait_for()


async def test_a_prompt_does_not_go_to_another_project(dashboard, screen, new):  # noqa: F811
    page = await screen(1300, 900)
    form, lead = page.locator("#view-start"), page.locator("#view-start .lead")
    await page.click("[aria-label='New session in shop']")
    await form.locator("textarea").fill("delete the old pictures")
    await form.locator("textarea").blur()
    await choose(dashboard, new)  # on another device
    await page.locator("#projects .name", has_text="site").wait_for()
    for _ in range(2):  # also when the form was left and opened again
        assert dashboard.shop in await lead.inner_text()
        assert await page.input_value("#field-project") == dashboard.shop
        await page.click("#strip")
        await page.click("#strip")
    await page.click("text=Start session")
    await form.locator(".error", has_text="not on the list").wait_for()
    assert not dashboard.sessions.items
    assert await form.locator("textarea").input_value() == "delete the old pictures"
    await page.select_option("#field-project", label="site")
    await page.click("text=Start session")
    await page.wait_for_selector(".pane-head")
    assert [s.project for s in dashboard.sessions.items.values()] == [str(new / "site")]
    # An empty form has nothing to keep.
    await choose(dashboard, "")
    await page.click("[aria-label='New session in shop']")
    await form.locator("textarea").blur()  # it is not drawn again while someone is in it
    await choose(dashboard, new / "tool")
    await page.locator("#projects .name", has_text="shop").wait_for(state="detached")
    await lead.get_by_text(str(new / "site")).wait_for()
    # From here on it is for that one, also when others come before it.
    async with page.expect_file_chooser() as chooser:
        await form.get_by_text("Add files").click()
    (dashboard.tmp / "list.txt").write_text("old pictures")
    await (await chooser.value).set_files(str(dashboard.tmp / "list.txt"))
    await form.get_by_text("list.txt").wait_for()
    await page.evaluate("document.activeElement.blur()")
    (new / "tool/first").mkdir()
    dashboard.publish({"type": "refresh"})
    await page.locator("#projects .name", has_text="first").wait_for()
    assert (await lead.inner_text()).endswith(str(new / "site"))
    for session in list(dashboard.sessions.items.values()):
        await dashboard.sessions.archive(session.id)
    dashboard.publish({"type": "refresh"})
    await page.locator("#projects .name", has_text="site").wait_for(state="detached")
    assert (await lead.inner_text()).endswith(str(new / "site"))  # the file was for it
    await choose(dashboard, "")  # and not for what the form was first opened for
    await page.locator("#projects .name", has_text="shop").wait_for()
    assert (await lead.inner_text()).endswith(str(new / "site"))
