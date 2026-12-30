import asyncio
import json
import os
import re
import shutil
import time

import jwt
import pytest
from aiohttp import ClientSession
from cryptography.hazmat.primitives.asymmetric import rsa
from yarl import URL

from countertop import server
from countertop.clis import Past
from countertop.config import around

TEAM, AUDIENCE = "team.cloudflareaccess.com", "a" * 64
PUBLIC = {"Host": "agents.example.com", "Cf-Ray": "1"}


async def test_other_websites_and_unknown_hosts_are_refused(dashboard):
    client, port = dashboard.client, dashboard.access.port
    assert (await client.get("/api/state")).status == 200
    assert (await client.get("/api/state", headers={"Host": "evil.example"})).status == 403
    own = {"Origin": f"http://127.0.0.1:{port}"}
    evil = {"Origin": "https://evil.example"}
    assert (await client.put("/api/settings", json={}, headers=own)).status == 200
    assert (await client.put("/api/settings", json={}, headers=evil)).status == 403
    for path in ("/ws/events", "/ws/terminal/x"):
        with pytest.raises(Exception, match="403"):
            await client.ws_connect(path, headers=evil)
    hidden = {"Sec-Fetch-Site": "cross-site"}
    assert (await client.put("/api/settings", json={}, headers=hidden)).status == 403


async def test_remote_requests_need_a_valid_cloudflare_sign_in(dashboard):
    client = dashboard.client
    assert (await client.get("/", headers=PUBLIC)).status == 403
    settings = {"public_hostname": "https://Agents.example.com/"}
    await client.put("/api/settings", json=settings)
    assert (await client.get("/", headers=PUBLIC)).status == 403  # Access is not set up yet
    settings = {"access_team_domain": TEAM, "access_audience": AUDIENCE}
    await client.put("/api/settings", json=settings)

    good, bad = (rsa.generate_private_key(public_exponent=65537, key_size=2048) for _ in "ab")

    class Keys:
        def get_signing_key_from_jwt(self, token):
            return type("Key", (), {"key": good.public_key()})

    dashboard.access.keys[TEAM] = Keys()

    async def status(key=good, path="/", **changes):
        now = int(time.time())
        claims = {"aud": [AUDIENCE], "iss": f"https://{TEAM}", "iat": now, "exp": now + 60}
        token = jwt.encode(claims | changes, key, algorithm="RS256")
        headers = PUBLIC | {"Cf-Access-Jwt-Assertion": token}
        return (await client.get(path, headers=headers)).status

    assert await status() == 200
    assert await status(key=bad) == 403
    assert await status(aud=["b" * 64]) == 403
    assert await status(iss="https://other.cloudflareaccess.com") == 403
    assert await status(exp=int(time.time()) - 5) == 403
    assert (await client.get("/", headers=PUBLIC)).status == 403
    # The agents' own endpoints are for this machine only, signed in or not.
    assert await status(path="/mcp") == 404
    # A request that came through Cloudflare is remote, whatever host it claims.
    for name in ("Cf-Connecting-Ip", "X-Forwarded-For", "Forwarded", "X-Real-IP"):
        assert (await client.get("/", headers={name: "1.2.3.4"})).status == 403


async def test_agent_endpoints_need_a_session_token(dashboard):
    message = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    for headers in ({}, {"Authorization": "Bearer nope"}, {"Authorization": "Bearer "}):
        assert (await dashboard.client.post("/mcp", json=message, headers=headers)).status == 401
        response = await dashboard.client.post("/internal/status", json={}, headers=headers)
        assert response.status == 401


async def test_terminal_replays_then_streams_without_repeating(dashboard):
    session = await dashboard.sessions.start(project=dashboard.shop, cli="claude")
    socket = await dashboard.client.ws_connect(f"/ws/terminal/{session.id}")
    seen, live = b"", False
    async with asyncio.timeout(5):
        while not (live and seen.count(b"ready")):
            message = await socket.receive()
            if isinstance(message.data, bytes):
                seen += message.data
            elif json.loads(message.data)["type"] == "live":
                live = True
    assert seen.count(b"ready") == 1
    await socket.send_json({"type": "resize", "rows": 33, "cols": 77})
    await socket.send_bytes(b"quit\r")
    async with asyncio.timeout(5):
        while session.running:
            await asyncio.sleep(0.02)
    await socket.close()


async def test_only_use_answers_a_question_and_only_use_takes_the_lead(dashboard):
    session = await dashboard.sessions.start(project=dashboard.shop, cli="codex")
    pressed, sizes = [], [(30, 90), (30, 90)]
    dashboard.sessions.key_pressed = pressed.append
    first, second = [await dashboard.client.ws_connect(f"/ws/terminal/{session.id}") for _ in "ab"]
    for socket, (rows, cols) in zip((first, second), sizes, strict=True):
        order = {"type": "resize", "rows": rows, "cols": cols, "claim": True}
        await socket.send_json(order)
        await asyncio.sleep(0.1)
    async with asyncio.timeout(3):  # told so, although the size is the same
        while "passed" not in str((await first.receive()).data):
            pass
    leader = dashboard.leaders[session.id]
    await first.send_bytes(b"\x1b[I")
    await first.send_bytes(b"\x1b[<35;4;4M")
    await first.send_json({"type": "roll", "data": "\x1b[<64;4;4M"})
    await asyncio.sleep(0.2)
    assert not pressed and dashboard.leaders[session.id] is leader
    await first.send_bytes(b"\x1b[<64;4;4M")
    await first.send_bytes(b"\x1b[A\x1b[5~\x1b[<0;4;4M")  # moving about is use, but no answer
    await asyncio.sleep(0.2)
    assert not pressed and dashboard.leaders[session.id] is not leader
    await first.send_bytes(b"y")
    await asyncio.sleep(0.2)
    assert pressed


async def test_new_projects_are_private_unless_asked_otherwise(dashboard, tmp_path, monkeypatch):
    tools = tmp_path / "bin"
    tools.mkdir()
    gh = tools / "gh"
    gh.write_text(f'#!/bin/sh\necho "$@" >> {tmp_path}/gh.log\n')
    gh.chmod(0o755)
    monkeypatch.setattr("countertop.clis.HOME", tmp_path / "nowhere")
    monkeypatch.setenv("PATH", f"{tools}:/usr/bin:/bin")
    post = dashboard.client.post
    for body in (
        {"name": "one"},
        {"name": "two", "private": None},
        {"name": "three", "private": False},
    ):
        response = await post("/api/projects", json=body | {"github": True})
        assert (await response.json())["warning"] == ""
    calls = (tmp_path / "gh.log").read_text().splitlines()
    assert ["--private" in line for line in calls] == [True, True, False]
    assert (dashboard.projects.root / "one/.git").is_dir()
    for name in ("../up", "one", "", "-x"):
        assert (await post("/api/projects", json={"name": name})).status == 400
    # The same for a folder that is there already, which gives the repository its name.
    root = dashboard.projects.root
    for name, status in (("my notes", 400), ("notes", 200)):
        (root / "one" / name).mkdir()
        shutil.rmtree(root / "one/.git", ignore_errors=True)
        body = {"parent": str(root / "one" / name), "github": True}
        assert (await post("/api/projects", json=body)).status == status
    last = (tmp_path / "gh.log").read_text().splitlines()[3:]
    assert last == [f"repo create notes --private --source={root}/one/notes"]
    # Without Git the project is there all the same, and the answer says what is missing.
    monkeypatch.setenv("PATH", str(tools))
    answer = await (await post("/api/projects", json={"name": "plain"})).json()
    assert "Git did not start in it" in answer["warning"] and (root / "plain").is_dir()


async def test_a_project_can_be_inside_another_folder(dashboard):
    async def listed():
        state = await (await dashboard.client.get("/api/state")).json()
        return {item["name"]: item for item in state["projects"]}

    async def make(**body):
        response = await dashboard.client.post("/api/projects", json=body)
        return response.status, await response.json()

    school = dashboard.projects.root / "school"
    (school / "notes").mkdir(parents=True)
    (school / "notes/plan.txt").write_text("mine")
    (school / "tool").mkdir()
    (school / "year-1/old/.git").mkdir(parents=True)
    assert not (await listed())["school"]["group"]
    sessions = dashboard.sessions
    inner = await sessions.start(project=str(school), cwd=str(school / "notes"), cli="codex")
    outer = await sessions.start(project=str(school), cli="codex")
    twin = await sessions.start(project=str(school), cwd=str(school / "tool"), cli="codex")

    # A folder that is there already gets Git. Every other one in there is listed with it.
    assert await make(parent=str(school / "notes")) == (
        200,
        {"path": str(school / "notes"), "warning": ""},
    )
    assert (school / "notes/.git/HEAD").exists()
    assert (school / "notes/plan.txt").read_text() == "mine"
    assert not (school / "tool/.git").exists()
    assert (await make(parent=str(school / "tool")))[0] == 400  # it is on the list already
    # A new one, also with a new folder in between.
    assert (await make(parent=str(school), name="year-1/essay"))[0] == 200
    assert (school / "year-1/essay/.git/HEAD").exists()

    now = await listed()
    names = ["Quick sessions", "school", "school/notes", "school/tool"]
    names += ["school/year-1", "school/year-1/essay", "school/year-1/old"]
    assert [*now] == [*names, "shop"]
    assert [name for name in now if now[name]["group"]] == ["school", "school/year-1"]
    parents = [now[name]["parent"] for name in names]
    assert parents == [None, None, *[str(school)] * 3, *[str(school / "year-1")] * 2]
    assert all(now[name]["memory"] for name in names[1:])
    # What was started in there earlier goes along, and nothing is lost from the list.
    assert (inner.project, outer.project) == (str(school / "notes"), str(school))
    assert twin.project == str(school / "tool")
    assert dashboard.store.get("session", twin.id)["project"] == twin.project
    assert (await make(parent=str(school)))[0] == 400  # it only holds projects now
    # The list is what is on disk, so nothing can be taken off it.
    for name in ("school/notes", "school", "shop"):
        body = {"path": str(dashboard.projects.root / name), "remove": True}
        assert (await dashboard.client.patch("/api/projects", json=body)).status == 400
    assert [*await listed()] == [*names, "shop"]


async def test_a_project_deep_inside_other_folders(dashboard):
    root = dashboard.projects.root
    (root / "a/b/c/.git").mkdir(parents=True)
    (root / "a/b/d").mkdir()
    # Folders are not searched to any depth, so this one has to be shown the way.
    assert [item["name"] for item in dashboard.projects.list()[1:]] == ["a", "shop"]
    await dashboard.projects.create("", False, parent=str(root / "a/b/c"))
    assert not (root / "a/b/c/.git/HEAD").exists()  # it had Git already, which is left alone
    found = {item["name"]: item["group"] for item in dashboard.projects.list()[1:]}
    assert found == {"a": True, "a/b": True, "a/b/c": False, "a/b/d": False, "shop": False}


async def test_folders_that_change_on_disk_are_followed(dashboard):
    root, sessions = dashboard.projects.root, dashboard.sessions
    (root / "school/tool/src").mkdir(parents=True)
    (root / "school/tool/.git").mkdir()  # by hand, as with everything else here

    async def look():
        dashboard.events_seen.clear()
        await sessions.scan()
        told = {"type": "refresh"} in dashboard.events_seen
        return told, [item["name"] for item in dashboard.projects.list()[1:]]

    names = ["school", "school/tool", "shop"]
    await look()
    assert await look() == (False, names)
    session = await sessions.start(project=str(root / "school/tool"), cli="codex")
    (root / "school/made elsewhere").mkdir()
    names.insert(1, "school/made elsewhere")
    assert await look() == (True, names) and await look() == (False, names)
    (root / "school/made elsewhere").rmdir()
    (root / "school/tool").rename(root / "tool")
    assert await look() == (True, ["school", "shop", "tool"])
    assert not dashboard.projects.get(str(root / "school"))["group"]  # there is nothing in it
    assert session.project == str(root / "school/tool")  # it can come back
    (root / "tool").rename(root / "school/tool")
    assert (await look())[1] == ["school", "school/tool", "shop"]
    # A link back to what is around it is not followed for ever.
    (root / "school/back").symlink_to(root / "school")
    assert await look() == (True, ["school", "school/back", "school/tool", "shop"])
    (root / "school/back").unlink()
    await look()
    # With Git of its own a folder is one project, whatever is in it. What runs in there stays
    # with a project that is on the list, or it could not be handed off.
    assert sessions.projects.get(session.project)
    (root / "school/.git").mkdir()
    assert await look() == (True, ["school", "shop"])
    assert session.project == str(root / "school")
    # Without it, and with another name, it is a group again.
    (root / "school/.git").rmdir()
    assert (await look())[1] == ["school", "school/tool", "shop"]
    assert session.project == str(root / "school/tool")
    (root / "school").rename(root / "university")
    assert (await look())[1] == ["shop", "university", "university/tool"]
    # Nothing is left behind by the last project in it, so its other folders are its own again.
    (root / "university/src").mkdir()
    assert (await look())[1] == ["shop", "university", "university/src", "university/tool"]
    (root / "university/tool/.git").rmdir()
    assert (await look())[1] == ["shop", "university"]


async def test_new_sessions_elsewhere_are_told_without_a_change_on_disk(dashboard):
    await dashboard.sessions.scan()
    dashboard.events_seen.clear()
    dashboard.sessions.clis["codex"].past = [
        Past("codex", "n1", dashboard.shop, "Elsewhere", time.time())
    ]
    await dashboard.sessions.scan()
    assert {"type": "refresh"} in dashboard.events_seen


async def test_a_folder_elsewhere_can_leave_the_list(dashboard, tmp_path):
    away = tmp_path / "away"
    away.mkdir()
    dashboard.projects.add(str(away))
    assert dashboard.projects.get(str(away))["parent"] is None
    body = {"path": str(away), "remove": True}
    assert (await dashboard.client.patch("/api/projects", json=body)).status == 200
    assert dashboard.projects.get(str(away)) is None and away.is_dir()


async def test_a_repository_that_holds_projects_stays_one(dashboard):
    shop = dashboard.projects.root / "shop"
    (shop / ".git").mkdir()
    (shop / "parts").mkdir()
    post = dashboard.client.post
    for body in ({"parent": str(shop / "parts")}, {"parent": str(shop), "name": "new"}):
        refused = await post("/api/projects", json=body | {"github": True})
        assert refused.status == 400 and "shop" in (await refused.json())["error"]
        assert not (shop / "new").exists()
        assert (await post("/api/projects", json=body)).status == 200
    assert not (shop / "parts/.git").exists() and not (shop / "new/.git").exists()
    found = {item["name"]: item for item in dashboard.projects.list()}
    assert not found["shop"]["group"] and found["shop/new"]["parent"] == str(shop)
    # Only what was chosen in there is listed, so that can also be taken back.
    (shop / "other").mkdir()
    session = await dashboard.sessions.start(project=str(shop / "new"), cli="codex")
    body = {"path": str(shop / "new"), "remove": True}
    assert (await dashboard.client.patch("/api/projects", json=body)).status == 200
    names = [item["name"] for item in dashboard.projects.list()]
    assert names == ["Quick sessions", "shop", "shop/parts"] and (shop / "new").is_dir()
    assert session.project == str(shop)


async def test_only_folders_among_the_projects_can_be_chosen(dashboard, tmp_path):
    root = dashboard.projects.root
    (tmp_path / "private/deep").mkdir(parents=True)
    (root / "school/.hidden").mkdir(parents=True)
    (root / "school/B").mkdir()
    (root / "school/a").mkdir()
    (root / "school/file").write_text("")
    (root / "school/away").symlink_to(tmp_path / "private")

    async def browse(path=""):
        response = await dashboard.client.get("/api/folders", params={"path": str(path)})
        return response.status, await response.json()

    status, top = await browse()
    assert status == 200 and top["path"] == str(root) and top["short"] == ""
    assert [(f["name"], f["project"]) for f in top["folders"]] == [("school", True), ("shop", True)]
    _, inside = await browse(root / "school")
    assert [folder["name"] for folder in inside["folders"]] == ["a", "B"]
    assert [place["path"] for place in inside["above"]] == [str(root), str(root / "school")]
    assert (inside["short"], inside["project"], inside["group"]) == ("school", True, False)
    assert (await browse(root / "school/a"))[1]["project"] is False
    for path in (
        tmp_path / "private",
        "/",
        root / "..",
        root / "school/away/deep",
        root / "school/.hidden",
        root / "school/file",
        root / "missing",
    ):
        assert (await browse(path))[0] == 400
        for name in ("", "new"):
            body = {"parent": str(path), "name": name}
            answer = await dashboard.client.post("/api/projects", json=body)
            assert answer.status == 400, (path, name)
    for name in ("a", "../up", "a/../../up", "a//b", "/tmp/x", "a/.git", "a/"):
        body = {"parent": str(root / "school"), "name": name}
        assert (await dashboard.client.post("/api/projects", json=body)).status == 400, name
    assert (await dashboard.client.post("/api/projects", json={})).status == 400
    assert not (tmp_path / "private/new").exists() and not (tmp_path / "private/deep/new").exists()
    assert len(dashboard.projects.list()) == 3


async def test_a_folder_that_cannot_be_read_hides_only_itself(dashboard, tmp_path):
    root, get = dashboard.projects.root, dashboard.client.get
    (root / "school/tool").mkdir(parents=True)
    (root / "loop").symlink_to(root / "loop")
    os.mkdir(os.fsencode(root / "school") + b"/caf\xe9")
    (root / "My\u00a0course \u2728").mkdir()  # unusual, but text
    await dashboard.projects.create("", False, parent=str(root / "school/tool"))
    outside = tmp_path / "away/work"
    outside.mkdir(parents=True)
    dashboard.projects.add(str(outside))
    folder = await (await get("/api/folders", params={"path": str(root / "school")})).json()
    assert [item["name"] for item in folder["folders"]] == ["tool"]  # no page could ask for caf\xe9
    names = ["Quick sessions", "My\u00a0course \u2728", "school", "school/tool", "shop", "work"]
    assert [item["name"] for item in dashboard.projects.list()] == names
    closed = [root / "school", outside.parent]
    try:
        for path in closed:
            path.chmod(0)
        state = await (await get("/api/state")).json()
        assert [item["name"] for item in state["projects"]] == [*names[:3], "shop"]
        for path in (root / "school", root / "school/tool", root / "loop", f"{root}/{'x' * 5000}"):
            assert (await get("/api/folders", params={"path": str(path)})).status == 400
            answer = await dashboard.client.post("/api/projects", json={"parent": str(path)})
            assert answer.status == 400
    finally:
        for path in closed:
            path.chmod(0o755)


async def test_sessions_from_other_terminals_are_listed_by_project(dashboard):
    cli = dashboard.sessions.clis["codex"]
    now = time.time()
    cli.past = [
        Past("codex", "n1", f"{dashboard.shop}/deep/er", "Old work", now),
        Past("codex", "n2", dashboard.shop, "Live work", now, pid=1, status="running"),
        Past("codex", "n3", "/somewhere/else", "Other", now),
    ]
    await dashboard.sessions.scan()
    state = await (await dashboard.client.get("/api/state")).json()
    assert {item["native_id"]: item["project"] for item in state["external"]} == {
        "n1": dashboard.shop,
        "n2": dashboard.shop,
    }
    response = await dashboard.client.post(
        "/api/sessions", json={"cli": "codex", "native_id": "n2"}
    )
    assert response.status == 400 and "still running" in (await response.json())["error"]


async def test_a_session_in_our_own_terminal_is_never_listed_twice(dashboard):
    """Whatever id was read for it, and also before there is one. The same for every CLI."""
    for key, cli in dashboard.sessions.clis.items():
        session = await dashboard.sessions.start(project=dashboard.shop, cli=key)
        pid = dashboard.sessions.pids[session.id]
        cli.past = [
            Past(
                key, "main", dashboard.shop, "The same one", time.time(), pid=pid, status="running"
            ),
            Past(key, "other", dashboard.shop, "Another", time.time(), pid=1, status="running"),
        ]
    await dashboard.sessions.scan()
    state = await (await dashboard.client.get("/api/state")).json()
    assert [item["native_id"] for item in state["external"]] == ["other"] * 3


async def test_sessions_in_the_projects_folder_itself_are_listed(dashboard):
    async def names():
        state = await (await dashboard.client.get("/api/state")).json()
        return [project["name"] for project in state["projects"]], state["external"]

    assert (await names())[0] == ["Quick sessions", "shop"]  # there before the first one
    root = str(dashboard.projects.root)
    cli = dashboard.sessions.clis["claude"]
    cli.past = [
        Past("claude", "n1", root, "At the top", time.time()),
        Past("claude", "n2", dashboard.shop, "In a project", time.time()),
    ]
    await dashboard.sessions.scan()
    listed, external = await names()
    assert listed == ["Quick sessions", "shop"]
    assert {item["native_id"]: item["project"] for item in external} == {
        "n1": root,
        "n2": dashboard.shop,
    }
    response = await dashboard.client.post(
        "/api/sessions", json={"cli": "claude", "native_id": "n1"}
    )
    assert response.status == 200
    assert dashboard.clis_spec("claude").memory_dir is None


async def test_an_untitled_session_takes_the_clis_title(dashboard):
    session = await dashboard.sessions.start(project=dashboard.shop, cli="codex")
    named = await dashboard.sessions.start(project=dashboard.shop, cli="codex", title="Mine")
    session.native_id, named.native_id = "n1", "n2"
    dashboard.sessions.clis["codex"].past = [
        Past("codex", key, dashboard.shop, "Fix the login", time.time()) for key in ("n1", "n2")
    ]
    await dashboard.sessions.scan()
    assert (session.title, named.title) == ("Fix the login", "Mine")


async def test_an_update_changes_the_address_of_every_file(dashboard, tmp_path, monkeypatch):
    folder = tmp_path / "web"
    shutil.copytree(server.WEB_DIR, folder)
    (tmp_path / "secret.js").write_text("not for the page")
    monkeypatch.setattr(server, "WEB_DIR", folder)
    get = dashboard.client.get

    async def addresses():
        page = await (await get("/")).text()
        return re.findall(r'(?:src|href)="(/static/[^"]+)"', page)

    before = await addresses()
    assert len(before) > 5 and await addresses() == before
    for address in before:
        assert (await get(address)).status == 200
    version = before[0].split("/")[2]
    outside = f"http://127.0.0.1:{dashboard.access.port}/static/{version}/%2e%2e/secret.js"
    assert (await get(f"/static/{version}/util.js")).status == 200
    # Sent exactly as written. The client would otherwise resolve the dots by itself.
    async with ClientSession() as plain, plain.get(URL(outside, encoded=True)) as answer:
        assert str(answer.url).endswith("%2e%2e/secret.js") and answer.status == 404
    # Only the module itself changed, which app.js imports from beside it.
    (folder / "util.js").write_text((folder / "util.js").read_text() + "\n")
    after = await addresses()
    assert not set(before) & set(after)
    scripts = "".join(path.read_text() for path in folder.glob("*.js"))
    assert "/static/" not in scripts


async def test_settings_are_checked(dashboard):
    put = dashboard.client.put
    for body in ({"handoff_percent": 99}, {"nope": 1}, {"handoff_prompt": "just stop"}):
        assert (await put("/api/settings", json=body)).status == 400
    saved = await (await put("/api/settings", json={"handoff_percent": 70})).json()
    assert saved["settings"]["handoff_percent"] == 70


def test_the_usual_projects_folder_is_the_one_around_the_program(tmp_path, monkeypatch):
    monkeypatch.setattr("countertop.config.Path.home", lambda: tmp_path / "home")
    program = tmp_path / "home/code/dashboard"
    program.mkdir(parents=True)
    (program / "pyproject.toml").touch()
    assert around(program) == tmp_path / "home/code"
    (tmp_path / "home/pyproject.toml").touch()
    at_home = tmp_path / "home/dashboard"
    at_home.mkdir()
    (at_home / "pyproject.toml").touch()
    fallback = tmp_path / "home/projects"
    assert around(at_home) == fallback  # or Downloads would be a project
    assert around(tmp_path / "site-packages") == fallback  # it was not cloned
    (tmp_path / "home/code/.git").mkdir()
    assert around(program) == fallback  # a repository is a project
    (tmp_path / "home/code/.git").rmdir()
    (tmp_path / "home/code").chmod(0o500)
    assert around(program) == fallback  # nothing can be made there
    (tmp_path / "home/code").chmod(0o700)
