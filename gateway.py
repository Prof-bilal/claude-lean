#!/usr/bin/env python3
"""One MCP server that starts the real stdio servers only when a tool is called.

  gateway.py             serve on stdin/stdout (what the lean plugin runs)
  gateway.py --import    move stdio servers from ~/.claude.json into ~/.config/lean/servers.json
  gateway.py --restore   move them back into ~/.claude.json
  gateway.py --refresh   start each server once and cache its tool list
  gateway.py --selftest
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import Future
from pathlib import Path

# Outside the plugin folder so an update cannot overwrite it.
REGISTRY = Path(os.environ.get("MCP_GATEWAY_REGISTRY", Path.home() / ".config" / "lean" / "servers.json"))
CACHE = REGISTRY.with_name("tools-cache.json")
CLAUDE_JSON = Path.home() / ".claude.json"
IDLE_MINUTES = float(os.environ.get("MCP_GATEWAY_IDLE_MINUTES", 10))
START_TIMEOUT = 120  # uvx may download on first start
PROTOCOL = "2025-06-18"


class Child:
    """One running real server."""

    def __init__(self, name, entry):
        env = {**os.environ, **(entry.get("env") or {})}
        self.proc = subprocess.Popen(
            [entry["command"], *entry.get("args", [])], env=env, text=True,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, start_new_session=False)
        self.pending = {}  # request id -> Future, one per call still running
        self.lock = threading.Lock()
        self.next_id = 0
        self.last_used = time.monotonic()
        threading.Thread(target=self._read, daemon=True).start()
        try:
            self.request("initialize", {
                "protocolVersion": PROTOCOL, "capabilities": {},
                "clientInfo": {"name": "mcp-gateway", "version": "0.1.0"}}, START_TIMEOUT)
            self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        except Exception:
            self.stop()
            raise

    def send(self, message):
        with self.lock:
            self.proc.stdin.write(json.dumps(message) + "\n")
            self.proc.stdin.flush()

    # shortcut: child progress and list-changed notifications are dropped; forward them if a server needs it.
    def _read(self):
        for line in self.proc.stdout:
            try:
                message = json.loads(line)
                if "method" in message:
                    if "id" in message:  # server asking us for sampling, roots, etc.
                        self.send({"jsonrpc": "2.0", "id": message["id"],
                                   "error": {"code": -32601, "message": "not supported by gateway"}})
                    continue
                future = self.pending.pop(message.get("id"), None)
            except (ValueError, AttributeError, OSError):
                continue
            if future:
                future.set_result(message)
        for key in list(self.pending):
            future = self.pending.pop(key, None)
            if future:
                future.set_exception(RuntimeError("server exited"))

    def request(self, method, params, timeout=None):
        future = Future()
        with self.lock:
            self.next_id += 1
            request_id = self.next_id
        self.pending[request_id] = future
        try:
            self.send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
            if self.proc.poll() is not None:
                raise RuntimeError("server exited")
            reply = future.result(timeout)
        finally:
            self.pending.pop(request_id, None)
            self.last_used = time.monotonic()
        if "error" in reply:
            raise RuntimeError(reply["error"].get("message", "server error"))
        return reply["result"]

    def list_tools(self):
        tools, cursor = [], None
        while True:
            result = self.request("tools/list", {"cursor": cursor} if cursor else {}, START_TIMEOUT)
            tools += result.get("tools", [])
            cursor = result.get("nextCursor")
            if not cursor:
                return tools

    def stop(self):
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        self.proc.terminate()
        try:
            self.proc.wait(5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()


def should_stop(child, now):
    """True if this running server can be stopped now. `now` is time.monotonic()."""
    # A running call always keeps the server, however long it takes.
    return not child.pending and now - child.last_used >= IDLE_MINUTES * 60


def load_json(path, default):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return default


def write_json(path, data):
    """Atomic write that keeps the file private: entries may hold API keys."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=path.parent)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=2)
    os.replace(temp, path)


class Gateway:
    def __init__(self):
        self.children = {}
        self.lock = threading.Lock()
        self.locks = {}  # per server, so one slow start doesn't block the others

    def servers(self):
        """Registry entries visible from this chat's folder."""
        cwd = Path.cwd()
        return {name: entry for name, entry in load_json(REGISTRY, {}).items()
                if not entry.get("project") or cwd.is_relative_to(entry["project"])}

    def child(self, name):
        with self.lock:
            lock = self.locks.setdefault(name, threading.Lock())
        with lock:
            child = self.children.get(name)
            if child and child.proc.poll() is None:
                child.last_used = time.monotonic()
                return child
            entry = self.servers()[name]
            child = self.children[name] = Child(name, entry)
            self.remember(name, entry, child.list_tools())
            return child

    def remember(self, name, entry, tools):
        with self.lock:
            cache = load_json(CACHE, {})
            cache[name] = {"key": entry_key(entry), "tools": tools}
            write_json(CACHE, cache)

    def tools(self):
        out = []
        for name, entry in self.servers().items():
            cached = load_json(CACHE, {}).get(name)
            if not cached or cached["key"] != entry_key(entry):
                try:
                    child = self.child(name)
                    cached = load_json(CACHE, {})[name]
                    self.reap(only=child)
                except Exception as error:  # one broken server must not hide the rest
                    print(f"gateway: {name}: {error}", file=sys.stderr)
                    continue
            out += [{**tool, "name": f"{name}__{tool['name']}"} for tool in cached["tools"]]
        return out

    def call(self, params):
        name, _, tool = params["name"].partition("__")
        if name not in self.servers():
            raise RuntimeError(f"unknown server: {name}")
        for _ in range(2):
            child = self.child(name)
            with self.lock:  # the reaper must not stop it between lookup and send
                if self.children.get(name) is child:
                    child.last_used = time.monotonic()
                    break
        return child.request("tools/call", {**params, "name": tool})

    def reap(self, only=None):
        """Stop idle servers; `only` stops one that was started just to list tools."""
        now = time.monotonic()
        with self.lock:
            stale = [n for n, c in list(self.children.items())
                     if (c is only and not c.pending) or (only is None and should_stop(c, now))]
            stopped = [self.children.pop(n) for n in stale]
        for child in stopped:
            child.stop()

    def close(self):
        for child in self.children.values():
            child.stop()


def entry_key(entry):
    return hashlib.sha256(json.dumps(entry, sort_keys=True).encode()).hexdigest()


def serve():
    gateway = Gateway()
    output = threading.Lock()

    def reply(request_id, **body):
        with output:
            print(json.dumps({"jsonrpc": "2.0", "id": request_id, **body}), flush=True)

    def handle(message):
        method, request_id = message.get("method"), message.get("id")
        try:
            if method == "initialize":
                result = {"protocolVersion": message["params"].get("protocolVersion", PROTOCOL),
                          "capabilities": {"tools": {}},
                          "serverInfo": {"name": "mcp-gateway", "version": "0.1.0"}}
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": gateway.tools()}
            elif method == "tools/call":
                result = gateway.call(message["params"])
            else:
                return reply(request_id, error={"code": -32601, "message": "method not found"})
            reply(request_id, result=result)
        except Exception as error:
            if method == "tools/call":
                reply(request_id, result={"isError": True, "content": [{"type": "text", "text": f"gateway: {error}"}]})
            else:
                reply(request_id, error={"code": -32603, "message": str(error)})

    def reaper():
        while True:
            time.sleep(30)
            gateway.reap()

    threading.Thread(target=reaper, daemon=True).start()
    try:
        # shortcut: cancel notifications are ignored, so a cancelled call finishes in the background.
        for line in sys.stdin:
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if "id" in message and "method" in message:
                threading.Thread(target=handle, args=(message,), daemon=True).start()
    finally:
        gateway.close()


def import_servers():
    config = json.loads(CLAUDE_JSON.read_text())
    registry = load_json(REGISTRY, {})
    scopes = [(None, config)] + list(config.get("projects", {}).items())
    moved = []
    for project, scope in scopes:
        for name, entry in list((scope.get("mcpServers") or {}).items()):
            if name == "gw" and any(str(a).endswith("gateway.py") for a in entry.get("args", [])):
                del scope["mcpServers"][name]  # the plugin provides the gateway now
                continue
            if entry.get("type", "stdio") != "stdio":
                continue  # HTTP servers start no local process
            new = {**entry, **({"project": project} if project else {})}
            if "__" in name or registry.get(name, new) != new:
                print(f"skipped {name} ({project or 'user'}): name conflict, left in place")
                continue
            registry[name] = new
            del scope["mcpServers"][name]
            moved.append(name)
    backup = CLAUDE_JSON.with_name(f".claude.json.before-gateway-{int(time.time())}")
    shutil.copy2(CLAUDE_JSON, backup)
    write_json(REGISTRY, registry)
    write_json(CLAUDE_JSON, config)
    print(f"moved: {', '.join(moved) or 'nothing'}\nbackup: {backup}")


def restore_servers():
    config = json.loads(CLAUDE_JSON.read_text())
    registry = load_json(REGISTRY, {})
    kept, restored = {}, []
    for name, entry in registry.items():
        entry = dict(entry)
        project = entry.pop("project", None)
        scope = config.setdefault("projects", {}).setdefault(project, {}) if project else config
        servers = scope.setdefault("mcpServers", {})
        if servers.get(name, entry) != entry:
            print(f"skipped {name}: a different server with that name exists")
            kept[name] = registry[name]
            continue
        servers[name] = entry
        restored.append(name)
    backup = CLAUDE_JSON.with_name(f".claude.json.before-restore-{int(time.time())}")
    shutil.copy2(CLAUDE_JSON, backup)
    write_json(CLAUDE_JSON, config)  # first, so a failure never loses an entry
    write_json(REGISTRY, kept)
    print(f"restored: {', '.join(restored) or 'nothing'}\nbackup: {backup}")


def refresh():
    gateway = Gateway()
    registry = load_json(REGISTRY, {})
    for name, entry in registry.items():
        try:
            child = Child(name, entry)
            tools = child.list_tools()
            child.stop()
            gateway.remember(name, entry, tools)
            print(f"{name}: {len(tools)} tools")
        except Exception as error:
            print(f"{name}: FAILED {error}")


FAKE_SERVER = """
import json, os, sys
for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m: continue
    r = {"tools": [{"name": "pid", "inputSchema": {"type": "object"}}]} if m["method"] == "tools/list" \\
        else {"content": [{"type": "text", "text": str(os.getpid())}]}
    print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": r}), flush=True)
"""


def selftest():
    global REGISTRY, CACHE, CLAUDE_JSON
    with tempfile.TemporaryDirectory() as folder:
        REGISTRY, CACHE = Path(folder, "servers.json"), Path(folder, "cache.json")
        write_json(REGISTRY, {"fake": {"command": sys.executable, "args": ["-c", FAKE_SERVER]}})
        gateway = Gateway()
        try:
            assert [t["name"] for t in gateway.tools()] == ["fake__pid"]
            assert not gateway.children, "listing tools must not leave a server running"
            first = gateway.call({"name": "fake__pid", "arguments": {}})
            child = gateway.children["fake"]
            assert gateway.call({"name": "fake__pid", "arguments": {}}) == first, "should reuse"
            now = time.monotonic()
            assert not should_stop(child, now), "just used"
            child.last_used = now - IDLE_MINUTES * 60 - 1
            child.pending[0] = Future()
            assert not should_stop(child, now), "a call is still running"
            child.pending.clear()
            assert should_stop(child, now), "idle long enough"
            gateway.reap()
            assert child.proc.poll() is not None and not gateway.children
            assert gateway.call({"name": "fake__pid", "arguments": {}}) != first, "should restart"
        finally:
            gateway.close()
        CLAUDE_JSON, REGISTRY = Path(folder, "claude.json"), Path(folder, "new", "servers.json")
        original = {"other": 1, "mcpServers": {"a": {"command": "a"}, "web": {"type": "http", "url": "u"}},
                    "projects": {"/p": {"mcpServers": {"b": {"command": "b"}}}}}
        write_json(CLAUDE_JSON, original)
        import_servers()
        assert json.loads(CLAUDE_JSON.read_text())["mcpServers"] == {"web": original["mcpServers"]["web"]}
        assert set(load_json(REGISTRY, {})) == {"a", "b"}
        restore_servers()
        assert json.loads(CLAUDE_JSON.read_text()) == original, "restore must undo import"
        assert load_json(REGISTRY, {}) == {}
    print("ok")


if __name__ == "__main__":
    actions = {"--import": import_servers, "--restore": restore_servers, "--refresh": refresh, "--selftest": selftest}
    actions.get(sys.argv[1] if len(sys.argv) > 1 else "", serve)()
