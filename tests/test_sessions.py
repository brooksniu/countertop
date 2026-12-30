import asyncio
import json
import os
import signal
import time

import pytest

from countertop import sessions as sessions_module
from countertop.clis import Past, Reading, process_tree, started
from countertop.sessions import SessionError

BACKGROUND = {"jobId": "job", "sessionId": "later", "pid": None}


async def until(check, seconds=8):
    async with asyncio.timeout(seconds):
        while not check():
            await asyncio.sleep(0.02)


async def begin(board, cli="claude", prompt="hello", **more):
    session = await board.sessions.start(project=board.shop, cli=cli, prompt=prompt, **more)
    await until(lambda: session.status == "idle" and (session.reply or not prompt))
    return session


async def tool(board, session, name, **arguments):
    """Call a dashboard tool the way an agent does."""
    message = {"jsonrpc": "2.0", "id": 1, "method": "tools/call"}
    message["params"] = {"name": name, "arguments": arguments}
    headers = {"Authorization": f"Bearer {session.token}"}
    response = await board.client.post("/mcp", json=message, headers=headers)
    assert response.status == 200
    text = await response.text()
    line = next(line for line in text.splitlines() if line.startswith("data: "))
    result = json.loads(line[6:])["result"]
    body = result["content"][0]["text"]
    return (body if result["isError"] or body[0] not in "[{" else json.loads(body)), result[
        "isError"
    ]


async def test_a_session_runs_and_answers(dashboard):
    session = await begin(dashboard)
    assert session.reply == "echo: hello"
    assert session.permission == "bypass"
    assert dashboard.clis_spec("claude").memory_dir.name == "claude"


async def test_a_session_survives_a_web_server_restart(dashboard):
    session = await begin(dashboard)
    dashboard.sessions.pids.clear()
    dashboard.sessions.memos.clear()
    await dashboard.sessions.reconcile()
    assert session.running and session.id in dashboard.sessions.pids


async def test_stopping_also_stops_what_the_cli_moved_to_the_background(dashboard):
    cli, stopped = dashboard.sessions.clis["claude"], []

    async def stop_job(job):
        await asyncio.sleep(0.2)
        stopped.append(job)

    cli.background_job = lambda job, native_id: None if stopped else BACKGROUND
    cli.continues_in = lambda native_id: None
    cli.stop_job = stop_job
    session = await begin(dashboard)
    await dashboard.sessions.stop_and_wait(session)
    assert stopped == ["job"] and not session.running

    async def refuse(job):
        raise RuntimeError("still running")

    cli.background_job = lambda job, native_id: BACKGROUND
    cli.stop_job = refuse  # the terminal is gone by now, and the job is still found
    with pytest.raises(SessionError, match="background session did not stop"):
        await dashboard.sessions.delete(session.id)
    assert session.id in dashboard.sessions.items and not cli.deleted
    assert "still runs it in the background" in session.notice and session.job == "job"
    # Archived after a handoff only once it is really over.
    session.handoff = "done"
    dashboard.sessions.look_behind(session)
    await asyncio.sleep(0.05)
    assert not session.archived
    cli.background_job = lambda job, native_id: None
    await dashboard.sessions.scan()
    await until(lambda: session.archived)
    assert session.notice == "" and session.job is None


async def test_stopping_ends_what_a_cli_left_behind_but_not_what_was_detached(dashboard):
    session = await begin(dashboard)
    pid = dashboard.sessions.pids[session.id]
    # In a session of its own, as CLIs start their commands, but still a child of the CLI.
    for name in ("left", "detached"):
        dashboard.sessions.terminal_input(session.id, f"run {name}\r".encode())
        await until(lambda name=name: session.reply == f"started {name}")
    left, detached = (int((dashboard.tmp / name).read_text()) for name in ("left", "detached"))
    try:
        assert left in process_tree(pid) and detached not in process_tree(pid)
        await dashboard.sessions.stop_and_wait(session)
        assert started(left) is None and started(detached)
    finally:
        os.kill(detached, signal.SIGKILL)


async def test_nothing_is_typed_while_the_terminal_shows_something_else(dashboard):
    caller = await begin(dashboard)
    call = await dashboard.sessions.call(caller, "codex", "do it")
    called = dashboard.sessions.get(call.session)
    await until(lambda: call.answer)
    dashboard.sessions.memos[called.id]["away"] = True
    dashboard.sessions.clis["codex"].poll = lambda *_: Reading(status="working", away=True)
    with pytest.raises(SessionError, match="list of agents"):
        await dashboard.sessions.send_to_call(caller, call.id, "and then?")
    assert call.answer


async def test_a_report_from_another_conversation_only_counts_for_the_limits(dashboard):
    session = await begin(dashboard)
    cli = dashboard.sessions.clis["claude"]
    limits = [{"group": "Claude", "window": "Weekly", "used": 7, "resets_at": None}]
    cli.status_line = lambda data: Reading(native_id=data["id"], model=data["model"], limits=limits)
    dashboard.sessions.status_line(session, {"id": "another", "model": "wrong"})
    assert session.model != "wrong" and session.native_id != "another"
    assert dashboard.usage.limits["claude"]["limits"] == limits
    dashboard.sessions.status_line(session, {"id": session.native_id, "model": "right"})
    assert session.model == "right"


async def test_a_quick_session_is_handed_off_without_docs(dashboard):
    root = str(dashboard.projects.root)
    for project, plain in ((dashboard.shop, True), (root, False)):
        session = await dashboard.sessions.start(project=project, cli="codex", prompt="hi there")
        await until(lambda s=session: s.reply and s.status == "idle")
        await dashboard.sessions.ask_for_handoff(session)
        await until(lambda s=session: "complete_handoff" in s.reply)
        assert ("Do not update or create any files" not in session.reply) == plain


async def test_a_background_session_can_outlive_its_terminal(dashboard):
    cli, jobs = dashboard.sessions.clis["claude"], [BACKGROUND]

    async def stop_job(job):
        jobs.clear()

    session = await begin(dashboard)
    dashboard.sessions.terminal_input(session.id, b"run left\r")  # a command it started
    await until(lambda: session.reply == "started left")
    left = int((dashboard.tmp / "left").read_text())
    await until(lambda: left in dashboard.sessions.memos[session.id].get("members", {}))
    cli.past = [Past("claude", session.native_id, dashboard.shop, "The older half", time.time())]
    await dashboard.sessions.scan()
    cli.background_job = lambda job, native_id: next(iter(jobs), None)
    cli.continues_in = lambda native_id: "later"
    cli.stop_job = stop_job
    dashboard.sessions.terminal_input(session.id, b"quit\r")  # leaves it by itself
    await until(lambda: session.status == "ended")
    assert "still runs it in the background" in session.notice
    assert session.native_id == "later"  # where the conversation went on
    assert dashboard.sessions.listing()["external"] == []
    assert started(left)
    await dashboard.sessions.resume(session.id)
    await until(lambda: session.status == "idle")
    assert not jobs and session.notice == ""
    assert started(left) is None  # stopped with the session it belongs to


async def test_a_new_conversation_does_not_inherit_the_context_of_the_last(dashboard):
    session = await begin(dashboard)
    session.context_tokens, session.context_limit = 850, 1000
    session.status = "waiting"  # so it cannot be asked yet
    dashboard.sessions.check_handoffs()
    assert session.handoff == "due"
    dashboard.sessions.apply(session, Reading(native_id="another", status="idle"))
    session.status_since -= 60
    dashboard.sessions.check_handoffs()
    await asyncio.sleep(0.05)
    assert session.context_percent is None and session.handoff == ""


async def test_a_conversation_that_moved_to_the_background_is_still_the_same_one(dashboard):
    session = await begin(dashboard)
    dashboard.sessions.clis["claude"].continues_in = lambda native_id: "another"
    session.context_tokens, session.context_limit, session.handoff = 850, 1000, "asked"
    dashboard.sessions.apply(session, Reading(native_id="another", status="idle", job="job"))
    assert (session.context_percent, session.handoff, session.job) == (85.0, "asked", "job")


async def test_a_handoff_that_could_not_be_asked_for_is_not_pending(dashboard):
    session = await begin(dashboard)
    dashboard.sessions.memos[session.id]["away"] = True
    with pytest.raises(SessionError, match="list of agents"):
        await dashboard.sessions.ask_for_handoff(session)
    assert session.handoff == ""
    with pytest.raises(SessionError, match="list of agents"):
        await dashboard.talk(session.id, True)


async def test_a_session_that_vanished_is_shown_as_ended_and_can_be_resumed(dashboard):
    session = await begin(dashboard)
    dashboard.sessions.stop(session.id)
    await until(lambda: session.status == "ended")
    await dashboard.sessions.resume(session.id)
    await until(lambda: session.status == "idle")
    assert dashboard.clis_spec("claude").resume


async def test_calling_another_cli_by_spoken_model_name(dashboard):
    caller = await begin(dashboard)
    started, failed = await tool(
        dashboard, caller, "call_agent", cli="codex", prompt="write it", model="Astra 6.3"
    )
    assert not failed and started["model"] == "gpt-6.3-astra"
    done, _ = await tool(dashboard, caller, "wait_for_call", call_id=started["call_id"])
    assert (done["state"], done["reply"]) == ("finished", "echo: write it")
    called = dashboard.sessions.get(dashboard.sessions.calls[started["call_id"]].session)
    assert called.permission == "bypass" and called.cwd == caller.cwd
    assert dashboard.sessions.view(called)["caller"] == caller.id

    await tool(dashboard, caller, "send_to_call", call_id=started["call_id"], prompt="again")
    done, _ = await tool(dashboard, caller, "wait_for_call", call_id=started["call_id"])
    assert done["reply"] == "echo: again"


async def test_a_model_is_found_by_what_a_person_would_say(dashboard):
    pick = dashboard.sessions.pick_model
    assert pick("agy", "Neon", "low") == ("gemini-4-neon", "low")
    # With the effort in the name, as Antigravity lists its models, and as people say it.
    for said in ("gemini-4-neon-high", "Gemini Neon (High)", "neon high"):
        assert pick("agy", said, "") == pick("agy", said, "low") == ("gemini-4-neon", "high")
    assert pick("agy", "Orchestrator", "high") == ("gemini-pro-orchestrator", "")  # it has none
    assert pick("codex", "astra 6.3", "high") == ("gpt-6.3-astra", "high")
    with pytest.raises(SessionError, match="no model matching"):
        pick("codex", "Nova", "")
    with pytest.raises(SessionError, match="effort levels"):
        pick("codex", "GPT-6.1 Astra", "high")


async def test_who_may_call(dashboard):
    caller = await begin(dashboard)
    message, failed = await tool(dashboard, caller, "call_agent", cli="claude", prompt="x")
    assert failed and "own subagents" in message
    started, _ = await tool(dashboard, caller, "call_agent", cli="codex", prompt="x")
    called = dashboard.sessions.get(dashboard.sessions.calls[started["call_id"]].session)
    message, failed = await tool(dashboard, called, "call_agent", cli="agy", prompt="x")
    assert failed and "cannot call" in message
    other = await begin(dashboard, cli="agy")
    message, failed = await tool(dashboard, other, "check_call", call_id=started["call_id"])
    assert failed and "no call" in message


async def test_only_so_many_calls_at_once(dashboard):
    dashboard.store.put("settings", "global", {"max_called_sessions": 2})
    caller = await begin(dashboard)
    calls = [
        (await tool(dashboard, caller, "call_agent", cli=cli, prompt="x"))[0]
        for cli in ("codex", "agy")
    ]
    message, failed = await tool(dashboard, caller, "call_agent", cli="codex", prompt="x")
    assert failed and "limit" in message
    await tool(dashboard, caller, "stop_call", call_id=calls[0]["call_id"])
    called = dashboard.sessions.get(dashboard.sessions.calls[calls[0]["call_id"]].session)
    await until(lambda: not called.running)
    _, failed = await tool(dashboard, caller, "call_agent", cli="codex", prompt="x")
    assert not failed


async def test_an_idle_caller_is_told_when_a_call_finishes(dashboard):
    caller = await begin(dashboard)
    await tool(dashboard, caller, "call_agent", cli="codex", prompt="x", title="job")
    await until(lambda: "[Countertop]" in caller.reply)
    assert '"job"' in caller.reply


async def test_an_answer_that_comes_late_is_not_a_second_turn(dashboard):
    """Antigravity is ready before its last answer is in its log."""
    sessions, caller = dashboard.sessions, await begin(dashboard)
    started, _ = await tool(dashboard, caller, "call_agent", cli="agy", prompt="x")
    call = sessions.calls[started["call_id"]]
    session = sessions.get(call.session)
    await until(lambda: call.answer == "echo: x")
    sessions.pids.clear()  # what follows is not read from it, but said here

    def finished():
        alerts = [e for e in dashboard.events_seen if e["type"] == "alert"]
        return sum(e["session"] == session.id and e["kind"] == "finished" for e in alerts)

    before = finished()
    for turn in ("one", "two"):
        sessions.apply(session, Reading(status="working"))
        sessions.apply(session, Reading(status="idle", turn=f"{turn}-a", reply="I will look"))
        await asyncio.sleep(0.5)
        sessions.apply(session, Reading(status="idle", turn=f"{turn}-b", reply=f"{turn} done"))
        await asyncio.sleep(0.9)
        assert finished() == before  # the last answer came less than 1.2 seconds ago
        await until(lambda count=before: finished() > count)
        assert call.answer == f"{turn} done"
        await asyncio.sleep(1.4)
        before += 1
        assert finished() == before
    # One that goes on working meanwhile has not finished yet.
    sessions.apply(session, Reading(status="idle", turn="three"))
    sessions.apply(session, Reading(status="working"))
    await asyncio.sleep(1.4)
    assert finished() == before
    sessions.apply(session, Reading(status="idle", turn="three"))
    await until(lambda: finished() == before + 1)


async def test_nothing_is_typed_over_an_unsent_message(dashboard):
    caller = await begin(dashboard)
    dashboard.sessions.terminal_input(caller.id, b"half a thou")
    await tool(dashboard, caller, "call_agent", cli="codex", prompt="x")
    await asyncio.sleep(5.5)
    assert caller.reply == "echo: hello"
    with pytest.raises(SessionError, match="unsent"):
        await dashboard.sessions.ask_for_handoff(caller)


async def test_typed_text_is_counted_until_it_is_sent(dashboard):
    session = await begin(dashboard)
    count = lambda: dashboard.sessions.typed[session.id]  # noqa: E731
    dashboard.sessions.terminal_input(session.id, b"\x1b[I\x1b[<0;3;4M\x1b[A")
    assert count() == 0
    dashboard.sessions.terminal_input(session.id, b"\x1b[200~ab\x1b[201~")
    assert count() == 2
    dashboard.sessions.terminal_input(session.id, b"\x7f\x7f\x7f")
    assert count() == 0
    dashboard.sessions.terminal_input(session.id, b"hey\r")
    assert count() == 0


async def test_automatic_handoff_moves_the_work_and_its_calls(dashboard):
    old = await begin(dashboard, model="big", effort="high", permission="ask")
    started, _ = await tool(dashboard, old, "call_agent", cli="codex", prompt="x")
    await tool(dashboard, old, "wait_for_call", call_id=started["call_id"])
    old.context_tokens, old.context_limit = 850, 1000
    await until(lambda: old.handoff in ("asked", "reminded"))
    await until(lambda: "complete_handoff" in old.reply)
    _, failed = await tool(dashboard, old, "complete_handoff", resume_prompt="carry on")
    assert not failed
    new = dashboard.sessions.get(old.successor)
    await until(lambda: new.reply == "echo: carry on")
    assert (new.cli, new.model, new.effort, new.permission) == ("claude", "big", "high", "ask")
    assert new.predecessor == old.id and new.title == old.title
    assert dashboard.sessions.calls[started["call_id"]].caller == new.id
    await until(lambda: old.status == "ended", 12)


async def test_a_called_sessions_handoff_keeps_its_answer(dashboard):
    caller = await begin(dashboard)
    started, _ = await tool(dashboard, caller, "call_agent", cli="codex", prompt="x")
    call = dashboard.sessions.calls[started["call_id"]]
    called = dashboard.sessions.get(call.session)
    await until(lambda: call.answer == "echo: x")
    await dashboard.sessions.ask_for_handoff(called)
    state, _ = await tool(dashboard, caller, "check_call", call_id=call.id)
    assert (state["state"], state["reply"]) == ("finished", "echo: x")
    await tool(dashboard, called, "complete_handoff", resume_prompt="next")
    assert call.session == called.successor
    tools = await dashboard.client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={"Authorization": f"Bearer {dashboard.sessions.get(call.session).token}"},
    )
    assert [t["name"] for t in (await tools.json())["result"]["tools"]] == ["complete_handoff"]


async def test_handoff_is_not_repeated_or_forced(dashboard):
    session = await begin(dashboard)
    _, failed = await tool(dashboard, session, "complete_handoff", resume_prompt="x")
    assert failed  # nobody asked for one
    session.auto_handoff = False
    session.context_tokens, session.context_limit = 900, 1000
    await until(lambda: session.handoff == "due")
    await asyncio.sleep(4.5)
    assert session.handoff == "due"
    session.context_tokens = 100
    await until(lambda: session.handoff == "")


async def test_an_agent_that_forgets_the_tool_is_reminded_once(dashboard):
    session = await begin(dashboard)
    await dashboard.sessions.ask_for_handoff(session)
    await until(lambda: session.handoff == "reminded")
    await until(lambda: session.handoff == "failed")
    assert session.running


async def work(board, cli="claude", **more):
    """A session in the middle of a turn that does not end by itself."""
    session = await begin(board, cli, **more)
    board.sessions.terminal_input(session.id, b"work\r")
    await until(lambda: session.status == "working")
    return session


def fill(session):
    session.context_tokens, session.context_limit = 850, 1000


@pytest.mark.parametrize("cli", ["claude", "codex", "agy"])
async def test_a_handoff_does_not_wait_for_a_long_turn(dashboard, cli):
    session = await work(dashboard, cli)
    fill(session)
    await until(lambda: "complete_handoff" in session.reply)
    assert session.handoff == "asked"
    # Antigravity would keep it until the end of the turn if it were sent with Enter.
    assert session.reply.startswith("echo: now ") == (cli == "agy")


async def test_hand_off_now_also_works_during_a_turn(dashboard):
    session = await work(dashboard)
    session.auto_handoff = False
    answer = await dashboard.client.post(f"/api/sessions/{session.id}/handoff")
    assert answer.status == 200
    await until(lambda: "complete_handoff" in session.reply)


async def test_a_handoff_waits_for_what_the_user_is_typing(dashboard, caplog):
    session = await work(dashboard)
    dashboard.sessions.terminal_input(session.id, b"half a sen")
    fill(session)
    await until(lambda: session.handoff == "due")
    alerts = [e["text"] for e in dashboard.events_seen if e.get("kind") == "context"]
    assert "Send or clear" in alerts[-1]
    await asyncio.sleep(2)
    assert session.handoff == "due" and session.status == "working"
    assert "background work failed" not in caplog.text  # it does not try all the time
    dashboard.sessions.terminal_input(session.id, b"tence\r")
    await until(lambda: "complete_handoff" in session.reply)


async def test_a_handoff_never_answers_a_question(dashboard, monkeypatch):
    """A working agent can ask for permission just when the request is typed."""
    session, cli = await work(dashboard), dashboard.sessions.clis["claude"]
    keys, send = [], dashboard.link.send
    monkeypatch.setattr(
        dashboard.link, "send", lambda head, data=b"": (keys.append(data), send(head, data))
    )
    paste = dashboard.sessions.paste

    async def asks_meanwhile(*args):
        await paste(*args)
        cli.asking = True

    monkeypatch.setattr(dashboard.sessions, "paste", asks_meanwhile)
    asked = asyncio.create_task(dashboard.sessions.ask_for_handoff(session))
    await until(lambda: cli.asking)
    await asyncio.sleep(1.5)
    assert session.status == "waiting" and b"\r" not in keys and not asked.done()
    cli.asking = False
    await asked
    await until(lambda: "complete_handoff" in session.reply)


async def test_a_handoff_is_not_typed_into_a_list_of_agents(dashboard, caplog):
    session = await work(dashboard)
    dashboard.sessions.clis["claude"].poll = lambda *_: Reading(status="working", away=True)
    await until(lambda: dashboard.sessions.memos[session.id].get("away"))
    fill(session)
    await until(lambda: session.handoff == "due")
    await asyncio.sleep(1.5)
    assert session.handoff == "due" and session.status == "working"
    assert "background work failed" not in caplog.text  # it does not try all the time


async def test_a_handoff_keeps_what_subagents_find(dashboard):
    session, cli = await work(dashboard), dashboard.sessions.clis["claude"]
    cli.subagents = 2
    fill(session)
    await until(lambda: "Subagents that you started" in session.reply)
    said, failed = await tool(dashboard, session, "complete_handoff", resume_prompt="go on")
    assert failed and "2 of your own subagents still run" in said
    # The turn is over, but this is not a session that forgot what it was asked for.
    await asyncio.sleep(2.5)
    assert (session.status, session.handoff, session.successor) == ("idle", "asked", None)
    # One may be noted a moment after the agent has its result.
    asyncio.get_running_loop().call_later(0.4, setattr, cli, "subagents", 0)
    _, failed = await tool(dashboard, session, "complete_handoff", resume_prompt="go on")
    assert not failed and session.handoff == "done"


async def test_a_cli_that_sleeps_on_after_its_subagents_is_woken(dashboard):
    session, cli = await begin(dashboard, "codex"), dashboard.sessions.clis["codex"]
    cli.subagents = 1
    await dashboard.sessions.ask_for_handoff(session)
    await until(lambda: "complete_handoff" in session.reply)
    await asyncio.sleep(2.5)
    assert session.handoff == "asked"
    cli.subagents = 0
    await until(lambda: not session.subagents)
    dashboard.sessions.check_handoffs()
    await asyncio.sleep(0.05)
    assert not dashboard.sessions.memos[session.id].get(
        "requesting"
    )  # most CLIs go on by themselves now
    await until(lambda: session.handoff == "reminded")
    await until(lambda: "take in their results" in session.reply)


async def test_a_forgotten_handoff_is_noticed_after_a_restart(dashboard):
    session = await begin(dashboard)
    session.handoff = "asked"
    session.status_since -= 60
    dashboard.sessions.memos.clear()
    await dashboard.sessions.reconcile()
    # When the program began tells which of its subagents can still be running.
    assert time.time() - 60 < dashboard.sessions.memos[session.id]["launched"] < time.time()
    dashboard.sessions.check_handoffs()
    await asyncio.sleep(0.05)
    assert not dashboard.sessions.memos[session.id].get(
        "requesting"
    )  # first it is seen what goes on there
    await until(lambda: session.handoff == "reminded")


async def test_a_session_is_handed_off_only_once(dashboard):
    session, cli = await begin(dashboard), dashboard.sessions.clis["claude"]
    cli.subagents = 1  # so that all of them wait
    await dashboard.sessions.ask_for_handoff(session)
    await until(lambda: session.subagents)
    asyncio.get_running_loop().call_later(0.3, setattr, cli, "subagents", 0)
    done = [tool(dashboard, session, "complete_handoff", resume_prompt="go on") for _ in range(3)]
    results = await asyncio.gather(*done)
    assert sorted(failed for _, failed in results) == [False, True, True]
    assert sum(s.predecessor == session.id for s in dashboard.sessions.items.values()) == 1


async def test_a_handoff_that_cannot_start_the_next_session_can_be_tried_again(dashboard):
    session = await begin(dashboard)
    await dashboard.sessions.ask_for_handoff(session)
    long = "x" * (sessions_module.MAX_PROMPT + 1)
    _, failed = await tool(dashboard, session, "complete_handoff", resume_prompt=long)
    assert failed and session.handoff in ("asked", "reminded")
    _, failed = await tool(dashboard, session, "complete_handoff", resume_prompt="short")
    assert not failed


async def test_a_called_session_can_be_handed_off_before_it_has_its_answer(dashboard, monkeypatch):
    monkeypatch.setattr(sessions_module, "INTERRUPTED_AFTER", 0)
    caller, cli = await begin(dashboard), dashboard.sessions.clis["codex"]
    started_call, _ = await tool(dashboard, caller, "call_agent", cli="codex", prompt="work")
    call = dashboard.sessions.calls[started_call["call_id"]]
    called = dashboard.sessions.get(call.session)
    await until(lambda: called.status == "working")
    cli.subagents = 1
    fill(called)
    await until(lambda: "Another agent called you" in called.reply)
    await asyncio.sleep(1.5)
    state, _ = await tool(dashboard, caller, "check_call", call_id=call.id)
    assert state["state"] == "working" and call.answer is None
    cli.subagents = 0
    await tool(dashboard, called, "complete_handoff", resume_prompt="the answer")
    await until(lambda: call.answer == "echo: the answer")


async def test_an_agent_can_wait_for_a_command_and_finish_its_handoff_late(dashboard):
    session, cli = await begin(dashboard), dashboard.sessions.clis["claude"]
    cli.command = True
    await dashboard.sessions.ask_for_handoff(session)
    await until(lambda: "complete_handoff" in session.reply)
    await asyncio.sleep(2.5)
    assert session.handoff == "asked"
    cli.command = False  # another CLI does not tell of its commands
    await until(lambda: session.handoff == "failed")
    _, failed = await tool(dashboard, session, "complete_handoff", resume_prompt="go on")
    assert not failed and session.handoff == "done"


async def test_a_failed_handoff_does_not_keep_an_answer_back(dashboard, monkeypatch):
    monkeypatch.setattr(sessions_module, "HANDOFF_QUIET", 2.5)  # longer than the end of a turn
    caller = await begin(dashboard)
    started_call, _ = await tool(dashboard, caller, "call_agent", cli="codex", prompt="work")
    call = dashboard.sessions.calls[started_call["call_id"]]
    called = dashboard.sessions.get(call.session)
    await until(lambda: called.status == "working")
    await dashboard.sessions.ask_for_handoff(called)
    await until(lambda: called.handoff == "failed", 14)
    await until(lambda: call.answer == called.reply)
    await until(lambda: call.told)


async def test_the_next_session_hears_of_a_call_that_finished_meanwhile(dashboard):
    caller, cli = await begin(dashboard), dashboard.sessions.clis["claude"]
    started_call, _ = await tool(dashboard, caller, "call_agent", cli="codex", prompt="work")
    call = dashboard.sessions.calls[started_call["call_id"]]
    called = dashboard.sessions.get(call.session)
    await until(lambda: called.status == "working")
    cli.subagents = 1
    await dashboard.sessions.ask_for_handoff(caller)
    dashboard.sessions.terminal_input(called.id, b"done\r")
    await until(lambda: call.answer)
    await asyncio.sleep(3.3)
    assert not call.told
    cli.subagents = 0
    await tool(dashboard, caller, "complete_handoff", resume_prompt="go on")
    successor = dashboard.sessions.get(caller.successor)
    await until(lambda: f"Your call {call.id}" in successor.reply, 12)


async def test_a_request_that_waits_survives_a_restart(dashboard, monkeypatch):
    session, cli = await work(dashboard), dashboard.sessions.clis["claude"]
    cli.asking = True
    asked = asyncio.create_task(dashboard.sessions.ask_for_handoff(session))
    await until(lambda: session.status == "waiting")
    with pytest.raises(SessionError, match="already"):
        session.status = "working"
        await dashboard.sessions.ask_for_handoff(session)
    fill(session)
    await until(lambda: session.handoff == "due")
    asked.cancel()  # the web server stops here
    await asyncio.sleep(0.05)
    assert dashboard.sessions.store.all("session")[session.id]["handoff"] == "due"
    cli.asking = False
    await until(lambda: "complete_handoff" in session.reply)
    assert session.handoff == "asked"


async def test_a_handoff_is_not_typed_into_a_list_that_has_just_opened(dashboard, monkeypatch):
    session, keys = await work(dashboard), []
    dashboard.sessions.clis["claude"].poll = lambda *_: Reading(status="working", away=True)
    dashboard.sessions.memos[session.id]["away"] = False
    send = dashboard.link.send
    monkeypatch.setattr(
        dashboard.link, "send", lambda head, data=b"": (keys.append(data), send(head, data))
    )
    with pytest.raises(SessionError, match="list of agents"):
        await dashboard.sessions.ask_for_handoff(session)
    assert keys == [] and session.handoff == ""


async def test_a_handoff_is_not_typed_when_the_session_ends_meanwhile(dashboard):
    session, cli = await work(dashboard), dashboard.sessions.clis["claude"]
    cli.asking = True
    asked = asyncio.create_task(dashboard.sessions.ask_for_handoff(session))
    await until(lambda: session.status == "waiting")
    dashboard.sessions.stop(session.id)
    with pytest.raises(SessionError, match="has ended"):
        await asked


async def test_what_is_typed_while_a_request_is_sent_does_not_block_the_reminder(dashboard):
    session, sessions = await begin(dashboard), dashboard.sessions
    asked = asyncio.create_task(sessions.ask_for_handoff(session))
    await asyncio.sleep(0.2)
    sessions.terminal_input(session.id, b"and")
    await asked
    assert sessions.typed[session.id] == 0
    await until(lambda: session.handoff == "reminded")


async def test_a_new_successor_and_a_turn_that_just_ended_are_left_alone(dashboard, monkeypatch):
    session, sessions = await begin(dashboard), dashboard.sessions
    session.status, session.status_since = "idle", time.time()
    assert not sessions.can_be_asked(session)  # a queued prompt may start
    session.status_since -= 4
    assert sessions.can_be_asked(session)
    session.predecessor = "another"
    monkeypatch.setattr(sessions_module, "HANDOFF_PAUSE", 600)
    assert not sessions.can_be_asked(session)
    session.created -= 601
    assert sessions.can_be_asked(session)


async def test_what_a_called_session_is_told_depends_on_its_answer(dashboard):
    caller = await begin(dashboard)
    call = await dashboard.sessions.call(caller, "codex", "x")
    called = dashboard.sessions.get(call.session)
    await until(lambda: call.answer)
    await dashboard.sessions.ask_for_handoff(called)
    await until(lambda: "in the middle of your work" in called.reply)
    assert "Another agent called you" not in called.reply  # it has given its answer


async def test_a_request_that_is_on_its_way_is_not_made_again(dashboard, caplog):
    session = await work(dashboard)
    session.auto_handoff = False
    fill(session)
    await until(lambda: session.handoff == "due")
    dashboard.sessions.memos[session.id]["requesting"] = True
    session.auto_handoff = True
    dashboard.sessions.check_handoffs()
    await asyncio.sleep(0.05)
    assert "background work failed" not in caplog.text
