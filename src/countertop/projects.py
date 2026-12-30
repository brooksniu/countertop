"""Which folders are projects, and creating new ones."""

from __future__ import annotations

import asyncio
import os
import re
import shutil
from collections.abc import Callable
from pathlib import Path

from .clis import CLAUDE_DIR, folder_name, output, tool_environment
from .config import PROJECTS_ROOT, Store

QUICK = "Quick sessions"
MEMORY = ".agent-memory/claude"
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")


class Projects:
    def __init__(self, store: Store, usual: Path = PROJECTS_ROOT, earlier: Path | None = None):
        self.store, self.usual = store, usual
        # The projects that sessions on the list belong to. Sessions tells them.
        self.in_use: Callable[[], set[str]] = set
        # Every folder that was the projects root once. The last one is in use.
        self.roots: list[str] = store.get("folders", "roots", [])
        first = not self.roots  # since the projects root can be another one
        if first and earlier and not store.empty() and earlier.is_dir() and earlier != usual:
            settings = store.get("settings", "global", {})
            store.put("settings", "global", settings | {"projects_folder": str(earlier)})
        self.use()
        if first:
            for path, extra in store.all("project").items():
                if self.below(Path(path)) and extra.pop("added", None):
                    store.put("project", path, extra | {"chosen": True})

    def use(self) -> None:
        """Use the folder in the settings as the projects root from now on, or the usual one."""
        if folder := self.store.settings()["projects_folder"]:
            self.root = Path(folder)  # not made when it is missing, as its disk may only be away
        else:
            self.root = self.usual
            self.root.mkdir(parents=True, exist_ok=True)  # quick sessions run in it from the start
        new = str(self.root)
        if self.roots[-1:] != [new]:
            self.roots = [*(root for root in self.roots if root != new), new]
            self.store.put("folders", "roots", self.roots)

    def apart(self, path: str) -> bool:
        """Whether a project is outside the projects root, or in an earlier one inside it. What is
        on the disk does not put it on the list then, but a session does."""
        folder = Path(path)
        inner = (Path(root) for root in self.roots if self.below(Path(root)))
        return not self.below(folder) or any(folder.is_relative_to(root) for root in inner)

    def memory_here(self, project: str) -> bool:
        """Whether Claude Code keeps its memory of a project in the project. Without a choice this
        depends on the projects root, and must not change with it. So the first look settles it."""
        extra = self.store.get("project", project, {})
        if "memory" not in extra:
            extra = {"memory": Path(project).is_relative_to(self.root)}
            self.update(project, **extra)
        return extra["memory"]

    def checked(self, path: str) -> str:
        """A folder that can be the projects root, or nothing if it is the usual one."""
        try:
            folder = Path(path).expanduser() if path else self.usual
            if not folder.is_absolute():
                raise ValueError("Use the full path of the projects folder, or one with ~.")
            folder = folder.resolve()
            # One that was used before keeps its name, which can be a link. The sessions have it.
            before = [root for root in self.roots if Path(root).resolve() == folder]
            if folder == self.usual.resolve() and (not before or str(self.usual) in before):
                self.usual.mkdir(parents=True, exist_ok=True)
                return ""
            there = folder.is_dir()
        except (OSError, RuntimeError):  # too long, links in a circle, or a ~ of nobody
            raise ValueError("That projects folder cannot be opened.") from None
        if not there:
            raise ValueError(f"There is no folder at {folder}.")
        if folder == Path("/") or not os.access(folder, os.R_OK | os.W_OK | os.X_OK):
            raise ValueError(f"{folder} cannot be the projects folder.")
        if has_git(folder):
            raise ValueError(
                f"{folder} is a Git repository, so a project. Use the folder around it."
            )
        return before[-1] if before else str(folder)

    def list(self) -> list[dict]:
        """The projects root, every folder in it, and folders that were added.

        A folder that has no Git itself but holds repositories is a group: a heading, with every
        folder in it listed the same way. All of that is read from the disk each time. What is
        saved only adds folders that this does not find, and what was last chosen for each: in the
        projects root those chosen in New project, and elsewhere those that a session was typed in.
        A project that is not in the projects root is also listed while it has a session.
        """
        saved = self.store.all("project")
        kept = {p for p, extra in saved.items() if extra.get(self.kind(p)) and os.path.isdir(p)}
        used = {path for path in self.in_use() if self.apart(path) and os.path.isdir(path)}
        added = sorted((kept | used) - {str(self.root)})
        holders = {str(f) for path in kept for f in Path(path).parents if self.below(f)}
        found = {}

        def look(folder: str, around: dict | None) -> None:
            for name in subfolders(folder):
                path = os.path.join(folder, name)
                git = has_git(path)
                # A link can lead back to what is around it.
                inside = [] if git or os.path.islink(path) else subfolders(path)
                holds = (has_git(os.path.join(path, each)) for each in inside)
                group = bool(inside) and (path in holders or any(holds))
                item = found[path] = {
                    "path": path,
                    "name": f"{around['name']}/{name}" if around else name,
                    "parent": around and around["path"],
                    "group": group,
                    "git": git,
                    "added": False,
                    "memory": True,
                }
                if group:
                    look(path, item)

        look(str(self.root), None)
        for path in added:
            if path not in found:  # in a repository, or not in the projects root at all
                around = [str(folder) for folder in Path(path).parents]
                parent = next((folder for folder in around if folder in found), None)
                ours = Path(path).is_relative_to(self.root)
                name = self.short(Path(path))
                if parent:
                    name = f"{found[parent]['name']}/{Path(path).relative_to(parent)}"
                names = {item["name"] for item in found.values()}
                while name in names and name != path[1:]:  # with one more folder around it
                    name = "/".join(Path(path).parts[-name.count("/") - 2 :])
                found[path] = {
                    "path": path,
                    "name": name,
                    "parent": parent,
                    "group": False,
                    "git": ours,
                    "added": path in kept,
                    "memory": ours,
                }
        for path, item in found.items():
            extra = saved.get(path, {})
            item["last"] = extra.get("last", {})
            item["memory"] = extra.get("memory", item["memory"])
        # For quick sessions, which belong to no project. Their memory stays where Claude keeps
        # it, because this folder is not a repository. The last choice for one can be from before
        # the projects root was this one.
        root = {"path": str(self.root), "name": QUICK, "root": True, "parent": None}
        root |= {"group": False, "git": False, "added": False, "memory": False}
        lasts = (saved.get(path, {}).get("last") for path in reversed(self.roots))
        root["last"] = next(filter(None, lasts), {})
        return [root, *sorted(found.values(), key=lambda item: item["name"].lower())]

    def get(self, path: str) -> dict | None:
        return next((item for item in self.list() if item["path"] == path), None)

    def paths(self) -> set[str]:
        return {item["path"] for item in self.list()}

    def owner(self, cwd: str, known: set[str] | None = None) -> str | None:
        """The project a folder belongs to: the deepest one that contains it."""
        known = self.paths() if known is None else known
        around = [cwd, *map(str, Path(cwd).parents)]
        return next((path for path in around if path in known), None)

    def below(self, folder: Path) -> tuple[str, ...]:
        """The way to a folder from the projects root, or nothing if it is not in there."""
        return folder.relative_to(self.root).parts if folder.is_relative_to(self.root) else ()

    def kind(self, path: str) -> str:
        """What puts a folder on the list that is not found there by itself."""
        return "chosen" if self.below(Path(path)) else "added"

    def short(self, folder: Path) -> str:
        """Its name on the list: the way to it from the projects root, or the nearest one before."""
        if below := self.below(folder):
            return "/".join(below)
        roots = [root for root in self.roots if Path(root) in folder.parents]
        return str(folder.relative_to(max(roots, key=len, default=folder.parent)))

    def inside(self, path: str | Path) -> Path:
        """A folder the page asks for. Links are followed first, so that none leads elsewhere."""
        try:
            root, folder = self.root.resolve(), Path(path).resolve()
        except (OSError, RuntimeError):  # too long, or links in a circle
            raise ValueError("That folder cannot be opened.") from None
        if not folder.is_relative_to(root):
            raise ValueError(f"Choose a folder in {self.root}.")
        below = folder.relative_to(root)
        if any(part.startswith(".") for part in below.parts):
            raise ValueError("Hidden folders cannot be projects.")
        return self.root / below

    def repository(self, folder: Path) -> Path | None:
        """The Git repository a folder inside the projects root belongs to."""
        around = [folder, *folder.parents]
        around = around[: around.index(self.root)]
        return next((place for place in around if has_git(place)), None)

    def browse(self, path: str = "") -> dict:
        """One folder and what is in it, for choosing where a new project goes."""
        folder = self.inside(path or self.root)
        try:
            with os.scandir(folder) as entries:
                names = [e.name for e in entries if e.is_dir(follow_symlinks=False)]
        except OSError as error:
            raise ValueError(f"{folder} cannot be opened: {error.strerror}.") from None
        groups = {item["path"]: item["group"] for item in self.list()}
        around = [folder, *folder.parents]
        repository = self.repository(folder)
        return {
            "path": str(folder),
            "short": "" if folder == self.root else self.short(folder),
            "above": [
                {"name": place.name, "path": str(place)}
                for place in reversed(around[: around.index(self.root) + 1])
            ],
            "folders": [
                {
                    "name": name,
                    "path": str(folder / name),
                    "project": groups.get(str(folder / name)) is False,
                }
                for name in sorted(names, key=str.lower)
                if shown(name)
            ],
            "project": groups.get(str(folder)) is False,
            "group": groups.get(str(folder), False),
            "repository": self.short(repository) if repository else "",
        }

    def update(self, path: str, **changes) -> None:
        self.store.put("project", path, self.store.get("project", path, {}) | changes)

    def add(self, path: str) -> str:
        """Put a folder outside the projects root on the list, as a session was started there."""
        folder = Path(path).expanduser()
        if not folder.is_absolute():
            raise ValueError("Use the full path of the folder.")
        folder = folder.resolve()
        if not folder.is_dir():
            raise ValueError(f"There is no folder at {folder}.")
        if folder in (Path("/"), Path.home(), self.root.resolve()):
            raise ValueError("Choose a project folder, not one that contains all your projects.")
        self.update(str(folder), added=True)
        return str(folder)

    def memory_folder(self, home: str, cwd: str) -> Path:
        """Where Claude Code keeps what it remembers in a session. One without a project uses its
        own place for the folder it runs in."""
        if home and self.memory_here(home):
            return Path(home) / MEMORY
        return CLAUDE_DIR / "projects" / folder_name(home or cwd) / "memory"

    @staticmethod
    def memories(folder: Path) -> list[str]:
        return sorted(path.name for path in folder.glob("*.md") if path.name != "MEMORY.md")

    @classmethod
    def copy_memories(cls, old: Path, new: Path) -> None:
        """Add the notes in one memory folder to another. What is there already is not changed."""
        if not old.is_dir():
            return
        new.mkdir(parents=True, exist_ok=True)
        for name in cls.memories(old):
            if not (new / name).exists():
                shutil.copyfile(old / name, new / name)
        lists = [
            (f / "MEMORY.md").read_text() if (f / "MEMORY.md").exists() else "" for f in (new, old)
        ]
        have = lists[0].splitlines()
        extra = [line for line in lists[1].splitlines() if line not in have]
        if extra:
            (new / "MEMORY.md").write_text("\n".join([*have, *extra]) + "\n")

    def remove(self, path: str) -> None:
        """Take a folder off the list that is only there because it was added."""
        if not (self.get(path) or {}).get("added"):
            raise ValueError("The list shows every folder that is there.")
        # What was chosen for it stays, as its archived sessions can come back.
        self.update(path, **{self.kind(path): False})

    async def create(
        self, name: str, github: bool, private: bool = True, parent: str = ""
    ) -> tuple[str, str]:
        """Make a new folder a project, or the parent itself when there is no name.

        It gets Git unless it has it already, and optionally a GitHub repository.
        Returns the path and a warning, which is empty when everything worked.
        """
        folder = self.inside(parent or self.root)
        if not os.access(folder, os.R_OK | os.X_OK) or not os.path.isdir(folder):
            raise ValueError(f"{folder} cannot be opened.")
        if name:
            if not all(NAME.fullmatch(part) for part in name.split("/")):
                raise ValueError("Use letters, numbers, dots, dashes and underscores for the name.")
            folder = self.inside(folder / name)
            if os.path.lexists(folder):
                raise ValueError(f"{folder} already exists. Open it in the list above to use it.")
        elif folder == self.root:
            raise ValueError("Type a name, or open a folder first.")
        elif known := self.get(str(folder)):
            what = "holds projects" if known["group"] else "is a project already"
            raise ValueError(f"{self.short(folder)} {what}. Type a name to create one inside it.")
        repository = self.repository(folder)
        if github and repository:
            raise ValueError(f"It is in the Git repository {self.short(repository)} already.")
        if github and not NAME.fullmatch(folder.name):
            raise ValueError(f"GitHub does not take {folder.name} as a name.")
        try:
            folder.mkdir(parents=True, exist_ok=not name)
        except OSError as error:
            raise ValueError(f"{folder} could not be made: {error.strerror}.") from None
        if len(self.below(folder)) > 1:
            self.update(str(folder), chosen=True)
        if repository:
            return str(folder), ""
        try:
            await run("git", "init", "-b", "main", str(folder))
        except RuntimeError as error:
            return str(folder), f"The project is there, but Git did not start in it: {error}"
        if not github:
            return str(folder), ""
        visibility = "--private" if private else "--public"
        try:
            await run("gh", "repo", "create", folder.name, visibility, f"--source={folder}")
        except RuntimeError as error:
            return str(
                folder
            ), f"The project was created, but its GitHub repository was not: {error}"
        return str(folder), ""

    @staticmethod
    async def github_ready() -> bool:
        try:
            return bool((await output("gh", "auth", "token", timeout=10)).strip())
        except (OSError, TimeoutError):
            return False


def subfolders(folder: str) -> list[str]:
    try:
        names = os.listdir(folder)
    except OSError:
        return []
    return [name for name in names if shown(name) and os.path.isdir(os.path.join(folder, name))]


def shown(name: str) -> bool:
    """Whether a folder is offered at all. The page could not ask for one that is not text."""
    return not name.startswith(".") and not any("\ud800" <= char <= "\udfff" for char in name)


def has_git(folder: str | Path) -> bool:
    return os.path.exists(os.path.join(folder, ".git"))


async def run(*argv: str) -> None:
    try:
        process = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
            env=tool_environment(argv[0]),
        )
    except FileNotFoundError:
        raise RuntimeError(f"{argv[0]} is not installed.") from None
    try:
        _, error = await asyncio.wait_for(process.communicate(), 60)
    except TimeoutError:
        process.kill()
        raise RuntimeError(f"{argv[0]} took too long.") from None
    if process.returncode:
        lines = error.decode(errors="replace").strip().splitlines()
        raise RuntimeError(lines[-1] if lines else f"{argv[0]} failed.")
