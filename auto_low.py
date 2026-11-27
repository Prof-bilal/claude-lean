#!/usr/bin/env python3
"""Lower the CPU priority of busy Claude desktop chats while the machine is busy.

Runs as a systemd user service (see auto-low.service). Without arguments it loops;
`--selftest` checks the decision rule.
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from low import LOW, NORMAL, set_weight  # noqa: E402

HIGH, LOW_MARK = 0.75, 0.40  # lower above 75% CPU, restore below 40% (hysteresis avoids flapping)
SAMPLE_SECONDS = 3
MEM_HIGH = os.environ.get("LEAN_MEM", "45%")  # soft cap for the chat's whole group: slows, never kills


def set_memory(pid, value):
    """Soft memory cap on the chat's systemd scope (set_weight creates it first)."""
    unit = f"lean-low-{pid}.scope"
    if Path(f"/proc/{pid}/cgroup").read_text().strip().endswith("/" + unit):
        subprocess.run(["systemctl", "--user", "set-property", "--runtime", unit, f"MemoryHigh={value}"],
                       check=True, stdout=subprocess.DEVNULL, timeout=10)


def cpu_busy_fraction(seconds=SAMPLE_SECONDS):
    def snapshot():
        fields = Path("/proc/stat").read_text().split("\n", 1)[0].split()[1:]
        values = list(map(int, fields))
        return sum(values), values[3] + values[4]  # total, idle + iowait
    total_a, idle_a = snapshot()
    time.sleep(seconds)
    total_b, idle_b = snapshot()
    return 1 - (idle_b - idle_a) / max(1, total_b - total_a)


def decide(busy, lowered, load):
    """Return (pids to lower, pids to restore) for this sample."""
    if not lowered and load >= HIGH:
        return set(busy), set()
    if lowered and load <= LOW_MARK:
        return set(), set(lowered)
    return set(), set()


def busy_chats():
    chats = set()
    for f in (Path.home() / ".claude" / "sessions").glob("*.json"):
        try:
            d = json.loads(f.read_text())
            if d.get("status") == "busy" and d.get("entrypoint") == "claude-desktop" and os.path.exists(f"/proc/{d['pid']}"):
                chats.add(int(d["pid"]))
        except (OSError, ValueError, KeyError):
            continue
    return chats


def run():
    lowered = set()
    while True:
        load = cpu_busy_fraction()
        lower, restore = decide(busy_chats(), lowered, load)
        if lowered and load > LOW_MARK:
            lower |= busy_chats() - lowered  # new busy chats join while the machine stays busy
        for pid in lower:
            try:
                set_weight(pid, LOW)
                set_memory(pid, MEM_HIGH)
                lowered.add(pid)
            except Exception as error:  # one chat failing must not stop the rest
                print(f"auto-low: {pid}: {error}", file=sys.stderr, flush=True)
        for pid in restore | {p for p in lowered if not os.path.exists(f"/proc/{p}")}:
            if os.path.exists(f"/proc/{pid}"):
                try:
                    set_weight(pid, NORMAL)
                    set_memory(pid, "infinity")
                except Exception as error:
                    print(f"auto-low: restore {pid}: {error}", file=sys.stderr, flush=True)
            lowered.discard(pid)


def selftest():
    assert decide({1}, set(), 0.9) == ({1}, set()), "busy machine lowers busy chats"
    assert decide({1}, set(), 0.5) == (set(), set()), "moderate load changes nothing"
    assert decide(set(), {1}, 0.2) == (set(), {1}), "quiet machine restores"
    assert decide(set(), {1}, 0.6) == (set(), set()), "between thresholds keeps the lowered state"
    print("ok")


if __name__ == "__main__":
    selftest() if "--selftest" in sys.argv else run()
