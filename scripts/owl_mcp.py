#!/usr/bin/env python3
"""stdio MCP bridge to owl's stateless POST /api/mcp.

Claude Code and Grok do not use it: they reach owl over HTTP (.mcp.json and
.grok-plugin/plugin.json). It is for a harness that can only start a stdio
server. The address and the token come from the first complete pair below. A value that still contains an unsubstituted ${…} is
skipped, so a harness that does not understand that form falls through.

  1. OWL_CONFIG_URL / OWL_CONFIG_TOKEN
     Claude Code fills these from the plugin settings (userConfig owl_url and
     owl_token) via .mcp.json. Another harness may do the same.
  2. CLAUDE_PLUGIN_OPTION_OWL_URL / CLAUDE_PLUGIN_OPTION_OWL_TOKEN
     Claude Code exports the same settings to hook processes under these names.
  3. OWL_URL / OWL_TOKEN
     The harness-neutral pair. Grok expands ${OWL_URL} in its own config, and
     any future harness can put them in the environment. They are used only
     when no plugin setting above is present, so a Claude Code setting is never
     replaced by a leftover variable.

owl's MCP endpoint is stateless Streamable HTTP: one JSON-RPC message per POST,
a JSON body or 202 for a notification, no session and no OAuth. The token is
sent only in the Authorization header. It is never placed on a command line and
never written to stdout or stderr. Redirects are not followed. The address must
be https://, or http:// on this machine's loopback (127.0.0.1, localhost, [::1]).

Run with `python3 -I`. Standard library only.
"""

import json
import os
import sys
import urllib.error
import urllib.request

PROTOCOL = "2025-06-18"
TIMEOUT = 120


def _real(value):
    if not value:
        return ""
    # "$" + "{" so this source contains no placeholder a harness would expand.
    if ("$" + "{") in value:
        return ""
    return value.strip()


def credentials():
    """The first source that has both an address and a token, or ('', '')."""
    pairs = (
        ("OWL_CONFIG_URL", "OWL_CONFIG_TOKEN"),
        ("CLAUDE_PLUGIN_OPTION_OWL_URL", "CLAUDE_PLUGIN_OPTION_OWL_TOKEN"),
        ("OWL_URL", "OWL_TOKEN"),
    )
    for url_key, token_key in pairs:
        url, token = _real(os.environ.get(url_key)), _real(os.environ.get(token_key))
        if url and token:
            return url, token
    return "", ""


def _strip_slashes(url):
    while len(url) > 1 and url.endswith("/"):
        url = url[:-1]
    return url


def endpoint(url):
    """Return (url, loopback) or raise ValueError. loopback is true for http:// on this machine."""
    url = _strip_slashes(url)
    if "@" in url or any(c.isspace() for c in url) or "\r" in url or "\n" in url:
        raise ValueError("the address must not contain spaces or user info")
    lower = url.lower()
    if lower.startswith("https://") and len(url) > len("https://"):
        return url, False
    if not lower.startswith("http://"):
        raise ValueError("the address must start with https://")
    rest = lower[len("http://"):]
    for host in ("127.0.0.1", "localhost", "[::1]"):
        if rest == host or rest.startswith(host + "/") or rest.startswith(host + ":"):
            return url, True
    raise ValueError("the address must start with https://")


def _token_ok(token):
    return bool(token) and "\r" not in token and "\n" not in token and "\x00" not in token


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "redirect refused", headers, fp)


class Bridge:
    def __init__(self, url, token, loopback):
        self.url = url
        self.token = token
        self.loopback = loopback
        self.protocol = PROTOCOL
        self.framing = None
        self.stdin = sys.stdin.buffer
        self.stdout = sys.stdout.buffer
        self.buf = b""
        handlers = [_NoRedirect]
        if loopback:
            handlers.append(urllib.request.ProxyHandler({}))
        self.opener = urllib.request.build_opener(*handlers)

    def _fill(self):
        # BufferedReader.read(n) waits for n bytes or EOF. A harness keeps
        # stdin open after one newline-delimited message, so that call never
        # returns. os.read returns the bytes already in the pipe.
        chunk = os.read(self.stdin.fileno(), 4096)
        if not chunk:
            return False
        self.buf += chunk
        return True

    def _read(self, n):
        while len(self.buf) < n:
            if not self._fill():
                return None
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def _pull(self):
        return self._fill()

    def next_message(self):
        while True:
            if not self.buf and not self._pull():
                return None
            if self.buf[:1] in b" \t\r\n":
                self.buf = self.buf[1:]
                continue
            if self.buf[:1] == b"{":
                while b"\n" not in self.buf:
                    if not self._pull():
                        return None
                line, self.buf = self.buf.split(b"\n", 1)
                self.framing = self.framing or "ndjson"
                line = line.strip()
                if not line:
                    continue
                return json.loads(line.decode("utf-8"))
            while b"\r\n\r\n" not in self.buf and b"\n\n" not in self.buf:
                if not self._pull():
                    return None
            sep = b"\r\n\r\n" if b"\r\n\r\n" in self.buf else b"\n\n"
            header, self.buf = self.buf.split(sep, 1)
            length = None
            for line in header.splitlines():
                if line.lower().startswith(b"content-length:"):
                    length = int(line.split(b":", 1)[1].strip())
            if length is None:
                raise ValueError("a framed message had no Content-Length")
            body = self._read(length)
            if body is None:
                return None
            self.framing = self.framing or "lsp"
            return json.loads(body.decode("utf-8"))

    def write(self, message):
        data = json.dumps(message, separators=(",", ":")).encode("utf-8")
        if self.framing == "lsp":
            self.stdout.write(b"Content-Length: %d\r\n\r\n" % len(data) + data)
        else:
            self.stdout.write(data + b"\n")
        self.stdout.flush()

    def post(self, message):
        if isinstance(message, dict):
            params = message.get("params")
            if message.get("method") == "initialize" and isinstance(params, dict):
                version = params.get("protocolVersion")
                if isinstance(version, str) and version:
                    self.protocol = version
        body = json.dumps(message).encode("utf-8")
        request = urllib.request.Request(
            self.url + "/api/mcp",
            data=body,
            method="POST",
            headers={
                "Authorization": "Bearer " + self.token,
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
                "MCP-Protocol-Version": self.protocol,
            },
        )
        try:
            with self.opener.open(request, timeout=TIMEOUT) as response:
                status = response.status
                payload = response.read()
                content_type = response.headers.get("Content-Type", "")
        except urllib.error.HTTPError as error:
            status = error.code
            payload = error.read()
            content_type = error.headers.get("Content-Type", "") if error.headers else ""
        return status, content_type, payload


def _reply_error(bridge, message, text):
    if not isinstance(message, dict) or "id" not in message or message.get("id") is None:
        sys.stderr.write("owl: " + text + "\n")
        return
    bridge.write({
        "jsonrpc": "2.0",
        "id": message["id"],
        "error": {"code": -32000, "message": text},
    })


def _forward(bridge, message, status, content_type, payload):
    text = payload.decode("utf-8", errors="replace")
    if status == 202:
        return
    if status == 401 or status == 403:
        _reply_error(
            bridge,
            message,
            "owl refused the call (%d): the token is missing, wrong, expired, "
            "suspended or revoked, or lacks the scope this tool needs." % status,
        )
        return
    if "text/event-stream" in content_type.lower():
        data = []
        for line in text.splitlines():
            if line.startswith("data:"):
                data.append(line[5:].lstrip())
            elif line == "" and data:
                blob = "\n".join(data)
                data = []
                if blob and blob != "[DONE]":
                    bridge.write(json.loads(blob))
        if data:
            blob = "\n".join(data)
            if blob and blob != "[DONE]":
                bridge.write(json.loads(blob))
        return
    if status < 200 or status >= 300:
        _reply_error(bridge, message, "owl answered HTTP %d." % status)
        return
    if not text.strip():
        return
    parsed = json.loads(text)
    if isinstance(parsed, dict):
        bridge.write(parsed)
        return
    _reply_error(bridge, message, "owl's answer was not a JSON-RPC object.")


def main():
    url, token = credentials()
    if not url or not token:
        sys.stderr.write(
            "owl: no address and token. In Claude Code set them with "
            "/plugin configure owl@owl-plugins. In Grok and any other harness "
            "export OWL_URL (https://…, no trailing slash, not ending in "
            "/api/mcp) and OWL_TOKEN (the personal API token, owl_pat_…). "
            "owl has no OAuth login.\n"
        )
        return 1
    if not _token_ok(token):
        sys.stderr.write("owl: the token cannot be sent as an HTTP header.\n")
        return 1
    try:
        url, loopback = endpoint(url)
    except ValueError as error:
        sys.stderr.write(
            "owl: %s (or http:// on this machine's loopback, 127.0.0.1, "
            "localhost or [::1]), so nothing was sent. In Claude Code fix it "
            "with /plugin configure owl@owl-plugins; otherwise set OWL_URL.\n" % error
        )
        return 1
    bridge = Bridge(url, token, loopback)
    while True:
        try:
            message = bridge.next_message()
        except (json.JSONDecodeError, ValueError, UnicodeError):
            sys.stderr.write("owl: the client sent a message that is not JSON-RPC.\n")
            return 1
        if message is None:
            return 0
        try:
            status, content_type, payload = bridge.post(message)
        except Exception as error:
            _reply_error(bridge, message, "owl could not be reached (%s)." % type(error).__name__)
            continue
        try:
            _forward(bridge, message, status, content_type, payload)
        except (json.JSONDecodeError, ValueError, UnicodeError):
            _reply_error(bridge, message, "owl's answer could not be read.")


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BrokenPipeError:
        sys.exit(0)
