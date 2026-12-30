# How it works

Facts here were measured on 2026-12-28 with Claude Code 2.1.358, Codex 0.180.0 and Antigravity 1.6.4.
Check them again when a CLI update breaks something.

## Two processes

`host.py` owns the pseudo-terminals. `server.py` serves the page, talks to the host over a Unix socket, and
can restart at any time. The host alone answers terminal queries (cursor position, colours), because
several browsers, or none, may be attached.

## Terminals and browsers on one session

`countertop run claude ...` (`local.py`) asks the server to start the session, then shows it over the same
WebSocket the browser uses. `arguments.py` decides what counts as a plain session; it only accepts options it
knows, because extra launch settings would break a subcommand. The terminal's environment variables are passed
on, except those that describe the window itself.

The client removes terminal queries from the output. The host has already answered them, and the answers of a
real terminal would arrive as typed text.

## What each CLI tells us

| | Claude Code | Codex | Antigravity |
| --- | --- | --- | --- |
| Session id | Chosen at launch | The session log the process has open | Status line |
| Working, idle, waiting | `~/.claude/sessions/<pid>.json` | Session log, and OSC 9 for approvals | Status line `agent_state` |
| Context used | Status line | Session log `token_count` | Status line |
| Plan limits | Status line | Session log, and `codex app-server` | Status line, and `agy usage` |
| Last reply | Transcript | `task_complete` in the log | Transcript |
| History | `~/.claude/projects` | `state_*.sqlite` | `conversation_summaries.db` |
| Tokens per day | Transcripts | `account/usage/read` (whole account) | Transcripts |

## One terminal, one entry

A CLI's id for the conversation on screen can be unknown at first, change, or be read wrongly. So the list goes by the
process: whatever a CLI's history says is open in one of the dashboard's own terminals is never listed as a second
session. This holds for every CLI (`Sessions.listing`).

- **Codex** also keeps the logs of its own subagents open, and they are often written last. Their first line names a
  `parent_thread_id`, and they are ignored. Taken for the conversation, they gave the session a wrong id and ended a
  call with a subagent's answer.
- After `/new`, Codex keeps the earlier log open too. That conversation is listed once the terminal is closed.
- **Antigravity** may end its turn while a subagent still works, and starts another turn when it is done.
  It also says that it is ready up to half a second before its last answer is in its log, so a turn is over only once
  nothing follows any more (`Sessions.turn_ended`).

## Messages during a turn, and subagents

Measured on 2026-12-30 with Claude Code 2.1.358, Codex 0.180.0 and Antigravity 1.6.6.

| | Claude Code | Codex | Antigravity |
| --- | --- | --- | --- |
| Sends into the running turn | Enter | Enter | Alt+M. Enter keeps it until the turn is over |
| A subagent runs | The transcript notes when it starts, goes on and ends | Its own log has a `task_started` without an end | `subagents` in the status line |
| While only a subagent works | Stays `busy` | Its turn is over, or it waits with a tool | Its turn is over |
| When the subagent is done | Goes on by itself | Does nothing, unless it waited with its tool | Goes on by itself |

- The agent reads such a message after the step it is on. A long command or a subagent that is not in the background holds it up.
- Alt+M does the opposite of Antigravity's `queuedMessages` setting, so Enter is used when the user has changed that.
- `finished` in Claude Code's `subagents/*.meta.json` is no use: it stays away when a subagent is stopped. The transcript has a
  `task-notification` for an end, but only its `enqueue` counts, as the `remove` comes later. What an earlier process started
  is gone, so only what is newer than `startedAt` counts.
- A subagent of Claude Code that waits for its own subagents sends no notice. One that waits for a command of its own does,
  "waiting on its own background work", and sends another when it is done. If it is stopped in between, only the result of
  `TaskStop` tells.
- Claude Code's `shell` means that it goes on by itself when a command ends, which can be never. So it is not reminded of a
  handoff for ten minutes, and `complete_handoff` is also accepted after it counted as failed.
- Antigravity can report a subagent as running for two seconds after its result has arrived. `complete_handoff` waits for that.
- Told only to wait, Claude Code ran `sleep`. The request therefore says to end the turn.
- A working agent can ask for permission at any moment, and Enter would grant it. So `send_prompt` looks again right before Enter.

## Stopping a session

Measured with commands in the foreground, in the background, and in a subagent, in all three CLIs: Stop and archive ends
all of them, like leaving the CLI does. What a CLI leaves behind when it is stopped hard, the dashboard ends itself, so
it notes the processes of a session while it runs (`family`). A command that was detached on purpose, with `setsid`,
goes on in both cases. Codex's own archive is updated too. A called session that still works is not stopped with its
caller. Only idle ones go along.

## Claude Code's background sessions

The left arrow key on an empty prompt moves the conversation to a background session that Claude Code itself runs, and
shows a list of these. The terminal's `~/.claude/sessions/<pid>.json` keeps its old `sessionId` and gets a `parkedJobId`.
The background session has a file there too, with that `jobId` and an id of its own.

- The dashboard follows the conversation to the new id, once its transcript exists. That is written with the first new
  prompt, and until then only the old id can be resumed. The old transcript then ends with `continued-in` and is not
  listed any more.
- Both processes run the status line with the same token, so a report about another id only counts for the plan limits.
- `unwatched` means that the terminal shows the list. Text typed there starts another agent, so the dashboard sends
  nothing, and shows an idle session as waiting.
- Ending the terminal leaves the background session running. The dashboard also runs `claude stop <jobId>`, and does
  not archive or delete anything until that session is really gone.
- Leaving Claude Code while a command still runs offers to keep it running in the background. The terminal closes at
  once then, and only `continued-in` at the end of the old transcript tells where the conversation went.
- Someone can also close the terminal and leave it running, with Ctrl+C twice in the list. The session then shows a
  note, and Resume stops it in the background first, because it cannot run twice.

## Settings passed at launch

Nothing is written to a CLI's own configuration. Each session has a private folder under
`~/.local/share/countertop/sessions` that is deleted when it ends.

- **Claude Code**: `--settings` (status line, compaction off, memory folder) and `--mcp-config`.
- **Codex**: `-c` keys, including the model's maximum context window. It tells its model only the first line of what an MCP
  server says about itself, so the dashboard's rules go into `developer_instructions`, behind the user's own. `--no-daemon` keeps the session in the
  terminal's own process.
- **Antigravity**: `--settings`, and `--add-dir` with a private folder that carries the MCP server and a rules
  file. The rules file is needed: this CLI loads outside tools on demand and does not mention them otherwise.
  `agy models` lists every effort as a model of its own (`gemini-4-neon-high`), but its menu and `--model` with `--effort`
  take them apart, so the dashboard does too (1.6.5). A model with an effort in its name clashes with another `--effort`.
  With a level that a model does not have, or any level for Orchestrator, it silently starts Gemini Neon instead.
  `--no-server` for the same reason as Codex.

## Voice

The CLIs record from the machine they run on. `voice.py` starts a `pipewire` process with two pipe-tunnel
devices, "Browser microphone" and "Browser speaker", when someone first talks after a server start. With no
other devices present they are the defaults. A real microphone or speaker connected to the machine may be
preferred by PipeWire instead.

`pw-dump --monitor` shows which process is connected to them, which tells when a session starts and stops
recording, whatever key was used. Processes that do not belong to a session are ignored.

Antigravity runs as if over SSH (see below) and then refuses local devices. It reads `ANTIGRAVITY_MIC`
instead: a local port that sends raw 16 kHz, 16-bit mono sound for as long as the connection is open. Its
live voice mode also needs to play sound over that port, in a protocol that is not documented, so it does not
work yet.

Claude Code listens while Space is held, which it recognises from key repeats. The server produces those,
because repeats sent over a network arrive too unevenly.

## Files from the browser

Measured on 2026-12-29 with a PNG, a JPEG, a PDF, a text file and a log of 43 MB, in all three CLIs.

- The path of a picture becomes the picture itself (`[Image #1]`), but only when it is pasted by itself. So every path is
  a paste of its own (`Sessions.add_file`). Other files stay a path, which the agent opens. In a first prompt all of them
  stay paths, and that works too.
- Every session is told where its files are (`FILE_RULES`), so that it can look there when the user mentions one that is
  not in the notes, for example after a handoff.
- The page asks to add a file until the server does it (`Sessions.not_now`). A file is marked as added before it is typed,
  so a second request, after a lost answer, does not add it twice.
- Files arrive in pieces of 50 MB, because Cloudflare's free plan refuses requests over 100 MB. The server counts what
  arrived, so a broken piece goes on in the middle (`files.py`).
- In the stricter permission levels, Claude Code gets a rule to read that one folder, and Antigravity gets the folder with
  `--add-dir`. Claude Code's own `--add-dir` asks at every start whether the folder is trusted. Codex asks about each
  command there, as it does everywhere.
- Browsers give a copied picture the name `image.png`, so it gets the time as its name. The CLIs do not know HEIC, the format
  of iPhone photos. The iPhone gave the page a JPEG by itself on 2026-12-29. Where one does not, the page converts it.

## Ways to the page

- On this machine: http://localhost:7420.
- From anywhere: the public hostname, through Cloudflare Access. Files the browser asks for may be cached on the way.
- With an SSH port forward to 7420. SSH can be published through the same Cloudflare Tunnel, so such a forward may go
  through Cloudflare too, although the page looks local. A login that comes from `127.0.0.1` (`echo $SSH_CONNECTION`) came
  that way. The server treats the forward as local, and only a visit through the public address as remote. Whatever another proxy passes on is refused (`access.py`).

## Things that are easy to get wrong

- **Antigravity keeps two logs.** `transcript.jsonl` leaves out the middle of long texts, so an answer to a call lost
  most of its content. `transcript_full.jsonl` has everything.
- **Claude Code's status `shell`** means ready, with a command still running in the background. It is not a question.
- **Antigravity compacts at 512,000 tokens**, whatever the model's window. Its handoff point is 80% of that.
- **Codex compacts at 90% of its configured window**, with no off switch. See ADR 0002.
- **Folder trust.** Codex and Antigravity get it per launch when the session has full bypass. Claude Code has no
  such option and asks once per project; the session is shown as needing input.
- **Claude Code drops an HTTP tool call after 60 seconds** without a response. Tool results are streamed with
  keep-alive lines, which lifts that.
- **`/cd` in Claude Code moves the session's file** to the new folder's place in `~/.claude/projects` and asks about
  trust first. It reads the new project's `CLAUDE.md` at once, but the dashboard's memory folder is a launch setting,
  so the session is restarted. Test this outside `/tmp/claude-*`, where Claude Code does not load instructions.
- **Deleting one conversation.** `codex delete --force <id>` and `agy conversations clean --yes <id>` remove exactly
  the one named. Without an id the second would match every conversation, so the id is checked first. Claude Code has
  no command for it, so its files for that session are removed. The prompts typed in it stay in Claude Code's own
  prompt history (`~/.claude/history.jsonl`).
- **`gh` can hang** on a machine without anyone at the screen, waiting for a locked desktop keyring. The dashboard
  runs it with the keyring out of reach.
- **Antigravity finds a sign-in made over SSH only when `SSH_CONNECTION` is set.** Otherwise it looks in the desktop
  keyring. The dashboard sets the variable for it when the sign-in file exists.
- **Shell functions must stand alone.** Claude Code copies a shell's functions for its own commands, but leaves out
  names that start with an underscore.
- **A restarted session is a new terminal.** It starts at the size its screens had. If the server remembered a size
  that the new terminal does not have, it would see nothing to change and leave the program too narrow.
- **A focus report is not a sign of use.** Programs ask for the focus with `?1004h`, Claude Code after every change of
  size, and each focused screen answers by itself. Taken as use, two screens took the size from each other for ever.
  Only getting the focus back after losing it counts (`Viewer.used`).
- **Wheel steps differ.** xterm.js cuts small movements to 30%, as if from a trackpad, so a finger is sent as whole
  steps. One step is one line in Codex. Claude Code moves three lines for a step that comes 40 ms or more after the last.
- **A cache can mix versions of the page.** Remote visits pass Cloudflare, which may keep scripts although they are sent
  with `no-cache`. New HTML with old scripts leaves a page where nothing works. So the page asks for its files at an
  address that changes with every version (`web_version`), and scripts refer to each other by relative address only.
- **The phone's own way of marking text does not work in a terminal.** xterm.js switches it off, and draws its lines anew
  with every output, which would end it. So `picker.js` marks with xterm's own selection, and output waits meanwhile.
- **Only a CLI can change its prompt.** To cut a marked part, `prompt.js` takes the cursor there with the arrow keys, counts
  the steps over it, goes back as many, and deletes them only if that ends in front of the marked part again. A network
  and a busy CLI both take breaks, so a cursor that rests on its way has not arrived.
  `test_random_cuts.py` tries hundreds. What it cannot notice is an arrow key on another screen in that half second. In every CLI the terminal's cursor is where typing goes, the text starts two
  columns in, and a step and a deletion are the same unit, also for a chip like `[Image #1]`. What a prompt is made of is
  read from the screen: up to its sign, and down to the line below it, or in Codex as far as its background goes. Text that
  is dim is a suggestion. Left in an empty prompt of Claude Code would open its background sessions.
- **An iPhone repeats its delete key only while the text field has something to delete.** The one of xterm.js is always
  empty, so it is filled, and what goes from it is deleted in the terminal (`holdDelete`). Confirmed on an iPhone.
- **An iPhone puts its keyboard away before it clicks a button**, also when `pointerdown` was prevented. Claude Code is told
  that the focus is gone, and the terminal gets another size. Either one closed the Paste bar, so the click went nowhere.
  With the keyboard up the bar therefore uses the touch itself (`Picker`). Playwright's WebKit for Linux does not do this.
- **Claude Code prints its start picture again whenever the terminal gets taller**, also when only the height changed
  (2.1.358). If a phone's keyboard left fewer lines than that picture has, the older one stays above as a copy.
- **A phone can be as wide as a small window**: on its side, unfolded, or with the browser's "Desktop site" on. The page
  therefore also looks at whether the main pointer is a finger. `util.js` decides, and the style sheet follows its class.
- **Text is never typed over a half-written message.** The server counts characters typed but not sent, and
  `send_prompt` refuses while there are any, because its Enter would send them too. What is typed into a question does not
  count, and does not clear the count either. Whether there is something is kept across a restart (`Session.unsent`).
- **Moving about is not an answer.** The mouse, the focus, arrows and Page Up do not close an open question of Codex, whose
  log says nothing about it. Coming back from another window sends a focus report, for example.
