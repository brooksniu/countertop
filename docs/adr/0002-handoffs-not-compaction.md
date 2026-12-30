# Handoffs, not compaction

Work that outgrows a context window continues in a new session, started from a resume prompt the old one wrote after updating the project's docs. We do not rely on the CLIs' automatic compaction, because its summary is invisible and untracked, while docs are reviewable and in Git.

Codex has no off switch for compaction: it always runs at 90% of the configured window. So the dashboard launches Codex with the model's maximum window, which puts the 80% handoff point first. This is why `model_context_window` is raised at launch.

## Consequences

The request for a handoff goes into the running turn. At first the dashboard waited for the turn to end. On 2026-12-30 a Claude Code session worked on for 32 minutes after it had passed 80%, until it stopped with "Prompt is too long". From there it could not even write its resume prompt.

The CLI's own subagents end with the session, so the agent has to wait for them. It is told so at once and starts nothing new meanwhile. Asking only after they finish would not do: in that same session, one ran until a minute before the end.

A session can still reach the limit when nothing can be typed into it, because of a half-written message, an open question or a menu. Codex then compacts, and Claude Code stops with a context-limit error. Sessions past the handoff point are marked so the user can step in.
