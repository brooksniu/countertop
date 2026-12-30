"""Command line: run the dashboard, or install it as a service."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path

from .config import HOST_SOCKET, PORT, STATE_DIR

UNITS = Path.home() / ".config/systemd/user"
HOST_UNIT = """\
[Unit]
Description=Countertop terminals (stopping this stops every running agent)
# Never give up: by default systemd stops trying after 5 failures in 10 seconds.
StartLimitIntervalSec=0

[Service]
ExecStart={command} host
Restart=always
RestartSec=2
KillMode=mixed
TimeoutStopSec=20
OOMPolicy=continue

[Install]
WantedBy=default.target
"""
WEB_UNIT = """\
[Unit]
Description=Countertop web server (safe to restart, agents keep running)
Wants=countertop-host.service
After=countertop-host.service
StartLimitIntervalSec=0

[Service]
ExecStart={command} serve
Restart=always
RestartSec=2

[Install]
WantedBy=default.target
"""


def host_running() -> bool:
    with socket.socket(socket.AF_UNIX) as probe:
        try:
            probe.connect(str(HOST_SOCKET))
        except OSError:
            return False
    return True


def serve() -> None:
    from aiohttp import web

    from .server import Dashboard

    STATE_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not host_running() and "INVOCATION_ID" not in os.environ:
        with open(STATE_DIR / "host.log", "ab") as log:
            subprocess.Popen(
                [sys.argv[0], "host"],
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
                start_new_session=True,
            )
    print(f"Countertop: http://localhost:{PORT}", flush=True)
    web.run_app(
        Dashboard().app(),
        host="127.0.0.1",
        port=PORT,
        print=None,
        access_log=None,
        shutdown_timeout=3,
    )


def units(program: str) -> dict[str, str]:
    """The service files. systemd needs the program's full path."""
    path = Path(shutil.which(program) or program).absolute()
    command = f'"{path}"'
    return {
        "countertop-host": HOST_UNIT.format(command=command),
        "countertop": WEB_UNIT.format(command=command),
    }


def install() -> None:
    UNITS.mkdir(parents=True, exist_ok=True)
    for name, text in units(sys.argv[0]).items():
        (UNITS / f"{name}.service").write_text(text)
    control = ["systemctl", "--user"]
    subprocess.run([*control, "daemon-reload"], check=True)
    subprocess.run([*control, "enable", "--now", "countertop-host.service"], check=True)
    subprocess.run([*control, "enable", "countertop.service"], check=True)
    subprocess.run([*control, "restart", "countertop.service"], check=True)
    print(f"Installed and running at http://localhost:{PORT}")
    share_terminals(command_path())


def command_path() -> Path:
    return Path(shutil.which(sys.argv[0]) or sys.argv[0]).absolute()


def share_terminals(program: Path) -> None:
    """Put the command on the PATH, and write the lines a shell needs to share its sessions."""
    from .local import SHELL, SHELL_FILE

    link = Path.home() / ".local/bin/countertop"
    link.parent.mkdir(parents=True, exist_ok=True)
    if link.is_symlink() or not link.exists():
        link.unlink(missing_ok=True)
        link.symlink_to(program)
    SHELL_FILE.write_text(SHELL.replace("@PROGRAM@", str(program)))
    print("To share sessions you start in a terminal, add this line to ~/.zshrc or ~/.bashrc:")
    print(f"  source {SHELL_FILE}")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    parser = argparse.ArgumentParser(prog="countertop", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("serve", help="run the web server")
    commands.add_parser("host", help="run the terminal host")
    commands.add_parser("install", help="install both as services that start at boot")
    runner = commands.add_parser("run", help="start a CLI here and in the dashboard")
    runner.add_argument("cli", choices=("claude", "codex", "agy"))
    runner.add_argument("args", nargs=argparse.REMAINDER, help="what the CLI itself understands")
    joiner = commands.add_parser("attach", help="show a running session in this terminal")
    joiner.add_argument("session", nargs="?", default="", help="its id, or part of its name")
    if sys.argv[1:2] == ["run"] and sys.argv[2:3] and sys.argv[2] in ("claude", "codex", "agy"):
        from . import local  # argparse would take some of the CLI's own options for itself

        sys.exit(local.run(sys.argv[2], sys.argv[3:]))
    order = parser.parse_args()
    if order.command == "serve":
        serve()
    elif order.command == "host":
        from . import host

        asyncio.run(host.run())
    elif order.command == "attach":
        from . import local

        sys.exit(asyncio.run(local.pick(order.session)))
    else:
        install()
