"""Adding files in a real browser: pasted, dropped and picked."""

import asyncio

import pytest
from test_page import screen, start, until  # noqa: F401  (the fixture is found by its name)

from countertop.clis import Reading
from countertop.sessions import SessionError

# What a browser gives the page when a picture was copied, or files are dragged onto it.
GIVE = """([kind, where, files, text]) => {
  const data = new DataTransfer();
  for (const [name, size] of files) data.items.add(new File([new Uint8Array(size).fill(65)], name));
  if (text) data.setData('text/plain', text);
  const node = document.querySelector(where);
  const all = {bubbles: true, cancelable: true};
  const event = kind === 'paste' ? new ClipboardEvent('paste', {...all, clipboardData: data})
    : new DragEvent(kind, {...all, dataTransfer: data});
  node.dispatchEvent(event);
  return event.defaultPrevented;
}"""


@pytest.fixture
async def typed(dashboard):
    """What arrives in the terminals."""
    pasted, paste = [], dashboard.sessions.paste

    async def watch(session, text):
        pasted.append((session.id, text))
        await paste(session, text)

    dashboard.sessions.paste = watch
    return pasted


async def has(what, count=1):
    async with asyncio.timeout(6):
        while len(what) < count:
            await asyncio.sleep(0.02)


async def test_pictures_are_pasted_and_text_stays_text(dashboard, screen, typed):  # noqa: F811
    session = await start(dashboard)
    page = await screen(1300, 800)
    await page.click(".row")
    await page.wait_for_selector(".xterm")
    await page.wait_for_timeout(300)
    area = ".xterm-helper-textarea"
    # An office program copies its text as a picture as well.
    await page.evaluate(GIVE, ["paste", area, [["image.png", 9]], "just words"])
    await page.wait_for_timeout(300)
    assert not typed and await page.locator(".upload").count() == 0
    assert await page.evaluate(GIVE, ["paste", area, [["image.png", 9]], ""])
    await has(typed)
    ((key, text),) = typed
    assert key == session.id and text.endswith(".png ") and "/pasted-20" in text
    await page.wait_for_selector(".upload", state="detached")  # it is in the prompt now
    folder = dashboard.sessions.files_of(session)
    assert [item.read_bytes() for item in folder.iterdir()] == [b"A" * 9]
    # Some browsers give a copied file together with its name.
    assert await page.evaluate(GIVE, ["paste", area, [["plan.pdf", 9]], "plan.pdf"])
    await has(typed, 2)


async def test_files_are_dropped_on_one_of_two_sessions(dashboard, screen, typed):  # noqa: F811
    await start(dashboard, "Alpha")
    second = await start(dashboard, "Beta")
    page = await screen(1300, 800)
    await page.click(".row >> text=Alpha")
    await page.click(".pane-head [data-menu]")
    await page.click("text=Split and pick a second session")
    await page.click("#dialog >> text=Beta")
    await page.wait_for_timeout(300)
    where = f'.pane[data-id="{second.id}"] .screen'
    files = [["one two.pdf", 5], ["three.txt", 0], ["four.bin", 3_000_000]]
    await page.evaluate(GIVE, ["dragover", where, files, ""])
    assert await page.locator(".pane.dropping").get_attribute("data-id") == second.id
    await page.evaluate(GIVE, ["drop", where, files, ""])
    assert await page.locator(".dropping").count() == 0
    await has(typed, 3)
    assert {key for key, _ in typed} == {second.id}
    names = [text.rsplit("/", 1)[-1] for _, text in typed]
    assert names == ["one-two.pdf ", "three.txt ", "four.bin "]  # in this order, each by itself
    # A drop next to a session does not replace the dashboard with the file.
    assert await page.evaluate(GIVE, ["drop", "#sidebar", files[:1], ""])


async def test_a_lost_connection_and_a_restart_in_the_middle(dashboard, screen, typed):  # noqa: F811
    session = await start(dashboard)
    page = await screen(412, 840, touch=True)
    await page.locator(".row").tap()
    await page.wait_for_timeout(300)
    uploads, receive, tries = dashboard.sessions.uploads, dashboard.sessions.uploads.receive, []

    async def fragile(upload, at, pieces):
        tries.append(at)

        async def broken():
            async for data in pieces:
                yield data
                if len(tries) < 3:
                    raise ConnectionResetError

        if len(tries) == 3:
            uploads.items.clear()  # as after a restart of the server
            raise ConnectionResetError
        await receive(upload, at, broken())

    uploads.receive = fragile
    async with page.expect_file_chooser() as chooser:
        await page.locator("[aria-label='Add files']").tap()
    body = bytes(range(256)) * 12_000
    file = {"name": "data.bin", "mimeType": "", "buffer": body}
    await (await chooser.value).set_files([file])
    await page.wait_for_selector(".upload.offline")
    async with asyncio.timeout(12):
        while not typed:
            await asyncio.sleep(0.05)
    assert tries[0] == 0 and tries[1] > 0 and 0 in tries[3:]  # goes on, then starts again
    path = dashboard.sessions.files_of(session) / "data.bin"
    assert path.read_bytes() == body


async def test_a_question_on_screen_delays_a_file(dashboard, screen, typed):  # noqa: F811
    session = await start(dashboard)
    page = await screen(1300, 800)
    await page.click(".row")
    await page.wait_for_timeout(300)
    dashboard.sessions.clis["claude"].poll = lambda *_: Reading(status="waiting")
    await until(lambda: asyncio.sleep(0, session.status == "waiting"))
    async with page.expect_file_chooser() as chooser:
        await page.click("[aria-label='Add files']")
    await (await chooser.value).set_files([{"name": "a.txt", "mimeType": "", "buffer": b"x"}])
    await page.wait_for_selector(".upload.held >> text=question on screen")
    assert not typed
    dashboard.sessions.clis["claude"].poll = lambda *_: Reading(status="idle")
    await has(typed)  # by itself, once it is answered
    await page.wait_for_selector(".upload", state="detached")
    # Enter sends the prompt now, and does not press the paperclip again.
    assert await page.evaluate("document.activeElement.className") == "xterm-helper-textarea"


async def test_adding_goes_on_after_a_lost_answer(dashboard, screen, typed):  # noqa: F811
    await start(dashboard)
    page = await screen(1300, 800)
    await page.click(".row")
    await page.wait_for_timeout(300)
    lost = []

    async def lose(route):
        if not lost:
            lost.append(await route.fetch())  # the server did it, but the page never hears of it
            await route.abort()
        else:
            await route.continue_()

    await page.route("**/api/uploads/*/add", lose)
    await page.evaluate(GIVE, ["drop", ".screen", [["a.txt", 3], ["b.txt", 3]], ""])
    await has(typed, 2)
    await page.wait_for_selector(".upload", state="detached")
    assert [text.rsplit("/", 1)[-1] for _, text in typed] == ["a.txt ", "b.txt "]


async def test_files_on_their_way_move_along_with_a_handoff(dashboard, screen, typed):  # noqa: F811
    session = await start(dashboard)
    page = await screen(1300, 800)
    await page.click(".row")
    await page.wait_for_timeout(300)
    hold = asyncio.Event()
    await page.route("**/api/uploads", lambda route: wait_then_go(route, hold))
    files = [["one.txt", 3], ["two.txt", 3]]
    await page.evaluate(GIVE, ["drop", ".screen", files, ""])
    await page.wait_for_selector(".upload >> text=two.txt")
    session.handoff = "asked"
    successor = await dashboard.sessions.complete_handoff(session, "go on")
    await page.wait_for_selector(f'.pane[data-id="{successor.id}"] .upload >> text=two.txt')
    await page.evaluate(GIVE, ["drop", ".pane", [["three.txt", 3]], ""])
    await page.wait_for_selector(".upload >> text=three.txt")
    hold.set()
    names = []
    async with asyncio.timeout(6):
        while len(names) < 3:  # the old session may be reminded of its handoff meanwhile
            await asyncio.sleep(0.02)
            names = [text.rsplit("/", 1)[-1] for key, text in typed if key == successor.id]
    assert names == ["one.txt ", "two.txt ", "three.txt "]


async def test_a_server_that_keeps_failing_is_not_asked_for_ever(dashboard, screen):  # noqa: F811
    await start(dashboard)
    page = await screen(1300, 800)
    await page.click(".row")
    await page.wait_for_timeout(300)
    asked = []

    async def fail(route):
        asked.append(route.request.method)
        await route.fulfill(status=404 if route.request.method == "POST" else 500, body="no")

    await page.route("**/api/uploads", fail)
    await page.evaluate(GIVE, ["drop", ".screen", [["a.txt", 3]], ""])
    await page.wait_for_selector(".upload.failed")
    assert len(asked) == 1
    await page.unroute("**/api/uploads")
    await page.route("**/api/uploads/*?at=*", fail)
    await page.evaluate(GIVE, ["drop", ".screen", [["b.txt", 3]], ""])
    await page.locator(".upload.failed").nth(1).wait_for(timeout=8000)
    assert 2 <= asked.count("PUT") <= 4


async def test_a_new_session_with_files(dashboard, screen):  # noqa: F811
    page = await screen(1300, 800)
    await page.click("[aria-label='New session in Quick sessions']")
    await page.fill("textarea", "compare these")
    await page.evaluate(
        GIVE, ["drop", "#view-start", [["a.pdf", 4], ["b.png", 4], ["c.txt", 4]], ""]
    )
    await page.evaluate(GIVE, ["paste", "textarea", [["image.png", 4]], ""])
    await page.locator(".upload.ready").nth(3).wait_for()
    await page.click("[aria-label='Remove b.png']")
    dashboard.publish({"type": "refresh"})  # draws the form again
    await page.wait_for_timeout(200)
    assert await page.locator("#view-start .upload").count() == 3
    await page.click("text=Start session")
    await page.wait_for_selector(".pane-head")
    (session,) = dashboard.sessions.items.values()
    folder = dashboard.sessions.files_of(session)
    prompt = dashboard.clis_spec("claude").prompt
    assert prompt.startswith(f"{folder}/a.pdf {folder}/c.txt {folder}/pasted-20")
    assert prompt.endswith(".png compare these") and len(list(folder.iterdir())) == 3
    await page.click("[aria-label='New session in shop']")
    assert await page.locator(".upload").count() == 0


async def test_cancelling_an_upload(dashboard, screen, typed):  # noqa: F811
    session = await start(dashboard)
    page = await screen(1300, 800)
    await page.click(".row")
    await page.wait_for_timeout(300)
    hold, receive = asyncio.Event(), dashboard.sessions.uploads.receive

    async def slow(upload, at, pieces):
        await hold.wait()
        await receive(upload, at, pieces)

    dashboard.sessions.uploads.receive = slow
    files = [["first.txt", 9], ["second.txt", 9]]
    await page.evaluate(GIVE, ["drop", ".screen", files, ""])
    await page.wait_for_selector(".upload.waiting >> text=second.txt")
    await page.click("[aria-label='Remove first.txt']")
    hold.set()
    await has(typed)
    await page.wait_for_timeout(200)
    assert [text.rsplit("/", 1)[-1] for _, text in typed] == ["second.txt "]
    folder = dashboard.sessions.files_of(session)
    assert [item.name for item in folder.iterdir()] == ["second.txt"]


async def test_photos_of_an_iphone_become_jpeg(dashboard, screen, typed):  # noqa: F811
    session = await start(dashboard)
    page = await screen(1300, 800)
    await page.click(".row")
    await page.wait_for_timeout(300)
    photo = [["IMG_1.HEIC", 50]]
    await page.evaluate(GIVE, ["drop", ".screen", photo, ""])  # Chromium cannot read the format
    await has(typed)
    # Safari can, which this stands in for.
    await page.evaluate("window.createImageBitmap = async () => new OffscreenCanvas(8, 6)")
    await page.evaluate(GIVE, ["drop", ".screen", photo, ""])
    await has(typed, 2)
    # Too large for a canvas, which then gives nothing.
    await page.evaluate("() => { HTMLCanvasElement.prototype.toBlob = (done) => done(null); }")
    await page.evaluate(GIVE, ["drop", ".screen", [["IMG_2.HEIC", 50]], ""])
    await has(typed, 3)
    folder = dashboard.sessions.files_of(session)
    assert (folder / "IMG_1.HEIC").read_bytes() == b"A" * 50
    assert (folder / "IMG_1.jpg").read_bytes()[:3] == b"\xff\xd8\xff"
    assert (folder / "IMG_2.HEIC").read_bytes() == b"A" * 50


async def test_remove_works_while_the_bar_moves(dashboard, screen, typed):  # noqa: F811
    await start(dashboard)
    page = await screen(1300, 800)
    await page.click(".row")
    await page.wait_for_timeout(300)
    receive = dashboard.sessions.uploads.receive

    async def slow(upload, at, pieces):
        async def drip():
            async for data in pieces:
                await asyncio.sleep(0.05)
                yield data

        await receive(upload, at, drip())

    dashboard.sessions.uploads.receive = slow
    await page.evaluate(GIVE, ["drop", ".screen", [["big.bin", 60_000_000]], ""])
    await page.wait_for_selector(".upload.sending")
    await page.wait_for_timeout(300)
    await page.click("[aria-label='Remove big.bin']", delay=250)  # a slow press
    await page.wait_for_selector(".upload", state="detached", timeout=1000)
    assert not typed


async def test_a_file_that_changes_does_not_hold_up_the_next(dashboard, screen, typed, tmp_path):  # noqa: F811
    await start(dashboard)
    page = await screen(1300, 800)
    await page.click(".row")
    await page.wait_for_timeout(300)
    log, fine = tmp_path / "running.log", tmp_path / "fine.txt"
    log.write_bytes(b"x" * 1000)
    fine.write_text("fine")
    hold = asyncio.Event()
    async with page.expect_file_chooser() as chooser:
        await page.click("[aria-label='Add files']")
    await page.route("**/api/uploads", lambda route: wait_then_go(route, hold))
    await (await chooser.value).set_files([log, fine])
    await page.wait_for_selector(".upload.waiting")
    with open(log, "ab") as file:
        file.write(b"one more line")
    hold.set()
    await page.wait_for_selector(".upload.failed >> text=was changed")
    await has(typed)
    assert typed[0][1].endswith("/fine.txt ")


async def wait_then_go(route, hold):
    await hold.wait()
    await route.continue_()


async def test_pictures_mean_nothing_outside_a_prompt(dashboard, screen):  # noqa: F811
    await start(dashboard)
    page = await screen(1300, 800)
    await page.click(".row")
    picture = [["image.png", 4]]
    await page.click("[data-opens=settings]")
    await page.wait_for_selector("#set-prompt")
    assert not await page.evaluate(GIVE, ["paste", "#set-prompt", picture, ""])
    await page.click("[data-opens=settings]")
    await page.click("#new-project")
    assert not await page.evaluate(GIVE, ["paste", "#field-name", picture, ""])
    await page.wait_for_timeout(200)
    assert not dashboard.sessions.uploads.items


async def test_the_form_keeps_its_files_when_a_start_fails(dashboard, screen):  # noqa: F811
    page = await screen(1300, 800)
    await page.evaluate(GIVE, ["drop", "#view-start", [["a.pdf", 4]], ""])
    await page.wait_for_selector(".upload.ready")
    start_session = dashboard.sessions.start

    async def fail(**_):
        raise SessionError("It could not start.")

    dashboard.sessions.start = fail
    await page.click("text=Start session")
    await page.wait_for_selector("text=It could not start.")
    assert await page.locator(".upload.ready").count() == 1

    async def slow(**all):
        await page.evaluate(GIVE, ["drop", "#view-start", [["late.txt", 4]], ""])
        await page.locator(".upload.ready").nth(1).wait_for()
        return await start_session(**all)

    dashboard.sessions.start = slow
    await page.click("text=Start session")
    await page.wait_for_selector(".pane-head")
    assert dashboard.clis_spec("claude").prompt.endswith("/a.pdf")
    await page.click("[aria-label='New session in shop']")
    assert await page.locator("#view-start .upload .name").all_inner_texts() == ["late.txt"]
