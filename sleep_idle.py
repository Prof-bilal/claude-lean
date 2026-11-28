#!/usr/bin/env python3
"""Stop idle Claude desktop Code sessions. Run with --dry-run to only list them."""
import json
import os
import signal
import sys
import time
from pathlib import Path

IDLE_MINUTES = 15  # Claude desktop chats
CLI_IDLE_MINUTES = 60  # terminal sessions: the user may be reading, so wait longer
STOPPABLE = {"claude-desktop": IDLE_MINUTES, "cli": CLI_IDLE_MINUTES}


def proc_stat(pid):
    """(parent pid, start time) of a live process, or None."""
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    except OSError:
        return None
    return int(fields[1]), fields[19]


def child_commands(pid):
    commands = []
    for d in Path("/proc").glob("[0-9]*"):
        stat = proc_stat(d.name)
        if stat and stat[0] == pid:
            try:
                commands.append((d / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace"))
            except OSError:
                pass
    return commands


def should_sleep(session, children, now_ms):
    """True if this session can be stopped without losing running work."""
    # shortcut: only shell commands count as running work; add other markers if another kind gets killed.
    return (
        session.get("status") == "idle"
        and now_ms - session.get("statusUpdatedAt", now_ms) >= STOPPABLE.get(session.get("entrypoint"), 10**9) * 60_000
        and not any("shell-snapshots" in c for c in children)
    )


def main():
    dry_run = "--dry-run" in sys.argv
    own = None
    if not sys.stdin.isatty():
        try:
            own = json.load(sys.stdin).get("session_id")
        except ValueError:
            pass
        # Without knowing the calling session we could stop it, so do nothing.
        if own is None and not dry_run:
            return
    elif not dry_run:
        sys.exit("run from a hook, or pass --dry-run")

    for path in (Path.home() / ".claude" / "sessions").glob("*.json"):
        try:
            session = json.loads(path.read_text())
            pid = int(session["pid"])
            stat = proc_stat(pid)
            if session["entrypoint"] not in STOPPABLE or session["sessionId"] == own:
                continue
            if not stat or stat[1] != session["procStart"]:
                continue
            if should_sleep(session, child_commands(pid), time.time() * 1000):
                if dry_run:
                    print(f"would stop {pid} {session['cwd']}")
                else:
                    os.kill(pid, signal.SIGTERM)
        except (OSError, ValueError, KeyError):
            continue


def selftest():
    now = 10_000_000_000
    old = now - (IDLE_MINUTES + 1) * 60_000
    mcp = ["node /usr/bin/rea mcp"]
    shell = mcp + ["/usr/bin/bash -c source /home/u/.claude/shell-snapshots/snapshot-bash-1.sh && npm run dev"]
    desktop = {"entrypoint": "claude-desktop"}
    assert should_sleep({**desktop, "status": "idle", "statusUpdatedAt": old}, mcp, now)
    assert not should_sleep({**desktop, "status": "busy", "statusUpdatedAt": old}, mcp, now)
    assert not should_sleep({**desktop, "status": "idle", "statusUpdatedAt": now - 60_000}, mcp, now)
    assert not should_sleep({**desktop, "status": "idle", "statusUpdatedAt": old}, shell, now)
    cli_old = now - (CLI_IDLE_MINUTES + 1) * 60_000
    assert should_sleep({"entrypoint": "cli", "status": "idle", "statusUpdatedAt": cli_old}, mcp, now)
    assert not should_sleep({"entrypoint": "cli", "status": "idle", "statusUpdatedAt": old}, mcp, now), "terminal waits longer"
    assert not should_sleep({"entrypoint": "sdk", "status": "idle", "statusUpdatedAt": cli_old}, mcp, now), "only known entrypoints"
    print("ok")


if __name__ == "__main__":
    selftest() if "--selftest" in sys.argv else main()
