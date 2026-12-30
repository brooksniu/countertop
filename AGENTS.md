# Countertop

A locally hosted web dashboard giving one project-based view of Claude Code,
Codex and Antigravity (`agy`) sessions.

Read `docs/STATUS.md` for known gaps and to-dos, and `docs/design.md` for the agreed design.
Read `docs/how-it-works.md` before changing how a CLI is launched or read, and `docs/testing.md` before trying anything out.
Update `docs/STATUS.md` when you finish a piece of work.

## Principles

- Run the real CLIs in real terminals. No API proxying, custom memory or custom tool frameworks.
- An agent calling another CLI is the same as the user prompting it: a normal, visible session.
- Sessions start with the CLI's full permission bypass by default. The user can pick a stricter level.
- Hand off at 80% of the model's full context window instead of compacting. Ask at once, also during a turn, but never interrupt a step, and let the CLI's own subagents finish first.
- What a handoff writes is up to the project's own docs. The dashboard only needs a resume prompt back.
- Every Git repository the dashboard creates is private unless the user explicitly chooses otherwise.
- Listen on 127.0.0.1 only. Remote access goes through Cloudflare Tunnel and Access.
- Delete from a CLI's own history only when the user confirms Delete for that one session. Never edit the user's global CLI configuration. Pass settings per launch.

## Where things are written down

| What | Where |
| --- | --- |
| Known gaps, to-dos and ideas | `docs/STATUS.md` |
| What was agreed | `docs/design.md` |
| Facts about the CLIs, and traps | `docs/how-it-works.md` |
| How to try and release a change | `docs/testing.md` |
| Terms, and the main decisions | `GLOSSARY.md`, `docs/adr/` |
| A larger piece of work that needs a spec or several tickets | GitHub Issues |
