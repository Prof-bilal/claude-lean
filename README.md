# lean

A Claude Code plugin that saves memory and keeps your machine usable. Early version, tested on one Linux machine.

![Benchmarks](bench/benchmarks.png)

- **Idle chats:** stops Claude desktop Code sessions idle for 15 minutes, and terminal (CLI) sessions idle for 60 minutes. The chat history stays on disk; `claude --resume` brings a terminal session back.
- **MCP servers (terminal and desktop):** starts a local (stdio) server only when one of its tools is called, and stops it after 10 idle minutes.
- **Busy chats:** `/lean:low` lowers a chat's CPU priority.
- **Heavy commands:** `lean-safe` keeps a build from taking over the machine.

## Requirements

Linux and Python 3 (tested on 3.15 only). No Python packages. `/lean:low` and `lean-safe` also need systemd with a user session.

## Install

```bash
claude plugin marketplace add Prof-bilal/claude-lean
```

```bash
claude plugin install lean@claude-lean
```

Open a new chat. The MCP server part works from this point in terminal and desktop. Idle-chat stopping starts after the first chat finishes a reply.

## Move your MCP servers behind lean

In a chat, run `/lean:import`, then open a new chat. This:

- moves stdio servers from `~/.claude.json` into `~/.config/lean/servers.json` (HTTP servers stay)
- saves a backup copy of `~/.claude.json` next to it
- keeps project-only servers limited to their project

Run it again after adding a server with `claude mcp add`. Servers declared in `.mcp.json` files or by plugins are not moved.

## Low priority for a busy chat

Run `/lean:low` in a chat to give it, its agents and its commands less CPU while other programs need it. `/lean:low off` restores it. Needs systemd with a user session. It does not reduce memory or token use, and has no effect when the CPU is free. The chat's processes move to their own systemd scope; whether quitting the app still cleans them up is untested.

## Heavy commands: lean-safe

For builds that make the machine hang, such as an ISO build. Run in a terminal:

```bash
lean-safe ./build.sh
```

It limits the command to half the CPU threads, low CPU priority, and slows and swaps it above 45% of RAM (it never kills it). Change with `LEAN_CPUS=4` or `LEAN_MEM=3G`. The build takes longer. Needs systemd with a user session, `taskset` and `ionice`; disk priority only works with some I/O schedulers. Link it once so your terminal finds it:

```bash
ln -s "$PWD/bin/lean-safe" ~/.local/bin/lean-safe
```

## Uninstall

First run `/lean:restore` to put your servers back, then:

```bash
claude plugin uninstall lean@claude-lean
```

## Benchmarks

One machine (12 threads, 7.2 GB RAM), medians of 3 runs. Yours will differ.

| What | Without lean | With lean |
|---|---|---|
| Memory for 3 MCP servers, per chat, nothing called yet | 346 MB | 38 MB |
| Fixed 4-process task while the CPU is fully loaded (0.46 s when idle) | 1.11 s | 0.69 s (`lean-safe`) |
| Speed of that heavy load | 100% | 59% (`lean-safe`) |
| First use of a server | already running | 1.4–2.8 s to start |

Stopping one real idle chat freed 312 MB (observed once). The CPU load is synthetic, and the memory limit of `lean-safe` is not benchmarked. To measure your own machine (keeps every core busy for about a minute):

```bash
python3 bench/bench.py
```

## How it works

- A hook runs when you send a message or a reply finishes. It sends `SIGTERM` to other desktop chats that are idle and have no shell command running. There is no timer: nothing is stopped while you are not using Claude.
- The gateway is one MCP server. It lists tools from a cache and forwards each call to the real server.

## Limits and risks

- The idle check reads Claude Code's session files in `~/.claude/sessions`. I found no documentation for them, so an update could break it.
- Stopping a chat may cancel background subagents or scheduled wake-ups. This is untested.
- Only MCP tools pass through the gateway. Server instructions, resources and prompts do not.
- A stopped server loses what it held in memory, such as an opened file.
- Tool names become `mcp__plugin_lean_gw__<server>__<tool>`, so permission rules for the old names no longer match. Names longer than 64 characters may be rejected.
- `/lean:import` and `/lean:restore` edit `~/.claude.json`. Close other chats first so they don't overwrite the change.
- `servers.json` can contain API keys. It is readable only by you; don't share it.
- After a server upgrade changes its tools, run `gateway.py --refresh`.

To change the idle limits: for chats, edit `IDLE_MINUTES` in `sleep_idle.py`; for MCP servers, set `MCP_GATEWAY_IDLE_MINUTES`.
