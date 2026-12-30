"""The page itself, in a real browser."""

import asyncio
import re
import time

import pytest
from playwright.async_api import Error, async_playwright

from countertop.clis import Past, Reading

READ = """() => {
  const term = window.terminals.at(-1), lines = term.buffer.active;
  const line = (_, i) => lines.getLine(i).translateToString(true);
  return [term.cols, Array.from({length: lines.length}, line).join('\\n')];
}"""
# Keeps hold of the terminals the page makes, so that a test can read them.
KEEP = """window.terminals = []; let made;
Object.defineProperty(window, 'Terminal', {get: () => made, set(Terminal) {
  made = class extends Terminal { constructor(...all) { super(...all); terminals.push(this); } };
}});"""


@pytest.fixture
async def screen(dashboard):
    async with async_playwright() as playwright:
        try:
            browser = await playwright.chromium.launch()
        except Error as error:
            pytest.skip(f"No browser to test with: {error}")

        async def open_page(width, height, touch=False):
            context = await browser.new_context(
                viewport={"width": width, "height": height}, has_touch=touch, is_mobile=touch
            )
            context.set_default_timeout(5000)
            await context.add_init_script(KEEP)
            page = await context.new_page()
            page.on("pageerror", lambda error: errors.append(error))
            await page.goto(f"http://127.0.0.1:{dashboard.access.port}/")
            await page.wait_for_selector(".project, .empty", state="attached")
            return page

        errors = []
        yield open_page
        await browser.close()
        assert not errors


async def start(dashboard, title="A piece of work with quite a long name", project="", **changes):
    project = project or dashboard.shop
    session = await dashboard.sessions.start(project=project, cli="claude", title=title)
    for name, value in changes.items():
        setattr(session, name, value)
    dashboard.publish({"type": "refresh"})
    return session


async def view(page):
    await page.wait_for_timeout(50)
    return await page.get_attribute("#app", "data-view")


async def test_a_second_press_closes_what_the_first_one_opened(dashboard, screen):
    await start(dashboard)
    page = await screen(1300, 800)
    await page.click(".row")
    menu, own = page.locator("#menu"), page.locator(".pane-head [data-menu]")
    for _ in range(2):
        await own.click()
        assert await menu.is_visible()
        dashboard.publish({"type": "refresh"})  # the page draws its buttons again meanwhile
        await page.wait_for_timeout(100)
        await own.click()
        assert not await menu.is_visible()
    await own.press("Enter")
    assert await menu.is_visible()
    await page.click("[aria-label='Options for shop']")  # another menu replaces it
    assert await page.locator("#menu >> text=Archive all ended sessions").is_visible()
    await page.click("[aria-label='Options for shop']")
    assert not await menu.is_visible()

    usage, archive = (
        page.locator(".side-foot [data-opens=usage]"),
        page.locator(".side-foot [data-opens=archive]"),
    )
    await usage.click()
    assert await view(page) == "usage"
    assert await usage.get_attribute("aria-pressed") == "true"
    await archive.click()
    assert await view(page) == "archive"
    await archive.click()
    assert await view(page) == "usage"
    await page.click("#strip")
    assert await view(page) == "sessions"

    new = page.locator("[aria-label='New session in shop']")
    await new.click()
    await page.fill("textarea", "Half a thought")
    await new.click()
    assert await view(page) == "sessions"
    await new.click()
    assert await page.input_value("textarea") == "Half a thought"


async def test_older_sessions_can_be_folded_away_again(dashboard, screen):
    dashboard.sessions.clis["codex"].past = [
        Past("codex", f"n{i}", dashboard.shop, f"Old {i}", time.time() - i) for i in range(7)
    ]
    await dashboard.sessions.scan()
    page = await screen(1300, 800)
    for button, count in (("Show 3 older", 7), ("Show fewer", 4), ("Show 3 older", 7)):
        await page.click(f"text={button}")
        assert await page.locator(".row").count() == count


async def test_a_half_filled_form_keeps_its_permission_level(dashboard, screen):
    page = await screen(1300, 800)
    new, level = (
        page.locator("[aria-label='New session in shop']"),
        page.locator("#field-permissions"),
    )
    await new.click()
    if not await level.is_visible():
        await new.click()
    await level.select_option("ask")
    await page.fill("textarea", "careful with this")
    await page.click(".side-foot [data-opens=usage]")
    dashboard.publish({"type": "refresh"})
    await page.click(".side-foot [data-opens=usage]")
    dashboard.publish({"type": "refresh"})  # draws the form again
    await page.wait_for_timeout(150)
    assert await level.input_value() == "ask"
    await page.click(".choice .cli-codex")
    assert await level.input_value() == "ask"
    assert await page.input_value("textarea") == "careful with this"
    # Codex has no "plan". Another project does not make it less strict either.
    await page.click(".choice .cli-claude")
    await level.select_option("plan")
    await page.click(".choice .cli-codex")
    assert await level.input_value() == "ask"
    await page.select_option("#field-project", label="Quick sessions")
    assert await level.input_value() == "ask"
    await page.click("text=Start session")
    await page.wait_for_selector(".pane-head")
    assert dashboard.clis_spec("codex").permission == "ask"


async def test_the_last_choice_survives_models_that_arrive_late(dashboard, screen):
    last = {"cli": "codex", "model": "gpt-6.3-astra", "effort": "high", "permission": "ask"}
    dashboard.projects.update(dashboard.shop, last=last)
    models, dashboard.sessions.models["codex"] = dashboard.sessions.models["codex"], []
    page = await screen(1300, 800)
    await page.wait_for_timeout(300)
    dashboard.sessions.models["codex"] = models
    dashboard.publish({"type": "options"})
    await page.wait_for_timeout(300)
    for name, value in (("model", "gpt-6.3-astra"), ("effort", "high"), ("permissions", "ask")):
        assert await page.input_value(f"#field-{name}") == value


async def test_the_form_starts_with_the_users_defaults(dashboard, screen):
    root = dashboard.projects.root
    for name in ("alpha", "beta"):
        (root / name).mkdir()
    last = {"cli": "claude", "model": "opus", "effort": "xhigh", "permission": "bypass"}
    dashboard.projects.update(str(root / "alpha"), last=last)
    page = await screen(1300, 800)

    async def form():
        effort = page.locator("#field-effort")
        return (
            await page.locator("#view-start input:checked").get_attribute("value"),
            await page.input_value("#field-model"),
            await effort.input_value() if await effort.is_visible() else None,
        )

    async def new(name):
        await page.click(f"[aria-label='New session in {name}']")

    # The last choice of a project comes first, and does not spread to others.
    assert await form() == ("claude", "opus", "xhigh")
    await new("beta")
    assert await form() == ("claude", "opus", "high")
    await page.click(".choice .cli-codex")
    assert await form() == ("codex", "gpt-6.3-astra", "high")
    await page.click(".choice .cli-agy")
    assert await form() == ("agy", "gemini-4-neon", "high")
    await page.select_option("#field-model", label="Orchestrator (Carbon)")
    assert await form() == ("agy", "gemini-pro-orchestrator", None)
    # Except what was picked by hand, for a project without a choice of its own.
    await page.select_option("#field-project", label="shop")
    assert await form() == ("agy", "gemini-pro-orchestrator", None)
    await page.select_option("#field-project", label="alpha")
    assert await form() == ("claude", "opus", "xhigh")
    # The CLI's own default can still be chosen, is passed on as nothing, and is remembered.
    await new("beta")
    assert await form() == ("claude", "opus", "high")
    texts = [page.locator(f"#field-{name} option").first for name in ("model", "effort")]
    assert [await text.inner_text() for text in texts] == ["Default", "Default"]
    for name in ("model", "effort"):
        await page.select_option(f"#field-{name}", label="Default")
    dashboard.publish({"type": "refresh"})
    await page.wait_for_timeout(150)
    assert await form() == ("claude", "", "")
    await page.click("text=Start session")
    await page.wait_for_selector(".pane-head")
    spec = dashboard.clis_spec("claude")
    assert (spec.model, spec.effort) == ("", "")
    await new("beta")
    assert await form() == ("claude", "", "")
    # A new project starts with the defaults, whatever was open before it.
    await page.click(".choice .cli-codex")
    await new("alpha")
    await page.click("#new-project")
    await page.fill("#field-name", "fresh")
    await page.click("text=Create project")
    await page.wait_for_selector("#dialog", state="hidden")
    await page.wait_for_selector("#view-start .lead >> text=fresh")
    assert await form() == ("claude", "opus", "high")
    await page.click("text=Start session")
    await page.wait_for_selector(".pane-head")
    spec = dashboard.clis_spec("claude")
    assert (spec.model, spec.effort) == ("opus", "high")


async def test_a_quick_session_needs_no_project(dashboard, screen):
    page = await screen(1300, 800)
    quick = page.locator("#quick")
    height = (await quick.bounding_box())["height"]
    assert "Quick sessions" in await quick.inner_text() and height < 50  # only its name
    assert "shop" in await page.locator("#view-start .lead").inner_text()  # not the usual choice
    await quick.locator(".name").click()  # closed, but the next session opens it again
    await quick.locator("[title='New session']").click()
    assert await page.locator("#view-start h2").inner_text() == "New quick session"
    await page.fill("textarea", "look something up")
    await page.click("text=Start session")
    await page.wait_for_selector(".pane-head")
    (session,) = dashboard.sessions.items.values()
    root = str(dashboard.projects.root)
    assert (session.cwd, session.project) == (root, root)
    assert await quick.locator(".row").count() == 1
    await quick.locator(".name").click()
    dashboard.publish({"type": "refresh"})
    await page.wait_for_timeout(150)
    assert await quick.locator(".row").count() == 0  # closed with a session in it, it stays closed


async def test_projects_stay_in_alphabetical_order(dashboard, screen):
    root = dashboard.projects.root
    names = ["alpha", "Beta", "gamma", "Shelf", "shop", "Uni", "zeta"]
    for name in ("Uni/Tool", "Uni/essay", *names):
        (root / name).mkdir(parents=True, exist_ok=True)
    await dashboard.projects.create("", False, parent=str(root / "Uni/essay"))
    names[6:6] = ["essay", "Tool"]
    page = await screen(1300, 560)
    heads = page.locator("#projects .project-head .name span:first-child")
    assert await heads.all_inner_texts() == names
    for name in ("zeta", "Uni/Tool", "gamma"):
        session = await start(dashboard, f"In {name}", project=str(root / name))
        await page.wait_for_selector(f".row >> text=In {name}")
        assert await heads.all_inner_texts() == names
    for status in ("working", "waiting"):
        dashboard.sessions.set_status(session, status)
        await page.wait_for_timeout(100)
        assert await heads.all_inner_texts() == names
    # Quick sessions are in reach without scrolling, however many there are of either.
    for number in range(9):
        await start(dashboard, f"Quick {number}", project=str(root))
    await page.wait_for_selector("#quick .row >> text=Quick 8")
    foot = await page.locator(".side-foot").bounding_box()
    box = await page.locator("#quick").bounding_box()
    above = await page.locator("#projects").bounding_box()
    assert abs(box["y"] + box["height"] - foot["y"]) < 1 and above["height"] > 150
    assert await page.locator("#projects").evaluate("node => node.scrollHeight > node.clientHeight")
    await page.fill("#filter", "zeta")
    assert not await page.locator("#quick").is_visible() and await heads.all_inner_texts() == [
        "zeta"
    ]
    await page.fill("#filter", "quick 3")
    assert await page.locator(".row").count() == 1
    assert await page.locator("#sidebar .empty").count() == 0


async def test_a_new_project_stays_on_this_machine_unless_asked(dashboard, screen):
    dashboard.github = True
    page = await screen(1300, 800)
    await page.click("#new-project")
    box, visibility = page.locator("#make-repo"), page.locator("#field-visibility")
    assert not await box.is_checked() and not await visibility.is_visible()
    await box.check()
    assert await visibility.input_value() == "private" and await visibility.is_visible()
    await box.uncheck()
    asked, create = [], dashboard.projects.create

    async def watch(name, github, private=True, parent=""):
        asked.append((name, github, private))
        return await create(name, False, parent=parent)  # never the real gh

    dashboard.projects.create = watch
    await page.fill("#field-name", "idea")
    await page.click("text=Create project")
    await page.wait_for_selector("#dialog", state="hidden")
    assert (dashboard.projects.root / "idea/.git").is_dir()
    await page.click("#new-project")
    await box.check()
    await page.fill("#field-name", "shared")
    await page.click("text=Create project")
    await page.wait_for_selector("#dialog", state="hidden")
    assert asked == [("idea", False, True), ("shared", True, True)]


async def test_a_project_goes_into_the_folder_that_is_open(dashboard, screen):
    dashboard.github = True
    school = dashboard.projects.root / "school"
    (school / "tool/deep").mkdir(parents=True)
    page = await screen(1300, 800)
    folders, name = page.locator(".folders button"), page.locator("#dialog input").first
    hint, submit = page.locator("#dialog .field .hint").first, page.locator("#dialog [type=submit]")
    heads = page.locator(".project-head .name span:first-child")

    async def opened(*names):
        for _ in range(100):
            if await folders.locator("span").all_inner_texts() == list(names):
                return
            await page.wait_for_timeout(20)
        raise AssertionError(await folders.all_inner_texts())

    await page.click("#new-project")
    await opened("school", "shop")
    assert await submit.inner_text() == "Create project"
    await submit.click()  # there is no name yet, so nothing happens
    await page.wait_for_timeout(100)
    assert await page.locator("#dialog").is_visible()
    assert await page.locator("#dialog .error").text_content() == ""  # and it was not even sent
    # A double click opens one folder, not also whatever is in its place by the second one.
    box = await folders.first.bounding_box()
    await page.mouse.click(box["x"] + 60, box["y"] + 9)
    await opened("tool")
    await page.mouse.down(click_count=2)
    await page.mouse.up(click_count=2)
    await page.wait_for_timeout(200)
    await opened("tool")
    assert "school is a project already" in await hint.inner_text()
    await name.fill("essay")
    assert "Creates school/essay and starts Git" in await hint.inner_text()
    await folders.first.click()
    await opened("deep")
    assert await name.input_value() == "essay"  # what was typed stays
    await page.click(".above >> text=school")
    await opened("tool")
    await submit.click()
    await page.wait_for_selector("#dialog", state="hidden")
    assert (school / "essay/.git").is_dir()
    await page.wait_for_selector("#view-start .lead >> text=school/essay")
    # The folder around it is only a heading from now on, for everything that is in it.
    assert await heads.all_inner_texts() == ["school", "essay", "tool", "shop", "Quick sessions"]
    assert await page.locator("[aria-label='New session in school']").count() == 0
    assert await page.locator(".project .project").count() == 2
    choices = await page.locator("#field-project option").all_inner_texts()
    assert choices == ["Quick sessions", "school/essay", "school/tool", "shop"]

    # The heading's own button starts in that folder.
    await page.click("[aria-label='New project in school']")
    assert "school holds projects" in await hint.inner_text()  # known before the folders are
    await opened("essay", "tool")
    assert await page.locator(".folders small").count() == 2
    await page.click(".folders >> text=tool")
    await opened("deep")
    assert "school/tool is a project already" in await hint.inner_text()
    await page.click(".folders >> text=deep")
    await opened()
    assert await submit.inner_text() == "Use this folder"
    text = await hint.inner_text()
    assert "Leave this empty to use school/tool/deep. Git is started" in text
    assert "school/tool becomes a heading, and every folder in it a project" in text
    await submit.click()
    await page.wait_for_selector("#dialog", state="hidden")
    assert (school / "tool/deep/.git").is_dir()
    names = ["school", "essay", "tool", "deep", "shop", "Quick sessions"]
    assert await heads.all_inner_texts() == names
    # Inside a repository there is nothing to start, and nothing to put on GitHub.
    (school / "essay/part").mkdir()
    await page.click("#new-project")
    await opened("school", "shop")
    assert await page.locator("#make-repo").is_enabled()
    for folder in ("school", "essay", "part"):
        await page.click(f".folders >> text={folder}")
    await opened()
    assert "part of the Git repository school/essay" in await hint.inner_text()
    assert await page.locator("#make-repo").is_disabled()
    await page.keyboard.press("Escape")

    # A session in there shows on its heading when that is folded, and is found by either name.
    await start(dashboard, "Reading", project=str(school / "tool/deep"))
    await page.click(".project .row >> text=Reading")
    await page.click("#projects > .group > .project-head .name")
    assert await page.locator(".row").count() == 0
    assert "1 running" in await page.locator("#projects > .group > .project-head").inner_text()
    for wanted, shown in (("school", 3), ("reading", 2), ("shop", 0)):
        await page.fill("#filter", wanted)
        assert await page.locator(".project .project").count() == shown


async def test_sessions_stay_listed_when_their_folder_is_gone(dashboard, screen):
    school = dashboard.projects.root / "school"
    for folder in ("tool", "essay"):
        (school / folder).mkdir(parents=True)
    await dashboard.projects.create("", False, parent=str(school / "tool"))
    await start(dashboard, "Lost", project=str(school / "tool"))
    page = await screen(1300, 800)
    assert await page.locator(".project .project .row").count() == 1
    (school / "tool").rename(school / "renamed")
    dashboard.publish({"type": "refresh"})
    await page.wait_for_selector(".group > .entry >> text=Lost")
    await page.click("[aria-label='Options for school']")  # the heading has a menu for them
    assert await page.locator("#menu >> text=Archive all ended sessions").is_visible()
    for folder in ("renamed", "essay"):  # with nothing in it, school is a project again
        (school / folder).rename(dashboard.projects.root / f"moved-{folder}")
    dashboard.publish({"type": "refresh"})
    await page.wait_for_selector("[aria-label='New session in school']")
    assert await page.locator(".row >> text=Lost").count() == 1


async def test_a_draft_never_changes_its_project_by_itself(dashboard, screen):
    school = dashboard.projects.root / "school"
    school.mkdir()
    page = await screen(1300, 800)
    await page.click("[aria-label='New session in school']")
    await page.fill("textarea", "delete all the old notes")
    await page.locator("#field-model").focus()
    await dashboard.projects.create("tool", False, parent=str(school))  # in another browser
    await page.evaluate("document.activeElement.blur()")
    dashboard.publish({"type": "refresh"})
    await page.wait_for_selector(".group")
    assert await page.input_value("textarea") == "delete all the old notes"
    assert await page.input_value("#field-project") == str(school)
    # Anywhere else it is not offered.
    await page.fill("textarea", "")
    await page.click("[aria-label='New session in shop']")
    choices = await page.locator("#field-project option").all_inner_texts()
    assert choices == ["Quick sessions", "school/tool", "shop"]
    await start(dashboard, "Moving")
    await page.click(".row >> text=Moving")
    await page.click(".pane-head [data-menu]")
    await page.click("#menu >> text=Move to another project")
    await page.wait_for_selector("#dialog option", state="attached")
    choices = await page.locator("#dialog option").all_inner_texts()
    assert choices == ["Quick sessions", "school/tool"]


async def test_the_folder_viewer_over_a_slow_connection(dashboard, screen):
    root = dashboard.projects.root
    long = "a_folder_with_quite_a_long_name_" * 5
    for folder in ("school/tool", long):
        (root / folder).mkdir(parents=True)
    page = await screen(390, 780, touch=True)
    slow, asked = asyncio.Event(), []

    async def hold(route):
        asked.append(route.request.url)
        if route.request.method == "POST" or "tool" in route.request.url:
            await slow.wait()
        await route.continue_()

    await page.route("**/api/folders*", hold)
    await page.route("**/api/projects", hold)
    await page.click("#new-project")
    name, submit = page.locator("#field-name"), page.locator("#dialog [type=submit]")
    await page.wait_for_selector(".folders button")
    assert not await name.evaluate("node => node === document.activeElement")  # no keyboard yet
    await page.click(".folders >> text=school")
    await page.wait_for_selector(".above >> text=school")
    await page.click(".folders >> text=tool")
    assert await submit.is_disabled()  # it would still go into the folder before
    await name.click()
    await page.keyboard.type("half")
    slow.set()
    await page.wait_for_selector(".above >> text=tool")
    await page.keyboard.type("-typed")
    assert await name.input_value() == "half-typed"
    # An answer that comes too late does not replace what was opened after it.
    slow.clear()
    await page.click(".above >> text=school")
    await page.wait_for_selector(".folders >> text=tool")
    await page.click(".folders >> text=tool")
    await page.click(".above >> text=projects")
    await page.wait_for_selector(".folders >> text=shop")
    slow.set()
    await page.wait_for_timeout(200)
    assert await page.locator(".folders >> text=shop").is_visible()
    # Whatever the names, nothing runs off the side.
    await page.click(f".folders >> text={long}")
    await page.wait_for_selector(f".above >> text={long}")
    wide = "node => node.scrollWidth > node.clientWidth"
    assert not await page.locator("#dialog").evaluate(wide)
    crumb, box = page.locator(f".above >> text={long}"), page.locator(".above")
    inner, outer = await crumb.bounding_box(), await box.bounding_box()
    assert inner["x"] + inner["width"] <= outer["x"] + outer["width"]
    # While one is being made, the button stays off.
    slow.clear()
    await page.click(".above >> text=projects")
    await page.wait_for_selector(".folders >> text=shop")
    await name.fill("thing")
    await submit.click()
    await page.click(".folders >> text=school")
    await page.wait_for_timeout(200)
    assert await submit.is_disabled()
    slow.set()
    await page.wait_for_selector("#dialog", state="hidden")
    assert (root / "thing/.git").is_dir() and not (root / "school/thing").exists()
    # A folder that cannot be opened says so in the form.
    await page.unroute("**/api/folders*")
    await page.click("#toggle-sidebar")
    await page.click("#new-project")
    await page.wait_for_selector(".folders >> text=school")
    (root / "school/tool").rmdir()
    (root / "school").rmdir()
    await page.click(".folders >> text=school")
    await page.wait_for_selector("#dialog .error >> text=cannot be opened")
    assert await submit.is_enabled()


async def test_a_plain_folder_says_that_it_becomes_a_heading(dashboard, screen):
    root = dashboard.projects.root
    for folder in ("alpha/.git", "beta", "school/tool"):
        (root / folder).mkdir(parents=True)
    page = await screen(1300, 800)
    hint, name = page.locator("#dialog .field .hint").first, page.locator("#field-name")
    (root / "school/deep/in").mkdir(parents=True)
    await page.click(".project-head .name >> text=school")  # folded
    for folder, becomes in (("alpha", False), ("school", True)):
        await page.click("#new-project")
        await page.click(f".folders >> text={folder}")
        await page.wait_for_selector(f".above >> text={folder}")
        assert "heading" not in await hint.inner_text()
        await name.fill("new")
        assert (f"{folder} becomes a heading" in await hint.inner_text()) == becomes
        # The same when the folder is typed instead of opened.
        await page.click(".above button >> nth=0")
        await page.wait_for_selector(".folders >> text=shop")
        await name.fill(f"{folder}/new")
        assert (f"{folder} becomes a heading" in await hint.inner_text()) == becomes
        await name.fill("new")
        assert "heading" not in await hint.inner_text()
        await page.click(f".folders >> text={folder}")
        await page.wait_for_selector(f".above >> text={folder}")
        await page.click("#dialog [type=submit]")
        await page.wait_for_selector("#dialog", state="hidden")
    # It is unfolded for the new one.
    heads = page.locator(".project-head .name span:first-child")
    names = ["alpha", "new", "beta", "school", "deep", "new", "tool", "shop", "Quick sessions"]

    async def equal(found, wanted):
        return await found.all_inner_texts() == wanted

    await until(lambda: equal(heads, names))
    # Only what is not listed by itself can be taken off the list.
    dashboard.projects.add(str(dashboard.tmp / "state"))
    dashboard.publish({"type": "refresh"})
    for project, removable in (("school/new", 0), ("alpha/new", 1), ("state", 1)):
        await page.click(f"[aria-label='Options for {project}']")
        assert await page.locator("#menu >> text=Archive all ended").is_visible()
        assert await page.locator("#menu >> text=Remove from this list").count() == removable
    await page.click("#menu >> text=Remove from this list")
    await page.wait_for_selector("[aria-label='Options for state']", state="detached")
    # At any depth.
    await page.click(".project .project-head .name >> text=deep")
    await page.click("#projects > .group > .project-head .name")
    assert await page.locator(".project .project").count() == 1  # what is in alpha
    await dashboard.projects.create("", False, parent=str(root / "school/deep/in"))
    await page.click("#new-project")
    for folder in ("school", "deep"):
        await page.click(f".folders >> text={folder}")
    await page.wait_for_selector(".folders >> text=in")
    await name.fill("last")
    await page.click("#dialog [type=submit]")
    await page.wait_for_selector("#dialog", state="hidden")
    names[5:5] = ["in", "last"]
    await until(lambda: equal(heads, names))


async def test_a_headings_button_shows_when_it_can_be_used(dashboard, screen):
    (dashboard.projects.root / "school/tool/.git").mkdir(parents=True)
    seen = "node => getComputedStyle(node).opacity"
    page, phone = await screen(1300, 800), await screen(390, 780, touch=True)
    button = page.locator("[aria-label='New project in school']")
    assert await button.evaluate(seen) == "0"
    await page.hover(".project-head .name >> text=tool")  # in the group, but not its heading
    assert await button.evaluate(seen) == "0"
    await page.hover(".project-head .name >> text=school")
    assert await button.evaluate(seen) == "1"
    await page.hover("#filter")
    assert await button.evaluate(seen) == "0"
    await page.focus(".group > .project-head .name")
    await page.keyboard.press("Tab")
    assert await button.evaluate(seen) == "1"
    assert await phone.locator("[aria-label='New project in school']").evaluate(seen) == "1"


async def test_a_heading_that_was_just_moved_is_not_made_again(dashboard, screen):
    root = dashboard.projects.root
    (root / "school/tool/.git").mkdir(parents=True)
    page = await screen(1300, 800)
    await page.click("[aria-label='New project in school']")
    await page.wait_for_selector(".folders >> text=tool")
    await page.fill("#field-name", "new")
    text = await page.locator("#dialog .field .hint").first.inner_text()
    assert "Creates school/new" in text and "heading" not in text  # it is one already
    await page.keyboard.press("Escape")
    (root / "school").rename(root / "university")
    await page.click("[aria-label='New project in school']")
    await page.wait_for_selector(".folders >> text=university")  # from the top instead
    await page.fill("#field-name", "new")
    await page.click("#dialog [type=submit]")
    await page.wait_for_selector("#dialog", state="hidden")
    assert (root / "new/.git").is_dir() and not (root / "school").exists()


async def test_a_phone_types_into_the_session_it_shows(dashboard, screen):
    first, second = await start(dashboard, "Alpha"), await start(dashboard, "Beta")
    page = await screen(1300, 800)
    await page.click(".row >> text=Alpha")
    await page.click(".pane-head [data-menu]")
    await page.click("text=Split and pick a second session")
    await page.click("#dialog >> text=Beta")
    await page.wait_for_timeout(300)
    await page.set_viewport_size({"width": 412, "height": 840})
    await page.wait_for_timeout(300)
    title = page.locator(".pane-head .title")
    assert await title.inner_text() == "Beta"
    await title.click()
    sent = []
    dashboard.sessions.terminal_input = lambda key, data: sent.append((key, data))
    await page.click("#keys >> text=Esc")
    await until(lambda: asyncio.sleep(0, sent))
    assert sent == [(second.id, b"\x1b")]
    first.status_since = time.time() + 1  # the one that is not shown wants something
    dashboard.publish({"type": "refresh"})
    dashboard.publish({"type": "alert", "session": first.id, "kind": "waiting", "text": "Look"})
    await page.wait_for_selector(".row.unread >> text=Alpha", state="attached")
    assert "Alpha: Look" in await page.locator("#toasts").inner_text()


async def test_a_button_is_not_replaced_while_it_is_pressed(dashboard, screen):
    await start(dashboard)
    page = await screen(1300, 800)
    await page.wait_for_selector(".row")
    # The page is asked to draw, and a button is pressed before it does.
    kept, later = await page.evaluate("""async () => {
        const wait = (time) => new Promise((done) => setTimeout(done, time));
        await wait(300);
        const button = document.querySelector('[data-menu^=row]');
        document.dispatchEvent(new Event('visibilitychange'));
        button.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true }));
        await wait(150);
        const kept = button.isConnected;
        await wait(500);
        return [kept, button.isConnected];
    }""")
    assert kept and not later


BOXES = """(names) => names.map((name) =>
  document.querySelector(name).getBoundingClientRect().toJSON())"""


@pytest.mark.parametrize("size", [(780, 320), (412, 840), (1300, 800)])
async def test_a_menu_never_covers_its_own_button(dashboard, screen, size):
    old = await start(dashboard, "Before")
    await start(dashboard, "After", predecessor=old.id)
    page = await screen(*size)
    await page.add_style_tag(content="#toasts { display: none }")  # or one may lie over a button
    if size[0] <= 760:
        await page.wait_for_timeout(250)  # the sidebar slides in
    for menu in ("row", "project", "pane"):
        if menu == "pane":
            await page.click(".row >> text=After")
            await page.wait_for_timeout(300)
        for button in await page.locator(f"[data-menu^={menu}]").all():
            if not await button.is_visible():
                continue
            name = await button.get_attribute("data-menu")
            await button.click()
            # Both at once, as the page may draw the button again at any time.
            own, box = await page.evaluate(BOXES, [f'[data-menu="{name}"]', "#menu"])
            clear = box["y"] >= own["y"] + own["height"] or box["y"] + box["height"] <= own["y"]
            assert clear and box["y"] >= 0 and box["y"] + box["height"] <= size[1], (own, box)
            await page.mouse.click(own["x"] + own["width"] / 2, own["y"] + own["height"] / 2)
            assert not await page.locator("#menu").is_visible()


async def test_one_finished_session_is_one_message(dashboard, screen):
    first, second = await start(dashboard, "Alpha"), await start(dashboard, "Beta")
    see = dashboard.sessions.view
    called = {"caller": first.id}  # Beta works for Alpha, which is told when it is done
    dashboard.sessions.view = lambda s: see(s) | (called if s is second else {})
    page = await screen(1300, 800)
    await page.evaluate("""() => {
      window.shown = [];
      window.Notification = class { constructor(title) { shown.push(title); } };
      Notification.permission = 'granted';
    }""")
    dashboard.publish({"type": "refresh"})
    for hidden in (False, True):
        await page.evaluate(
            "(value) => Object.defineProperty(document, 'hidden', { value, configurable: true })",
            hidden,
        )
        for kind, session in (("finished", first), ("finished", second), ("waiting", second)):
            event = {"type": "alert", "session": session.id, "kind": kind, "text": kind}
            dashboard.publish(event)
        await page.wait_for_timeout(150)
    toasts = await page.locator("#toasts .toast").all_inner_texts()
    assert toasts == ["Alpha: finished", "Beta: waiting"]
    assert await page.evaluate("shown") == ["Alpha", "Beta"]


async def test_what_the_sidebar_covers_is_not_seen_yet(dashboard, screen):
    session = await start(dashboard)
    page = await screen(412, 840, touch=True)
    await page.locator(".row").tap()
    await page.wait_for_timeout(400)
    toggle = page.locator("#toggle-sidebar")
    await toggle.tap()
    await page.wait_for_timeout(400)
    session.status_since = time.time() + 1
    dashboard.publish({"type": "refresh"})
    await page.wait_for_selector(".row.unread", state="attached")
    await page.wait_for_timeout(1100)
    await toggle.tap()
    await page.wait_for_selector(".row:not(.unread)", state="attached")


async def test_the_sidebar_hides_and_stays_as_it_was_left(dashboard, screen):
    await start(dashboard)
    page = await screen(1300, 800)
    side = page.locator("#sidebar")
    await page.click(".row")
    narrow = (await page.locator("#main").bounding_box())["width"]
    await page.click("#toggle-sidebar")
    assert not await side.is_visible()
    assert (await page.locator("#main").bounding_box())["width"] == 1300 > narrow
    await page.reload()
    await page.wait_for_selector(".pane-head")
    assert not await side.is_visible()
    await page.click("#toggle-sidebar")
    assert await side.is_visible()


# Upright, small, unfolded, on its side, and asking for the desktop site.
@pytest.mark.parametrize("size", [(412, 840), (360, 640), (800, 840), (892, 380), (980, 1900)])
async def test_a_phone_keeps_the_important_buttons_on_screen(dashboard, screen, size):
    await start(dashboard, context_tokens=400_000, context_limit=1_000_000)
    page = await screen(*size, touch=True)
    side = page.locator("#sidebar")
    await page.locator(".row").tap()
    await side.wait_for(state="hidden")  # picking something puts it away
    assert not await page.locator(".pane-head .facts").is_visible()
    names = (
        "#toggle-sidebar",
        ".pane-head .title",
        ".context",
        ".talk-button",
        "[data-menu^=pane]",
    )
    # All at once, as the page may draw its header again between two looks.
    look = """(names) => names.map((name) => {
      const {left, width} = document.querySelector(name).getBoundingClientRect();
      return [left, width];
    })"""
    end = 0
    for name, (left, width) in zip(names, await page.evaluate(look, names), strict=True):
        assert left >= end - 1 and width > 30, name
        end = left + width
    assert end <= size[0]
    assert (await page.locator("#strip").bounding_box())["height"] < 30
    keys = await page.locator("#keys").evaluate("(keys) => keys.scrollWidth - keys.clientWidth")
    assert keys == 0 or size[0] < 390
    await page.locator("#toggle-sidebar").tap()
    await side.wait_for(state="visible")  # it slides in
    await page.locator(".side-foot [data-opens=usage]").tap()
    assert await view(page) == "usage"
    await page.locator("#back").tap()
    assert await view(page) == "sessions"


async def until(check, seconds=4):
    async with asyncio.timeout(seconds):
        while not await check():
            await asyncio.sleep(0.02)


async def swipe(page, distance, pause=0.0):
    """A finger moves up or down by so many pixels quickly. A pause ends it without a fling."""
    touch = await page.context.new_cdp_session(page)

    async def send(kind, *points):
        points = [{"x": 200, "y": y} for y in points]
        await touch.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": points})

    await send("touchStart", 400)
    for step in range(1, 6):
        await asyncio.sleep(0.008)
        await send("touchMove", 400 + distance * step / 5)
    await asyncio.sleep(pause)
    await send("touchEnd")


async def test_two_screens_with_the_focus_do_not_fight_over_the_size(dashboard, screen):
    session = await start(dashboard)
    computer, phone = await screen(1300, 800), await screen(412, 840, touch=True)
    shapes, lead = [], dashboard.lead
    for page in (computer, phone):
        await page.click(".row")
        await page.wait_for_selector(".xterm")
        await page.wait_for_timeout(200)
        await page.click(".screen")
    dashboard.lead = lambda key, viewer: (lead(key, viewer), shapes.append(dashboard.shapes[key]))
    dashboard.sessions.terminal_input(session.id, b"full screen\r")
    await phone.wait_for_timeout(400)
    small = dashboard.shapes[session.id]
    await computer.click(".screen")
    await until(lambda: asyncio.sleep(0, dashboard.shapes[session.id] != small))
    wide = dashboard.shapes[session.id]
    await phone.wait_for_timeout(500)
    await swipe(phone, 150)  # scrolling is enough to take over, although the focus never left
    await phone.wait_for_timeout(800)
    assert [
        shape for shape, before in zip(shapes, [small, *shapes], strict=False) if shape != before
    ] == [wide, small]


async def test_a_rolling_phone_leaves_the_size_to_the_computer(dashboard, screen):
    session = await start(dashboard)
    computer, phone = await screen(1300, 800), await screen(412, 840, touch=True)
    for page in (computer, phone):
        await page.click(".row")
        await page.wait_for_selector(".xterm")
        await page.wait_for_timeout(200)
    dashboard.sessions.terminal_input(session.id, b"full screen\r")
    await computer.click(".screen")
    await computer.wait_for_timeout(200)
    wide = dashboard.shapes[session.id]
    await swipe(phone, 300)
    assert dashboard.shapes[session.id] != wide
    await computer.click(".screen")
    await computer.wait_for_timeout(1200)
    assert dashboard.shapes[session.id] == wide


async def test_a_session_can_end_while_its_text_still_rolls(dashboard, screen):
    session = await start(dashboard)
    page = await screen(412, 840, touch=True)
    await page.locator(".row").tap()
    await page.wait_for_selector(".xterm")
    await page.wait_for_timeout(300)
    await swipe(page, 300)
    await dashboard.sessions.stop_and_wait(session)  # its terminal leaves the page
    await page.wait_for_selector(".transcript")
    await page.wait_for_timeout(500)  # the fixture fails on any error of the page


async def test_the_screen_used_last_decides_also_among_equal_ones(dashboard, screen):
    session = await start(dashboard)
    first, second = await screen(1300, 800), await screen(1300, 800)
    for page in (first, second):
        await page.click(".row")
        await page.wait_for_selector(".xterm")
        await page.wait_for_timeout(300)
    before = dashboard.shapes[session.id]
    for page in (second, first):  # quickly one after the other
        await page.click(".screen")
    await first.click("#toggle-sidebar")
    await first.wait_for_timeout(300)
    assert dashboard.shapes[session.id][1] > before[1]


async def test_a_finger_scrolls_smoothly_and_can_fling(dashboard, screen):
    session = await start(dashboard)
    page = await screen(412, 840, touch=True)
    await page.locator(".row").tap()
    await page.wait_for_selector(".xterm")
    await page.wait_for_timeout(300)
    at = "() => terminals.at(-1).buffer.active.viewportY"
    line = await page.evaluate(
        "document.querySelector('.xterm-screen').clientHeight / terminals.at(-1).rows"
    )
    await page.evaluate(
        "new Promise((done) => terminals.at(-1).write('line\\r\\n'.repeat(500), done))"
    )
    bottom = await page.evaluate(at)
    await swipe(page, 10 * line, pause=0.1)
    await page.wait_for_timeout(300)
    slow = bottom - await page.evaluate(at)
    assert 9 <= slow <= 10  # exactly as far as the finger
    went = []
    for _ in range(3):  # a busy machine moves the finger too slowly for a fling now and then
        before = await page.evaluate(at)
        await swipe(page, 10 * line)
        await page.wait_for_timeout(1500)
        went.append(before - await page.evaluate(at))
        if went[-1] > 17:
            break
    assert max(went) > 17  # clearly further than the ten of the finger

    sent, pass_on = [], dashboard.sessions.terminal_input
    dashboard.sessions.terminal_input = lambda key, data: (sent.append(data), pass_on(key, data))
    dashboard.sessions.terminal_input(session.id, b"full screen\r")
    await page.wait_for_timeout(300)
    sent.clear()
    await swipe(page, -10 * line, pause=0.1)
    await page.wait_for_timeout(200)
    steps = b"".join(sent).count(b"\x1b[<65;")
    # Claude Code moves three lines for a step that comes alone. The first one does, and on a slow
    # machine all of them may.
    assert 3 <= steps <= 8
    assert len(sent) < steps + 3
    sent.clear()
    for _ in range(3):  # each is less than the three lines that Claude Code moves at once
        await swipe(page, -2 * line, pause=0.1)
    await page.wait_for_timeout(200)
    assert b"".join(sent).count(b"\x1b[<65;") == 2


MARKED = "() => terminals.at(-1).getSelection()"


class Finger:
    """One finger on a terminal, which goes to cells instead of pixels."""

    def __init__(self, page, touch):
        self.page, self.touch, self.sent = page, touch, []

    async def cell(self, col, row):
        box, cols, rows = await self.page.evaluate(
            """() => { const box = document.querySelector('.xterm-screen').getBoundingClientRect();
              return [box.toJSON(), terminals.at(-1).cols, terminals.at(-1).rows]; }"""
        )
        x = box["x"] + (col + 0.5) * box["width"] / cols
        return x, box["y"] + (row + 0.5) * box["height"] / rows

    async def send(self, kind, *at):
        points = [{"x": at[0], "y": at[1]}] if at else []
        await self.touch.send(
            "Input.dispatchTouchEvent", {"type": f"touch{kind}", "touchPoints": points}
        )

    async def hold(self, col, row, *then):
        """Rest on a cell until it is marked, go on to others, and lift."""
        await self.send("Start", *await self.cell(col, row))
        await self.page.wait_for_timeout(550)
        for place in then:
            await self.send("Move", *await self.cell(*place))
        await self.send("End")

    async def write(self, text):
        await self.page.evaluate("t => new Promise((d) => terminals.at(-1).write(t, d))", text)


@pytest.fixture
async def finger(dashboard, screen):
    session = await start(dashboard)
    await until(lambda: asyncio.sleep(0, session.status == "idle"))
    page = await screen(412, 840, touch=True)
    await page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    await page.locator(".row").tap()
    await page.wait_for_selector(".xterm")
    await page.wait_for_timeout(400)
    finger = Finger(page, await page.context.new_cdp_session(page))
    finger.session, pass_on = session, dashboard.sessions.terminal_input
    dashboard.sessions.terminal_input = lambda key, data: (
        finger.sent.append(data),
        pass_on(key, data),
    )
    await finger.write("\x1b[2J\x1b[Hsee /home/me/a-file.txt (now)\r\nand \u4f60\u597d there\r\n")
    return finger


async def test_holding_a_finger_marks_a_word_to_copy(finger):
    page, bar = finger.page, finger.page.locator(".pick-bar")
    await finger.send("Start", *await finger.cell(8, 0))
    await page.wait_for_timeout(150)
    await finger.send("End")  # only a tap
    await page.wait_for_timeout(500)
    assert not await bar.is_visible() and await page.evaluate(MARKED) == ""
    await page.evaluate("document.activeElement.blur()")
    for col, row, word in ((8, 0, "/home/me/a-file.txt"), (26, 0, "now"), (5, 1, "\u4f60\u597d")):
        await finger.hold(col, row)
        assert await page.evaluate(MARKED) == word
        assert await bar.inner_text() == "Copy\nPaste"
    # All of a word that was too long for its line, from either part of it.
    cols = await page.evaluate("terminals.at(-1).cols")
    await finger.write("\x1b[12;1H" + "a" * (cols % 2 == 0) + "\u4f60" * cols)
    await finger.hold(5, 12)  # a wide character that did not fit leaves the last cell empty
    assert await page.evaluate(MARKED) == "a" * (cols % 2 == 0) + "\u4f60" * cols
    path = "/a-long-way" * 7
    await finger.write(f"\x1b[5;11H{path} end")
    for place in ((cols - 2, 4), (3, 5)):
        await finger.hold(*place)
        assert await page.evaluate(MARKED) == path
    await finger.write(f"\x1b[8;1H{'x' * cols}\x1b[9;1Hnext")  # which only touch each other
    await finger.hold(1, 8)
    assert await page.evaluate(MARKED) == "next"
    # Nothing went to the program, and the keyboard stays away.
    assert await page.evaluate("document.activeElement.tagName") == "BODY"
    assert not any(b"\x1b[<" in data for data in finger.sent)
    await finger.hold(8, 0)
    await bar.locator("text=Copy").tap()
    assert await page.evaluate("navigator.clipboard.readText()") == "/home/me/a-file.txt"
    assert not await bar.is_visible() and await page.evaluate(MARKED) == ""
    # A tap elsewhere only puts it away.
    await finger.hold(8, 0)
    await finger.send("Start", *await finger.cell(3, 9))
    await finger.send("End")
    await page.wait_for_timeout(100)
    assert not await bar.is_visible() and await page.evaluate(MARKED) == ""
    assert await page.evaluate("document.activeElement.tagName") == "BODY"


async def test_marked_text_can_be_made_longer_and_shorter(finger):
    page = finger.page
    await finger.hold(8, 0, (12, 0), (10, 1))
    assert await page.evaluate(MARKED) == "/home/me/a-file.txt (now)\nand \u4f60\u597d th"
    await finger.hold(26, 0, (1, 0))  # to the left the first word stays as well
    assert await page.evaluate(MARKED) == "ee /home/me/a-file.txt (now"

    async def drag(name, col, row):
        box = await page.locator(f".pick-handle.{name}").bounding_box()
        x, y = box["x"] + {"first": 34, "last": 10}[name], box["y"] + 11
        cells = {"first": (from_col, from_row), "last": (to_col, to_row)}[name]
        here, there = await finger.cell(*cells), await finger.cell(col, row)
        await finger.send("Start", x, y)
        await finger.send("Move", x + there[0] - here[0], y + there[1] - here[1])
        assert not await page.locator(".pick-bar").is_visible()
        await finger.send("End")
        assert await page.locator(".pick-bar").is_visible()

    await finger.hold(8, 0)
    (from_col, from_row), (to_col, to_row) = (4, 0), (22, 0)
    await drag("last", 8, 0)
    assert await page.evaluate(MARKED) == "/home"
    to_col = 8
    await drag("first", 0, 0)
    assert await page.evaluate(MARKED) == "see /home"
    from_col = 0
    await drag("first", 2, 1)  # past the other end, which stays where it is
    assert await page.evaluate(MARKED) == "/me/a-file.txt (now)\nand"
    await finger.hold(10, 1, (5, 1))  # to the second half of a wide character, which goes along
    assert await page.evaluate(MARKED) == "\u4f60\u597d there"
    # Both handles of a short word can be reached, also on the last line.
    rows = await page.evaluate("terminals.at(-1).rows")
    await finger.write(f"\x1b[{rows};5Hx")
    await finger.hold(4, rows - 1)
    assert await page.evaluate(MARKED) == "x"
    for name in ("first", "last"):
        dot = await page.locator(f".pick-handle.{name}").evaluate(
            """(node) => { const { x, y } = node.getBoundingClientRect();
              const middle = node.classList.contains('first') ? 34 : 10;
              return document.elementFromPoint(x + middle, y + 11) === node; }"""
        )
        assert dot, name


async def test_the_text_stands_still_while_it_is_marked(dashboard, finger):
    page = finger.page
    await finger.hold(8, 0)
    order = "(text) => terminals.at(-1).buffer.active.getLine(3).translateToString(true) === text"
    dashboard.output(finger.session.id, b"\x1b[4;1Hlater", 10**9)
    await page.wait_for_timeout(200)
    assert await page.evaluate(order, "")
    assert await page.evaluate(MARKED) == "/home/me/a-file.txt"
    await page.locator(".pick-bar >> text=Copy").tap()
    await page.wait_for_timeout(100)
    assert await page.evaluate(order, "later")
    # Too much of it ends the marking, and nothing is lost.
    await finger.hold(8, 0)
    for _ in range(9):
        dashboard.output(finger.session.id, b"\0" * 500_000, 10**9)
        await page.wait_for_timeout(60)  # or the server would take this screen for too slow
    dashboard.output(finger.session.id, b"\x1b[4;1H\x1b[Klast", 10**9)
    await until(lambda: page.evaluate(order, "last"))
    assert not await page.locator(".pick-bar").is_visible()
    # So does another size, after which the text is somewhere else.
    await finger.write("\x1b[2J\x1b[Hword")
    await finger.hold(1, 0)
    assert await page.locator(".pick-bar").is_visible()
    await page.set_viewport_size({"width": 412, "height": 500})
    await page.wait_for_timeout(200)
    assert not await page.locator(".pick-bar").is_visible()


async def test_pasting_without_a_keyboard(finger):
    page, session, bar = finger.page, finger.session, finger.page.locator(".pick-bar")
    await page.evaluate("navigator.clipboard.writeText('from elsewhere')")
    await finger.write("\x1b[?2004h")
    await finger.hold(5, 12)  # where there is no text
    assert await bar.inner_text() == "Paste"
    await bar.locator("text=Paste").tap()
    await until(lambda: asyncio.sleep(0, finger.sent))
    assert b"".join(finger.sent) == b"\x1b[200~from elsewhere\x1b[201~"  # and it is not sent off
    await page.evaluate("terminals.at(-1).input('\\r')")
    await until(lambda: asyncio.sleep(0, session.reply == "echo: from elsewhere"))
    await page.evaluate("navigator.clipboard.writeText('')")
    await finger.hold(5, 12)
    await bar.locator("text=Paste").tap()
    await page.wait_for_selector("text=There is no text to paste")


# A tap on an iPhone, as a user saw it: the keyboard goes away first, and only then comes the click,
# to whatever is under the finger by then. Neither happens when the page takes the touch for itself.
TAP = """(node) => {
  const { x, y, width, height } = node.getBoundingClientRect();
  const at = [x + width / 2, y + height / 2], on = document.elementFromPoint(...at);
  const touch = new Touch({ identifier: 1, target: on, clientX: at[0], clientY: at[1] });
  const all = { bubbles: true, cancelable: true };
  const send = (type, touches) => on.dispatchEvent(
    new TouchEvent(type, { ...all, touches, targetTouches: touches, changedTouches: [touch] }));
  on.dispatchEvent(new PointerEvent('pointerdown', { ...all, pointerType: 'touch' }));
  send('touchstart', [touch]);
  if (!send('touchend', [])) return;
  document.activeElement.blur();
  if (document.elementFromPoint(...at) === on) on.click();
}"""


async def test_pasting_with_the_keyboard_up(finger):
    page, bar = finger.page, finger.page.locator(".pick-bar")
    await page.evaluate("navigator.clipboard.writeText('from elsewhere')")
    await finger.write("\x1b[?2004h\x1b[?1004h")  # Claude Code wants to know about the focus
    typing = "document.activeElement === terminals.at(-1).textarea"
    for up in (True, False):
        await page.evaluate(f"terminals.at(-1).{'focus' if up else 'blur'}()")
        await page.wait_for_timeout(100)
        finger.sent.clear()
        await finger.hold(5, 12)
        assert await bar.inner_text() == "Paste"
        await bar.locator("text=Paste").evaluate(TAP)
        await page.wait_for_timeout(200)
        assert b"".join(finger.sent) == b"\x1b[200~from elsewhere\x1b[201~"
        assert await page.evaluate(typing) == up  # the keyboard stays as it was
        assert not await bar.is_visible()
    # The other two buttons as well. A finger that leaves one before it lifts does nothing.
    await finger.write("\x1b[2J\x1b[Hsee /home/me/a-file.txt")
    await page.evaluate("terminals.at(-1).focus()")
    await finger.hold(8, 0)
    box = await bar.locator("text=Copy").bounding_box()
    await page.evaluate(GLASS, ["start", [box["x"] + 9, box["y"] + 9]])
    await page.evaluate(GLASS, ["end", [200, 700]])
    assert await page.evaluate("navigator.clipboard.readText()") == "from elsewhere"
    await bar.locator("text=Copy").evaluate(TAP)
    await until(lambda: page.evaluate("navigator.clipboard.readText().then((t) => t[0] === '/')"))
    assert await page.evaluate("navigator.clipboard.readText()") == "/home/me/a-file.txt"
    assert await page.evaluate(typing)


async def test_marking_in_a_full_screen_program_and_past_the_edge(dashboard, finger):
    page = finger.page
    await finger.write("".join(f"line-{n}\r\n" for n in range(200)))
    rows = await page.evaluate("terminals.at(-1).rows")
    await finger.send("Start", *await finger.cell(2, 5))
    await page.wait_for_timeout(550)
    await finger.send("Move", *await finger.cell(2, 0))
    await page.wait_for_timeout(700)  # rests at the top, where older text comes in
    await finger.send("End")
    assert len((await page.evaluate(MARKED)).splitlines()) > 9
    await page.locator(".pick-bar >> text=Copy").tap()

    dashboard.sessions.terminal_input(finger.session.id, b"full screen\r")
    await page.wait_for_timeout(300)
    await finger.write(f"\x1b[2J\x1b[{rows // 2};1Hwords in here")
    finger.sent.clear()
    line = rows // 2 - 1
    await finger.hold(1, line, (7, line + 6), (7, line - 6), (7, line))
    assert await page.evaluate(MARKED) == "words in"
    assert finger.sent == []  # the program would take it for its own mouse


# Safari on an iPhone tells of the smallest movement, which Chromium keeps to itself. So these are
# made in the page. A touch belongs to what it started on, wherever it goes.
GLASS = """([kind, ...places]) => {
  if (kind === 'start') window.on = document.elementFromPoint(...places[0]);
  const changedTouches = places.map(([clientX, clientY], identifier) =>
    new Touch({ identifier, target: on, clientX, clientY }));
  const touches = ['end', 'cancel'].includes(kind) ? [] : changedTouches;
  return on.dispatchEvent(new TouchEvent(`touch${kind}`,
    { touches, targetTouches: touches, changedTouches, bubbles: true, cancelable: true }));
}"""


async def test_a_resting_finger_is_never_quite_still(finger):
    page, bar = finger.page, finger.page.locator(".pick-bar")
    await finger.write("".join(f"line-{n}\r\n" for n in range(200)))
    top = "terminals.at(-1).buffer.active.viewportY"
    before = await page.evaluate(top)

    async def rest(col, row, *then, wait=550):
        x, y = await finger.cell(col, row)
        await page.evaluate(GLASS, ["start", [x, y]])
        await page.wait_for_timeout(wait)
        for right, down in then:
            await page.evaluate(GLASS, ["move", [x + right, y + down]])
        return x, y

    # On the first line, where moving on would bring in older text.
    x, y = await rest(2, 0, (0, -1), (1, 0), (3, -2))
    await page.wait_for_timeout(300)
    await page.evaluate(GLASS, ["end", [x, y]])
    assert await page.evaluate(top) == before
    word = await page.evaluate(MARKED)
    assert word.startswith("line-") and "\n" not in word
    # A handle goes along that line without moving the text either.
    spot = await page.locator(".pick-handle.last").bounding_box()
    x, y = spot["x"] + 10, spot["y"] + 11
    await page.evaluate(GLASS, ["start", [x, y]])
    await page.evaluate(GLASS, ["move", [x - 18, y]])
    await page.wait_for_timeout(300)
    await page.evaluate(GLASS, ["end", [x - 18, y]])
    assert await page.evaluate(top) == before
    assert word.startswith(await page.evaluate(MARKED)) and word != await page.evaluate(MARKED)
    # Just over the end of a word is not beyond it yet.
    await finger.write("\x1b[7;1Hab(cd)")
    x, y = await rest(1, 6, (5, 0))
    await page.evaluate(GLASS, ["end", [x, y]])
    assert await page.evaluate(MARKED) == "ab"
    await finger.write("\x1b[7;1H\x1b[Kline-x")
    # Where there is no text there is none to copy, however far the finger goes.
    await page.evaluate("navigator.clipboard.writeText('kept')")
    for then in ((4, 0), (60, 0)):
        x, y = await rest(20, 5, then)
        await page.evaluate(GLASS, ["end", [x, y]])
        assert await bar.inner_text() == "Paste"
    # The word is the one that was touched, also when that tipped the text over to the next line.
    await page.locator("#toggle-sidebar").focus()
    for _ in range(12):
        x, y = await finger.cell(2, 8)
        under = await page.evaluate(
            "terminals.at(-1).buffer.active.getLine(terminals.at(-1).buffer.active.viewportY + 8)"
            ".translateToString(true)"
        )
        await page.evaluate(GLASS, ["start", [x, y]])
        await page.evaluate(GLASS, ["move", [x, y + 3]])
        await page.wait_for_timeout(500)
        await page.evaluate(GLASS, ["end", [x, y + 3]])
        assert await page.evaluate(MARKED) == under
    # Slowly scrolling is not resting, and neither are two fingers.
    x, y = await rest(2, 8, (0, 12), wait=0)
    for step in range(8):
        await page.evaluate(GLASS, ["move", [x, y + 12 + 2 * step]])
        await page.wait_for_timeout(80)
    await page.evaluate(GLASS, ["end", [x, y]])
    assert not await bar.is_visible()
    await page.evaluate(GLASS, ["start", [x, y], [x + 50, y]])
    await page.wait_for_timeout(550)
    await page.evaluate(GLASS, ["end", [x, y]])
    assert not await bar.is_visible() and await page.evaluate(MARKED) == ""
    # A call or the system's own gesture takes the touch away.
    await rest(2, 8)
    await page.evaluate(GLASS, ["cancel", [x, y]])
    assert await bar.is_visible()
    await page.evaluate(GLASS, ["start", [x, y]])
    await page.evaluate(GLASS, ["cancel", [x, y]])
    await page.wait_for_timeout(550)
    assert not await bar.is_visible()


LINES = """() => { const buffer = terminals.at(-1).buffer.active;
  const line = (_, i) => buffer.getLine(buffer.baseY + i).translateToString(true);
  return Array.from({ length: 14 }, line); }"""


@pytest.fixture(params=["lined", "coloured"])
async def box(request, dashboard, finger):
    """A session with a prompt that is drawn and changed like those of the CLIs."""
    pass_on = dashboard.sessions.terminal_input
    pass_on(finger.session.id, f"prompt box {request.param}\r".encode())
    await until(lambda: shows(finger.page, "Try something"))

    async def typed(text, *keys):
        old = b"\x1b[C" * 400 + b"\x7f" * 400
        pass_on(finger.session.id, old + text.encode() + b"".join(keys))
        await until(lambda: asyncio.sleep(0, finger.session.reply == text))
        await finger.page.wait_for_timeout(150)
        finger.sent.clear()

    finger.typed = typed
    return finger


async def shows(page, text):
    return text in "\n".join(await page.evaluate(LINES))


async def find(page, text):
    """The cell where a text starts on the screen."""
    lines = await page.evaluate(LINES)
    return next((line.index(text), row) for row, line in enumerate(lines) if text in line)


async def test_a_marked_part_of_the_prompt_can_be_cut(box):
    page, session, bar = box.page, box.session, box.page.locator(".pick-bar")
    cut = bar.locator("text=Cut")

    async def reply(text):
        await until(lambda: asyncio.sleep(0, session.reply == text))
        assert await page.evaluate("document.querySelector('.pick-bar').hidden")

    await box.typed("one two three four")
    col, row = await find(page, "two")
    await box.hold(col, row)
    assert await bar.inner_text() == "Cut\nCopy\nPaste"
    await cut.tap()
    await reply("one  three four")
    assert await page.evaluate("navigator.clipboard.readText()") == "two"
    # The cursor stays there, so typing goes on in that place. Also what is typed meanwhile.
    col, row = await find(page, "three")
    await box.hold(col, row)
    await cut.tap()
    await page.evaluate("terminals.at(-1).input('3')")
    await reply("one  3 four")
    # On an iPhone with the keyboard up, which stays.
    await page.evaluate("terminals.at(-1).focus()")
    col, row = await find(page, "four")
    await box.hold(col, row)
    await cut.evaluate(TAP)
    await reply("one  3 ")
    assert await page.evaluate("document.activeElement === terminals.at(-1).textarea")


@pytest.mark.parametrize("left", [0, 40, 400])
async def test_a_cut_goes_over_lines_from_wherever_the_cursor_is(box, left):
    page, session = box.page, box.session
    whole = (
        "please look at the file /home/me/some/very/long/path/that/never/ends/and/goes/on/on.txt"
        " and then\n\nfix 你好 what is wrong with it [Image #1] before you go on with the rest"
    )
    for first, last, gone in (
        ("look", "file", "look at the file"),
        ("file", "/on", None),
        ("then", "wrong", "then\n\nfix 你好 what is wrong"),
        ("好", "Image", "你好 what is wrong with it [Image #1]"),
        ("rest", "rest", "rest"),
        ("please", "please", "please"),
    ):
        await box.typed(whole, b"\x1b[D" * left)
        begin, end = await find(page, first), await find(page, last)
        await box.hold(*begin, (end[0] + 1, end[1]))
        await page.locator(".pick-bar >> text=Cut").tap()
        await until(lambda: asyncio.sleep(0, session.reply != whole))
        clip = await page.evaluate("navigator.clipboard.readText()")
        assert gone is None or clip.startswith(gone[: len(clip)]), (first, last, clip)
        assert whole.count(clip) == 1 and session.reply == whole.replace(clip, ""), (first, last)


async def test_a_cut_is_exact_where_the_screen_does_not_tell(box):
    """Two words that touch at the end of a line look like one that was too long for it."""
    page, session = box.page, box.session
    room = await page.evaluate("terminals.at(-1).cols") - 4
    first, second = "go " + "a" * (room - 3), "b" * 30
    for left in (0, 400):
        await box.typed(f"{first} {second} end", b"\x1b[D" * left)
        await box.hold(*await find(page, "bbb"))
        begin = await find(page, "bbb")
        await box.hold(begin[0] + 29, begin[1])  # held on the second line, which marks its word
        handle = await page.locator(".pick-handle.first").bounding_box()
        x, y = await box.cell(*begin)
        await box.send("Start", handle["x"] + 34, handle["y"] + 11)
        await box.send("Move", x, y + 14)
        await box.send("End")
        assert await page.evaluate(MARKED) == second
        await page.locator(".pick-bar >> text=Cut").tap()
        await until(lambda: asyncio.sleep(0, session.reply == f"{first}  end"))


async def test_how_each_cli_breaks_its_lines(dashboard, screen):
    """Drawn as measured in them, 50 columns wide. What was typed has to come out again."""
    rule = "\u2500" * 49
    path = "/home/me/some/very/long/path/that/never/"
    end = "it.txt and fix it"
    tail = f"ends/and/goes/on/and/on/and/on/notes-about-{end}"
    drawn = [
        (
            "claude",
            ["first line here", "second one is a bit longer than the first one", "and wraps"],
        ),
        ("claude", ["go /abcdefghijabcdefghijabcdefghijabcdefghijab", "cdefghijabcdefghij end"]),
        ("agy", ["open", "/abcdefghijabcdefghijabcdefghijabcdefghijabcdef", "ghijabcdefghij end"]),
        ("codex", [f"open {path}", tail.removesuffix(end), end]),
        ("codex", ["看看这个文件为什么不行看看这个文件为什么不行看", "看这个 file"]),
        ("codex", ["one paragraph", "", "and another"]),
        ("agy", ["aa bb cc dd ee ff gg hh ii jj kk ll mm nn oo pp", "/abcdefghij" * 4]),
        ("codex", ["please look at this and tell me what is new 看", "这个 file"]),
        ("codex", ["please look at this and tell me what is 说明", "README now"]),
        ("codex", ["please have a look at this and then at [Image", "#1] once more"]),
    ]
    typed = [
        "first line here\nsecond one is a bit longer than the first one and wraps",
        "go /abcdefghijabcdefghijabcdefghijabcdefghijabcdefghijabcdefghij end",
        "open /abcdefghijabcdefghijabcdefghijabcdefghijabcdefghijabcdefghij end",
        f"open {path}{tail}",
        "看看这个文件为什么不行看看这个文件为什么不行看看这个 file",
        "one paragraph\n\nand another",
        "aa bb cc dd ee ff gg hh ii jj kk ll mm nn oo pp " + "/abcdefghij" * 4,
        "please look at this and tell me what is new 看这个 file",
        "please look at this and tell me what is 说明README now",
        "please have a look at this and then at [Image #1] once more",
    ]
    page = await screen(1300, 800)
    for (cli, lines), text in zip(drawn, typed, strict=True):
        rows = [f"{'  ' if n else '> '}{line}" for n, line in enumerate(lines)]
        if cli == "codex":
            blue = [f"\x1b[44m\x1b[K{row}\x1b[0m" for row in ("", *rows, "")]
            shown = ["before", *blue, "  a footer", "  of two lines"]
        else:
            shown = ["before", rule, *rows, rule, "  a footer"]
        data = "\r\n".join(shown) + "\x1b[3;3H"  # the cursor in front of the first word
        found = await page.evaluate(
            """async ([cli, data]) => {
              const app = document.querySelector('script[type=module]').src;
              const { Prompt } = await import(app.replace('app.js', 'prompt.js'));
              const term = new window.Terminal({ cols: 50, rows: 20, allowProposedApi: true });
              await new Promise((done) => term.write(data, done));
              return new Prompt({ term, cli, asks: () => false }).read()?.text;
            }""",
            [cli, data],
        )
        assert found == text, cli


async def test_only_what_is_typed_can_be_cut(dashboard, box):
    page, session, bar = box.page, box.session, box.page.locator(".pick-bar")
    # Above and below the prompt, and what an empty one suggests.
    for text in ("answer", "hint", "something"):
        await box.hold(*await find(page, text))
        assert await bar.inner_text() == "Copy\nPaste", text
        await box.send("Start", *await box.cell(20, 25))  # puts it away, or it covers the next one
        await box.send("End")
    await box.typed("some words")
    col, row = await find(page, "words")
    top = (await find(page, "answer"))[1]
    await box.hold(col, row, (5, top))
    assert await bar.inner_text() == "Copy\nPaste"
    # Not while the session asks something, as the keys would answer it.
    pids = dict(dashboard.sessions.pids)
    dashboard.sessions.pids.clear()  # or its state is read from it again
    dashboard.sessions.set_status(session, "waiting")
    await page.wait_for_timeout(200)
    await box.hold(col, row)
    assert await bar.inner_text() == "Copy\nPaste"
    dashboard.sessions.set_status(session, "idle")
    dashboard.sessions.pids.update(pids)
    await page.wait_for_timeout(200)
    # Whatever changed the prompt since it was marked, then nothing is deleted.
    await box.hold(col, row)
    assert await bar.inner_text() == "Cut\nCopy\nPaste"
    data = (
        "\x1b[2J\x1b[H\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\r\n\u276f other words"
    )
    dashboard.output(session.id, data.encode(), 10**9)
    await page.wait_for_timeout(100)
    await bar.locator("text=Cut").tap()
    await page.wait_for_selector("text=Nothing was deleted")
    # Nor when the browser did not take the text.
    assert box.sent == []
    await box.typed("some words")
    await page.evaluate(
        "() => { navigator.clipboard.writeText = () => Promise.reject(new Error()); }"
    )
    await box.hold(*await find(page, "words"))
    await bar.locator("text=Cut").tap()
    await page.wait_for_selector("text=did not allow copying")
    await page.wait_for_timeout(200)
    assert box.sent == [] and session.reply == "some words"


# Holds back what goes to and from a terminal, always or now and then, and never out of order.
LAG = """window.lag = { up: 0, down: 0, stalls: 0 };
const Real = window.WebSocket;
window.WebSocket = class extends Real {
  later(which, stall, act) {
    const line = (this.lines ||= {})[which] ||= { due: 0, last: Promise.resolve() };
    line.due = Math.max(Date.now() + lag[which], line.due + stall);
    const { due } = line;
    line.last = line.last.then(async () => { // strictly in order, also within a millisecond
      while (Date.now() < due) await new Promise((done) => setTimeout(done, due - Date.now()));
      act();
    });
  }
  send(data) {
    if (!this.url.includes('/ws/terminal')) { super.send(data); return; }
    const deletes = typeof data !== 'string' && new Uint8Array(data).includes(127);
    if (lag.after && deletes) lag.down = lag.after;
    this.later('up', 0, () => super.send(data));
  }
  set onmessage(act) {
    super.onmessage = (event) => {
      if (!this.url.includes('/ws/terminal')) act(event);
      else {
        // Now and then, but not for each of many small pictures.
        const stall = Date.now() > (this.next || 0) && Math.random() < lag.stalls;
        if (stall) this.next = Date.now() + 2000;
        this.later('down', stall ? 250 : 0, () => act(event));
      }
    };
  }
};"""


async def far_away(dashboard, finger, kind, script=""):
    """The same kind of session as `box`, over a connection that can be slowed down."""
    page, pass_on = finger.page, dashboard.sessions.terminal_input
    pass_on(finger.session.id, f"prompt box {kind}\r".encode())
    await until(lambda: shows(page, "Try something"))
    await page.context.add_init_script(LAG + script)
    await page.reload()
    await page.wait_for_selector(".xterm")
    await page.wait_for_timeout(500)
    finger.touch = await page.context.new_cdp_session(page)

    async def typed(text, *keys, **lag):
        await page.evaluate("() => Object.assign(lag, { up: 0, down: 0, stalls: 0, after: 0 })")
        old = b"\x1b[C" * 400 + b"\x7f" * 400
        pass_on(finger.session.id, old + text.encode() + b"".join(keys))
        await until(lambda: asyncio.sleep(0, finger.session.reply == text))
        await page.wait_for_timeout(250)
        finger.sent.clear()
        await page.evaluate("(now) => Object.assign(lag, now)", lag)

    async def cut(word, wait=True):
        await page.evaluate("() => document.querySelectorAll('.toast').forEach((t) => t.remove())")
        await finger.hold(*await find(page, word))
        button = page.locator(".pick-bar >> text=Cut")
        if not await button.is_visible():
            return False
        await button.tap()
        if wait:
            await ended(page)
        return True

    finger.typed, finger.cut, finger.raw = typed, cut, lambda d: pass_on(finger.session.id, d)
    return finger


async def ended(page):
    """Wait until nothing is being cut any more, and what it sent has arrived."""
    await page.wait_for_selector(".screen:not([aria-busy])", timeout=20000)
    await page.wait_for_timeout(600)


@pytest.mark.parametrize("kind", ["lined", "lined slow"])
async def test_a_cut_over_a_bad_connection_is_right_or_does_nothing(dashboard, finger, kind):
    box = await far_away(dashboard, finger, kind)
    text = "one two three four five six seven eight nine ten eleven"
    cases = [({"up": 50, "down": 50}, b"", "two"), ({"up": 200, "down": 200}, b"", "nine")]
    cases += [({"stalls": 0.3}, b"\x1b[D" * left, word) for left, word in ((0, "six"), (54, "ten"))]
    for lag, keys, word in cases:
        await box.typed(text, keys, **lag)
        assert await box.cut(word)
        refused = await box.page.locator("text=Nothing was deleted").count()
        want = text if refused else text.replace(word, "")
        await until(lambda want=want: asyncio.sleep(0, box.session.reply == want))
        # Breaks alone are no reason to refuse. Two at a bad moment may be.
        assert not refused or lag.get("stalls")


async def test_one_cut_right_after_another(dashboard, finger):
    box = await far_away(dashboard, finger, "lined")
    text = "one two three four five six seven eight nine ten"
    await box.typed(text, up=150, down=150)
    assert await box.cut("nine", wait=False)
    assert not await box.cut("two", wait=False)  # the first one is still at work
    await ended(box.page)
    want = text.replace("nine", "")
    await until(lambda: asyncio.sleep(0, box.session.reply == want))
    assert await box.cut("two")
    await until(lambda: asyncio.sleep(0, box.session.reply == want.replace("two", "")))
    # Nor before the answer to the first one shows, when the prompt is really empty by now.
    await box.typed("hello", after=1500)
    assert await box.cut("hello", wait=False)
    await until(lambda: asyncio.sleep(0, any(b"\x7f" in data for data in box.sent)), 12)
    assert not await box.cut("hello", wait=False)
    await ended(box.page)
    assert b"\x7f" in box.sent[-1] and box.session.reply != "LEFT IN AN EMPTY PROMPT"


async def test_a_cut_after_the_last_word_of_a_line_was_cut(dashboard, finger):
    """The cursor is behind a space there, which is only seen as long as it is."""
    box = await far_away(dashboard, finger, "lined")
    await box.typed("please fix this now\nand then do that as well")
    assert await box.cut("now")
    await until(lambda: asyncio.sleep(0, box.session.reply.startswith("please fix this \n")))
    assert await box.cut("then")
    want = "please fix this \nand  do that as well"
    await until(lambda: asyncio.sleep(0, box.session.reply == want))


async def test_a_cut_ends_by_itself_and_says_when_it_did_not_work(dashboard, finger):
    box = await far_away(dashboard, finger, "lined")
    page, text = box.page, "one two three four"
    # The deletion gets lost on its way.
    await box.typed(text)
    await page.evaluate("""() => {
      const real = Object.getPrototypeOf(WebSocket.prototype);
      const { send } = real;
      real.send = function (data) {
        if (typeof data === 'string' || !new Uint8Array(data).includes(127)) send.call(this, data);
      };
      window.whole = () => { real.send = send; };
    }""")
    assert await box.cut("two")
    assert box.session.reply == text
    await page.wait_for_selector("text=check whether the marked text is gone")
    await page.evaluate("whole()")
    # The cursor never comes to rest.
    await page.evaluate("""() => {
      const buffer = terminals.at(-1).buffer.active;
      let on = 0;
      const place = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(buffer), 'cursorX').get;
      const now = () => place.call(buffer) - (on ^= 1);
      Object.defineProperty(Object.getPrototypeOf(buffer), 'cursorX', { get: now });
    }""")
    before = time.monotonic()
    assert await box.cut("three")
    await page.evaluate("terminals.at(-1).input('!')")
    await until(lambda: asyncio.sleep(0, b"!" in b"".join(box.sent)), 16)
    assert time.monotonic() - before < 18 and text.replace(" ", "") in box.session.reply.replace(
        " ", ""
    )


@pytest.mark.parametrize("wait", [0, 60, 120, 180, 300])
async def test_a_file_that_arrives_during_a_cut_loses_nothing(dashboard, finger, wait):
    box = await far_away(dashboard, finger, "lined")
    text = "one two three four"
    await box.typed(text, up=50, down=50)
    assert await box.cut("two", wait=False)
    await box.page.wait_for_timeout(wait)
    box.raw(b"[Image #1]")  # typed by the server, or on another screen
    await ended(box.page)
    refused = await box.page.locator("text=Nothing was deleted").count()
    want = text if refused else text.replace("two", "")
    left = lambda: box.session.reply.replace("[Image #1]", "", 1)  # noqa: E731
    await until(lambda: asyncio.sleep(0, "[Image #1]" in box.session.reply and left() == want))


async def test_a_chip_over_two_lines_is_one_step(dashboard, finger):
    box = await far_away(dashboard, finger, "lined split")
    room = await box.page.evaluate("terminals.at(-1).cols") - 4
    head = "keep all of these words "
    head += "x" * (room - len(head) - 8) + " "
    for left in (0, 60):
        await box.typed(f"{head}[Image #1] and more", b"\x1b[D" * left)
        begin, end = await find(box.page, "[Image"), await find(box.page, "more")
        await box.hold(*begin, (end[0] + 3, end[1]))
        await box.page.locator(".pick-bar >> text=Cut").tap()
        await ended(box.page)
        assert await box.page.evaluate("navigator.clipboard.readText()") == "[Image #1] and more"
        await until(lambda: asyncio.sleep(0, box.session.reply == head))


async def test_a_browser_that_never_answers_does_not_keep_the_typing(dashboard, finger):
    box = await far_away(dashboard, finger, "lined")
    await box.typed("one two three")
    await box.page.evaluate(
        "() => { navigator.clipboard.writeText = () => new Promise(() => {}); }"
    )
    assert await box.cut("two", wait=False)
    await box.page.evaluate("terminals.at(-1).input('!')")
    await until(lambda: asyncio.sleep(0, box.session.reply == "one two three!"), 8)


IPHONE = """
Object.defineProperty(navigator, 'platform', { get: () => 'iPhone' });
Object.defineProperty(navigator, 'maxTouchPoints', { get: () => 5 });"""
# Chinese input as WebKit tells of it. Letters are taken back with an event that also deletes.
PINYIN = (
    IPHONE
    + """
window.ime = {
  letters: 0,
  get field() { return document.querySelector('.xterm-helper-textarea'); },
  tell(type, inputType, data) {
    const Kind = type === 'input' ? InputEvent : CompositionEvent;
    const event = new Kind(type, { data, bubbles: true });
    Object.defineProperty(event, 'inputType', { value: inputType }); // Chromium has fewer of these
    this.field.dispatchEvent(event);
  },
  key(key) {
    const init = { key, keyCode: 229, bubbles: true, cancelable: true };
    this.field.dispatchEvent(new KeyboardEvent('keydown', init));
  },
  put(text) {
    const end = this.field.selectionStart;
    this.field.setRangeText(text, end - this.letters, end, 'end');
    this.letters = text.length;
  },
  write(text) {
    if (!this.letters) this.tell('compositionstart');
    this.put(text);
    this.tell('compositionupdate', '', text);
    this.tell('input', 'insertCompositionText', text);
  },
  choose(text) {
    this.put('');
    this.tell('input', 'deleteCompositionText');
    this.put(text);
    this.letters = 0;
    this.tell('input', 'insertFromComposition', text);
    this.tell('compositionend', '', text);
  },
};"""
)


async def test_chinese_input_on_an_iphone_deletes_only_its_own_letters(dashboard, finger):
    box = await far_away(dashboard, finger, "lined", PINYIN)
    page = box.page
    await page.evaluate("terminals.at(-1).focus()")
    for steps, added in (
        (["key('n')", "write('n')", "write('ni')", "choose('你')"], "你"),
        (
            ["write('n')", "write('nihap')", "key('Backspace')", "write('niha')", "choose('你好')"],
            "你好",
        ),
        (["write('n')", "key('Backspace')", "choose('')"], ""),
    ):
        await box.typed("one two ")
        # Where the caret of the hidden field was left does not matter.
        await page.evaluate(f"{FIELD}.setSelectionRange(700, 700)")
        await page.evaluate("ime.key('Shift')")
        for step in steps:
            await page.evaluate(f"ime.{step}")
            await page.wait_for_timeout(30)
        await page.wait_for_timeout(400)
        wanted = f"one two {added}"
        await until(lambda wanted=wanted: asyncio.sleep(0, box.session.reply == wanted))
        await page.wait_for_timeout(900)  # the reply is read every 0.8 seconds
        assert box.session.reply == wanted, steps


async def test_the_delete_key_of_an_iphone_is_a_key_like_any_other(dashboard, finger):
    box = await far_away(dashboard, finger, "lined", IPHONE)
    page = box.page
    await page.evaluate("terminals.at(-1).focus()")
    await box.typed("one two")
    await page.evaluate(f"{FIELD}.setSelectionRange(0, 0)")
    await page.locator("#keys >> text=Ctrl").tap()
    await page.keyboard.press("Backspace")
    await page.keyboard.type("c")  # Ctrl was for the key before
    await until(lambda: asyncio.sleep(0, box.session.reply == "one twc"))
    # A tap on the terminal is not the key that Ctrl is for.
    await page.locator("#keys >> text=Ctrl").tap()
    await page.evaluate("terminals.at(-1).input('\\x1b[I')")
    await page.keyboard.type("u")
    await until(lambda: asyncio.sleep(0, b"\x15" in box.sent))
    await page.wait_for_timeout(2100)
    # At the start there is nothing to delete. The server would take the prompt for empty.
    await box.typed("one two", b"\x1b[D" * 7)
    for _ in range(9):
        await page.keyboard.down("Backspace")
    await page.keyboard.up("Backspace")
    await page.wait_for_timeout(150)
    assert box.sent == [] and dashboard.sessions.typed[box.session.id] >= 7
    # Except what was only just typed there, and does not show yet.
    await page.evaluate("() => Object.assign(lag, { up: 150, down: 150 })")
    await page.keyboard.type("a")
    await page.keyboard.press("Backspace")
    await until(lambda: asyncio.sleep(0, b"".join(box.sent) == b"a\x7f"))


FIELD = "document.querySelector('.xterm-helper-textarea')"


async def test_a_held_delete_key_goes_on_on_an_iphone(box):
    page, session = box.page, box.session
    # Elsewhere nothing changes: the key goes to the terminal alone, and repeats by itself.
    await box.typed("one two three")
    await page.evaluate("terminals.at(-1).focus()")
    await page.keyboard.press("Backspace")
    await until(lambda: asyncio.sleep(0, session.reply == "one two thre"))
    assert await page.evaluate(f"{FIELD}.value") == ""

    await page.context.add_init_script("""
      Object.defineProperty(navigator, 'platform', { get: () => 'iPhone' });
      Object.defineProperty(navigator, 'maxTouchPoints', { get: () => 5 });
      window.kept = [];
      addEventListener('keydown', (event) => {
        setTimeout(() => kept.push(event.defaultPrevented));
      }, true);
    """)
    await page.reload()
    await page.wait_for_selector(".xterm")
    await page.wait_for_timeout(500)
    await page.evaluate("terminals.at(-1).focus()")
    await page.wait_for_timeout(50)
    full = await page.evaluate(f"{FIELD}.value")
    assert len(full) > 500 and not full.endswith(" ")  # there is always something to delete
    await box.typed("one two three four")
    for _ in range(3):  # held, so that it only comes down again and again
        await page.keyboard.down("Backspace")
    await until(lambda: asyncio.sleep(0, session.reply == "one two three f"))
    assert b"".join(box.sent) == b"\x7f" * 3
    # The iPhone goes on only when it is let to change its text field.
    assert await page.evaluate("kept") == [False] * 3
    assert await page.evaluate(f"{FIELD}.value.length") == len(full) - 3

    # After a while it takes whole words, without a key.
    async def takes(count, kind="deleteWordBackward"):
        box.sent.clear()
        await page.evaluate(
            f"""([count, inputType]) => {{ const field = {FIELD};
              field.value = field.value.slice(0, field.value.length - count);
              field.dispatchEvent(new InputEvent('input', {{ inputType, bubbles: true }})); }}""",
            [count, kind],
        )
        await page.wait_for_timeout(100)
        return b"".join(box.sent)

    assert await takes(6) == b"\x7f" * 6
    await until(lambda: asyncio.sleep(0, session.reply == "one two t"))
    await takes(await page.evaluate(f"{FIELD}.value.length") - 5, "deleteContentForward")
    assert await page.evaluate(f"{FIELD}.value") == full  # it never runs out
    # Dictation takes text back in the same way, but nobody pressed the key then.
    await page.keyboard.up("Backspace")
    await page.wait_for_timeout(1600)
    assert await takes(6) == b""
    # Everything else is typed as before.
    await box.typed("x")
    await page.keyboard.type("yz")
    await until(lambda: asyncio.sleep(0, session.reply == "xyz"))
    assert b"".join(box.sent) == b"yz"


@pytest.mark.parametrize("platform", ["iPhone", "Linux armv8l"])
async def test_the_delete_key_takes_what_is_marked(box, platform):
    page, session = box.page, box.session
    await page.context.add_init_script(
        f"Object.defineProperty(navigator, 'platform', {{ get: () => '{platform}' }});"
        "Object.defineProperty(navigator, 'maxTouchPoints', { get: () => 5 });"
    )
    await page.reload()
    await page.wait_for_selector(".xterm")
    await page.wait_for_timeout(500)
    await page.evaluate("terminals.at(-1).focus()")
    await page.evaluate("navigator.clipboard.writeText('kept')")
    await box.typed("one two three")
    await box.hold(*await find(page, "two"))
    await page.keyboard.press("Backspace")
    await until(lambda: asyncio.sleep(0, session.reply == "one  three"))
    assert await page.evaluate("navigator.clipboard.readText()") == "kept"
    await page.wait_for_timeout(100)
    await page.keyboard.press("Backspace")  # from here on one at a time again
    await until(lambda: asyncio.sleep(0, session.reply == "one three"))
    # Only spaces are nothing that could be found again. Then it takes one, as always.
    await box.typed("some        words")
    col, row = await find(page, "    words")
    await box.hold(col - 1, row, (col + 2, row))
    assert not await page.locator(".pick-bar >> text=Cut").is_visible()
    await page.keyboard.press("Backspace")
    await until(lambda: asyncio.sleep(0, session.reply == "some        word"))
    await box.typed("one three", b"\x1b[D" * 6)
    # Marked anywhere else, it only does what it always does.
    await box.hold(*await find(page, "answer"))
    await page.keyboard.press("Backspace")
    await until(lambda: asyncio.sleep(0, session.reply == "on three"))
    assert not await page.locator(".pick-bar").is_visible()


async def test_whatever_else_happens_ends_the_marking(dashboard, finger):
    page, bar = finger.page, finger.page.locator(".pick-bar")
    await page.evaluate("navigator.clipboard.writeText('kept')")
    line = "() => terminals.at(-1).buffer.active.getLine(3).translateToString(true)"

    async def gone():
        await page.wait_for_timeout(60)
        text = f"{len(finger.sent)}-{time.time()}"
        dashboard.output(finger.session.id, f"\x1b[4;1H\x1b[K{text}".encode(), 10**9)
        await until(lambda: equal(line, text))  # so the output goes on
        assert not await bar.is_visible() and await page.evaluate(MARKED) == ""
        assert not await page.locator(".pick-handle.last").is_visible()

    async def equal(script, value):
        return await page.evaluate(script) == value

    for col, row in ((8, 0), (5, 12)):  # with a word marked, and only to paste
        await finger.hold(col, row)
        await page.evaluate("terminals.at(-1).input('a')")
        await gone()
        await finger.hold(col, row)
        await page.locator("#keys >> text=Esc").tap()
        await gone()
    assert await page.evaluate("navigator.clipboard.readText()") == "kept"
    await finger.hold(8, 0)
    await page.evaluate("terminals.at(-1).focus()")
    await page.keyboard.press("Control+c")
    await gone()
    assert await page.evaluate("navigator.clipboard.readText()") == "/home/me/a-file.txt"
    # The sidebar covers it, and another page puts it away.
    await finger.hold(8, 0)
    place = await bar.bounding_box()
    await page.click("#toggle-sidebar")
    await page.wait_for_timeout(300)
    on = "([x, y]) => Boolean(document.elementFromPoint(x, y).closest('#sidebar'))"
    assert await page.evaluate(on, [place["x"] + 5, place["y"] + 5])
    await page.click(".side-foot [data-opens=usage]")
    assert await view(page) == "usage"
    await page.click("#back")
    await gone()
    # A new connection draws everything again.
    for col, row in ((8, 0), (5, 12)):
        await finger.write("\x1b[2J\x1b[Hsee /home/me/a-file.txt")
        await finger.hold(col, row)
        for viewer in list(dashboard.viewers[finger.session.id]):
            viewer.queue.put_nowait(None)
        await until(lambda: equal("document.querySelector('.pick-bar').hidden", True))
        await page.wait_for_timeout(700)
    # The session ends while the finger still rests at the edge.
    await finger.write("".join(f"line-{n}\r\n" for n in range(200)))
    await finger.send("Start", *await finger.cell(2, 9))
    await page.wait_for_timeout(550)
    await finger.send("Move", *await finger.cell(2, 0))
    await dashboard.sessions.stop(finger.session.id)
    await page.wait_for_selector(".transcript, .notice")
    await page.wait_for_timeout(300)  # an error in the page fails this test
    await finger.send("End")


async def test_pasting_waits_for_the_connection(dashboard, finger):
    page = finger.page
    await page.evaluate("navigator.clipboard.writeText('late')")
    await finger.hold(5, 12)
    for viewer in list(dashboard.viewers[finger.session.id]):
        viewer.queue.put_nowait(None)  # coming back from another app often finds it closed
    await page.evaluate("document.querySelector('.pick-bar button:last-child').click()")
    await until(lambda: asyncio.sleep(0, b"late" in b"".join(finger.sent)))


async def test_the_bar_is_where_the_keyboard_leaves_room(finger):
    page = finger.page
    await page.evaluate("""() => {
      Object.defineProperty(window, 'visualViewport', { value: Object.assign(new EventTarget(),
        { offsetTop: 200, offsetLeft: 0, width: 412, height: 300 }) });
    }""")
    await finger.write("\x1b[2J\x1b[14;4Hword")
    await finger.hold(4, 13)
    await page.evaluate("visualViewport.dispatchEvent(new Event('scroll'))")
    box = await page.locator(".pick-bar").bounding_box()
    assert box["y"] >= 200 and box["y"] + box["height"] <= 500


async def test_opening_a_page_while_the_text_still_rolls(dashboard, screen):
    session = await start(dashboard)
    page = await screen(412, 840, touch=True)
    await page.locator(".row").tap()
    await page.wait_for_selector(".xterm")
    dashboard.sessions.terminal_input(session.id, b"full screen\r")
    await page.wait_for_timeout(400)
    await swipe(page, 250)
    await page.locator("#strip").tap()
    async with asyncio.timeout(5):  # it once froze for good, scrolling a terminal without a height
        assert await view(page) == "usage"
        await page.wait_for_timeout(1000)
        await page.locator("#strip").tap()
        assert await view(page) == "sessions"


async def test_every_button_has_a_name(dashboard, screen):
    session = await start(dashboard)
    page = await screen(1300, 800)
    await page.click(".row")
    nameless = """() => [...document.querySelectorAll('button')]
      .filter((button) => !(button.ariaLabel || button.textContent).trim())
      .map((button) => button.outerHTML)"""
    assert await page.evaluate(nameless) == []
    talk = page.locator(".talk-button")
    assert await talk.get_attribute("aria-label") == "Dictate a prompt"
    dashboard.publish({"type": "voice", "listening": [session.id]})
    await page.wait_for_selector(".talk-button.on .square")
    assert await talk.get_attribute("aria-label") == "Stop listening"
    for name in ("usage", "archive", "settings"):
        await page.click(f".side-foot [data-opens={name}]")
        await page.wait_for_timeout(100)
        assert await page.evaluate(nameless) == []


async def test_the_usage_page_keeps_its_order(dashboard, screen):
    page = await screen(1300, 800)
    names = ["Other models", "Gemini models"]
    limits = [{"group": n, "window": "Weekly", "used": 5, "resets_at": None} for n in names]
    for order in (limits, limits[::-1]):
        dashboard.usage.record("agy", order)
        await page.click(".side-foot [data-opens=usage]")
        await page.wait_for_timeout(200)
        shown = await page.locator(".plan-card.cli-agy .label").all_inner_texts()
        assert shown == ["Gemini models", "Other models"]
        await page.click(".side-foot [data-opens=usage]")


async def test_the_bar_is_full_at_the_handoff(dashboard, screen):
    session = await start(dashboard, context_tokens=400_000, context_limit=1_000_000)
    page = await screen(1300, 800)
    await page.click(".row")
    meter = page.locator(".context")
    assert await meter.inner_text() == "50%"  # 40% used, and the handoff is at 80%
    # A new handoff point, set in another browser.
    await dashboard.client.put("/api/settings", json={"handoff_percent": 40})

    async def full():
        return await meter.inner_text() in ("100%", "Handoff due")

    await until(full)
    await dashboard.client.put("/api/settings", json={"handoff_percent": 80})
    session.auto_handoff = False
    dashboard.publish({"type": "refresh"})

    async def whole():
        return await meter.inner_text() == "40%"

    await until(whole)  # of the whole window, once it is no longer due


TABS = """() => [...document.querySelectorAll('.tab-group')].map(group => [
  group.querySelector('.tab-project').innerText.replace(/\\s+/g, ' ').trim(),
  ...[...group.querySelectorAll('.tab .pick')].map(tab =>
    (tab.ariaSelected === 'true' ? '*' : '') + tab.innerText.trim())])"""


async def tabs(page, *wanted):
    """The page draws with the next frame, so this waits for what it should show."""

    async def right():
        return await page.evaluate(TABS) == list(wanted)

    try:
        await until(right)
    except TimeoutError:
        assert await page.evaluate(TABS) == list(wanted)


@pytest.fixture
async def two_projects(dashboard):
    """Four sessions, by title. Both projects are in the same folder, like those of a course."""
    root = dashboard.tmp / "projects"
    for name in ("course/Maths", "course/Physics"):
        (root / name / ".git").mkdir(parents=True)
    paths = {project["name"]: project["path"] for project in dashboard.projects.list()}
    made = {}
    for title, name in (
        ("n1", "course/Physics"),
        ("d1", "course/Maths"),
        ("q1", "Quick sessions"),
        ("d2", "course/Maths"),
        ("n2", "course/Physics"),
    ):
        made[title] = await start(dashboard, title=title, project=paths[name])
    return made


async def test_tabs_are_folded_by_project(dashboard, screen, two_projects):
    page = await screen(1300, 800)
    for title in ("n1", "d1", "q1", "d2", "n2", "d1"):
        await page.click(f".row[title={title}]")
    # In the order of the sidebar. Only the project that is being looked at shows its tabs.
    await tabs(page, ["Maths", "*d1", "d2"], ["Physics 2"], ["Quick sessions 1"])
    # Another project opens with what was last looked at there.
    await page.click(".tab-project >> text=Physics")
    physics = [["Maths 2"], ["Physics", "n1", "*n2"], ["Quick sessions 1"]]
    await tabs(page, *physics)
    await page.click(".tab >> text=n1")
    await page.click(".tab-project >> text=Maths")
    await tabs(page, ["Maths", "*d1", "d2"], ["Physics 2"], ["Quick sessions 1"])
    # That is still known when the page is loaded again.
    await page.reload()
    await page.click(".tab-project >> text=Physics")
    await tabs(page, ["Maths 2"], ["Physics", "*n1", "n2"], ["Quick sessions 1"])
    # Pressed again, it folds, and the session stays on screen until another one is opened.
    await page.click(".tab-project >> text=Physics")
    await tabs(page, ["Maths 2"], ["Physics 2"], ["Quick sessions 1"])
    assert await page.inner_text(".pane-head .title") == "n1"
    await page.click(".tab-project >> text=Physics")
    await tabs(page, ["Maths 2"], ["Physics", "*n1", "n2"], ["Quick sessions 1"])
    await page.click(".tab-project >> text=Physics")
    await page.click(".row[title=n2]")
    await tabs(page, *physics)


async def test_a_folded_project_shows_that_it_needs_someone(dashboard, screen, two_projects):
    page = await screen(1300, 800)
    for title in ("n1", "d1"):
        await page.click(f".row[title={title}]")
    name = page.locator(".tab-project", has_text="Physics").locator("span").first
    assert await name.get_attribute("class") is None
    dashboard.sessions.clis["claude"].poll = lambda *_: Reading()  # only this one asks something
    dashboard.sessions.set_status(two_projects["n1"], "waiting")
    await page.locator(".tab-project .needs", has_text="Physics").wait_for()


async def test_closing_a_tab_stays_in_its_project(dashboard, screen, two_projects):
    page = await screen(1300, 800)
    for title in ("d1", "n1", "d2", "q1", "d2", "n2"):
        await page.click(f".row[title={title}]")
    await page.click("[aria-label='Close tab n2']")
    await tabs(page, ["Maths 2"], ["Physics", "*n1"], ["Quick sessions 1"])
    # Nothing is left there, so it goes on with what was looked at before.
    await page.click("[aria-label='Close tab n1']")
    await tabs(page, ["Maths", "d1", "*d2"], ["Quick sessions 1"])
    await page.click("[aria-label='Close tab d1']")
    await tabs(page, ["Maths", "*d2"], ["Quick sessions 1"])


async def test_two_projects_side_by_side_both_show_their_tabs(dashboard, screen, two_projects):
    page = await screen(1300, 800)
    ids = {title: session.id for title, session in two_projects.items()}
    layout = {"tabs": [ids["n1"], ids["d1"], ids["q1"]], "panes": [ids["n1"], ids["d1"]]}
    await page.evaluate("l => localStorage.setItem('dashboard:layout', JSON.stringify(l))", layout)
    await page.reload()
    await page.wait_for_selector(".tab-group")
    await tabs(page, ["Maths", "*d1"], ["Physics", "*n1"], ["Quick sessions 1"])
    await page.click(".tab-project >> text=Maths")  # each can be folded for itself
    await tabs(page, ["Maths 1"], ["Physics", "*n1"], ["Quick sessions 1"])


async def test_a_handoff_keeps_the_place_among_the_tabs(dashboard, screen, two_projects):
    page = await screen(1300, 800)
    for title in ("d1", "d2", "d1", "n1"):
        await page.click(f".row[title={title}]")
    old = two_projects["d1"]
    await dashboard.sessions.ask_for_handoff(old)
    new = await dashboard.sessions.complete_handoff(old, "go on")
    await page.locator(f".row.open[title={new.title}]").first.wait_for()
    await page.click(".tab-project >> text=Maths")
    await tabs(page, ["Maths", "*d1", "d2"], ["Physics 1"])
    layout = await page.evaluate("() => JSON.parse(localStorage.getItem('dashboard:layout'))")
    assert layout["panes"] == [new.id] and old.id not in layout["tabs"] + layout["recent"]


HUES = """() => Object.fromEntries([...document.querySelectorAll('.tab-group')].map(group => [
  group.querySelector('.tab-project span').innerText,
  [...group.classList].find(name => name.startsWith('hue-'))]))"""


async def test_every_project_has_an_outline_of_its_own(dashboard, screen, two_projects):
    page = await screen(1300, 800)
    await page.click(".row[title=n1]")
    await page.click("[aria-label='Close tab n1']")
    for title in ("d1", "n1", "q1"):  # a colour is taken also while its project has no tab
        await page.click(f".row[title={title}]")
    first = await page.evaluate(HUES)
    assert first == {"Physics": "hue-0", "Maths": "hue-1", "Quick sessions": "hue-none"}
    edges = [
        await group.evaluate("node => getComputedStyle(node).borderTopColor")
        for group in await page.locator(".tab-group").all()
    ]
    assert len(set(edges)) == 3
    # It keeps its colour, also when all its tabs were closed and the page was loaded again.
    await page.click(".tab-project >> text=Physics")
    await page.click("[aria-label='Close tab n1']")
    await page.reload()
    await page.click(".row[title=n2]")
    assert await page.evaluate(HUES) == first


async def test_colours_are_only_shared_when_none_is_left(dashboard, screen):
    names = [f"p{number}" for number in range(9)]
    for name in names:
        folder = dashboard.tmp / "projects" / name
        folder.mkdir()
        await start(dashboard, title=name, project=str(folder))
    page = await screen(1300, 800)
    for name in names[:8]:
        await page.click(f".row[title={name}]")
    hues = await page.evaluate(HUES)
    assert sorted(hues.values()) == [f"hue-{number}" for number in range(8)]
    # The ninth takes the colour of one that has no tab now.
    await page.click(".tab-project >> text=p3")
    await page.click("[aria-label='Close tab p3']")
    await page.click(".row[title=p8]")
    assert (await page.evaluate(HUES))["p8"] == hues["p3"]


async def test_tabs_shrink_to_fit(dashboard, screen, two_projects):
    page = await screen(1300, 800)
    for title in ("q1", "n1", "d1"):
        await page.click(f".row[title={title}]")
    sizes = """() => { const width = node => Math.round(node.getBoundingClientRect().width);
      const bar = document.querySelector('#tabs');
      return {
        over: bar.scrollWidth - bar.clientWidth,
        cut: [...document.querySelectorAll('.tab-project')]
          .some(node => node.scrollWidth > node.clientWidth),
        tabs: [...document.querySelectorAll('.tab')].map(width),
        closing: [...document.querySelectorAll('.tab .close')].filter(width).length,
      }; }"""
    room = await page.evaluate(sizes)
    assert (room["over"], room["cut"], room["closing"]) == (0, False, 1)
    assert abs(room["tabs"][0] - 200) <= 2
    maths = two_projects["d1"].project
    for number in range(6):
        await start(dashboard, title=f"More work {number}", project=maths)
        await page.click(f".row[title='More work {number}']")
    full = await page.evaluate(sizes)
    assert (full["over"], full["cut"]) == (0, False)
    *others, shown = full["tabs"]  # the one that was opened last
    assert max(others) - min(others) <= 2 and max(others) < 110 and shown >= 116
    assert full["closing"] == 1  # only on the one that has room for it
    # With no room left, the bar scrolls, and what is opened comes into view.
    await page.set_viewport_size({"width": 900, "height": 800})
    tight = await page.evaluate(sizes)
    assert tight["over"] > 0 and not tight["cut"] and min(tight["tabs"]) >= 50
    await page.evaluate("document.querySelector('#tabs').scrollLeft = 0")
    await page.hover(".tab-project")
    await page.mouse.wheel(0, 4000)
    place = "() => document.querySelector('#tabs').scrollLeft"
    await until(lambda: page.evaluate(place))
    await page.click(".row[title=d1]")  # the first one, which is out of sight now
    bar = await page.locator("#tabs").bounding_box()
    box = await page.locator(".tab.shown").bounding_box()
    # Scrolling goes by whole pixels.
    assert box["x"] >= bar["x"] - 1 and box["x"] + box["width"] <= bar["x"] + bar["width"] + 1


async def test_projects_of_the_same_name_are_told_apart(dashboard, screen):
    root = dashboard.tmp / "projects"
    for name in ("one/app", "two/app"):
        (root / name / ".git").mkdir(parents=True)
    for title, name in (("a", "one/app"), ("b", "two/app")):
        await start(dashboard, title=title, project=str(root / name))
    page = await screen(1300, 800)
    await page.click(".row[title=a]")
    await tabs(page, ["app", "*a"])
    await page.click(".row[title=b]")
    await tabs(page, ["one/app 1"], ["two/app", "*b"])


async def test_it_shows_that_a_handoff_waits_for_subagents(dashboard, screen):
    session = await start(dashboard, context_tokens=850_000, context_limit=1_000_000)
    page = await screen(1300, 800)
    await page.click(".row")
    for number, text in ((2, "Handoff waits for 2 subagents"), (1, "Handoff waits for 1 subagent")):
        dashboard.sessions.clis["claude"].subagents = number
        await page.locator(".context", has_text=re.compile(f"{text}$")).wait_for()
    assert session.handoff == "asked"


async def test_a_phone_and_a_computer_show_the_same_session(dashboard, screen):
    session = await start(dashboard)
    computer, phone = await screen(1300, 800), await screen(412, 840, touch=True)
    await computer.click(".row")
    await computer.wait_for_function("window.terminals.length && document.querySelector('.xterm')")
    await computer.wait_for_timeout(300)
    wide = (await computer.evaluate(READ))[0]
    await phone.locator(".row").tap()
    await phone.wait_for_timeout(400)
    small = (await phone.evaluate(READ))[0]
    assert small < wide and (await computer.evaluate(READ))[0] == small
    # The computer's terminal still has the focus. Pressing it is enough to get its size back.
    await computer.click(".screen", position={"x": 60, "y": 60})
    async with asyncio.timeout(3):
        while (await phone.evaluate(READ))[0] != wide:
            await asyncio.sleep(0.02)
    assert dashboard.sessions.shapes[session.id][1] == wide
