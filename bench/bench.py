#!/usr/bin/env python3
"""Measure lean on this machine and write bench/results.json.

Uses the servers in ~/.config/lean/servers.json that are not limited to a project.
The CPU test keeps every core busy for about a minute.
"""
import json
import os
import platform
import statistics
import subprocess
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import gateway  # noqa: E402
from low import tree  # noqa: E402

RUNS = 3


def pss_mb(pids):
    total = 0
    for pid in pids:
        try:
            for line in Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines():
                if line.startswith("Pss:"):
                    total += int(line.split()[1])
        except OSError:
            pass
    return total / 1024


def memory_direct(servers):
    children = [gateway.Child(name, entry) for name, entry in servers.items()]
    try:
        for child in children:
            child.list_tools()
        time.sleep(5)
        return pss_mb([p for c in children for p in tree(c.proc.pid)])
    finally:
        for child in children:
            child.stop()


def memory_gateway(servers):
    """Gateway with nothing started, then the cold and warm time of the first real call."""
    g = gateway.Gateway()
    before = set(tree(os.getpid()))
    process = subprocess.Popen([sys.executable, "-B", str(HERE.parent / "gateway.py")], text=True,
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        for i, method in enumerate(("initialize", "tools/list"), 1):
            process.stdin.write(json.dumps({"jsonrpc": "2.0", "id": i, "method": method, "params": {}}) + "\n")
            process.stdin.flush()
            process.stdout.readline()
        time.sleep(5)
        idle = pss_mb(set(tree(process.pid)) - before)
    finally:
        process.stdin.close()
        process.wait(20)
    starts = {}
    for name in servers:
        began = time.monotonic()
        g.child(name)
        starts[name] = time.monotonic() - began
    g.close()
    return idle, starts


WORKER = """
import sys, time
end, n = time.time() + float(sys.argv[1]), 0
while time.time() < end:
    sum(range(20000)); n += 1
print(n)
"""
PROBE = "for _ in range(1500): sum(range(20000))"


def probe_seconds():
    """Time for four parallel fixed tasks, standing in for the app you are using."""
    began = time.monotonic()
    jobs = [subprocess.Popen([sys.executable, "-I", "-c", PROBE]) for _ in range(4)]
    for job in jobs:
        job.wait()
    return time.monotonic() - began


def cpu_case(prefix, seconds=15):
    loop = f'for i in $(seq {os.cpu_count()}); do "$0" -I -c "$1" {seconds} & done; wait'
    load = subprocess.Popen([*prefix, "sh", "-c", loop, sys.executable, WORKER],
                            stdout=subprocess.PIPE, text=True)
    time.sleep(2)
    times = [probe_seconds() for _ in range(5)]
    output = load.communicate(timeout=seconds * 4)[0]
    return statistics.median(times), sum(map(int, output.split())) / seconds


def main():
    servers = {n: e for n, e in gateway.load_json(gateway.REGISTRY, {}).items() if not e.get("project")}
    direct, idle, starts = [], [], []
    for _ in range(RUNS):
        direct.append(memory_direct(servers))
        mb, start = memory_gateway(servers)
        idle.append(mb)
        starts.append(start)
        print(f"memory run: direct {direct[-1]:.0f} MB, gateway {idle[-1]:.0f} MB", flush=True)
    quiet = statistics.median(probe_seconds() for _ in range(5))
    plain, safe = [], []
    for _ in range(RUNS):
        plain.append(cpu_case([]))
        safe.append(cpu_case([str(HERE.parent / "bin" / "lean-safe")]))
        print(f"cpu run: plain {plain[-1][0]:.2f}s, lean-safe {safe[-1][0]:.2f}s, idle {quiet:.2f}s", flush=True)
    median = statistics.median
    results = {
        "machine": {"cpu_threads": os.cpu_count(), "kernel": platform.release(),
                    "ram_gb": round(os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") / 2**30, 1)},
        "runs": RUNS,
        "mcp": {"servers": len(servers), "direct_mb": median(direct), "gateway_idle_mb": median(idle),
                "raw_direct_mb": direct, "raw_gateway_mb": idle,
                "first_call_start_s": {n: median(s[n] for s in starts) for n in servers}},
        "cpu": {"probe_idle_s": quiet,
                "probe_load_s": median(p[0] for p in plain), "probe_safe_s": median(s[0] for s in safe),
                "build_rate_load": median(p[1] for p in plain), "build_rate_safe": median(s[1] for s in safe),
                "raw_plain": plain, "raw_safe": safe},
    }
    (HERE / "results.json").write_text(json.dumps(results, indent=2) + "\n")
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
