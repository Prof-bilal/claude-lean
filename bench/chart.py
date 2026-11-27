#!/usr/bin/env python3
"""Draw bench/results.json as bench/benchmarks.svg and .png (needs rsvg-convert)."""
import json
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
r = json.loads((HERE / "results.json").read_text())
mcp, cpu, machine = r["mcp"], r["cpu"], r["machine"]
IDLE_CHAT_MB = 312  # observed once by stopping a real idle chat; bench.py does not stop chats

INK, MUTED, OLD, NEW, SURFACE, CARD = "#0b0b0b", "#52514e", "#a8a79f", "#2a78d6", "#f3f2ee", "#fcfcfb"
out = []


def text(x, y, value, size=18, color=INK, weight=400, anchor="start"):
    out.append(f'<text x="{x}" y="{y}" font-size="{size}" fill="{color}" font-weight="{weight}" '
               f'text-anchor="{anchor}">{value}</text>')


def card(x, y, title, subtitle):
    out.append(f'<rect x="{x}" y="{y}" width="744" height="296" rx="14" fill="{CARD}"/>')
    text(x + 32, y + 46, title, 23, weight=700)
    text(x + 32, y + 74, subtitle, 16, MUTED)


def bars(x, y, rows):
    top = max(value for _, value, _, _ in rows)
    for i, (label, value, shown, color) in enumerate(rows):
        yy, width = y + i * 54, 340 * value / top
        text(x + 32, yy + 21, label, 17, MUTED)
        # square at the baseline, rounded at the data end
        out.append(f'<path d="M{x + 250} {yy}h{width - 4}q4 0 4 4v22q0 4 -4 4h{4 - width}z" fill="{color}"/>')
        text(x + 262 + width, yy + 22, shown, 19, weight=700)


saved = 1 - mcp["gateway_idle_mb"] / mcp["direct_mb"]
text(48, 66, "lean: a Claude Code plugin that saves memory", 36, weight=700)
text(48, 102, "Gray = without lean, blue = with lean", 18, MUTED)

card(48, 132, f'{saved:.0%} less memory for {mcp["servers"]} MCP servers', "Per chat, before any tool is called (lower is better)")
bars(48, 244, [("Without lean", mcp["direct_mb"], f'{mcp["direct_mb"]:.0f} MB', OLD),
               ("With lean", mcp["gateway_idle_mb"], f'{mcp["gateway_idle_mb"]:.0f} MB', NEW)])

card(808, 132, "Idle chats are stopped", "History stays on disk; the chat resumes when opened")
text(840, 306, f"{IDLE_CHAT_MB} MB", 80, NEW, 700)
text(840, 348, "freed by stopping one idle chat (observed once)", 18, MUTED)

faster = 1 - cpu["probe_safe_s"] / cpu["probe_load_s"]
card(48, 452, f"Tasks take {faster:.0%} less time under heavy load", "Time for a fixed 4-process task (lower is better)")
bars(48, 548, [("Machine idle", cpu["probe_idle_s"], f'{cpu["probe_idle_s"]:.2f} s', "#d3d2ca"),
               ("Heavy load", cpu["probe_load_s"], f'{cpu["probe_load_s"]:.2f} s', OLD),
               ("Load in lean-safe", cpu["probe_safe_s"], f'{cpu["probe_safe_s"]:.2f} s', NEW)])

rate = cpu["build_rate_safe"] / cpu["build_rate_load"]
card(808, 452, f"The cost: heavy load runs {1 - rate:.0%} slower", "Work done by the load itself (higher is better)")
bars(808, 564, [("Unrestricted", 1, "100%", OLD), ("In lean-safe", rate, f"{rate:.0%}", NEW)])

starts = mcp["first_call_start_s"].values()
text(48, 790, f'First use of a server takes {min(starts):.1f}–{max(starts):.1f} s to start it.', 17, MUTED)
text(48, 820, f'One Linux machine: {machine["cpu_threads"]} threads, {machine["ram_gb"]} GB RAM. Medians of {r["runs"]} runs '
              '(except the idle chat). Memory is PSS. CPU load is synthetic, not a real ISO build.', 17, MUTED)

svg = ('<svg xmlns="http://www.w3.org/2000/svg" width="1600" height="852" font-family="Inter, Noto Sans, sans-serif">'
       f'<rect width="100%" height="100%" fill="{SURFACE}"/>' + "".join(out) + "</svg>")
(HERE / "benchmarks.svg").write_text(svg)
subprocess.run(["rsvg-convert", "-w", "1600", "-o", str(HERE / "benchmarks.png"), str(HERE / "benchmarks.svg")], check=True)
print(HERE / "benchmarks.png")
