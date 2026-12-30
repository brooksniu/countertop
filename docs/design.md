# Design

What was agreed. Terms are defined in `GLOSSARY.md`.

## Projects and sessions

- The list shows what is on disk. Every folder in the projects folder is a project, and one that is made, moved or deleted there without the dashboard is followed within seconds.
- The projects folder is the one the dashboard itself was put in, or `~/projects` when that is the home folder. Another one can be chosen in the settings. Nothing is moved or deleted then. A project outside it is on the list as long as it has a session that was started or resumed in the dashboard and is not archived, and quick sessions stay quick sessions. Going back leaves everything as it was. The same holds when the usual folder is another one after a restart, because the dashboard was moved. A Git repository cannot be the projects folder, as it is a project.
- A folder without Git that holds Git repositories, or a project chosen further down, is a group: a heading in the list, with every folder in it as a project under it, at any depth. Nothing about that is saved, so it is a project again when it holds none any more. Its button starts a new project in there. It shows while the mouse is over the heading, and always on a touch screen. New session does not offer it, and sessions it already had stay under the heading. New project says so before a folder becomes one.
- A Git repository is always one project. Of the folders inside it, only those chosen in New project are listed under it.
- Sessions that were started in a folder follow it when it becomes a project. When the folder is gone, they are listed with what was around it.
- A session belongs for good to the project it was started in or moved to, or to none if it is a quick session. Where it is listed is worked out from that each time, and its memory stays with the project it belongs to.
- A prompt that is being written stays with its project, also when that leaves the list.
- New project shows the folders from the projects folder on. The project is a new folder in the one that is open, or that folder itself. The name can include a folder in between, as in `folder/my-app`. Nothing outside it can be chosen. A folder elsewhere joins the list only when a session is started there in a terminal, or goes there with `/cd`. Only such a folder, or one chosen inside a repository, can be removed from it, as neither is listed by itself.
- Quick sessions are for anything that belongs to no project. They run in the projects folder itself, have a permanent place at the bottom of the sidebar, which opens when there are any, and are ordinary sessions otherwise. As they have no docs, a handoff puts everything into the resume prompt. One can be moved to a project later (Claude Code only).
- A session started deeper inside a project folder is listed under that project.
- A session can be shown on several screens at once, in browsers and in ordinary terminals, and used from each. With the shell lines installed, `claude`, `codex` and `agy` typed in a terminal start a shared session. What was typed is passed on unchanged, and anything that is not a plain session runs as if the dashboard did not exist.
- The screen used last decides the size. Typing, pressing, scrolling and coming back to its window count as use. A terminal that is too small for it shows a note until it is used again.
- Closing a terminal only disconnects it.
- External sessions are listed too. Finished ones can be resumed; running ones are shown as running elsewhere.
- A session is the CLI's real terminal. There is no chat view.
- A new session picks CLI, model, effort and permission level. The last choice is remembered per project. Without one, the form starts with Claude Code, and with Opus 5.6, GPT-6.3-Astra or Gemini Neon, depending on the CLI, each at high effort. "Default" in its lists means the CLI's own default. Full bypass is the default permission level.
- Every session is told never to stop a process through its parent, as that can end every session at once.
- Sessions keep running when the browser closes or the dashboard restarts. After a reboot they are listed with a Resume button and nothing starts by itself.
- New projects start with Git on this machine only, unless the folder is in a repository already. A GitHub repository is an option that is off by default, and private unless chosen otherwise.

## Calls between CLIs

- Agents call another CLI only when the user asks for it. This is an instruction, not enforced.
- A caller can start a session with a chosen CLI and model, check progress, read the reply, follow up and stop it.
- Called sessions run in the same project folder with full bypass.
- At most 4 called sessions run at once (adjustable). A called session cannot make calls. Both are enforced.
- Subagents inside a CLI are not calls and are not limited.

## Handoffs

- Every CLI uses the model's full context window. The handoff point is 80% of it (adjustable). Antigravity compacts by itself at 512K tokens, so its handoff point is 80% of that.
- A successor is not handed off again automatically in its first 10 minutes, so handoffs cannot loop.
- The dashboard asks as soon as the handoff point is reached, also in the middle of a turn. Nothing is interrupted: the agent finishes the step it is on and leaves the rest to its successor. Hand off now works the same way. (Changed on 2026-12-30. Until then it waited for the turn to end, and a turn of half an hour filled up the context window.)
- It does wait for a half-typed message to be sent or cleared, and for the answer to a question on screen.
- Subagents of the CLI itself would be lost with the session. So the agent stops its own work, lets them finish and takes in their results first, and the handoff is refused while one still runs. Called sessions in other CLIs are not waited for, as they go on and move to the successor.
- It sends an editable prompt: update the docs the way this project does it, then return a resume prompt. The agent decides what to write. The dashboard adds the rules about subagents to it.
- The successor starts with the same CLI, model, effort and permission level, and continues. If the old session was waiting for the user, the successor asks the same thing.
- The successor takes over the old session's tab, name and place in the list. The old session stops and goes to the archive, linked to its successor. Calls in progress move to the successor.
- Automatic handoff can be switched off per session, and every session has a "Hand off now" button.

## Memory

- Claude Code's project memory is stored in `.agent-memory/claude/` in the project and tracked in Git. This is on for everything in the projects folder and off for folders elsewhere. It is settled when Claude Code first runs in a folder, so it does not depend on the projects folder later.
- This is the default and has no switch in the menu. Only folders elsewhere start without it and offer it.
- Codex has one memory store for everything, in its own folder, and it is off by default. Antigravity's program describes a global and a per-project memory, but on 2026-12-28 its agent had no memory tool. Neither can be kept in the project, so shared knowledge belongs in `AGENTS.md` and the project's docs, which all three CLIs read.

## Archive

- Any session can be archived from its menu. A running one is stopped first, after a confirmation, and idle sessions it called go with it. One that still works carries on, so that no work is lost by accident.
- Archived sessions have a page of their own. They can be read, restored or resumed. Nothing is deleted.
- Codex has an archive of its own, and the two are kept in step. Claude Code and Antigravity have none that can be reached from outside, so theirs exists only in the dashboard.
- A session that is over is shown as a plain, read-only conversation. ADR 0001 is about live sessions, which stay real terminals.

- Deleting is separate and permanent. After a confirmation, the conversation is removed from the dashboard and from the CLI itself. If the CLI does not delete it, it stays in the list.
- Each session in the list has a menu with Rename, Copy session ID, Archive and Delete.

## Moving a session

- A Claude Code session can move to another project from its menu, with its whole conversation and ID. This uses Claude Code's own `/cd`, then restarts the session so that it uses the project's memory folder.
- Its old project's memories can be copied along. They stay in the old project too, and nothing in the new one is overwritten.
- A session moved by typing `/cd` is followed to its new project.
- Codex and Antigravity have no such command, so their sessions cannot be moved.

## Voice

- The microphone button uses each CLI's own voice feature with the microphone and speaker of the device the browser runs on. The dashboard does not recognise or produce speech.
- Claude Code and Antigravity dictate into the prompt and do not send it. Codex holds a spoken conversation.
- One shortcut starts and stops talking in every CLI. It is Ctrl + Space, can be changed in Settings, and is kept per browser. In an ordinary terminal the CLIs keep their own keys.
- The browser's microphone is opened when someone starts to talk and closed completely when they stop. Nothing stays connected in between. Sound leaves the browser only while a session is recording.

## Files

- Files and pictures can be pasted, dropped or picked with the paperclip, on a running session and in the New session form. Plain text pastes as before.
- A file goes to this machine, and its path into the prompt. It is not sent: the user presses Enter.
- It waits, and says why, while the session is starting, has a question on screen or is being handed off. Then it goes in by itself, after a handoff into the session that took over.
- One file can be up to 1 GB. It goes on by itself after a lost connection.
- They are kept in the dashboard's own folder, so nothing lands in a project or in Git. They stay when a session ends, is archived or handed off, and go when the last session that uses them is deleted. A session is told which folder it is, but not what is in it.
- Downloading from a session and a file viewer are not part of this.

## Usage

- The usage page shows what is left of each plan's limits with reset times, and tokens per day. No dollar costs.
- The strip at the bottom shows rings for each CLI's own models, in its colour, that fill up as a limit is used. Limits of other models in Antigravity are on the usage page.
- Claude Code's limits come from its status line, so they are as recent as its last activity in the dashboard.

## Interface

- Projects are in alphabetical order, upper and lower case alike, and never move because of what goes on in them. The same holds inside a group. In a project, running sessions come first, in the order they were started, then the ended ones, newest first.
- Dark theme. Projects and sessions in a sidebar on the left that one button hides and shows, terminal tabs with an optional side-by-side split, and a thin usage strip that opens the usage page.
- The tabs are grouped by project, in the order of the sidebar. Only a project that is on screen shows its tabs. Every other one is its name with the number of tabs, in the colour for attention when one of them needs input. Pressing it opens what was last looked at there. Pressing the name of the project on screen folds and unfolds it. Each project has an outline in a colour of its own, which it keeps in that browser, and quick sessions are grey. The tabs get narrower together when there are many, and names of projects stay whole. A phone has no tabs, as it shows one session at a time.
- Buttons that are always on screen are icons with a name that shows on hover. Buttons in forms, dialogs and menus are words.
- A button that opens something closes it when pressed again. For a page, that means going back to whatever was open before it.
- A session's context bar is full at the handoff, not at the end of the context window. With automatic handoff off, it shows the whole window.
- A badge and a browser notification when a session needs input, finishes or hands off.
- Holding a finger on a terminal marks the word there. Moving on, or one of the two handles, marks more, and Copy and Paste show next to it, and Cut for what is typed in the prompt. The delete key also deletes what is marked there. The picture stands still meanwhile and catches up when it is put away with a tap.
- Usable on a phone: one terminal at a time, the sidebar slides over it, and there are on-screen Esc, Tab, Ctrl and arrow keys. The top row gives up the model and permissions, but never the context bar, the microphone or the menu.
- Open tabs and a half-written New session form belong to each browser. A session, with whatever is typed in it, is the same everywhere.

## Remote access

- The server listens on 127.0.0.1 and is published through the user's existing Cloudflare Tunnel.
- The dashboard also verifies Cloudflare Access's signed login on every remote request.

## Not in the first version

Chat view, phone notifications, separate Git worktrees and a file browser.
