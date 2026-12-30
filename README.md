# Countertop

One web page for every Claude Code, Codex and Antigravity session on this machine, grouped by project.

It is only a dashboard. It runs the CLIs that you have already, signed in as you, in real terminals on your own machine.
There is no server in between and no account to make.

- Start, watch and resume sessions in the CLI's own terminal, from a computer or a phone.
- Paste a screenshot, or add files, from the computer or the phone.
- Use a quick session for anything that belongs to no project.
- Ask one agent to use another: "use Astra 6.3 to review this". The called session shows up in the list like any other.
- Sessions that reach 80% of their context update the project's docs and continue in a fresh session.
- See what is left of each plan, and tokens per day.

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

Every folder in `~/projects` is a project. To use another folder, run `systemctl --user edit countertop`, add these
lines, and restart that service:

```ini
[Service]
Environment=COUNTERTOP_PROJECTS=%h/code
```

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
