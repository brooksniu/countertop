# Testing

`uv run pytest -n 8` uses pretend CLIs and spends no quota. It does not show whether a real CLI still behaves as
`how-it-works.md` says, and most bugs so far were found by trying a change with the real ones.

`test_page.py` drives the page in Chromium. It is skipped when Playwright has no browser
(`uv run playwright install chromium-headless-shell`).

## A development copy

Never try things out in the real dashboard. Run a second one with its own port, data and projects:

```sh
export COUNTERTOP_HOME=<scratch>/state COUNTERTOP_PORT=7421 COUNTERTOP_PROJECTS=<scratch>/projects
.venv/bin/countertop host &
.venv/bin/countertop serve &
```

The real dashboard serves the page's files straight from this folder, so an unfinished edit is live at the next reload.
For more than a small change, work in a `git worktree` and start the copy's `serve` with `PYTHONPATH=<worktree>/src`.

- Use the cheapest models: `haiku`, `gpt-5.6-luna`, `gemini-4-hydrogen` at low effort.
- Drive the page with Playwright, which is a development dependency. Chromium can play a recording as its microphone:
  `--use-fake-ui-for-media-stream --use-fake-device-for-media-stream --use-file-for-fake-audio-capture=<file.wav>`.
  The files in `/usr/share/sounds/alsa` contain spoken words.
- Test conversations land in the CLIs' real histories. Delete them afterwards, matching only the scratch folder.
- What a prompt does with keys can be tried in the real CLIs without sending anything, which costs no quota. Claude Code asks
  whether a new folder is trusted and would note the answer in the user's settings, so run it in this project's own folder
  (`COUNTERTOP_PROJECTS=` the folder around it).
- A connection or CLI that is made slow for a test must keep its messages in order. Two `setTimeout` calls that are due in
  the same millisecond can swap, which looked like lost text three times. `LAG` in `test_page.py` does it right.
- With a simulated pixel ratio (`device_scale_factor`), a terminal is drawn too large and cut off, as WebGL sees the real one.
  With a real ratio it is right. For pictures, switch WebGL off.
- Chromium hides small movements of a simulated finger. Safari tells of every one, so use `GLASS` in `test_page.py` for that.
  Nothing here can show what a real iPhone does. That needs a real one.

## Take care

- **You may be running inside the dashboard.** Restarting `countertop-host` ends every session in it, including
  your own. `countertop install` restarts only the web server, which is safe.
- **Never stop the parent of a leftover process.** Once the shell that started it is gone, its parent is the user's
  `systemd --user`, not process 1. On 2026-12-30 an agent in another project did that with `kill $(ps -o ppid= ...)`. It
  ended both services and every session, and nothing came back until the next login.
- To stop a development copy, pick its processes by their `COUNTERTOP_PORT`, not by name, or the real one goes too.
- Check a process id before `kill`. systemd reports 0 for a service without a process, and `kill 0` ends your own group.
- The development copy's sound devices have the same names as the real ones. If someone has talked in the real
  dashboard since it started, test voice with Antigravity, which uses a port of its own.
- Slash commands in a test session can write to the user's real settings. `/tui fullscreen` did. For full-screen mode,
  press the left arrow key on an empty prompt and then Enter instead.
- A second opinion is worth it, also after fixing what the first one found. Every review so far, by three different CLIs,
  found 12 to 26 problems that all tests had missed. Give it the design and the limits it must keep, and ask for proof of
  each finding.
- A test only counts if it fails without the code it tests. Break that code in a copy and see. Reviews found over a dozen
  such places where nothing failed.
- A low handoff point in a development copy counts for every session in it. Idle test sessions then hand off to each other
  again and again and use up quota. Delete the old ones first, and set it back right after the test.
- Clean up by exact id, and look at the job's `cwd` first. Searching Claude's files for the test folder's name also finds
  your own conversation, which mentions it. `claude rm` on that match ended the session that ran it.
- Do not trust instructions tests under `/tmp/claude-*`. Claude Code does not load `CLAUDE.md` there.
- A test that fails now and then may be a real bug. Run it many times on the old and the new code before calling it
  timing. One such test led to a click that got lost.
- Let a test wait for what it expects instead of for a time. It has to pass on a busy machine too.

## Releasing a change

For whoever maintains this repository. Everyone else opens a pull request.

`uv run ruff format . && uv run ruff check .`, the tests, then `.venv/bin/countertop install`, then commit and push
to `main`. A script that does this must stop when a test fails. Reload the page to get the change. A change to `host.py` only
takes effect when the terminal service is restarted, which ends every running session, so choose the moment.
