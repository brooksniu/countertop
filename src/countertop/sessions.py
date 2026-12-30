"""Sessions: starting them, following their state, calls between CLIs, and handoffs."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import secrets
import shutil
import signal
import time
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, fields
from pathlib import Path

from .arguments import UUID, Arguments, understand
from .clis import (
    CLIS,
    NAMELESS,
    Model,
    Past,
    Reading,
    Spec,
    end_leftovers,
    family,
    flatten,
    launched,
    process_tree,
    split_effort,
)
from .config import MICROPHONE_PORT, PORT, STATE_DIR, Store
from .files import Upload, Uploads
from .hostlink import HostError, HostLink
from .projects import MEMORY, Projects

log = logging.getLogger("countertop.sessions")

RUNNING = ("starting", "working", "idle", "waiting")
STARTING_GRACE = 8.0  # seconds before a silent start is taken as a question on screen
USUAL_SHAPE = (40, 120)
WORDS = r"[a-z]+|\d+(?:\.\d+)*"
IN_BACKGROUND = (
    "Its terminal is closed, but Claude Code still runs it in the background."
    " Resume stops it there and continues here."
)
PICTURES = {".png", ".jpg", ".jpeg", ".gif", ".webp"}  # what the CLIs show as a picture
NO_DOCS = (
    "One exception to the above: this session belongs to no project, so there are no docs. Do not"
    " update or create any files for the handoff, and put everything into the resume prompt."
)
IN_THE_MIDDLE = (
    "This may reach you in the middle of your work, because waiting for its end could fill up the"
    " context window. Finish the step you are on and leave the rest to the next session."
)
OWN_SUBAGENTS = (
    "Subagents that you started yourself end with this session, and what they found would be lost."
    " If any still run, start no new ones and let them finish. Update the docs meanwhile. To wait,"
    " use your tool for that if you have one, or just end your turn, as you are told when they"
    " finish. Do not wait with a command such as sleep. Take in their results before you call"
    " `complete_handoff`. The same goes for a command that still runs in the background, if its"
    " result matters. Sessions that you started with `call_agent` are different: they go on, and"
    " the next session takes them over. Do not wait for those, but name the ones it still needs in"
    " the resume prompt."
)
CALLED = (
    "Another agent called you, and it gets the last message of the next session as your answer. So"
    " put the task that it gave you into the resume prompt, word for word. If your answer is"
    " finished already, put in all of it, to be given back unchanged."
)
HANDOFF_PAUSE = 600  # seconds a new successor is left alone, so handoffs cannot loop
HANDOFF_QUIET = 5  # seconds without a turn after which a handoff was forgotten
COMMAND_QUIET = 600  # the same while a command runs in the background. It may never end
SUBAGENT_LAG = 15  # seconds a CLI may take to note that a subagent has ended
INTERRUPTED_AFTER = 15  # seconds a call may sit idle without an answer before it counts
UNTITLED = "New session"
MAX_PROMPT = 100_000  # one program argument is limited to 128 KB


@dataclass
class Session:
    id: str
    project: str
    cwd: str
    cli: str
    model: str
    effort: str
    permission: str
    token: str
    created: float
    updated: float
    native_id: str | None = None
    job: str | None = None  # what the CLI itself runs in the background for this session
    subagents: int = 0  # how many helpers of its own the CLI runs in this session
    files: str = ""  # the folder with files that were added from a browser
    unsent: bool = False  # whether something is typed that was not sent, for after a restart
    title: str = ""
    renamed: bool = False
    status: str = "starting"
    status_since: float = 0
    notice: str = ""
    context_tokens: int | None = None
    context_limit: int | None = None
    reply: str = ""
    turn: str = ""
    auto_handoff: bool = True
    handoff: str = ""  # "", "due", "asked", "reminded", "done" or "failed"
    predecessor: str | None = None
    successor: str | None = None
    call: str | None = None  # the call this session answers, when it is a called session
    hidden: bool = False  # another entry has taken its place
    archived: float = 0  # when it was put away, or 0
    prompted: bool = False  # started with a prompt, so its first turn begins by itself
    # The project it was started in or moved to, or nothing for a quick session. `project` is where
    # it is listed, which follows from this and changes with the list.
    home: str | None = None

    @property
    def running(self) -> bool:
        return self.status in RUNNING

    @property
    def context_percent(self) -> float | None:
        if not self.context_tokens or not self.context_limit:
            return None
        return round(100 * self.context_tokens / self.context_limit, 1)

    def public(self) -> dict:
        data = asdict(self)
        for private in ("token", "reply", "turn"):
            del data[private]
        return data | {"context_percent": self.context_percent, "running": self.running}


@dataclass
class Call:
    """One session using another CLI. The sessions on both ends can change by handoff."""

    id: str
    caller: str
    session: str
    title: str
    created: float
    answer: str | None = None  # the reply to the newest prompt, kept across a handoff
    told: bool = False  # whether the caller has seen that answer


class SessionError(Exception):
    """A problem to show to the user, or to the agent that asked."""


def load(cls, data: dict):
    known = {item.name for item in fields(cls)}
    return cls(**{key: value for key, value in data.items() if key in known})


class Sessions:
    def __init__(
        self,
        store: Store,
        link: HostLink,
        projects: Projects,
        *,
        clis: dict = CLIS,
        port: int = PORT,
        state_dir: Path = STATE_DIR,
    ):
        self.store, self.link, self.projects = store, link, projects
        self.clis, self.url, self.state_dir = clis, f"http://127.0.0.1:{port}", state_dir
        self.items = {k: load(Session, v) for k, v in store.all("session").items()}
        self.calls = {k: load(Call, v) for k, v in store.all("call").items()}
        self.models: dict[str, list[Model]] = {}
        self.past: list[Past] = []
        self.folders: list[
            tuple[str, bool]
        ] = []  # the projects at the last look, and which are groups
        projects.in_use = self.in_use
        self.give_homes()
        self.sort_again()  # the projects folder can be another one since the last time
        self.uploads = Uploads(state_dir / "uploads", store)
        self.pids: dict[str, int] = {}
        self.behind: dict[str, dict] = {}  # processes of a session that went on without a terminal
        self.memos: dict[str, dict] = {}
        self.typed: dict[str, int] = {}  # characters in each prompt that were not sent
        self.sending: dict[str, asyncio.Lock] = {}
        self.polling = asyncio.Lock()
        self.changed = asyncio.Condition()
        self.tasks: set[asyncio.Task] = set()
        self.publish: Callable[[dict], None] = lambda event: None
        self.shapes: dict[str, tuple[int, int]] = {}  # rows and columns of each terminal
        self.publish_output: Callable[[str, bytes, int], None] = lambda key, data, end: None
        self.on_limits: Callable[[str, list[dict]], None] = lambda cli, limits: None
        link.on_event = self.host_event
        link.on_connect = self.reconcile

    # Basics

    def background(self, work) -> asyncio.Task:
        task = asyncio.ensure_future(work)
        self.tasks.add(task)

        def finished(done: asyncio.Task) -> None:
            self.tasks.discard(done)
            if not done.cancelled() and (error := done.exception()):
                log.error("background work failed", exc_info=error)

        task.add_done_callback(finished)
        return task

    def get(self, key: str) -> Session:
        if key not in self.items:
            raise SessionError("That session no longer exists.")
        return self.items[key]

    def by_token(self, token: str) -> Session | None:
        for session in self.items.values():
            if secrets.compare_digest(session.token.encode(), token.encode()):
                return session
        return None

    def save(self, session: Session) -> None:
        self.store.put("session", session.id, asdict(session))
        self.publish({"type": "session", "session": self.view(session)})
        self.background(self.wake())

    async def wake(self) -> None:
        async with self.changed:
            self.changed.notify_all()

    def view(self, session: Session) -> dict:
        data = session.public()
        call = self.calls.get(session.call or "")
        data["caller"] = call.caller if call else None
        return data

    def alert(self, session: Session, kind: str, text: str) -> None:
        self.publish({"type": "alert", "session": session.id, "kind": kind, "text": text})

    def set_status(self, session: Session, status: str, notice: str = "") -> None:
        if session.status == status and session.notice == notice:
            return
        before, session.status, session.notice = session.status, status, notice
        session.status_since = session.updated = time.time()
        self.save(session)
        if status == "waiting" and before != "waiting":
            self.alert(session, "waiting", notice or "Needs your input")

    # Starting and stopping

    async def start(
        self,
        *,
        project: str,
        cli: str,
        model: str = "",
        effort: str = "",
        permission: str = "bypass",
        prompt: str = "",
        cwd: str = "",
        title: str = "",
        remember: bool = False,
        typed: Arguments | None = None,
        env: dict[str, str] | None = None,
        uploads: list[str] | None = None,
        files: str = "",
        **extra,
    ) -> Session:
        if cli not in self.clis:
            raise SessionError(f"Unknown CLI: {cli}")
        if permission not in self.clis[cli].permissions:
            raise SessionError(
                f"{self.clis[cli].name} has no permission level called {permission}."
            )
        if self.projects.get(project) is None:
            raise SessionError("That project is not on the list.")
        if len(prompt.encode()) > MAX_PROMPT:
            raise SessionError("That prompt is too long to start a session with.")
        paths = self.uploads.gather(uploads or [])
        extra.setdefault("home", self.home_in(project))
        now = time.time()
        session = Session(
            id=uuid.uuid4().hex[:12],
            project=project,
            cwd=cwd or project,
            cli=cli,
            model=model,
            effort=effort,
            permission=permission,
            token=secrets.token_urlsafe(32),
            created=now,
            updated=now,
            # Claude Code takes an id we choose, but not when it continues an older session.
            native_id=str(uuid.uuid4()) if cli == "claude" and (not typed or typed.fresh) else None,
            title=flatten(title or prompt or " ".join(p.name for p in paths), 80) or UNTITLED,
            files=files or (paths[0].parent.name if paths else uuid.uuid4().hex[:12]),
            renamed=bool(title),
            auto_handoff=self.store.settings()["auto_handoff"],
            **extra,
        )
        self.items[session.id] = session
        prompt = " ".join([*map(str, paths), prompt]).strip()
        try:
            await self.launch(session, prompt=prompt, resume=False, typed=typed, env=env)
        except (HostError, OSError) as error:
            del self.items[session.id]
            raise SessionError(f"{self.clis[cli].name} could not start: {error}") from error
        self.uploads.taken(uploads or [])
        if remember:
            choice = {"cli": cli, "model": model, "effort": effort, "permission": permission}
            self.projects.update(project, last=choice)
        return session

    async def start_typed(
        self, cli: str, args: list[str], cwd: str, env: dict[str, str]
    ) -> Session:
        """Start what someone typed in an ordinary terminal, which then attaches to it."""
        typed = understand(cli, args) if cli in self.clis else None
        if typed is None:
            raise SessionError("This is not a plain session.")
        folder = str(Path(cwd).resolve())
        project = self.projects.owner(folder) or self.projects.add(folder)
        known = [s for s in self.items.values() if typed.native_id and s.cli == cli]
        known = [s for s in known if s.native_id == typed.native_id and typed.command != "fork"]
        for session in sorted(known, key=lambda s: s.running, reverse=True):
            if session.running:
                return session  # it is open already, so show that one
            session.permission = typed.permission
            await self.stop_and_wait(session)
            await self.set_archived(session, False)
            self.revive(session)
            await self.launch(session, prompt=typed.prompt, resume=True, typed=typed, env=env)
            return session
        return await self.start(
            project=project,
            cwd=folder,
            cli=cli,
            model=typed.model,
            effort=typed.effort,
            permission=typed.permission,
            prompt=typed.prompt,
            typed=typed,
            env=env,
        )

    async def launch(
        self,
        session: Session,
        *,
        prompt: str,
        resume: bool,
        typed: Arguments | None = None,
        env: dict[str, str] | None = None,
    ) -> None:
        cli = self.clis[session.cli]
        bundle = self.state_dir / "sessions" / session.id
        memory = None
        if session.cli == "claude" and session.home and self.projects.memory_here(session.home):
            memory = self.projects.memory_folder(session.home, session.cwd)
        spec = Spec(
            cwd=session.cwd,
            model=session.model,
            effort=session.effort,
            permission=session.permission,
            native_id=session.native_id,
            resume=resume,
            prompt=prompt or None,
            url=self.url,
            token=session.token,
            bundle=bundle,
            memory_dir=memory,
            can_call=session.call is None,
            typed=typed,
            files=self.files_of(session),
            microphone=f"127.0.0.1:{MICROPHONE_PORT}",
        )
        argv, needed = cli.launch(spec)
        started = time.time()
        # Started again, it goes on at the size its screens already have.
        rows, cols = self.shapes.setdefault(session.id, USUAL_SHAPE)
        order = {"op": "spawn", "id": session.id, "argv": argv, "cwd": session.cwd}
        order |= {"rows": rows, "cols": cols}
        info, _ = await self.link.ask(order | {"env": (env or {}) | needed})
        self.pids[session.id] = info["pid"]
        self.memos[session.id] = {"ended": session.turn, "launched": started}
        self.count(session, 0)
        session.prompted = bool(prompt)
        session.status, session.notice, session.subagents = "starting", "", 0
        session.status_since = session.updated = time.time()
        self.save(session)

    async def resume(self, key: str) -> Session:
        session = self.get(key)
        if session.running:
            return session
        if not session.native_id:
            raise SessionError("This session ended before it had anything to resume.")
        if not Path(session.cwd).is_dir():
            raise SessionError(f"The folder {session.cwd} no longer exists.")
        for other in self.items.values():
            if other.running and (other.cli, other.native_id) == (session.cli, session.native_id):
                raise SessionError("This session is already open in the dashboard.")
        await self.stop_and_wait(session)  # it can still run in the background
        await self.set_archived(session, False)
        self.revive(session)
        try:
            await self.launch(session, prompt="", resume=True)
        except (HostError, OSError) as error:
            raise SessionError(f"The session could not be resumed: {error}") from error
        return session

    @staticmethod
    def revive(session: Session) -> None:
        if session.handoff:
            # It is past the handoff point already, so it would be handed off again at once.
            session.handoff, session.auto_handoff = "", False
        session.hidden = False

    async def adopt(self, cli: str, native_id: str) -> Session:
        """Resume a session that was started outside the dashboard."""
        past = next((p for p in self.past if (p.cli, p.native_id) == (cli, native_id)), None)
        if past is None:
            raise SessionError("That session is no longer in the CLI's history.")
        if past.status == "running":
            raise SessionError("That session is still running in another terminal.")
        project = self.projects.owner(past.cwd)
        if project is None:
            raise SessionError("That session's folder is not one of your projects.")
        await self.archive_past(cli, native_id, False)
        last = (self.projects.get(project) or {}).get("last", {})
        same = last.get("cli") == cli
        now = time.time()
        session = Session(
            id=uuid.uuid4().hex[:12],
            project=project,
            cwd=past.cwd,
            cli=cli,
            model=past.model,
            effort="",
            permission=last.get("permission", "bypass") if same else "bypass",
            token=secrets.token_urlsafe(32),
            created=now,
            updated=now,
            native_id=native_id,
            home=self.home_in(project),
            title=self.store.get("title", f"{cli}:{native_id}", past.title),
            renamed=self.store.get("title", f"{cli}:{native_id}") is not None,
            status="ended",
            auto_handoff=self.store.settings()["auto_handoff"],
        )
        self.items[session.id] = session
        try:
            return await self.resume(session.id)
        except SessionError:
            del self.items[session.id]
            raise

    def stop(self, key: str) -> asyncio.Task | None:
        """End a session's terminal, and what its CLI moved from there to the background."""
        session = self.get(key)
        job = self.background_job(session)
        if not session.running and not job:
            return None
        members = family(self.pids.get(key)) | family(job and job["pid"])
        members |= self.behind.pop(key, {})
        if session.running:
            self.memos.setdefault(key, {})["stopping"] = True
            with contextlib.suppress(HostError):
                self.link.send({"op": "stop", "id": key})
        return self.background(self.finish_stop(session, job, members))

    async def finish_stop(self, session: Session, job: dict | None, members: dict) -> None:
        """A CLI normally ends the commands it started, but one that is stopped hard leaves them.
        A command that was detached from its CLI on purpose is not among them, and goes on."""
        try:
            if job:
                await self.clis[session.cli].stop_job(job["jobId"])
            async with asyncio.timeout(30):
                while session.running:
                    await asyncio.sleep(0.05)
            await end_leftovers(members)
        finally:
            if not session.running:
                self.look_behind(session)

    def background_job(self, session: Session) -> dict | None:
        """What the CLI itself runs in the background for this session, terminal or not."""
        cli = self.clis[session.cli]
        if not hasattr(cli, "background_job"):
            return None
        return cli.background_job(session.job, session.native_id)

    def goes_on(self, session: Session, new: str) -> bool:
        """Whether a new id means the same conversation, moved to the background."""
        cli = self.clis[session.cli]
        return hasattr(cli, "continues_in") and cli.continues_in(session.native_id) == new

    def follow(self, session: Session, new: str) -> None:
        """Take the new id. The old one was the same conversation, so it is not listed by itself."""
        old = (session.cli, session.native_id)
        self.past = [past for past in self.past if (past.cli, past.native_id) != old]
        session.native_id = new

    def look_behind(self, session: Session) -> None:
        """Say so when an ended session still runs in the background, but only while it does."""
        job, before = self.background_job(session), (session.job, session.notice, session.native_id)
        session.job = job and job["jobId"]
        if job:
            session.notice = IN_BACKGROUND
            if session.native_id and self.goes_on(session, job["sessionId"]):
                self.follow(session, job["sessionId"])
        elif session.notice == IN_BACKGROUND:
            session.notice = ""
        if before != (session.job, session.notice, session.native_id):
            self.save(session)
        if session.handoff == "done" and not job and not session.archived:
            self.background(self.set_archived(session, True))

    # The archive

    async def set_archived(self, session: Session, archived: bool) -> None:
        if bool(session.archived) == archived:
            return
        session.archived = time.time() if archived else 0
        self.save(session)
        if session.home and self.projects.apart(session.home):  # it may be why that is listed
            self.publish({"type": "refresh"})
        await self.tell_cli(session.cli, session.native_id, archived)

    async def tell_cli(self, cli: str, native_id: str | None, archived: bool) -> None:
        """Pass it on to a CLI with an archive of its own. The dashboard's does not depend on it."""
        if native_id and hasattr(self.clis[cli], "archive"):
            try:
                await self.clis[cli].archive(native_id, archived)
            except (OSError, TimeoutError) as error:
                log.warning("%s could not archive %s: %r", cli, native_id, error)

    async def archive(self, key: str) -> Session:
        """Stop a session if needed, and put it away with the sessions it called."""
        session = self.get(key)
        for call in self.called(session):
            called = self.items.get(call.session)
            if called and not called.archived and called.status not in ("working", "waiting"):
                await self.archive(called.id)
        await self.stop_and_wait(session)
        await self.set_archived(session, True)
        return session

    async def stop_and_wait(self, session: Session) -> None:
        ending = self.stop(session.id)
        if ending:
            await asyncio.wait([ending], timeout=20)
        if session.running:
            raise SessionError("The session did not stop, so nothing was changed.")
        if ending and (not ending.done() or ending.cancelled() or ending.exception()):
            raise SessionError("Its background session did not stop, so nothing else was changed.")

    async def unarchive(self, key: str) -> Session:
        session = self.get(key)
        await self.set_archived(session, False)
        return session

    async def archive_past(self, cli: str, native_id: str, archived: bool) -> None:
        """The same for a session the dashboard did not start."""
        past, name = self.find_past(cli, native_id), f"{cli}:{native_id}"
        if past.status == "running":
            raise SessionError("That session is still running in another terminal.")
        if archived:
            self.store.put("archived", name, time.time())
        else:
            self.store.delete("archived", name)
        if past.archived or archived:
            await self.tell_cli(cli, native_id, archived)
        past.archived = False  # the next scan reads what the CLI says now
        self.publish({"type": "refresh"})

    def find_past(self, cli: str, native_id: str) -> Past:
        for past in self.past:
            if (past.cli, past.native_id) == (cli, native_id):
                return past
        raise SessionError("That session is no longer in the CLI's history.")

    def rename_past(self, cli: str, native_id: str, title: str) -> None:
        self.find_past(cli, native_id)
        if title := flatten(title, 80):
            self.store.put("title", f"{cli}:{native_id}", title)
            self.publish({"type": "refresh"})

    # Deleting, for good

    async def delete(self, key: str) -> None:
        session = self.get(key)
        await self.stop_and_wait(session)
        await self.erase(session.cli, session.native_id)
        self.forget(session)
        await self.scan()  # an older part of the conversation may have gone with it
        self.publish({"type": "refresh"})

    async def delete_past(self, cli: str, native_id: str) -> None:
        if self.find_past(cli, native_id).status == "running":
            raise SessionError("That session is still running in another terminal.")
        await self.erase(cli, native_id)
        self.publish({"type": "refresh"})

    async def erase(self, cli: str, native_id: str | None) -> None:
        """Remove a conversation from its CLI, and every trace of it here."""
        if not native_id:
            return
        if not UUID.fullmatch(native_id):
            raise SessionError("This session has no usable id, so it was not deleted.")
        try:
            gone = await self.clis[cli].delete(native_id)
        except (OSError, TimeoutError) as error:
            log.warning("deleting %s %s: %r", cli, native_id, error)
            gone = False
        if not gone:
            raise SessionError(f"{self.clis[cli].name} did not delete this session. Try again.")
        self.past = [p for p in self.past if (p.cli, p.native_id) != (cli, native_id)]
        for kind in ("archived", "title"):
            self.store.delete(kind, f"{cli}:{native_id}")
        for other in list(self.items.values()):
            if (other.cli, other.native_id) == (cli, native_id) and not other.running:
                self.forget(other)

    def forget(self, session: Session) -> None:
        if self.items.pop(session.id, None) is None:
            return
        self.store.delete("session", session.id)
        if session.files and not any(o.files == session.files for o in self.items.values()):
            self.uploads.drop(session.files)
        for call in list(self.calls.values()):
            if session.id in (call.caller, call.session):
                del self.calls[call.id]
                self.store.delete("call", call.id)
        for other in self.items.values():
            if session.id in (other.predecessor, other.successor):
                other.predecessor = None if other.predecessor == session.id else other.predecessor
                other.successor = None if other.successor == session.id else other.successor
                self.save(other)

    def edit(self, key: str, changes: dict) -> Session:
        session = self.get(key)
        if title := str(changes.get("title", "")).strip():
            session.title, session.renamed = flatten(title, 80), True
        if "auto_handoff" in changes:
            session.auto_handoff = bool(changes["auto_handoff"])
        self.save(session)
        return session

    # Terminal input

    def terminal_input(self, key: str, data: bytes) -> None:
        """Keys from a browser. Counts what is typed but not sent, so nothing talks over it."""
        self.link.send({"op": "input", "id": key}, data)
        session = self.items.get(key)
        if session is None or session.status == "waiting":
            return  # this answers a question. What was in the prompt is still there afterwards
        count = self.typed.get(key, 0)
        text = data.decode(errors="ignore")
        text = text.replace("\x1b[200~", "").replace("\x1b[201~", "")
        text = re.sub(r"\x1b(\[[?<]?[\d;]*[A-Za-z~]|O[A-Z]|\r)", "", text)
        for char in text:
            if char in "\r\x03\x15":
                count = 0
            elif char in "\x7f\x08":
                count = max(0, count - 1)
            elif char >= " " or char == "\n":
                count += 1
        self.count(session, count)
        if "\x1a" in text:
            self.background(self.wake_suspended(key))

    def count(self, session: Session, number: int) -> None:
        if self.typed.get(session.id) and not number:
            self.stirred(session)  # it was sent or cleared
        self.typed[session.id] = number
        if session.unsent != bool(number):
            session.unsent = bool(number)
            self.store.put("session", session.id, asdict(session))

    async def wake_suspended(self, key: str) -> None:
        """Ctrl+Z suspends some CLIs. There is no shell here to bring them back, so do it."""
        await asyncio.sleep(0.4)
        if pid := self.pids.get(key):
            with contextlib.suppress(OSError):
                state = Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[0]
                if state == "T":
                    os.killpg(pid, signal.SIGCONT)

    def check_on_screen(self, session: Session) -> None:
        if self.memos.get(session.id, {}).get("away"):
            raise SessionError(
                "The terminal shows Claude Code's list of agents. Open the session there first."
            )

    async def send_prompt(
        self,
        session: Session,
        text: str,
        *,
        at_once: bool = False,
        note: Callable[[], None] = lambda: None,
    ) -> None:
        """Type a prompt into a session, exactly as the user would. It can also go into the turn
        that runs, which the agent reads after its current step. The note is made just before it is
        sent, as the answer can be quick."""
        self.check_on_screen(session)
        async with self.sending.setdefault(session.id, asyncio.Lock()):
            if self.typed.get(session.id):  # Enter would send that as well
                raise SessionError("There is unsent text in this session. Send or clear it first.")
            if at_once:
                await self.no_question(session)
            await self.paste(session, text)
            if at_once:
                await self.no_question(session)
            key = self.clis[session.cli].send_now if at_once else b"\r"
            note()
            self.link.send({"op": "input", "id": session.id}, key)
            self.count(session, 0)  # what the user typed in this moment went along

    async def no_question(self, session: Session) -> None:
        """A working agent can ask for permission at any moment, and Enter would grant it."""
        await self.look(session)
        self.check_on_screen(session)
        while session.status == "waiting":
            await asyncio.sleep(0.3)
            await self.look(session)
            self.check_on_screen(session)
        if not session.running:
            raise SessionError("This session has ended.")

    async def paste(self, session: Session, text: str) -> None:
        clean = text.replace("\r\n", "\n").replace("\x1b", "")
        data = b"\x1b[200~" + clean.encode() + b"\x1b[201~"
        self.link.send({"op": "input", "id": session.id}, data)
        await asyncio.sleep(0.4)

    def files_of(self, session: Session) -> Path:
        if not session.files:  # it is older than this feature
            session.files = uuid.uuid4().hex[:12]
            self.save(session)
        return self.uploads.folder_of(session.files)

    async def add_file(self, upload: Upload) -> str:
        """Put a file into the prompt and leave it there, so that the user can go on writing. All
        three CLIs take the path of a picture as the picture, if it is pasted by itself.

        Returns why it has to wait, or nothing when it is done. The page then asks again.
        """
        session = self.current(self.get(upload.session or ""))
        if not session.running:
            raise SessionError("This session has ended. Resume it, then add the file.")
        if self.memos.get(session.id, {}).get("requesting"):
            return "Waits for the handoff."
        async with self.sending.setdefault(session.id, asyncio.Lock()):
            if why := self.not_now(session):
                return why
            if upload.id not in self.uploads.items:
                return ""  # an earlier request did it, or the file was removed meanwhile
            self.uploads.taken([upload.id])
            # In the prompt a picture is one thing, and the space behind it another.
            size = 2 if upload.path.suffix.lower() in PICTURES else len(str(upload.path)) + 1
            self.count(session, self.typed.get(session.id, 0) + size)
            await self.paste(session, f"{upload.path} ")
        return ""

    def current(self, session: Session) -> Session:
        """The session that has taken over from this one, if it was handed off."""
        while session.handoff == "done" and session.successor in self.items:
            session = self.items[session.successor]
        return session

    def not_now(self, session: Session) -> str:
        """Why a file has to wait before it can go into the prompt, or nothing."""
        if session.status == "starting":
            return "Waits until the session is ready."
        if self.memos.get(session.id, {}).get("away"):
            return "Waits until you open the session in Claude Code's list of agents."
        if session.status == "waiting":
            return "Waits until the question on screen is answered."
        if session.handoff in ("asked", "reminded"):
            return "Waits for the handoff."
        return ""

    def tidy_files(self) -> None:
        self.uploads.tidy({session.files for session in self.items.values()})

    # Following state

    def host_event(self, header: dict, data: bytes) -> None:
        key, op = header.get("id", ""), header["op"]
        if op == "output":
            self.publish_output(key, data, header["end"])
            return
        session = self.items.get(key)
        if session is None:
            return
        if op == "exit":
            self.ended(session, header.get("code"))
        elif op == "notify" and session.cli == "codex":
            self.memos.setdefault(key, {})["asking"] = time.time()
            self.set_status(session, "waiting", flatten(header["text"]))

    def ended(self, session: Session, code: int | None) -> None:
        self.pids.pop(session.id, None)
        memo = self.memos.pop(session.id, {})
        stopping = memo.get("stopping")
        early = session.status == "starting"
        session.subagents = 0
        self.set_status(session, "ended", f"Exited with code {code}" if code and early else "")
        shutil.rmtree(self.state_dir / "sessions" / session.id, ignore_errors=True)
        if not stopping:  # otherwise this waits until the background is stopped too
            self.behind[session.id] = memo.get("members", {})
            self.look_behind(session)

    async def reconcile(self) -> None:
        """Match the saved sessions with what the terminal host is really running."""
        reply, _ = await self.link.ask({"op": "list"})
        alive = {item["id"]: item for item in reply["terminals"] if item["alive"]}
        for session in self.items.values():
            if session.id in alive:
                self.pids[session.id] = alive[session.id]["pid"]
                fresh = {"ended": session.turn, "launched": launched(self.pids[session.id])}
                memo = self.memos.setdefault(session.id, fresh)
                self.stirred(session)
                if session.status == "waiting":
                    memo.setdefault("asking", time.time())  # an open question of Codex
                if session.unsent and not self.typed.get(session.id):
                    self.typed[session.id] = 10_000  # how much is not known, only that it is there
                if not session.running:
                    self.set_status(session, "idle")
            elif session.running:
                self.ended(session, None)
            elif session.job or session.handoff == "done":
                self.look_behind(session)
        self.publish({"type": "refresh"})

    async def poll_forever(self) -> None:
        while True:
            await asyncio.sleep(0.8)
            for key, pid in list(self.pids.items()):
                session = self.items.get(key)
                if session is None or not await self.look(session):
                    continue
                memo = self.memos.get(key)
                if memo is not None and time.time() - memo.get("looked_at", 0) > 3:
                    memo |= {
                        "looked_at": time.time(),
                        "members": await asyncio.to_thread(family, pid),
                    }
            self.check_handoffs()

    async def look(self, session: Session) -> bool:
        """Read what a running session is doing now."""
        key = session.id
        async with self.polling:  # what was read so far is noted in the memo
            if key not in self.pids:
                return False
            try:
                reading = await asyncio.to_thread(
                    self.clis[session.cli].poll, self.pids[key], session.native_id, self.memos[key]
                )
            except (OSError, KeyError, ValueError) as error:
                log.debug("polling %s: %s", key, error)
                return False
            if key in self.pids:
                self.apply(session, reading)
            return True

    def apply(self, session: Session, reading: Reading) -> None:
        before = asdict(session)
        if reading.native_id and reading.native_id != session.native_id:
            old = session.native_id
            if old and self.goes_on(session, reading.native_id):
                self.follow(session, reading.native_id)
            elif old:
                # A new conversation, which starts empty and was not asked to hand off.
                session.context_tokens = session.context_limit = None
                session.handoff = "" if session.handoff != "done" else "done"
            session.native_id = reading.native_id
            self.absorb(session)
        if reading.title and not session.renamed:
            session.title = flatten(reading.title, 80)
        if reading.cwd and reading.cwd != session.cwd:
            self.moved(session, reading.cwd)
        if session.subagents and reading.subagents == 0:
            self.stirred(session)  # it may go on by itself now
        read = ("model", "effort", "context_tokens", "context_limit", "reply", "turn", "subagents")
        for name in read:
            if (value := getattr(reading, name)) is not None:
                setattr(session, name, value)
        if reading.limits:
            self.on_limits(session.cli, reading.limits)
        if asdict(session) != before:
            session.updated = time.time()
            self.save(session)
        status = reading.status
        memo = self.memos.get(session.id, {})
        if status:
            memo["away"], memo["command"] = reading.away, reading.command
            if session.job != reading.job:
                session.job = reading.job
                self.save(session)
        # Codex's log says nothing about an open question. A key press answers it.
        unanswered = memo.get("answered", 0) < memo.get("asking", 0)
        if session.status == "waiting" and status == "working" and unanswered:
            return
        if status is None and session.status == "starting":
            if time.time() - session.status_since > STARTING_GRACE and "looked" not in memo:
                memo["looked"] = True
                self.background(self.look_at_silent_start(session))
        elif status:
            self.set_status(session, status, "Needs your input" if status == "waiting" else "")
        # A quick turn can start and end between two polls, so look at the turn, not the status.
        if session.status == "idle" and session.turn != memo.get("ended", session.turn):
            memo["ended"] = session.turn
            if not memo.get("ending"):
                memo["ending"] = True
                self.background(self.turn_ended(session, memo))

    def moved(self, session: Session, cwd: str) -> None:
        """The session went to another folder, by Claude Code's /cd."""
        session.cwd = cwd
        try:
            session.project = self.projects.owner(cwd) or self.projects.add(cwd)
            session.home = self.home_in(session.project)
        except ValueError as error:
            log.info("%s is now in %s, which is not a project: %s", session.id, cwd, error)

    def sort_again(self) -> None:
        """List every session where it belongs, after the projects changed."""
        known = self.projects.paths()
        for session in self.items.values():
            place = self.place(session, known)
            if place != session.project:
                session.project = place
                self.store.put("session", session.id, asdict(session))

    def place(self, session: Session, known: set[str]) -> str:
        """The deepest project around its folder. Its own one can be missing on the list only
        because it is elsewhere and has no other session, and then it still belongs there."""
        if not session.home:
            return str(self.projects.root)
        if not os.path.isdir(session.cwd):
            return session.project  # left alone, as it can come back
        owner = self.projects.owner(session.cwd, known)
        inside = owner and Path(owner).is_relative_to(session.home)
        return (
            owner if owner and (inside or not self.projects.apart(session.home)) else session.home
        )

    def home_in(self, project: str) -> str:
        return "" if project == str(self.projects.root) else project

    def give_homes(self) -> None:
        """Once, to the sessions from before the projects folder could be another one."""
        homeless = [session for session in self.items.values() if session.home is None]
        known = self.projects.paths() if homeless else set()
        for session in homeless:
            session.home = self.home_in(session.project)
            nowhere = self.projects.owner(session.project, known) is None
            if nowhere and os.path.isdir(session.project) and not session.running:
                # Its project was taken off the list, and would be back with it.
                session.archived = session.archived or time.time()
            self.store.put("session", session.id, asdict(session))
        if homeless:
            self.keep_memories()

    def keep_memories(self) -> None:
        """Settle where Claude Code keeps its memory, while that is known: for every session, and
        where there is something to remember without one."""
        homes = {s.home for s in self.items.values() if s.cli == "claude" and s.home}
        projects = [item["path"] for item in self.projects.list() if not item.get("root")]
        for home in homes.union(p for p in projects if os.path.isdir(f"{p}/{MEMORY}")):
            self.projects.memory_here(home)

    def in_use(self) -> set[str]:
        """The projects that have a session on the list."""
        return {s.home for s in self.items.values() if s.home and self.is_listed(s)}

    @staticmethod
    def is_listed(session: Session) -> bool:
        return not session.hidden and (session.running or not session.archived)

    def projects_folder_changed(self) -> None:
        self.keep_memories()
        self.projects.use()
        self.sort_again()

    def take_off(self, path: str) -> None:
        """Take a project off the list. One elsewhere stays as long as it has sessions there."""
        if self.projects.apart(path) and path in self.in_use():
            # They can be listed under a folder in it, so say which ones.
            mine = [s.title for s in self.items.values() if s.home == path and self.is_listed(s)]
            raise ValueError(f"Archive its sessions first: {', '.join(mine)}.")
        self.projects.remove(path)
        self.sort_again()

    async def move(self, key: str, project: str, memories: bool) -> Session:
        """Take a session to another project, with everything said in it."""
        session, target = self.get(key), self.projects.get(project)
        if not self.clis[session.cli].can_move:
            raise SessionError(f"{self.clis[session.cli].name} cannot move a session.")
        if target is None:
            raise SessionError("That project is not on the list.")
        if session.cwd == project:
            raise SessionError("The session is in that project already.")
        if not session.running:
            await self.resume(key)
            await self.settle(session)
        if session.status != "idle":
            raise SessionError("The session is busy. Move it when its turn has ended.")
        if self.typed.get(key):
            raise SessionError("There is unsent text in this session. Send or clear it first.")
        source = self.projects.memory_folder(session.home, session.cwd) if memories else None
        await self.send_prompt(session, f"/cd {project}")
        self.background(self.finish_move(session, source, target))
        return session

    async def finish_move(self, session: Session, source: Path | None, target: dict) -> None:
        """Claude Code may first ask whether the new folder is trusted, which takes its time."""
        loop = asyncio.get_running_loop()
        begun = settled = loop.time()
        while session.cwd != target["path"]:
            if session.status == "waiting":
                settled = loop.time()
            if not session.running or loop.time() - settled > 12 or loop.time() - begun > 900:
                self.note(f"{session.title} was not moved to {target['name']}.")
                return
            await asyncio.sleep(0.1)
        if source:
            folder = self.projects.memory_folder(session.home, session.cwd)
            await asyncio.to_thread(self.projects.copy_memories, source, folder)
        # Which folder Claude Code keeps its memory in is settled when it starts.
        try:
            await self.stop_and_wait(session)
            await self.resume(session.id)
        except SessionError as error:
            self.note(f"{session.title} moved to {target['name']}, but did not restart: {error}")
            return
        self.note(f"{session.title} is now in {target['name']}.")

    def note(self, text: str) -> None:
        self.publish({"type": "note", "text": text})

    def absorb(self, session: Session) -> None:
        """A session resumed by other means takes the place of its older, ended entry."""
        for other in self.items.values():
            same = (other.cli, other.native_id) == (session.cli, session.native_id)
            if other is not session and same and not other.running and not other.hidden:
                session.title, session.renamed = other.title, other.renamed
                other.hidden = True
                self.save(other)

    async def look_at_silent_start(self, session: Session) -> None:
        """The CLI is up but reports nothing: it has a question, or waits for a first prompt."""
        _, screen = await self.link.ask({"op": "buffer", "id": session.id})
        if session.status != "starting":
            return
        asks = session.cli != "codex" or session.prompted or b"Trust this folder" in screen
        if asks:
            self.set_status(session, "waiting", "Has a question on screen")
        else:
            self.set_status(session, "idle")

    def key_pressed(self, key: str) -> None:
        if key in self.memos:
            self.memos[key]["answered"] = time.time()

    def status_line(self, session: Session, data: dict) -> None:
        cli = self.clis[session.cli]
        if hasattr(cli, "status_line"):
            reading = cli.status_line(data)
            if session.cli == "claude" and session.native_id not in (None, reading.native_id):
                # From another conversation in the same terminal. Which one it shows is polled.
                reading = Reading(limits=reading.limits)
            self.apply(session, reading)

    async def scan_forever(self) -> None:
        """Keep the list of sessions started outside the dashboard fresh."""
        while True:
            await self.scan()
            await asyncio.sleep(6)

    async def scan(self) -> None:
        for session in list(self.items.values()):
            # One that has just ended may have moved there, which its CLI takes a moment to note.
            recent = session.status == "ended" and time.time() - session.status_since < 60
            if not session.running and (session.job or recent):
                self.look_behind(session)
        found: list[Past] = []
        for cli in self.clis.values():
            try:
                found += await asyncio.to_thread(cli.history)
            except Exception:
                log.exception("reading the history of %s failed", cli.name)
        folders = [(project["path"], project["group"]) for project in self.projects.list()]
        same = folders == self.folders
        if not same:  # they can change at any time, without the dashboard
            self.folders = folders
            self.sort_again()
        if [asdict(p) for p in found] != [asdict(p) for p in self.past]:
            self.past, same = found, False
            self.name_untitled()
        if not same:
            self.publish({"type": "refresh"})

    def name_untitled(self) -> None:
        """A session started without a prompt gets the title its CLI gave it later."""
        titles = {(past.cli, past.native_id): past.title for past in self.past}
        for session in self.items.values():
            title = titles.get((session.cli, session.native_id))
            if title not in (None, NAMELESS) and session.title == UNTITLED and not session.renamed:
                session.title = title
                self.save(session)

    def listing(self) -> dict:
        projects = self.projects.list()
        paths = {project["path"] for project in projects}
        known = {(s.cli, s.native_id) for s in self.items.values() if s.native_id}
        # A conversation in one of the dashboard's own terminals is never a second session, also
        # while its id is not known yet or was not read right. That holds for every CLI.
        own = {member for pid in self.pids.values() for member in process_tree(pid)}
        external = []
        put_away, titles = self.store.all("archived"), self.store.all("title")
        for past in self.past:
            if (past.cli, past.native_id) in known or past.pid in own:
                continue
            owner = self.projects.owner(past.cwd, paths)
            if owner is None:
                continue
            name = f"{past.cli}:{past.native_id}"
            when = put_away.get(name) or (past.archived and past.updated)
            extra = {"project": owner, "archived": when or 0, "title": titles.get(name, past.title)}
            external.append(asdict(past) | extra)
        sessions = [self.view(s) for s in self.items.values()]
        return {
            "projects": projects,
            "sessions": sessions,
            "external": external,
            "host": self.link.connected,
        }

    # After a turn

    async def turn_ended(self, session: Session, memo: dict) -> None:
        # Let the reply reach the log, and a queued prompt start. Antigravity is ready before its
        # last answer is in there, and the one before that is no turn of its own. So wait until
        # nothing follows any more.
        turn = None
        while turn != session.turn and session.status == "idle":
            turn = session.turn
            await asyncio.sleep(1.2)
        memo["ending"] = False
        if session.status != "idle":
            memo["ended"] = ""  # not over yet, so look again later
            return
        if session.handoff in ("asked", "reminded", "done"):
            return
        self.alert(session, "finished", "Finished its turn")
        await self.answer_caller(session)
        for call in self.called(session):  # those that finished while it was busy or handed off
            if call.answer is not None and not call.told:
                await self.report(call, self.get(call.session))

    # Calls between CLIs

    async def answer_caller(self, session: Session) -> None:
        call = self.calls.get(session.call or "")
        if call and session.reply:
            call.answer, call.told = session.reply, False
            self.save_call(call)
            await self.wake()
            await self.report(call, session)

    def called(self, caller: Session) -> list[Call]:
        return [call for call in self.calls.values() if call.caller == caller.id]

    def own_call(self, caller: Session, key: str) -> tuple[Call, Session]:
        call = self.calls.get(key)
        if call is None or call.caller != caller.id:
            raise SessionError(f"You have no call with the id {key}.")
        return call, self.get(call.session)

    def save_call(self, call: Call) -> None:
        self.store.put("call", call.id, asdict(call))

    def pick_model(self, cli: str, wanted: str, effort: str) -> tuple[str, str]:
        """Match what a person would say, such as "Astra 6.3", to an exact model and effort."""
        models = self.models.get(cli, [])
        if not models:
            return wanted, effort
        if not wanted:
            return "", effort

        def matching(said: str) -> list[Model]:
            words = set(re.findall(WORDS, said.lower()))
            exact = [m for m in models if said.lower() in (m.id.lower(), m.name.lower())]
            return exact or [
                m for m in models if words <= set(re.findall(WORDS, f"{m.id} {m.name}".lower()))
            ]

        matches = matching(wanted)
        if not matches:  # perhaps the effort was said with it, as in "Neon high"
            said, level = split_effort(wanted)
            matches, effort = matching(said) if level else [], level or effort
        if not matches:
            names = ", ".join(model.id for model in models)
            raise SessionError(
                f"{self.clis[cli].name} has no model matching {wanted.strip()!r}. It has: {names}"
            )
        model = matches[0]
        if effort and model.efforts and effort not in model.efforts:
            raise SessionError(f"{model.name} has these effort levels: {', '.join(model.efforts)}")
        return model.id, effort if model.efforts else ""

    async def call(
        self,
        caller: Session,
        cli: str,
        prompt: str,
        model: str = "",
        effort: str = "",
        title: str = "",
    ) -> Call:
        if caller.call:
            raise SessionError("A called session cannot call other CLIs.")
        if cli not in self.clis:
            raise SessionError(f"Unknown CLI {cli!r}. Choose from: {', '.join(self.clis)}")
        if cli == caller.cli:
            raise SessionError(
                f"You are running in {self.clis[cli].name} already. Use your own subagents instead."
            )
        limit = self.store.settings()["max_called_sessions"]
        running = [s for s in self.items.values() if s.call and s.running]
        if len(running) >= limit:
            raise SessionError(
                f"{limit} called sessions are already running, which is the limit."
                " Stop one with stop_call, or wait for the user to close one."
            )
        if not prompt.strip():
            raise SessionError("The prompt is empty.")
        model, effort = self.pick_model(cli, model, effort)
        call = Call(
            id=uuid.uuid4().hex[:8],
            caller=caller.id,
            session="",
            title=flatten(title or prompt, 80),
            created=time.time(),
        )
        self.calls[call.id] = call
        try:
            session = await self.start(
                project=caller.project,
                home=caller.home,
                cwd=caller.cwd,
                cli=cli,
                model=model,
                effort=effort,
                prompt=prompt,
                title=title,
                call=call.id,
            )
        except SessionError:
            del self.calls[call.id]
            raise
        call.session = session.id
        self.save_call(call)
        self.save(session)
        return call

    def call_state(self, call: Call, session: Session) -> dict:
        state = session.status
        handing_off = session.handoff in ("asked", "reminded")
        if call.answer is not None and (state == "idle" or handing_off):
            state = "finished"
        elif state == "idle":
            quiet = time.time() - session.status_since > INTERRUPTED_AFTER
            quiet = quiet and not session.subagents and not handing_off
            state = "interrupted" if quiet else "working"
        data = {
            "call_id": call.id,
            "title": call.title,
            "agent": self.clis[session.cli].name,
            "model": session.model,
            "state": state,
            "seconds_in_state": round(time.time() - session.status_since),
        }
        if session.notice:
            data["notice"] = session.notice
        if state == "waiting":
            data["hint"] = "The user has to answer this in the dashboard. Tell them."
        if session.context_percent is not None:
            data["context_used_percent"] = session.context_percent
        if call.answer is not None:
            data["reply"] = call.answer
        return data

    async def check_call(self, caller: Session, key: str, wait: float = 0) -> dict:
        call, session = self.own_call(caller, key)
        deadline = time.monotonic() + wait
        while True:
            session = self.get(call.session)
            state = self.call_state(call, session)
            if state["state"] in ("finished", "waiting", "interrupted", "ended"):
                if call.answer is not None and not call.told:
                    call.told = True
                    self.save_call(call)
                return state
            left = deadline - time.monotonic()
            if left <= 0:
                return state
            async with self.changed:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self.changed.wait(), min(left, 5))

    async def send_to_call(self, caller: Session, key: str, prompt: str) -> dict:
        call, session = self.own_call(caller, key)
        if not prompt.strip():
            raise SessionError("The prompt is empty.")
        if not session.running:
            session = await self.resume(session.id)
            await self.settle(session)
        if session.status == "waiting":
            raise SessionError("That agent is waiting for the user to answer a question on screen.")
        self.check_on_screen(session)
        if self.typed.get(session.id):
            raise SessionError("The user is writing in that session. Try again later.")
        call.answer, call.told = None, False
        self.save_call(call)
        session.status_since = time.time()
        await self.send_prompt(session, prompt)
        return {"call_id": call.id, "state": "working"}

    async def settle(self, session: Session, limit: float = 30) -> None:
        """Wait until a session that was just started can take a prompt."""
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(limit):
                while session.status == "starting":
                    await asyncio.sleep(0.3)
        await asyncio.sleep(1)

    async def report(self, call: Call, session: Session) -> None:
        """Tell an idle caller that a call has finished, unless it already knows."""
        await asyncio.sleep(3)
        caller = self.items.get(call.caller)
        if not caller or caller.status != "idle" or self.typed.get(caller.id):
            return
        if call.told or call.answer is None or caller.handoff in ("asked", "reminded"):
            return
        try:
            call.told = True  # first, as the caller can be quick
            await self.send_prompt(
                caller,
                f"[Countertop] Your call {call.id} to {self.clis[session.cli].name}"
                f' ("{call.title}") has finished. Read its reply with check_call.',
            )
        except SessionError:  # it cannot be told now, so it finds out when it looks
            call.told = False
        self.save_call(call)

    # Handoffs

    def stirred(self, session: Session) -> None:
        """Note that something happened which may start a turn."""
        self.memos.setdefault(session.id, {})["stirred"] = time.time()

    def check_handoffs(self) -> None:
        settings = self.store.settings()
        for session in list(self.items.values()):
            percent = session.context_percent
            if not session.running or percent is None:
                continue
            if session.handoff == "due" and percent < settings["handoff_percent"]:
                session.handoff = ""  # the user cleared the conversation
                self.save(session)
            elif not session.handoff and percent >= settings["handoff_percent"]:
                session.handoff = "due"
                self.save(session)
                text = f"Has used {percent:.0f}% of its context"
                if session.auto_handoff and self.typed.get(session.id):
                    text += ". Send or clear what is typed there, so that it can be handed off"
                self.alert(session, "context", text)
        for session in list(self.items.values()):
            if self.typed.get(session.id) or self.memos.get(session.id, {}).get("requesting"):
                continue
            if session.handoff == "due" and self.can_be_asked(session):
                self.background(self.ask_for_handoff(session))
            elif session.handoff in ("asked", "reminded") and self.forgot(session):
                self.background(self.remind(session))

    def can_be_asked(self, session: Session) -> bool:
        """Also in the middle of a turn, as a long one would fill up what is left."""
        if not session.auto_handoff or self.memos.get(session.id, {}).get("away"):
            return False
        if session.predecessor and time.time() - session.created < HANDOFF_PAUSE:
            return False
        rested = session.status == "idle" and time.time() - session.status_since > 3
        return session.status == "working" or rested

    def forgot(self, session: Session) -> bool:
        """Whether it was asked for a handoff, and nothing more will come of it by itself."""
        memo = self.memos.get(session.id, {})
        patience = COMMAND_QUIET if memo.get("command") else HANDOFF_QUIET
        quiet = time.time() - max(session.status_since, memo.get("stirred", 0)) > patience
        return session.status == "idle" and not session.subagents and quiet

    async def ask_for_handoff(self, session: Session) -> None:
        if session.handoff not in ("", "due", "failed"):
            raise SessionError("This session is already being handed off.")
        if session.status not in ("idle", "working"):
            raise SessionError("The session is not ready. Answer the question on its screen first.")
        if self.typed.get(session.id):
            raise SessionError("There is unsent text in this session. Send or clear it first.")
        parts = [self.store.settings()["handoff_prompt"], IN_THE_MIDDLE, OWN_SUBAGENTS]
        call = self.calls.get(session.call or "")
        if call and call.answer is None:
            parts.append(CALLED)
        if not session.home:
            parts.append(NO_DOCS)
        await self.ask(session, "asked", "\n\n".join(parts))

    async def ask(self, session: Session, state: str, prompt: str) -> None:
        """Note that it was asked only when it is sent. If the web server stops while this waits for
        a question on screen, the session is still due and will be asked again."""
        memo, before = self.memos.setdefault(session.id, {}), session.handoff
        if memo.get("requesting"):
            raise SessionError("This session is already being handed off.")

        def note() -> None:
            session.handoff = state
            self.stirred(session)
            self.save(session)

        memo["requesting"] = True
        try:
            await self.send_prompt(session, prompt, at_once=True, note=note)
        except (SessionError, HostError):
            session.handoff = before
            self.save(session)
            raise
        finally:
            memo["requesting"] = False

    async def remind(self, session: Session) -> None:
        """The turn ended without a resume prompt: remind once, then leave it to the user."""
        if session.handoff == "asked":
            await self.ask(
                session,
                "reminded",
                "The handoff is not finished yet. If subagents of yours have finished meanwhile,"
                " take in their results first. Then call the dashboard MCP tool `complete_handoff`"
                " with the resume prompt for the next session.",
            )
        elif session.handoff == "reminded":
            session.handoff = "failed"
            self.save(session)
            self.alert(session, "waiting", "Did not complete its handoff")
            if (call := self.calls.get(session.call or "")) and call.answer is None:
                await self.answer_caller(session)

    async def subagents_ended(self, session: Session) -> bool:
        """Whether all its helpers have ended. Some CLIs note that a little late."""
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(SUBAGENT_LAG):
                while session.subagents:
                    await asyncio.sleep(0.3)
        return not session.subagents

    async def complete_handoff(self, session: Session, resume_prompt: str) -> Session:
        if session.handoff not in ("asked", "reminded", "failed"):  # better late than never
            raise SessionError("No handoff was requested for this session.")
        if not resume_prompt.strip():
            raise SessionError("The resume prompt is empty.")
        if not await self.subagents_ended(session):
            raise SessionError(
                f"Not yet: {session.subagents} of your own subagents still run, and what they find"
                " would be lost. Wait until they finish, add their results, and call this again."
                " If one hangs or is not needed any more, stop it first."
            )
        if session.handoff not in ("asked", "reminded", "failed"):  # another one was quicker
            raise SessionError("This session was handed off already.")
        before, session.handoff = session.handoff, "done"
        try:
            successor = await self.start(
                project=session.project,
                home=session.home,
                cwd=session.cwd,
                cli=session.cli,
                model=session.model,
                effort=session.effort,
                permission=session.permission,
                prompt=resume_prompt,
                predecessor=session.id,
                call=session.call,
                files=session.files,  # the resume prompt may name files that were added here
            )
        except SessionError:
            session.handoff = before
            raise
        successor.title, successor.renamed = session.title, True  # one piece of work, one name
        successor.auto_handoff = session.auto_handoff
        session.successor = successor.id
        for call in self.calls.values():
            if call.caller == session.id:
                call.caller = successor.id
            if call.session == session.id:
                call.session = successor.id
            self.save_call(call)
        self.save(session)
        self.save(successor)
        self.publish({"type": "handoff", "from": session.id, "to": successor.id})
        self.alert(successor, "handoff", "Took over after a handoff")
        self.background(self.retire(session))
        return successor

    async def retire(self, session: Session) -> None:
        """Stop a handed-off session once its last turn is over."""
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(60):
                await asyncio.sleep(3)
                while session.status == "working":
                    await asyncio.sleep(0.5)
        self.stop(session.id)
