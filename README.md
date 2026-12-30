<p align="center"><img src="src/countertop/web/icon.svg" alt="" width="72"></p>
<h1 align="center">Countertop</h1>

<p align="center">
  <b>Every Claude Code, Codex and Antigravity session on one page.</b><br>
  Light, on your own machine, and in the CLIs' own terminals.
</p>

<p align="center">
  <img src="https://img.shields.io/badge/licence-MIT-338ced?style=flat" alt="Licence: MIT">
  <img src="https://img.shields.io/badge/runs%20on-Linux-00a888?style=flat" alt="Runs on Linux">
  <img src="https://img.shields.io/badge/Python-3.12+-e76624?style=flat" alt="Python 3.12 or newer">
</p>

<p align="center">
  <img src="docs/pictures/overview.webp" alt="The dashboard on a computer, with sessions of three CLIs grouped by project and two of them side by side, and the same session on a phone in front" width="100%">
</p>

## Sessions that do not run out of context

When a session has used 80% of its context window, it hands its work over to a fresh one, by itself. It writes what matters
into your project's own docs, writes a prompt for its successor, and the successor goes on in the same place, with the same
model and settings. So a piece of work can go on for as long as it needs to.

Nothing is squeezed into a summary that you never see. What was handed over is in files that you can read, correct and keep
in Git.

<p align="center">
  <img src="docs/pictures/handoff.webp" alt="A session reaches 80% of its context, updates the project's docs, and a fresh session takes over in the same tab and goes on" width="100%">
</p>

- It is asked in the middle of its turn, so that a long one does not fill up the window. Nothing is interrupted.
- Its own subagents finish first, and their results go along.
- You choose the point and the wording, and can switch it off for a session.

## All sessions in one place

One list for all three CLIs, by project. It also has the sessions that you started somewhere else.

<p align="center">
  <img src="docs/pictures/manage.webp" alt="Archiving a session, finding it again in the archive, reading and resuming it, and deleting another one for good" width="100%">
</p>

- **Archive** what is done. You can still read it, and resume it where it stopped.
- **Resume** any session, also one that never ran here.
- **Delete** really deletes. The conversation is removed from the CLI's own history too, not only from this page. Only what
  you typed stays in Claude Code's separate list of earlier prompts.
- **Move** a Claude Code session to another project, with everything said in it.

## Only a dashboard

It runs the CLIs that you have already, signed in as you. There is no account to make and no service in between.

| | |
| --- | --- |
| What runs | Two small Python processes, together about 250 MB with six sessions open. The CLIs need what they always need. |
| What it needs | Two Python packages, aiohttp and PyJWT, and what those need. No database server, no Docker, no Node, no build step. |
| How big it is | About 9,000 lines of Python, JavaScript and CSS, which you can read. |
| What it changes | Nothing in the CLIs' own settings. Everything is passed along when a session starts. |

## Agents that ask each other

Say "use Astra to review this", and Claude Code starts a session in Codex, reads the answer and goes on. The called session
is an ordinary one: you can watch it, answer it or take it over.

<p align="center">
  <img src="docs/pictures/calls.webp" alt="Claude Code asked Codex for a review. Both sessions are open side by side, and the called one is listed below its caller" width="100%">
</p>

## And also

- **From anywhere.** Open the same session on your computer, your phone and in an ordinary terminal, and type in any of them.
- **Files.** Paste a screenshot, or drop files up to 1 GB, from the computer or the phone.
- **Voice.** The CLIs' own dictation and Codex's spoken conversations, with the microphone of the device you are on.
- **Usage.** What is left of each plan, and tokens per day.
- **Quick sessions** for anything that belongs to no project.

The pictures show the real page with made-up projects and sessions.

## Before you install it

- **Agents start with full permission bypass.** They run commands and change files without asking. You can pick a stricter
  level in the New session form. Two cases get the full bypass by themselves: a session that one agent starts in another CLI,
  and one from elsewhere that you resume here, unless you last chose a stricter level for that CLI in the project.
- **Whoever can open the page can run any command as you.** On the machine itself there is no sign-in, so every local program
  and every other user of that machine gets in. Install it only where you are the only user.
- **Do not make it public with another proxy or tunnel.** Only a sign-in through Cloudflare Access is checked, as described
  under "Open it from elsewhere".
- **Claude Code's memory is kept in your projects**, in `.agent-memory/claude/`. Add that folder to `.gitignore` in a repository
  that others can see.

## Run it

Needs Linux with systemd, Python 3.12, [uv](https://docs.astral.sh/uv/), Git, `curl`, and the CLIs you want to use, signed in.

```console
git clone https://github.com/brooksniu/countertop.git
cd countertop
uv sync
uv run countertop install
```

This installs two user services and serves http://localhost:7420.

| Service | What it does | Restarting it |
| --- | --- | --- |
| `countertop` | Web page and agent tools | Safe. Agents keep running. |
| `countertop-host` | Owns the terminals | Stops every running agent. Resume them from the list. |

After changing the code: `systemctl --user restart countertop`.
Logs: `journalctl --user -u countertop -f`.
Data is kept in `~/.local/share/countertop`.

Both start with the machine and come back by themselves after a failure, however often it happens. Agents that
were running when the machine went down are listed with a Resume button.

For services to start at boot without signing in, run `loginctl enable-linger` once.

### Where your projects are

Every folder in the projects folder is a project. To begin with, that is the folder you cloned this into, or `~/projects`
if you cloned it right into your home folder. Choose another one under Settings.

### Remove it

```sh
systemctl --user disable --now countertop countertop-host
rm ~/.config/systemd/user/countertop.service ~/.config/systemd/user/countertop-host.service
rm ~/.local/bin/countertop
```

Its own data is in `~/.local/share/countertop`. The conversations belong to the CLIs and stay.

## Share the sessions you start in a terminal

Add this line to `~/.zshrc` or `~/.bashrc`:

```sh
source ~/.local/share/countertop/shell.sh
```

`claude`, `codex` and `agy` then start a session that is open in your terminal and in the dashboard at the same
time. Type in either. Closing the terminal, or pressing `Ctrl+]`, only disconnects it.

- `countertop attach` shows a running session in this terminal, wherever it was started.
- `command claude` runs the CLI without the dashboard.

## Talk to a session

Press the microphone button in a session. Claude Code and Antigravity write what you say into the prompt, and Codex answers
aloud. This uses the CLIs' own voice features with your browser's microphone, so it needs a secure address:
your `https` hostname, or `localhost`. The machine needs PipeWire, which most Linux desktops have.

## Open it from elsewhere

The server only listens on this machine and refuses remote requests until Cloudflare Access is set up.
Agents run with full permission bypass by default, so **anyone who can open the dashboard can run any
command as you**. Do these in order:

1. In Cloudflare Zero Trust, add an Access application for the hostname and allow only yourself.
2. In the dashboard's Settings, fill in the hostname, your team domain and the application's Audience tag.
3. Add the hostname to your tunnel, pointing to `http://localhost:7420`.

## Work on it

```console
uv run pytest -n 8
uv run ruff check . && uv run ruff format .
```

The tests use pretend CLIs and spend no quota. To try changes without touching your real sessions, set
`COUNTERTOP_HOME`, `COUNTERTOP_PORT` and `COUNTERTOP_PROJECTS` and run
`uv run countertop serve`. In a session of the dashboard itself, start `uv run countertop host` as well.

Start with `docs/design.md`, `docs/how-it-works.md`, `docs/testing.md` and `GLOSSARY.md`. Much here depends on how the CLIs
behave, which changes with their versions. `docs/how-it-works.md` says what was measured, and with which one.

## Not an official product

This is a personal project. It is not affiliated with or supported by Anthropic, OpenAI or Google. Claude Code, Codex and
Antigravity are products and trademarks of their owners, and you use them under your own accounts and their terms.

## Credits

[Switchboard](https://github.com/deadeye636/switchboard) and
[Open Agent View](https://github.com/xhluca/open-agent-view), both MIT, documented much of how these CLIs
store and report their state. The terminal is [xterm.js](https://xtermjs.org/) (MIT) and the icons are from
[Lucide](https://lucide.dev) (ISC). Their licences are in `src/countertop/web/vendor`.

## Licence

[MIT](LICENSE)
