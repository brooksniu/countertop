# Status

## Known gaps

- A handoff cannot be asked for while a message is half typed, a question is open, or Claude Code shows its list of agents.
  If Claude Code shows a menu or its transcript (Ctrl + O), the request is typed but gets lost, and only the end of the turn
  brings a reminder. A long turn can still fill up the context window then.

- Codex has a tool that asks a question while the agent works on (`request_user_input_async`). The dashboard does not notice
  such a question, and it is not known whether the Enter of a handoff would answer it. The models tried so far did not have it.

- `/new` typed in Codex just as a handoff is due can send the handoff message into the new, empty conversation. Codex
  notes the new conversation only with its first prompt, so the dashboard cannot tell yet.

- When a folder inside a project becomes a project of its own, sessions started there go along, but what Claude remembered
  stays in the memory folder of the project around it. Nothing copies it, unlike Move to another project.

- A process that ends the user's service manager ends every session (`docs/testing.md`). The
  sessions can be resumed, but what they were running is lost.

- Each backspace lowers the server's count of what is typed and not sent, also one that finds nothing to delete. With text
  left behind the cursor, many of them make the prompt look empty, and a handoff or a file would be typed into it.

- When the web server stops for a restart, its log sometimes shows "Event loop is closed" from asyncio. It has had no effect.

## Ideas, not agreed yet

- Antigravity's live voice mode
- Phone notifications
- A file and diff viewer
