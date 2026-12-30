"""Understand what was typed after `claude`, `codex` or `agy` in an ordinary terminal.

Only plain interactive sessions are taken into the dashboard. For anything else, or anything
unknown, the answer is None and the CLI runs by itself, as if the dashboard did not exist.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

UUID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.IGNORECASE)

# Options without a value, with a value, and with an optional value.
OPTIONS: dict[str, tuple[set[str], set[str], set[str]]] = {
    "claude": (
        {
            *("-c", "--continue", "--dangerously-skip-permissions", "--fork-session"),
            *("--allow-dangerously-skip-permissions", "--verbose", "--ide", "--chrome"),
            *("--no-chrome", "--brief", "--disable-slash-commands"),
        },
        {
            *("--model", "--effort", "--permission-mode", "--add-dir", "--agent", "-n", "--name"),
            *("--append-system-prompt", "--fallback-model"),
        },
        {"-r", "--resume"},
    ),
    "codex": (
        {
            *("--dangerously-bypass-approvals-and-sandbox", "--yolo", "--search", "--last"),
            *("--all", "--no-daemon", "--approve-for-me", "--oss"),
        },
        {
            *("-m", "--model", "-s", "--sandbox", "-a", "--ask-for-approval", "-c", "--config"),
            *("-p", "--profile", "--add-dir", "--enable", "--disable"),
        },
        set(),
    ),
    "agy": (
        {"-c", "--continue", "--dangerously-skip-permissions", "--sandbox", "--no-server"},
        {
            *("--model", "--effort", "--mode", "--add-dir", "--agent", "--project"),
            *("-i", "--prompt-interactive", "-r", "--resume", "--conversation"),
        },
        set(),
    ),
}
PERMISSIONS = {
    "--dangerously-skip-permissions": "bypass",
    "--dangerously-bypass-approvals-and-sandbox": "bypass",
    "--yolo": "bypass",
    "bypassPermissions": "bypass",
    "acceptEdits": "edits",
    "accept-edits": "edits",
    "workspace-write": "edits",
    "plan": "plan",
    "default": "ask",
    "read-only": "ask",
}


@dataclass
class Arguments:
    command: str = ""  # "resume" or "fork", which Codex has as commands
    rest: tuple[str, ...] = ()
    fresh: bool = True  # a new conversation, not an earlier one
    native_id: str | None = None
    prompt: str = ""
    model: str = ""
    effort: str = ""
    permission: str = "own"  # whatever the CLI's own settings say


def understand(cli: str, args: list[str]) -> Arguments | None:
    plain, valued, optional = OPTIONS[cli]
    found = Arguments()
    if cli == "codex" and args[:1] in (["resume"], ["fork"]):
        found.command, found.fresh, args = args[0], False, args[1:]
    found.rest = tuple(args)
    words, queue = [], list(args)
    while queue:
        item = queue.pop(0)
        if item == "--":
            words += queue
            break
        if not item.startswith("-") or item == "-":
            words.append(item)
            continue
        name, equals, value = item.partition("=")
        if name in plain and not equals:
            value = ""
        elif name in valued:
            if not equals:
                if not queue:
                    return None
                value = queue.pop(0)
        elif name in optional:
            if not equals and queue and not queue[0].startswith("-"):
                value = queue.pop(0)
        else:
            return None
        note(cli, found, name, value)
    if found.command:
        if words and UUID.fullmatch(words[0]):
            found.native_id = words[0]
        found.prompt = words[1] if len(words) == 2 else ""
        return found if len(words) <= 2 else None
    # A single word is a subcommand, such as `claude mcp`. A prompt has spaces.
    if len(words) > 1 or (words and not any(char.isspace() for char in words[0])):
        return None
    found.prompt = found.prompt or (words[0] if words else "")
    return found


def note(cli: str, found: Arguments, name: str, value: str) -> None:
    earlier = {"--continue", "-r", "--resume", "--conversation"}
    if name in earlier or (name == "-c" and cli != "codex"):
        found.fresh = False
        if UUID.fullmatch(value):
            found.native_id = value
    elif name in ("--model", "-m"):
        found.model = value
    elif name == "--effort":
        found.effort = value
    elif name in ("-c", "--config") and value.startswith("model_reasoning_effort="):
        found.effort = value.partition("=")[2].strip("\"'")
    elif name in ("-i", "--prompt-interactive"):
        found.prompt = value
    elif name in PERMISSIONS:
        found.permission = PERMISSIONS[name]
    elif name in ("--permission-mode", "--mode", "-s", "--sandbox"):
        found.permission = PERMISSIONS.get(value, found.permission)
