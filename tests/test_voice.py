import asyncio
import json
import os

import pytest

from countertop.sessions import SessionError
from countertop.voice import MICROPHONE, SPEAKER, Graph, Voice


def node(key, name, client):
    props = {"node.name": name, "client.id": client}
    return {"id": key, "type": "PipeWire:Interface:Node", "info": {"props": props}}


def client(key, pid):
    props = {"application.process.id": pid}
    return {"id": key, "type": "PipeWire:Interface:Client", "info": {"props": props}}


def link(key, source, target):
    info = {"output-node-id": source, "input-node-id": target}
    return {"id": key, "type": "PipeWire:Interface:Link", "info": info}


def test_who_records_and_who_plays():
    graph = Graph()
    graph.update([node(1, MICROPHONE, 9), node(2, SPEAKER, 9), client(43, 100), client(44, 200)])
    assert graph.users() == (set(), set())
    graph.update([node(54, "alsa_capture.claude", 43), link(59, 1, 54)])
    graph.update([node(55, "alsa_playback.codex", 44), link(60, 55, 2)])
    assert graph.users() == ({100}, {200})
    graph.update([{"id": 59, "info": None}])
    assert graph.users() == (set(), {200})


def test_a_process_is_traced_to_its_session(tmp_path):
    voice = Voice(tmp_path, 1, {"mine": os.getppid()})
    assert voice.owner(os.getpid()) == "mine"
    assert Voice(tmp_path, 1, {"other": 999_999_999}).owner(os.getpid()) is None


async def heard(socket, seconds=5):
    async with asyncio.timeout(seconds):
        return (await socket.receive()).json()["on"]


async def test_antigravity_hears_the_browser_and_others_do_not(dashboard):
    voice, port = dashboard.voice, dashboard.microphone_port
    browser = await dashboard.client.ws_connect("/ws/voice")
    assert await heard(browser) is False
    await browser.send_bytes(b"too early!")

    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    assert await reader.read() == b""  # not one of the dashboard's sessions
    writer.close()

    voice.pids["s1"] = os.getpid()
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    assert await heard(browser) is True
    assert voice.listening == {"s1"}
    await browser.send_bytes(b"\x01\x02" * 640)
    async with asyncio.timeout(5):
        assert await reader.readexactly(1280) == b"\x01\x02" * 640
    writer.close()
    assert await heard(browser) is False
    del voice.pids["s1"]
    told = {"type": "voice", "listening": ["s1"], "speaking": [], "heard": True}
    assert told in dashboard.voice_events


async def test_only_the_page_in_use_is_heard(dashboard):
    first = await dashboard.client.ws_connect("/ws/voice")
    second = await dashboard.client.ws_connect("/ws/voice")
    dashboard.voice.playing = {"s1"}
    dashboard.voice.recording = {"s1"}
    dashboard.voice.refresh()
    assert [dashboard.voice.hears(b) for b in dashboard.voice.browsers] == [False, True]
    before = dashboard.voice.browsers[0]
    await first.send_str("here")
    async with asyncio.timeout(5):
        while dashboard.voice.browsers[-1] is not before:
            await asyncio.sleep(0.01)
    await first.close()
    await second.close()


async def test_talking_presses_the_right_keys(dashboard):
    sent = []
    send = dashboard.link.send
    dashboard.link.send = lambda header, data=b"": (sent.append(data), send(header, data))
    made = {}
    for cli in ("claude", "codex", "agy"):
        made[cli] = await dashboard.sessions.start(project=dashboard.shop, cli=cli)
    sent.clear()
    await dashboard.talk(made["codex"].id, True)
    await dashboard.talk(made["agy"].id, True)
    assert sent == [b"\x1b[19~", b"\x1b[15~"]
    assert dashboard.sessions.typed[made["agy"].id] == 1  # its words must not be typed over

    claude = made["claude"].id
    sent.clear()
    await dashboard.talk(claude, True)
    dashboard.voice.lines["fake"] = claude
    await asyncio.sleep(0.3)
    assert len(sent) >= 5 and set(sent) == {b" "}
    await dashboard.talk(claude, False)
    count = len(sent)
    await asyncio.sleep(0.2)
    assert len(sent) == count
    dashboard.voice.lines.clear()

    dashboard.sessions.clis["claude"].voice = lambda: {"enabled": False, "mode": "hold"}
    with pytest.raises(SessionError, match="/voice"):
        await dashboard.talk(claude, True)
    assert json.dumps(sorted(dashboard.talks)) == "[]"
