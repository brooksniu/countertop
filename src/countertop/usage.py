"""What is left of each plan, and how many tokens were used per day."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from .clis import AGY_DIR, CLAUDE_DIR, HOME, Codex, json_lines, output, timestamp
from .config import Store

log = logging.getLogger("countertop.usage")
STALE = 300


class Usage:
    def __init__(self, store: Store):
        self.store = store
        self.limits: dict[str, dict] = store.all("limits")
        self.days: dict[str, dict[str, int]] = store.all("days")
        self.files: dict[str, tuple[int, dict[str, int]]] = {}
        self.checked = 0.0
        self.lock = asyncio.Lock()
        self.publish = lambda event: None

    def record(self, cli: str, limits: list[dict]) -> None:
        # Antigravity has reported 101% remaining, so keep every reading within 0 to 100.
        limits = [item | {"used": min(100, max(0, item["used"]))} for item in limits]
        previous = self.limits.get(cli)
        self.limits[cli] = {"limits": limits, "as_of": time.time()}
        if not previous or previous["limits"] != limits:
            self.store.put("limits", cli, self.limits[cli])
            self.publish({"type": "limits", "limits": self.limits})

    def report(self) -> dict:
        return {"limits": self.limits, "days": self.days, "as_of": self.checked}

    async def refresh(self, force: bool = False) -> dict:
        async with self.lock:
            if force or time.time() - self.checked > STALE:
                self.checked = time.time()
                parts = (self.codex(), self.antigravity(), asyncio.to_thread(self.count_tokens))
                for result in await asyncio.gather(*parts, return_exceptions=True):
                    if isinstance(result, BaseException):
                        log.warning("reading usage failed: %r", result)
                for cli, days in self.days.items():
                    self.store.put("days", cli, days)
        return self.report()

    async def codex(self) -> None:
        """Ask Codex itself, over its app-server protocol."""
        answers = await codex_requests("account/rateLimits/read", "account/usage/read")
        limits = answers.get("account/rateLimits/read", {}).get("rateLimits") or {}
        if found := Codex.limits(limits.get("primary"), limits.get("secondary")):
            self.record("codex", found)
        buckets = answers.get("account/usage/read", {}).get("dailyUsageBuckets") or []
        if buckets:
            self.days["codex"] = {item["startDate"]: item["tokens"] for item in buckets}

    async def antigravity(self) -> None:
        limits = []
        for line in (await output("agy", "usage")).splitlines():
            group, _, rest = line.partition("\t")
            cells = rest.split("\t")
            if len(cells) < 2 or not cells[1].endswith("%"):
                continue
            limits.append(
                {
                    "group": "Gemini models" if group.startswith("Gemini") else "Other models",
                    "window": "Weekly" if "Weekly" in cells[0] else "5-hour",
                    "used": round(100 - float(cells[1].rstrip("%")), 1),
                    "resets_at": timestamp(cells[2]) if len(cells) > 2 else None,
                }
            )
        if limits:
            self.record("agy", limits)

    def count_tokens(self) -> None:
        """Add up the tokens in the logs. Only files that changed are read again."""
        claude = (CLAUDE_DIR / "projects").glob("*/**/*.jsonl")
        agy = (AGY_DIR / "brain").glob("*/.system_generated/logs/transcript.jsonl")
        for cli, paths, reader in (("claude", claude, claude_days), ("agy", agy, agy_days)):
            totals: dict[str, int] = defaultdict(int)
            for path in paths:
                with contextlib.suppress(OSError):
                    size = path.stat().st_size
                    known = self.files.get(str(path))
                    if not known or known[0] != size:
                        known = self.files[str(path)] = (size, reader(path))
                    for day, tokens in known[1].items():
                        totals[day] += tokens
            # A CLI may clean up old logs. Keep what was counted while they existed.
            old = self.days.get(cli, {})
            self.days[cli] = {d: max(totals.get(d, 0), old.get(d, 0)) for d in totals | old}


def local_day(text: str) -> str | None:
    when = timestamp(text)
    return datetime.fromtimestamp(when).strftime("%Y-%m-%d") if when else None


def claude_days(path: Path) -> dict[str, int]:
    seen: dict[str, tuple[str, int]] = {}
    for item in json_lines(path):
        message = item.get("message")
        usage = message.get("usage") if isinstance(message, dict) else None
        day = local_day(item.get("timestamp", ""))
        if usage and day:  # one reply is logged once per part, with the same usage
            tokens = sum(
                v for k, v in usage.items() if k.endswith("_tokens") and isinstance(v, int)
            )
            seen[message.get("id") or item.get("uuid", "")] = (day, tokens)
    return add_up(seen.values())


def agy_days(path: Path) -> dict[str, int]:
    found = []
    for item in json_lines(path):
        day = local_day(item.get("created_at", ""))
        tokens = sum(
            item.get(k) or 0 for k in ("input_tokens", "cache_read_tokens", "output_tokens")
        )
        if day and tokens:
            found.append((day, tokens))
    return add_up(found)


def add_up(pairs) -> dict[str, int]:
    days: dict[str, int] = defaultdict(int)
    for day, tokens in pairs:
        days[day] += tokens
    return dict(days)


async def codex_requests(*methods: str) -> dict[str, dict]:
    process = await asyncio.create_subprocess_exec(
        str(HOME / ".local/bin/codex") if (HOME / ".local/bin/codex").exists() else "codex",
        "app-server",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        limit=8 * 1024 * 1024,
    )
    client = {"name": "countertop", "title": "Countertop", "version": "0.1"}
    messages = [{"id": 0, "method": "initialize", "params": {"clientInfo": client}}]
    messages.append({"method": "initialized"})
    messages += [{"id": n, "method": m} for n, m in enumerate(methods, 1)]
    answers: dict[str, dict] = {}
    try:
        process.stdin.write(b"".join(json.dumps(m).encode() + b"\n" for m in messages))
        async with asyncio.timeout(25):
            while len(answers) < len(methods):
                line = await process.stdout.readline()
                if not line:
                    break
                reply = json.loads(line)
                if isinstance(reply.get("id"), int) and reply["id"] > 0 and "method" not in reply:
                    answers[methods[reply["id"] - 1]] = reply.get("result") or {}
    finally:
        with contextlib.suppress(ProcessLookupError):
            process.terminate()
        await process.wait()
    return answers
