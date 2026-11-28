#!/usr/bin/env python3
"""Give this chat and everything it runs less CPU when the machine is busy.

  low.py          lower priority
  low.py off      back to normal
  low.py --selftest
"""
import os
import subprocess
import sys
import time
from pathlib import Path

from sleep_idle import proc_stat

LOW, NORMAL = 20, 100  # systemd CPUWeight; 100 is the default


def session_pid():
    """The nearest parent process that Claude Code lists as a session."""
    pid = os.getpid()
    while pid > 1:
        if (Path.home() / ".claude" / "sessions" / f"{pid}.json").exists():
            return pid
        stat = proc_stat(pid)
        pid = stat[0] if stat else 0
    return None


def tree(root):
    children = {}
    for d in Path("/proc").glob("[0-9]*"):
        stat = proc_stat(d.name)
        if stat:
            children.setdefault(stat[0], []).append(int(d.name))
    pids = [root]
    for pid in pids:
        pids += children.get(pid, [])
    return [p for p in pids if proc_stat(p)]


def set_weight(root, weight):
    """Put root's process tree in its own systemd scope with this CPU weight."""
    unit = f"lean-low-{root}.scope"
    if Path(f"/proc/{root}/cgroup").read_text().strip().endswith("/" + unit):
        command = ["systemctl", "--user", "set-property", "--runtime", unit, f"CPUWeight={weight}"]
    elif weight == NORMAL:
        return
    else:
        pids = [str(p) for p in tree(root)]
        command = ["busctl", "--user", "call", "org.freedesktop.systemd1", "/org/freedesktop/systemd1",
                   "org.freedesktop.systemd1.Manager", "StartTransientUnit", "ssa(sv)a(sa(sv))",
                   unit, "fail", "3",
                   "PIDs", "au", str(len(pids)), *pids,
                   "CPUWeight", "t", str(weight),
                   "CollectMode", "s", "inactive-or-failed", "0"]
    subprocess.run(command, check=True, stdout=subprocess.DEVNULL, timeout=10)
    # systemd moves the processes after replying; the memory cap that follows needs them there.
    for _ in range(50):
        if Path(f"/proc/{root}/cgroup").read_text().strip().endswith("/" + unit):
            return
        time.sleep(0.1)
    raise OSError(f"process did not move to {unit}")


def selftest():
    process = subprocess.Popen(["sh", "-c", "sleep 30 & wait"])
    try:
        def weight():
            group = Path(f"/proc/{process.pid}/cgroup").read_text().strip().split(":", 2)[2]
            return group, Path(f"/sys/fs/cgroup{group}/cpu.weight").read_text().strip()

        def wait_for(value):
            for _ in range(50):
                try:
                    group, found = weight()
                    if group.endswith(f"lean-low-{process.pid}.scope") and found == value:
                        return
                except OSError:
                    pass
                time.sleep(0.1)
            raise AssertionError(f"weight never became {value}: {weight()}")

        time.sleep(0.2)
        pids = tree(process.pid)
        assert len(pids) == 2
        set_weight(process.pid, LOW)
        assert weight()[0].endswith(f"lean-low-{process.pid}.scope"), "callers need the move done on return"
        wait_for(str(LOW))
        assert len({Path(f"/proc/{p}/cgroup").read_text() for p in pids}) == 1, "children must move too"
        set_weight(process.pid, NORMAL)
        wait_for(str(NORMAL))
    finally:
        for pid in reversed(tree(process.pid)):
            os.kill(pid, 9)
        process.wait()
    print("ok")


def main():
    argument = sys.argv[1:]
    if argument == ["--selftest"]:
        return selftest()
    turn_off = bool(argument) and argument[0] == "off"  # extra words typed after /lean:low are ignored
    root = session_pid()
    if root is None:
        sys.exit("run this inside a Claude Code chat")
    try:
        set_weight(root, NORMAL if turn_off else LOW)
    except (OSError, subprocess.SubprocessError) as error:
        sys.exit(f"could not change priority (needs systemd with a user session): {error}")
    print("this chat is back to normal priority" if turn_off else "this chat now runs at low CPU priority")


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    main()
