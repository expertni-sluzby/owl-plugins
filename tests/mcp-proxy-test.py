#!/usr/bin/env python3
"""Tests scripts/owl_mcp.py against a local stand-in of owl's POST /api/mcp.

Nothing leaves 127.0.0.1. When `grok` is on PATH, one more check installs a
throwaway copy of this plugin under a temporary GROK_HOME and asks
`grok mcp doctor` to complete the handshake through .mcp.json.
"""

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROXY = ROOT / "scripts" / "owl_mcp.py"
TOKEN = "owl_pat_test_ok"
failures = 0


def free_port():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


class Owl(ThreadingHTTPServer):
    def __init__(self):
        self.port = free_port()
        self.hits = []
        self.mode = "json"
        super().__init__(("127.0.0.1", self.port), Handler)
        self.daemon_threads = True


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        server = self.server
        server.hits.append({
            "path": self.path,
            "auth": self.headers.get("Authorization", ""),
            "accept": self.headers.get("Accept", ""),
            "protocol": self.headers.get("MCP-Protocol-Version", ""),
            "body": body.decode("utf-8"),
        })
        if server.mode == "redirect":
            self.send_response(302)
            self.send_header("Location", "/stolen")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if server.mode == "unauthorized":
            data = b'{"error":"no"}'
            self.send_response(401)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        message = json.loads(body)
        if "id" not in message:
            self.send_response(202)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        method = message.get("method")
        if method == "initialize":
            # The shape owl's MCP server returns. capabilities is required;
            # without it a client treats the body as an unknown result.
            body_result = {
                "protocolVersion": "2025-06-18",
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "owl", "version": "test"},
            }
        elif method == "tools/list":
            body_result = {"tools": [{
                "name": "list_applications",
                "description": "List applications the token can see.",
                "inputSchema": {"type": "object", "properties": {}},
            }]}
        else:
            body_result = {}
        result = {"jsonrpc": "2.0", "id": message["id"], "result": body_result}
        if server.mode == "sse":
            payload = ("event: message\r\ndata: " + json.dumps(result) + "\r\n\r\n").encode()
            content_type = "text/event-stream"
        else:
            payload = json.dumps(result).encode()
            content_type = "application/json"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        self.server.hits.append({"path": self.path, "method": "GET"})
        self.send_response(405)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


def check(name, ok, detail=""):
    global failures
    if ok:
        print("ok  ", name)
    else:
        print("FAIL", name, detail)
        failures += 1


def run_open(env, payload):
    """Write one message and leave stdin open, as a harness does."""
    child = subprocess.Popen(
        [sys.executable, "-I", str(PROXY)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    child.stdin.write(payload.encode() + b"\n")
    child.stdin.flush()
    line = b""

    def read_line():
        nonlocal line
        line = child.stdout.readline()

    reader = threading.Thread(target=read_line)
    reader.start()
    reader.join(3)
    if reader.is_alive():
        child.kill()
        reader.join()
        child.wait(timeout=5)
        return child, None
    child.stdin.close()
    child.wait(timeout=5)
    return child, line


def run_proxy(env, payload, framing="ndjson"):
    if framing == "lsp":
        body = payload if isinstance(payload, bytes) else payload.encode()
        framed = b"Content-Length: %d\r\n\r\n" % len(body) + body
    else:
        framed = payload if isinstance(payload, bytes) else (payload.encode() + b"\n")
    child = subprocess.run(
        [sys.executable, "-I", str(PROXY)],
        input=framed,
        capture_output=True,
        env=env,
        timeout=10,
    )
    return child


def base_env(url):
    env = {"PATH": os.environ.get("PATH", ""), "PYTHONNOUSERSITE": "1"}
    if url:
        env["OWL_URL"] = url
        env["OWL_TOKEN"] = TOKEN
    return env


def one(server, message, env=None, framing="ndjson"):
    server.hits.clear()
    raw = json.dumps(message)
    child = run_proxy(env or base_env("http://127.0.0.1:%d" % server.port), raw, framing)
    return child, server.hits


def main():
    owl = Owl()
    thread = threading.Thread(target=owl.serve_forever, daemon=True)
    thread.start()
    url = "http://127.0.0.1:%d" % owl.port

    child, hits = one(owl, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}})
    answer = json.loads(child.stdout.decode()) if child.stdout else {}
    check(
        "ndjson initialize is posted once and answered",
        child.returncode == 0 and answer.get("id") == 1 and answer.get("result", {}).get("serverInfo", {}).get("name") == "owl"
        and len(hits) == 1 and hits[0]["path"] == "/api/mcp" and hits[0]["auth"] == "Bearer " + TOKEN
        and "application/json" in hits[0]["accept"] and "text/event-stream" in hits[0]["accept"]
        and hits[0]["protocol"] == "2025-03-26" and TOKEN not in child.stderr.decode(),
        "code %s stdout %r stderr %r hits %s" % (child.returncode, child.stdout, child.stderr, hits),
    )

    owl.hits.clear()
    child, line = run_open(base_env(url), json.dumps({"jsonrpc": "2.0", "id": 2, "method": "initialize", "params": {}}))
    answer = json.loads(line.decode()) if line else {}
    err = child.stderr.read().decode()
    check(
        "one message on an open stdin is answered without waiting for more",
        child.returncode == 0 and answer.get("id") == 2 and len(owl.hits) == 1 and TOKEN not in err,
        "code %s line %r stderr %r hits %s" % (child.returncode, line, err, len(owl.hits)),
    )

    child, hits = one(owl, {"jsonrpc": "2.0", "id": 7, "method": "initialize", "params": {}}, framing="lsp")
    text = child.stdout.decode()
    check(
        "Content-Length framing is answered the same way",
        child.returncode == 0 and text.startswith("Content-Length:") and '"id":7' in text and len(hits) == 1,
        "stdout %r stderr %r" % (child.stdout, child.stderr),
    )

    child, hits = one(owl, {"jsonrpc": "2.0", "method": "notifications/initialized"})
    check(
        "a notification gets 202 and no stdout",
        child.returncode == 0 and child.stdout == b"" and len(hits) == 1,
        "stdout %r hits %s" % (child.stdout, hits),
    )

    owl.mode = "unauthorized"
    child, hits = one(owl, {"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
    body = json.loads(child.stdout.decode()) if child.stdout else {}
    check(
        "401 becomes a JSON-RPC error and the token is not printed",
        body.get("id") == 3 and "401" in body.get("error", {}).get("message", "") and TOKEN not in child.stdout.decode() and TOKEN not in child.stderr.decode(),
        "stdout %r stderr %r" % (child.stdout, child.stderr),
    )

    owl.mode = "sse"
    child, hits = one(owl, {"jsonrpc": "2.0", "id": 4, "method": "initialize", "params": {}})
    answer = json.loads(child.stdout.decode()) if child.stdout else {}
    check("an event-stream answer is forwarded", answer.get("id") == 4 and "result" in answer, "stdout %r" % child.stdout)

    owl.mode = "redirect"
    child, hits = one(owl, {"jsonrpc": "2.0", "id": 5, "method": "initialize", "params": {}})
    paths = [hit["path"] for hit in hits]
    check(
        "a redirect is not followed",
        paths == ["/api/mcp"] and not any(hit["path"] == "/stolen" for hit in hits),
        "hits %s stdout %r" % (hits, child.stdout),
    )

    owl.mode = "json"
    owl.hits.clear()
    child = run_proxy(base_env(""), b"")
    check(
        "no settings: exit 1, names OWL_URL, prints no token",
        child.returncode == 1 and b"OWL_URL" in child.stderr and b"OAuth" in child.stderr and TOKEN.encode() not in child.stderr and child.stdout == b"" and owl.hits == [],
        "code %s stderr %r hits %s" % (child.returncode, child.stderr, owl.hits),
    )

    before = len(owl.hits)
    child = run_proxy(
        {"PATH": os.environ.get("PATH", ""), "OWL_URL": "http://example.com", "OWL_TOKEN": TOKEN},
        b"",
    )
    check(
        "http to a name that is not loopback sends nothing",
        child.returncode == 1 and len(owl.hits) == before and b"https://" in child.stderr,
        "stderr %r hits %s" % (child.stderr, owl.hits[before:]),
    )

    env = base_env("http://127.0.0.1:1")
    env["OWL_CONFIG_URL"] = url
    env["OWL_CONFIG_TOKEN"] = TOKEN
    child, hits = one(owl, {"jsonrpc": "2.0", "id": 8, "method": "initialize", "params": {}}, env=env)
    check(
        "plugin settings win over OWL_URL",
        len(hits) == 1 and hits[0]["path"] == "/api/mcp" and json.loads(child.stdout.decode()).get("id") == 8,
        "hits %s stderr %r" % (hits, child.stderr),
    )

    env = base_env(url)
    env["OWL_CONFIG_URL"] = "${user_config.owl_url}"
    env["OWL_CONFIG_TOKEN"] = "${user_config.owl_token}"
    child, hits = one(owl, {"jsonrpc": "2.0", "id": 9, "method": "initialize", "params": {}}, env=env)
    check(
        "an unsubstituted plugin setting falls back to OWL_URL",
        len(hits) == 1 and hits[0]["auth"] == "Bearer " + TOKEN,
        "hits %s stderr %r" % (hits, child.stderr),
    )

    wide = {"jsonrpc": "2.0", "id": 10, "method": "tools/call", "params": {"name": "x", "arguments": {"content": "y" * 20000}}}
    child, hits = one(owl, wide)
    check(
        "a message larger than one read is posted whole",
        len(hits) == 1 and len(hits[0]["body"]) > 20000 and json.loads(hits[0]["body"])["id"] == 10,
        "body length %s" % (len(hits[0]["body"]) if hits else 0),
    )

    owl.shutdown()
    grok_doctor()
    print()
    if failures:
        print("%d mcp proxy test(s) failed" % failures)
        return 1
    print("all mcp proxy tests passed")
    return 0


def grok_doctor():
    grok = shutil.which("grok")
    if not grok:
        print("skip grok mcp doctor (grok is not on PATH)")
        return
    owl = Owl()
    thread = threading.Thread(target=owl.serve_forever, daemon=True)
    thread.start()
    home = tempfile.mkdtemp(prefix="owl-grok-home-")
    plugin = tempfile.mkdtemp(prefix="owl-grok-plugin-")
    try:
        spec = json.loads((ROOT / ".mcp.json").read_text())
        entry = spec["mcpServers"]["owl"]
        plugin_path = Path(plugin)
        (plugin_path / ".claude-plugin").mkdir()
        (plugin_path / ".claude-plugin" / "plugin.json").write_text(json.dumps({
            "name": "owlbridge",
            "version": "0.0.0",
            "description": "doctor probe",
        }))
        (plugin_path / "scripts").mkdir()
        shutil.copy(PROXY, plugin_path / "scripts" / "owl_mcp.py")
        (plugin_path / ".mcp.json").write_text(json.dumps({"mcpServers": {"owlbridge": entry}}))
        sock = str(Path(home) / "leader.sock")
        env = os.environ.copy()
        env["GROK_HOME"] = home
        env["OWL_URL"] = "http://127.0.0.1:%d" % owl.port
        env["OWL_TOKEN"] = TOKEN
        installed = subprocess.run(
            [grok, "--leader-socket", sock, "plugin", "install", plugin, "--trust"],
            env=env, capture_output=True, text=True, timeout=60,
        )
        doctor = subprocess.run(
            [grok, "--leader-socket", sock, "mcp", "doctor", "owlbridge", "--json"],
            env=env, capture_output=True, text=True, timeout=60,
        )
        healthy = False
        detail = doctor.stderr[-500:]
        try:
            data = json.loads(doctor.stdout)
            for server in data.get("servers", []):
                if server.get("name") == "owlbridge":
                    healthy = bool(server.get("healthy"))
                    detail = json.dumps(server.get("checks"))[:500]
        except json.JSONDecodeError:
            detail = doctor.stdout[:500] + doctor.stderr[:500]
        auths = [hit.get("auth") for hit in owl.hits]
        check(
            "grok mcp doctor completes the handshake through .mcp.json",
            installed.returncode == 0 and healthy and auths and all(item == "Bearer " + TOKEN for item in auths) and TOKEN not in doctor.stderr,
            "install %s doctor %s detail %s hits %s" % (installed.returncode, doctor.returncode, detail, len(owl.hits)),
        )
    finally:
        owl.shutdown()
        shutil.rmtree(home, ignore_errors=True)
        shutil.rmtree(plugin, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
