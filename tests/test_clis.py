"""Launch settings and log reading, checked against records the real CLIs wrote."""

import asyncio
import json
import os
import sqlite3
import time
import tomllib
from pathlib import Path

import pytest

from countertop import clis, usage
from countertop.clis import Antigravity, Claude, Codex, Spec
from countertop.config import Store


def spec(tmp_path, **changes) -> Spec:
    base = {
        "cwd": "/work/shop",
        "model": "m",
        "effort": "high",
        "permission": "bypass",
        "native_id": "id-1",
        "resume": False,
        "prompt": "-do it",
        "url": "http://127.0.0.1:1",
        "token": "secret-token",
        "bundle": tmp_path / "bundle",
        "files": Path("/data/files"),
        "memory_dir": Path("/work/shop/.agent-memory/claude"),
    }
    return Spec(**base | changes)


@pytest.mark.parametrize("cli", [Claude(), Codex(), Antigravity()], ids=lambda c: c.id)
def test_the_token_is_never_on_the_command_line_or_readable_by_others(cli, tmp_path):
    argv, _ = cli.launch(spec(tmp_path))
    assert not any("secret-token" in item for item in argv)
    script = tmp_path / "bundle/status.sh"
    assert not script.exists() or "secret-token" not in script.read_text()
    for path in (tmp_path / "bundle").rglob("*"):
        assert path.stat().st_mode & 0o077 == 0, path


@pytest.mark.parametrize("cli", [Claude(), Codex(), Antigravity()], ids=lambda c: c.id)
def test_bypass_is_passed_only_when_chosen(cli, tmp_path):
    flags = {"--dangerously-skip-permissions", "--dangerously-bypass-approvals-and-sandbox"}
    for level in cli.permissions:
        argv, _ = cli.launch(spec(tmp_path, permission=level))
        assert bool(flags & set(argv)) == (level == "bypass")
        config = tmp_path / "bundle/agy-settings.json"
        trusted = "trust_level" in " ".join(argv)
        if cli.id == "agy":
            trusted = "/work/shop" in json.loads(config.read_text())["trustedWorkspaces"]
        assert trusted == (level == "bypass" and cli.id != "claude")


@pytest.mark.parametrize("cli", [Claude(), Codex(), Antigravity()], ids=lambda c: c.id)
def test_files_from_the_browser_can_be_read(cli, tmp_path):
    argv, _ = cli.launch(spec(tmp_path, permission="ask"))
    if cli.id == "claude":
        settings = json.loads(Path(argv[argv.index("--settings") + 1]).read_text())
        assert settings["permissions"] == {"allow": ["Read(//data/files/**)"]}
    # Codex asks about commands, not about folders, so it has no use for this.
    assert ("/data/files" in argv) == (cli.id == "agy")
    argv, _ = cli.launch(spec(tmp_path))  # with full bypass it needs no permission
    assert "/data/files" not in argv
    if cli.id == "claude":
        settings = json.loads(Path(argv[argv.index("--settings") + 1]).read_text())
        assert "permissions" not in settings
    if cli.id == "agy":  # the others read this from the MCP server
        told = next((tmp_path / "bundle").rglob("dashboard.md")).read_text()
        assert "`/data/files`" in told


def test_codex_gets_the_rules_behind_the_users_own(tmp_path, monkeypatch):
    def told():
        argv, _ = Codex().launch(spec(tmp_path))
        return next(tomllib.loads(i) for i in argv if i.startswith("developer_instructions="))

    monkeypatch.setattr(clis, "CODEX_DIR", tmp_path)
    alone = told()["developer_instructions"]
    assert "`/data/files`" in alone and "call_agent" in alone and "complete_handoff" in alone
    own = 'Say "hé 👋",\nalways.'
    config = f"developer_instructions = {json.dumps(own, ensure_ascii=False)}\n"
    (tmp_path / "config.toml").write_text(config)
    assert told()["developer_instructions"] == f"{own}\n\n{alone}"
    (tmp_path / "config.toml").write_text("not = = toml")
    assert told()["developer_instructions"] == alone


def test_claude_keeps_memory_in_the_project_and_never_compacts(tmp_path):
    argv, _ = Claude().launch(spec(tmp_path))
    settings = json.loads((tmp_path / "bundle/settings.json").read_text())
    assert settings["autoMemoryDirectory"] == "/work/shop/.agent-memory/claude"
    assert settings["autoCompactEnabled"] is False
    assert argv[-2:] == ["--", "-do it"]
    argv, _ = Claude().launch(spec(tmp_path, memory_dir=None, resume=True, prompt=None))
    assert "autoMemoryDirectory" not in (tmp_path / "bundle/settings.json").read_text()
    assert argv[argv.index("--resume") + 1] == "id-1"


def test_codex_gets_the_models_largest_window(tmp_path):
    codex = Codex()
    codex.windows = {"m": 872_000, "small": 272_000}
    assert "model_context_window=872000" in codex.launch(spec(tmp_path))[0]
    argv, env = codex.launch(spec(tmp_path, model="small", resume=True, prompt=None))
    assert "model_context_window=272000" in argv
    assert argv[1] == "resume" and argv[-2:] == ["--", "id-1"]
    assert env == {"COUNTERTOP_TOKEN": "secret-token"}


def test_antigravity_gets_the_model_and_the_effort_apart(tmp_path):
    def passed(model, effort):
        argv = Antigravity().launch(spec(tmp_path, model=model, effort=effort))[0]
        return [argv[argv.index(f) + 1] if f in argv else None for f in ("--model", "--effort")]

    assert passed("gemini-4-neon", "xhigh") == ["gemini-4-neon", "xhigh"]
    assert passed("gemini-4-neon", "") == ["gemini-4-neon", None]
    assert passed("", "high") == [None, "high"]
    assert passed("gemini-pro-orchestrator-neon", "") == ["gemini-pro-orchestrator-neon", None]


async def test_antigravitys_list_is_taken_apart(monkeypatch):
    lines = [
        "Fetching available models...",
        "gemini-4-neon-high\tGemini Neon (High)",
        "gemini-4-neon-xhigh\tGemini Neon (XHigh)",
        "gemini-4-neon-low\tGemini Neon (Low)",
        "gemini-pro-orchestrator-neon\tOrchestrator (Neon)",
        "gemini-pro-orchestrator\tOrchestrator (Carbon)",
        "claude-opus-5-5-medium\tClaude Opus 5.5 (Medium)",
        "some-model-max\tSome Model Max Edition",  # a name that only looks like it has a level
    ]

    async def output(*argv, **_):
        return "\n".join(lines)

    monkeypatch.setattr(clis, "output", output)
    assert [(m.id, m.name, m.efforts) for m in await Antigravity().models()] == [
        ("gemini-4-neon", "Gemini Neon", ["low", "high", "xhigh"]),
        ("gemini-pro-orchestrator-neon", "Orchestrator (Neon)", []),
        ("gemini-pro-orchestrator", "Orchestrator (Carbon)", []),
        ("claude-opus-5-5", "Claude Opus 5.5", ["medium"]),
        ("some-model-max", "Some Model Max Edition", []),
    ]


def test_every_session_is_told_not_to_end_all_the_others(tmp_path):
    """Claude Code reads it from the MCP server, Codex and Antigravity from what they start with."""
    words = "never by looking up its parent"
    for can_call in (True, False):
        assert words in clis.rules(can_call, tmp_path)
        codex, _ = Codex().launch(spec(tmp_path, can_call=can_call))
        assert any(words in item for item in codex)
        Antigravity().launch(spec(tmp_path, can_call=can_call))
        assert words in (tmp_path / "bundle/agy/.agents/rules/dashboard.md").read_text()


def test_a_called_antigravity_session_is_not_told_about_calls(tmp_path):
    rules = tmp_path / "bundle/agy/.agents/rules/dashboard.md"
    Antigravity().launch(spec(tmp_path))
    assert "call_agent" in rules.read_text()
    Antigravity().launch(spec(tmp_path, can_call=False))
    assert "call_agent" not in rules.read_text() and "complete_handoff" in rules.read_text()


def test_codex_log_gives_state_context_and_limits(tmp_path):
    codex, memo = Codex(), {"offset": 0, "status": "idle"}
    codex.windows = {"gpt-5.6-luna": 872_000}
    path = tmp_path / "rollout-2026-01-01T00-00-00-00000000-0000-7000-8000-00000000000a.jsonl"
    codex.open_logs = lambda pid: {path: ""}
    window = {"used_percent": 1.0, "window_minutes": 10080, "resets_at": 1799030948}
    usage_info = {"last_token_usage": {"total_tokens": 10852}, "model_context_window": 828400}
    lines = [
        {"type": "event_msg", "payload": {"type": "task_started"}},
        {"type": "turn_context", "payload": {"model": "gpt-5.6-luna", "effort": "low"}},
        {
            "type": "event_msg",
            "payload": {
                "type": "token_count",
                "info": usage_info,
                "rate_limits": {"primary": window, "secondary": None},
            },
        },
    ]
    path.write_text("".join(json.dumps(line) + "\n" for line in lines))
    reading = codex.poll(1, None, memo)
    assert reading.native_id == "00000000-0000-7000-8000-00000000000a"
    assert (reading.status, reading.model, reading.effort) == ("working", "gpt-5.6-luna", "low")
    assert (reading.context_tokens, reading.context_limit) == (10852, 872_000)
    assert reading.limits[0] | {"window": "Weekly", "used": 1.0} == reading.limits[0]
    done = {"type": "event_msg", "payload": {"type": "task_complete", "last_agent_message": "OK"}}
    with open(path, "a") as file:
        file.write(json.dumps(done)[:20])  # a line still being written
        file.flush()
        assert codex.poll(1, None, memo).status == "working"
        file.write(json.dumps(done)[20:] + "\n")
    reading = codex.poll(1, None, memo)
    assert (reading.status, reading.reply) == ("idle", "OK")
    with open(path, "a") as file:
        file.write(json.dumps({"type": "event_msg", "payload": {"type": "turn_aborted"}}) + "\n")
    assert codex.poll(1, None, memo).reply == ""


def test_a_codex_turn_cut_off_before_a_resume_is_not_running(tmp_path):
    codex = Codex()
    path = tmp_path / "rollout-2026-01-01T00-00-00-00000000-0000-7000-8000-00000000000a.jsonl"
    codex.open_logs = lambda pid: {path: ""}

    def begin(at):
        line = {"timestamp": at, "type": "event_msg", "payload": {"type": "task_started"}}
        with open(path, "a") as file:
            file.write(json.dumps(line) + "\n")

    memo = {"launched": clis.timestamp("2026-12-28T21:00:00Z")}
    begin("2026-12-28T20:00:00Z")
    assert codex.poll(1, None, memo).status == "idle"
    begin("2026-12-28T21:00:05Z")
    assert codex.poll(1, None, memo).status == "working"


def test_antigravity_status_line_uses_the_size_where_it_compacts():
    data = {
        "conversation_id": "c1",
        "agent_state": "working",
        "model": {"id": "gemini-4-hydrogen-low", "effort": "low"},
        "context_window": {
            "total_input_tokens": 17214,
            "context_window_size": 1048576,
            "used_percentage": 3.3621093749999997,
        },
        "quota": {"gemini-5h": {"remaining_fraction": 0.92, "reset_time": "2026-12-28T21:50:32Z"}},
    }
    reading = Antigravity().status_line(data)
    assert (reading.status, reading.context_limit) == ("working", 512_000)
    assert reading.limits[0]["window"] == "5-hour" and reading.limits[0]["used"] == 8.0
    assert (reading.model, reading.effort) == ("gemini-4-hydrogen", "low")
    plain = Antigravity().status_line(data | {"model": {"id": "gemini-pro-orchestrator-neon"}})
    assert (plain.model, plain.effort) == ("gemini-pro-orchestrator-neon", "")
    nothing = Antigravity().status_line(data | {"model": None})  # as it is while it starts
    assert (nothing.model, nothing.effort) == (None, None)
    assert Antigravity().status_line(data | {"agent_state": "tool_permission"}).status == "waiting"
    assert Antigravity().status_line({}).status is None


def test_claude_status_line_before_and_after_the_first_reply():
    empty = {"session_id": "s", "context_window": {"current_usage": None}}
    assert Claude().status_line(empty).context_tokens is None
    current = {"input_tokens": 2, "output_tokens": 4, "cache_read_input_tokens": 19136}
    data = {
        "context_window": {"current_usage": current, "context_window_size": 1_000_000},
        "rate_limits": {"five_hour": {"used_percentage": 14, "resets_at": 1798500000}},
    }
    reading = Claude().status_line(data)
    assert (reading.context_tokens, reading.context_limit) == (19138, 1_000_000)
    assert [item["window"] for item in reading.limits] == ["5-hour"]


def test_claude_history_skips_scripted_runs(tmp_path, monkeypatch):
    monkeypatch.setattr(clis, "CLAUDE_DIR", tmp_path)
    folder = tmp_path / "projects/-work"
    folder.mkdir(parents=True)

    def write(name, entry, *extra):
        user = {
            "type": "user",
            "cwd": "/work",
            "entrypoint": entry,
            "message": {"content": "Fix it"},
        }
        lines = [user, *extra]
        (folder / f"{name}.jsonl").write_text("".join(json.dumps(i) + "\n" for i in lines))

    write("a", "cli", {"type": "ai-title", "aiTitle": "Fix the build"})
    write("b", "sdk-cli")
    write("c", "cli")
    (tmp_path / "sessions").mkdir()
    live = {"pid": os.getpid(), "sessionId": "c", "kind": "interactive"}
    (tmp_path / "sessions/1.json").write_text(json.dumps(live))
    found = {item.native_id: item for item in Claude().history()}
    assert {k: (v.title, v.status) for k, v in found.items()} == {
        "a": ("Fix the build", "ended"),
        "c": ("Fix it", "running"),
    }


def test_claude_is_followed_into_its_background_session(tmp_path, monkeypatch):
    monkeypatch.setattr(clis, "CLAUDE_DIR", tmp_path)
    folder = tmp_path / "projects/-work"
    folder.mkdir(parents=True)
    (tmp_path / "sessions").mkdir()

    def write(name, *extra):
        first = {"type": "user", "cwd": "/work", "message": {"content": "Fix it"}}
        reply = {"type": "text", "text": f"said in {name}"}
        answer = {"type": "assistant", "uuid": name, "message": {"content": [reply]}}
        lines = [first, answer, *extra]
        (folder / f"{name}.jsonl").write_text("".join(json.dumps(i) + "\n" for i in lines))

    def note(name, **state):
        (tmp_path / f"sessions/{name}.json").write_text(json.dumps({"pid": os.getpid()} | state))

    claude, memo = Claude(), {}
    write("first")
    note("7", kind="interactive", sessionId="first", status="idle")
    assert claude.poll(7, "first", memo).reply == "said in first"
    # The left arrow key on an empty prompt moves the conversation to the background.
    write("first", {"type": "continued-in", "continuedInSessionId": "second"})
    note("7", kind="interactive", sessionId="first", status="idle", parkedJobId="job")
    note("8", kind="bg", sessionId="second", status="busy", jobId="job")
    reading = claude.poll(7, "first", memo)  # nothing was said there yet, so it has no file
    assert (reading.native_id, reading.status) == ("first", "working")
    assert claude.background_job(None, "first") and claude.continues_in("first") is None
    write("second")
    note("9", kind="bg", sessionId="third", status="idle", jobId="other", spare=True)
    reading = claude.poll(7, "first", memo)
    assert (reading.native_id, reading.status) == ("second", "working")
    assert reading.reply == "said in second"
    for known in (("job", None), (None, "first"), (None, "second")):
        assert claude.background_job(*known)["jobId"] == "job"
    assert claude.background_job(None, "else") is claude.background_job(None, None) is None
    assert claude.continues_in("first") == "second" and claude.continues_in("second") is None
    assert (reading.job, claude.poll(7, "second", memo).job) == ("job", "job")
    assert [(past.native_id, past.status) for past in claude.history()] == [("second", "running")]
    note("8", kind="bg", sessionId="second", status="shell", jobId="job")  # a command still runs
    reading = claude.poll(7, "second", memo)
    assert (reading.status, reading.command) == ("idle", True)
    # The terminal shows the list of agents. Whatever is typed there would start another one.
    note("8", kind="bg", sessionId="second", status="idle", jobId="job", unwatched=True)
    assert claude.poll(7, "second", memo).status == "waiting"
    (tmp_path / "sessions/8.json").unlink()
    assert claude.poll(7, "second", memo).native_id == "second"
    # Incomplete notes of other sessions are no reason to stop reading.
    (tmp_path / "sessions/5.json").write_text('{"kind": "bg", "jobId": "half"}')
    before = claude.history()
    note("8", kind="bg", sessionId="second", status="idle", jobId="job")
    assert [past.status for past in claude.history()] == ["running"]
    assert [past.status for past in before] == ["ended"]  # what was found earlier stays as it was
    # Both files are one conversation, so they are deleted together.
    assert claude.remove_files("second")
    assert claude.history() == []


def test_codex_subagents_are_not_taken_for_the_conversation(tmp_path, monkeypatch):
    def log(name, turn, **about):
        lines = [
            {"type": "session_meta", "payload": {"id": name} | about},
            {"type": "event_msg", "payload": {"type": "task_started"}},
        ]
        if turn:
            done = {"type": "task_complete", "last_agent_message": turn, "turn_id": turn}
            lines.append({"type": "event_msg", "payload": done})
        path = tmp_path / f"rollout-2026-01-01T00-00-04-{name}.jsonl"
        path.write_text("".join(json.dumps(line) + "\n" for line in lines))
        return path

    main, helper = (f"00000000-0000-7000-8000-00000000000{n}" for n in "12")
    paths = [log(main, ""), log(helper, "only a part", parent_thread_id=main)]
    os.utime(paths[0], (1, 1))  # the helper wrote last
    unfinished = tmp_path / "rollout-2026-01-01T00-00-05-new.jsonl"
    unfinished.write_text('{"type": "session_meta"')
    gone = tmp_path / "rollout-2026-01-01T00-00-06-gone.jsonl"
    monkeypatch.setattr(clis, "open_files", lambda pid: map(str, [gone, *paths, unfinished]))
    codex, memo = Codex(), {}
    reading = codex.poll(os.getpid(), None, memo)
    assert (reading.native_id, reading.status, reading.reply) == (main, "working", None)
    # A /new inside Codex opens a conversation that has no parent.
    paths.append(log("00000000-0000-7000-8000-000000000003", "hello"))
    memo["ticks"] = 4
    assert codex.poll(os.getpid(), main, memo).reply == "hello"


def test_codex_tells_how_many_subagents_still_work(tmp_path, monkeypatch):
    main, one, two, other = (f"00000000-0000-7000-8000-00000000000{n}" for n in "1234")

    def log(name, *events, **about):
        path = tmp_path / f"rollout-2026-01-01T00-00-04-{name}.jsonl"
        lines = [{"type": "session_meta", "payload": {"id": name} | about}]
        lines += [
            {"type": "event_msg", "timestamp": at, "payload": {"type": e}} for at, e in events
        ]
        path.write_text("".join(json.dumps(line) + "\n" for line in lines))
        return path

    early, late = "2026-12-28T18:00:00Z", "2026-12-28T18:20:00Z"
    paths = [
        log(main, (late, "task_started")),
        log(one, (late, "task_started"), session_id=main, parent_thread_id=main),
        # One that a subagent started belongs to the same conversation.
        log(two, (late, "task_started"), session_id=main, parent_thread_id=one),
        log(other, (late, "task_started"), session_id="another", parent_thread_id="another"),
    ]
    monkeypatch.setattr(clis, "open_files", lambda pid: map(str, paths))
    codex, memo = Codex(), {"launched": clis.timestamp("2026-12-28T18:10:00Z")}

    def add(path, event, at=late):
        with open(path, "a") as file:
            item = {"type": "event_msg", "timestamp": at, "payload": {"type": event}}
            file.write(json.dumps(item) + "\n")

    assert codex.poll(os.getpid(), None, memo).subagents == 2
    add(paths[1], "task_complete")
    assert codex.poll(os.getpid(), main, memo).subagents == 1
    add(paths[2], "turn_aborted")
    assert codex.poll(os.getpid(), main, memo).subagents == 0
    add(paths[1], "task_started")  # it got another task
    assert codex.poll(os.getpid(), main, memo).subagents == 1
    add(paths[1], "task_started", early)  # cut off when an earlier Codex ended
    assert codex.poll(os.getpid(), main, memo).subagents == 0


async def test_when_a_process_was_launched():
    process = await asyncio.create_subprocess_exec("sleep", "5")
    assert time.time() - 4 < clis.launched(process.pid) <= time.time()
    process.kill()
    await process.wait()
    assert clis.launched(process.pid) == 0


def test_claude_tells_how_many_subagents_still_work(tmp_path, monkeypatch):
    monkeypatch.setattr(clis, "CLAUDE_DIR", tmp_path)
    (tmp_path / "projects/-work").mkdir(parents=True)
    (tmp_path / "sessions").mkdir()
    path = tmp_path / "projects/-work/first.jsonl"
    launched = clis.timestamp("2026-12-28T18:10:00Z") * 1000
    note = {"sessionId": "first", "status": "busy", "startedAt": launched}
    (tmp_path / "sessions/7.json").write_text(json.dumps(note))
    claude, memo = Claude(), {}

    def add(at="2026-12-28T18:20:00Z", **item):
        with open(path, "a") as file:
            file.write(json.dumps({"timestamp": at} | item) + "\n")

    def starts(key, **more):
        add(type="user", toolUseResult={"status": "async_launched"} | {key: more.pop("id")}, **more)

    def tells(helper, *lines, operation="enqueue"):
        text = "\n".join(["<task-notification>", f"<task-id>{helper}</task-id>", *lines])
        add(type="queue-operation", operation=operation, content=text)

    def ends(helper, status):
        tells(helper, f"<status>{status}</status>")
        add(type="queue-operation", operation="dequeue")

    def running():
        return claude.poll(7, "first", memo).subagents

    starts("agentId", id="lost", at="2026-12-28T18:00:00Z")  # with an earlier process
    assert running() == 0
    starts("agentId", id="a1")
    starts("agentId", id="a2")
    starts("taskId", id="w3")  # a workflow
    assert running() == 3
    ends("b7", "completed")  # a command in the background
    ends("a1", "completed")
    assert running() == 2
    ends("a2", "killed")
    ends("w3", "failed")
    assert running() == 0
    add(type="user", toolUseResult={"success": True, "resumedAgentId": "a1"})
    assert running() == 1
    # The earlier notice is noted once more when it is read, after the subagent was sent on.
    tells("a1", "<status>completed</status>", operation="remove")
    assert running() == 1
    # It has a command of its own in the background, and comes back when that ends.
    later = '<summary>Agent "x" is waiting on its own background work</summary>'
    tells("a1", "<status>completed</status>", later)
    assert running() == 1
    add(type="user", toolUseResult={"message": "Successfully stopped task: a1", "task_id": "a1"})
    assert running() == 0  # no notice tells of that
    tells("a1", '<summary>Agent "x" was resumed by the user</summary>')
    assert running() == 1
    # What a subagent reports can be about anything.
    tells("a1", "<status>completed</status>", f"<result>It said: {later}</result>")
    assert running() == 0
    add(type="user", toolUseResult={"success": True, "resumedAgentId": "a1"})
    assert running() == 1
    with open(path, "a") as file:  # a line that is still being written, or is broken
        file.write('{"x": "<task-notification>"\n{"toolUseResult": {"status": "async_launched", ')
    assert running() == 1
    with open(path, "a") as file:
        file.write('"agentId": "a4"}, "timestamp": "2026-12-28T18:20:00Z"}\n')
    assert running() == 2
    note["sessionId"] = "second"  # a new conversation in the same terminal
    (tmp_path / "sessions/7.json").write_text(json.dumps(note))
    (tmp_path / "projects/-work/second.jsonl").write_text("{}\n")
    assert running() == 0


def test_antigravity_tells_how_many_subagents_still_work():
    states = ["running", "completed", "waiting", "killed"]
    data = {"agent_state": "idle", "subagents": [{"status": state} for state in states]}
    assert Antigravity().status_line(data).subagents == 2
    assert Antigravity().status_line(data | {"subagents": None}).subagents == 0


def test_antigravity_gets_a_message_during_its_turn(tmp_path, monkeypatch):
    monkeypatch.setattr(clis, "AGY_DIR", tmp_path)
    assert Antigravity().send_now == b"\x1bm"  # the opposite of the setting, which is to wait
    (tmp_path / "settings.json").write_text('{"queuedMessages": "send-immediately"}')
    assert Antigravity().send_now == b"\r"


def test_antigravity_history_skips_subagents(tmp_path, monkeypatch):
    monkeypatch.setattr(clis, "AGY_DIR", tmp_path)
    db = sqlite3.connect(tmp_path / "conversation_summaries.db")
    db.execute(
        "create table conversation_summaries (conversation_id, title, preview,"
        " last_modified_time, workspace_uris, parent_conversation_id)"
    )
    when = "2026-12-28 20:29:41.028591309+00:00"
    uris = '["file:///work/my%20shop", "file:///bundle"]'
    for key, parent in (("one", ""), ("two", "one")):
        row = (key, "", "Hello there", when, uris, parent)
        db.execute("insert into conversation_summaries values (?,?,?,?,?,?)", row)
    db.commit()
    (past,) = Antigravity().history()
    assert (past.native_id, past.cwd, past.title) == ("one", "/work/my shop", "Hello there")
    assert past.updated == pytest.approx(1798489781.03, abs=1)


def test_limits_stay_within_0_and_100_percent(tmp_path):
    report = usage.Usage(Store(tmp_path / "test.db"))
    report.record("agy", [{"window": "Weekly", "used": -1.0}, {"window": "5-hour", "used": 104}])
    assert [item["used"] for item in report.limits["agy"]["limits"]] == [0, 100]


def test_claude_tokens_are_counted_once_per_reply(tmp_path):
    path = tmp_path / "s.jsonl"
    reply = {
        "timestamp": "2026-12-28T20:30:27.461Z",
        "message": {"id": "msg_1", "usage": {"input_tokens": 2, "cache_read_input_tokens": 10}},
    }
    other = reply | {"message": reply["message"] | {"id": "msg_2"}}
    path.write_text("".join(json.dumps(item) + "\n" for item in (reply, reply, other)))
    assert sum(usage.claude_days(path).values()) == 24


def test_antigravity_is_pointed_at_a_sign_in_made_over_ssh(tmp_path, monkeypatch):
    monkeypatch.setattr(clis, "AGY_DIR", tmp_path)
    assert Antigravity().launch(spec(tmp_path))[1] == {}
    (tmp_path / "antigravity-oauth-token-unified").touch()
    assert "SSH_CONNECTION" in Antigravity().launch(spec(tmp_path))[1]
    assert "SSH_CONNECTION" in clis.tool_environment("agy")
    assert "SSH_CONNECTION" not in clis.tool_environment("codex") or "SSH_CONNECTION" in os.environ


async def test_deleting_takes_only_the_note_of_that_background_session(tmp_path, monkeypatch):
    monkeypatch.setattr(clis, "CLAUDE_DIR", tmp_path)
    called = []

    async def output(*argv, **_):
        called.append(argv)

    monkeypatch.setattr(clis, "output", output)
    for job, session in (("aaaa", "one"), ("bbbb", "two")):
        (tmp_path / "jobs" / job).mkdir(parents=True)
        note = {"sessionId": session, "detail": "about session one"}
        (tmp_path / "jobs" / job / "state.json").write_text(json.dumps(note))
    assert await Claude().delete("one")
    assert called == [("claude", "rm", "aaaa")]


def test_antigravitys_long_answers_are_read_whole(tmp_path, monkeypatch):
    monkeypatch.setattr(clis, "AGY_DIR", tmp_path)
    agy, memo = Antigravity(), {}
    for key, text in (("one", "a" * 9000), ("two", "b" * 9000)):
        logs = tmp_path / "brain" / key / ".system_generated/logs"
        logs.mkdir(parents=True)
        for name, content in (("transcript", "cut"), ("transcript_full", text)):
            item = {"type": "PLANNER_RESPONSE", "content": content, "step_index": 1}
            (logs / f"{name}.jsonl").write_text(json.dumps(item) + "\n")
        assert agy.poll(1, key, memo).reply == text  # equally long, and still not the last one
