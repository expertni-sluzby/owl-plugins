#!/usr/bin/env python3
"""Open, use and close a temporary database (or Garage storage) tunnel on this computer.

owl returns the tunnel token and the temporary password sealed to the personal
API token. This script opens the seal here and starts a small bridge of its
own (a WebSocket client, standard library only) that listens on 127.0.0.1.
It prints only the local port, the account and a connect command. The
password stays in a file of this user. Nothing secret is written to stdout or
stderr. Python 3.8 or newer, standard library only; run with -I.

  python3 -I owl_db_tunnel.py [--plugin-data <dir>] check
  python3 -I owl_db_tunnel.py targets --application-id <uuid>
  python3 -I owl_db_tunnel.py targets --service-id <uuid>
  python3 -I owl_db_tunnel.py open < request.json
  python3 -I owl_db_tunnel.py status
  python3 -I owl_db_tunnel.py close <grant-id>

On Windows use the Python that `check` accepts, for example `py -3` or
`python`, in place of python3.

The address and the token, in this order:

  1. The plugin's settings in Claude Code. Claude Code gives them to hooks, not
     to the commands the assistant runs, so the hook scripts/tunnel-credentials.sh
     copies them into <dir>/credentials.env (readable only by this user) just
     before this script runs. The skill passes that folder, Claude Code's data
     folder of the plugin, as --plugin-data.
  2. OWL_CONFIG_URL / OWL_CONFIG_TOKEN, CLAUDE_PLUGIN_OPTION_OWL_URL /
     CLAUDE_PLUGIN_OPTION_OWL_TOKEN, OWL_URL / OWL_TOKEN in the environment
     (the pairs scripts/owl_mcp.py reads).
  3. A file of this user with the lines OWL_URL=... and OWL_TOKEN=...:
     OWL_CONFIG_FILE, or else ~/.config/owl/env ($XDG_CONFIG_HOME/owl/env) and
     %APPDATA%\\owl\\env on Windows: for Grok and other harnesses. On Linux
     and macOS a file is refused when another user could read it.

request.json is either an application or service target:

  {"targetType":"APP_INSTANCE","targetId":"<uuid>","level":"READ","ttlMinutes":60,"reason":"..."}

or a component of the project's own chart (tunnel only, no level):

  {"appInstanceId":"<uuid>","chartComponentId":"<uuid>","ttlMinutes":60,"reason":"..."}

A Garage (S3 object storage) service opens the same way (targetType
INFRA_SERVICE): the local port leads to its S3 API, and a level gives a
temporary access key. owl_s3.py, next to this script, reads and writes its
files through the access (ls, get, put, rm, head, buckets).

A Redis service opens the same way: the local port leads to Redis, and a level
gives a temporary Redis user. owl_redis.py, next to this script, sends it
commands through the access (one command per call, or scan).

A RabbitMQ service opens the same way, to its AMQP port or, with
"endpoint":"MANAGEMENT" in the request, to its web management and HTTP API;
a level gives a temporary RabbitMQ user. owl_rabbitmq.py, next to this
script, lists queues, peeks, publishes and purges through the management
endpoint; on the AMQP port the user's own client connects with the URL in the
access's amqp-url file.

An Elasticsearch service opens the same way: the local port leads to its
HTTPS API, and a level gives a temporary API key. owl's answer names the
cluster certificate's authority and name; open writes the authority to the
access's ca.pem, and owl_es.py, next to this script, searches, reads and loads
documents through the access, checking the certificate against both.

A Mailpit service (owl 1.0.85 or later) opens without a level: the local port
(18025 upwards) leads to its web UI and HTTP API, which have no account. The
answer gives the browser address (web) and a curl of the latest messages.

A token limited to selected applications cannot call these paths: owl's
address does not name the application.
"""

import base64
import hashlib
import json
import os
import select
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

# python3 -I does not put the script's directory on sys.path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import owl_mcp  # noqa: E402
import owl_seal  # noqa: E402

MIN_PYTHON = (3, 8)
WINDOWS = sys.platform.startswith("win")
DEFAULT_PORTS = {"POSTGRES": 15432, "MYSQL": 13306, "MSSQL": 11433, "GARAGE": 13900, "REDIS": 16379,
                 # AMQP: its own 5672 and the management's 15672 may both be held by a local RabbitMQ
                 "RABBITMQ": 15673,
                 # HTTPS; never 9200, which a local Elasticsearch may hold
                 "ELASTICSEARCH": 19200,
                 # Mailpit's web UI and HTTP API; never 8025, which a local Mailpit may hold (owl's panel: 18025)
                 "MAILPIT": 18025}
# RabbitMQ's web management and HTTP API, the access's other endpoint (never its own 15672).
MANAGEMENT_PORT = 16672
# GARAGE: the AWS CLI is optional — owl_s3.py, next to this script, needs nothing but Python.
# REDIS: redis-cli is optional too — owl_redis.py needs nothing but Python.
CLIENTS = {"POSTGRES": "psql", "MYSQL": "mysql", "MSSQL": "sqlcmd", "GARAGE": "aws", "REDIS": "redis-cli"}
S3_SCRIPT = Path(__file__).resolve().parent / "owl_s3.py"
REDIS_SCRIPT = Path(__file__).resolve().parent / "owl_redis.py"
RABBITMQ_SCRIPT = Path(__file__).resolve().parent / "owl_rabbitmq.py"
ES_SCRIPT = Path(__file__).resolve().parent / "owl_es.py"
# The S3 region of owl's Garage chart (garage.toml s3_region); SigV4 signs with it.
GARAGE_REGION = "garage"
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
# owl's container buffers 64 KiB of a binary frame; a smaller frame stays whole.
FRAME_BYTES = 32 * 1024
MAX_FRAME_BYTES = 16 * 1024 * 1024
HEARTBEAT_SECONDS = 2
IDLE_PING_SECONDS = 25
READY_WAIT_SECONDS = 20
CLOSE_WAIT_SECONDS = 5.0


def fail(message, code=1):
    sys.stderr.write("owl: %s\n" % message)
    raise SystemExit(code)


def emit(payload):
    sys.stdout.write(json.dumps(payload, separators=(",", ":")) + "\n")
    sys.stdout.flush()


# --- where things live -------------------------------------------------------


def config_file():
    override = os.environ.get("OWL_CONFIG_FILE")
    if override:
        return Path(override).expanduser()
    if WINDOWS:
        base = os.environ.get("APPDATA")
        root = Path(base) if base else Path.home() / "AppData" / "Roaming"
        return root / "owl" / "env"
    base = os.environ.get("XDG_CONFIG_HOME")
    return (Path(base) if base else Path.home() / ".config") / "owl" / "env"


def _usable_dir(path):
    try:
        return path.is_dir() and os.access(str(path), os.W_OK | os.X_OK)
    except OSError:
        return False


def state_root():
    override = os.environ.get("OWL_TUNNEL_STATE_DIR")
    if override:
        return Path(override).expanduser()
    if WINDOWS:
        base = os.environ.get("LOCALAPPDATA")
        root = Path(base) if base else Path.home() / "AppData" / "Local"
        return root / "owl" / "db-tunnels"
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    # WSL and some containers name a runtime directory that does not exist.
    if runtime and _usable_dir(Path(runtime)):
        return Path(runtime) / "owl-db-tunnels"
    base = os.environ.get("XDG_STATE_HOME")
    return (Path(base) if base else Path.home() / ".local" / "state") / "owl" / "db-tunnels"


def state_dir():
    path = state_root()
    try:
        path.mkdir(parents=True, mode=0o700, exist_ok=True)
        if not WINDOWS:
            os.chmod(str(path), 0o700)
    except OSError as error:
        fail(
            "%s cannot hold the tunnel's state (%s). Set OWL_TUNNEL_STATE_DIR to a "
            "directory of yours." % (path, error.strerror or error.__class__.__name__)
        )
    return path


def platform_name():
    if WINDOWS:
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    try:
        with open("/proc/version", encoding="utf-8", errors="replace") as handle:
            if "microsoft" in handle.read().lower():
                return "wsl"
    except OSError:
        pass
    return "linux"


# --- the address and the token -----------------------------------------------


def read_config_file(path):
    """(url, token, problem). Values are never returned in a message."""
    try:
        if not path.is_file():
            return "", "", None
        info = path.stat()
    except OSError:
        return "", "", None
    if not WINDOWS:
        if info.st_mode & 0o077:
            return "", "", "%s can be read by other users. Run: chmod 600 %s" % (path, path)
        if hasattr(os, "getuid") and info.st_uid != os.getuid():
            return "", "", "%s belongs to another user" % path
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError):
        return "", "", "%s cannot be read as UTF-8 text" % path
    values = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key.strip()] = value
    url = owl_mcp._real(values.get("OWL_URL"))
    token = owl_mcp._real(values.get("OWL_TOKEN"))
    if (url or token) and not (url and token):
        return "", "", "%s needs both OWL_URL=... and OWL_TOKEN=..." % path
    return url, token, None


# --plugin-data: Claude Code's data folder of this plugin, or None
PLUGIN_DATA = None
# where the address and the token came from, for hints in error messages
CREDENTIAL_SOURCE = None

CONFIGURE = "/plugin, then owl, then Configure options"


def plugin_file():
    if not PLUGIN_DATA:
        return None
    return Path(PLUGIN_DATA) / "credentials.env"


def plugin_state():
    """'set', 'unset' (the hook ran, the plugin has no settings), 'no-hook' or None."""
    path = plugin_file()
    if path is None:
        return None
    try:
        if not path.is_file():
            return "no-hook"
    except OSError:
        return "no-hook"
    url, token, problem = read_config_file(path)
    return "set" if url and token and not problem else "unset"


def find_credentials():
    """(url, token, source, problem); source is 'plugin', 'environment', 'file' or None."""
    path = plugin_file()
    problem = None
    if path is not None:
        url, token, problem = read_config_file(path)
        if url and token:
            return url, token, "plugin", None
    url, token = owl_mcp.credentials()
    if url and token:
        return url, token, "environment", None
    url, token, file_problem = read_config_file(config_file())
    if url and token:
        return url, token, "file", None
    return "", "", None, problem or file_problem


def missing_message():
    own = ("write OWL_URL=https://... and OWL_TOKEN=owl_pat_... on two lines into %s "
           "(only you may read it: chmod 600 on Linux and macOS)" % config_file())
    state = plugin_state()
    if state == "unset":
        return ("the owl plugin has no address and token in Claude Code. Set them with %s "
                "(the same settings the owl MCP server uses), then run this again." % CONFIGURE)
    if state == "no-hook":
        return ("Claude Code did not hand the plugin's settings to the tunnel: its hook did "
                "not run (hooks switched off, or Claude Code older than the plugin). "
                "Check the settings with %s, or %s." % (CONFIGURE, own))
    return "no address and token for the tunnel: %s, or export OWL_URL and OWL_TOKEN." % own


def session():
    global CREDENTIAL_SOURCE
    url, token, source, problem = find_credentials()
    if problem:
        fail(problem + ". Nothing was sent.")
    if not url or not token:
        fail(missing_message())
    CREDENTIAL_SOURCE = source
    if not owl_mcp._token_ok(token):
        fail("the token cannot be sent as an HTTP header.")
    try:
        url, loopback = owl_mcp.endpoint(url)
    except ValueError as error:
        fail("%s. Nothing was sent." % error)
    handlers = [owl_mcp._NoRedirect]
    if loopback:
        handlers.append(urllib.request.ProxyHandler({}))
    return url, token, urllib.request.build_opener(*handlers)


def tls_hint(error):
    text = str(error)
    if "CERTIFICATE_VERIFY_FAILED" in text and sys.platform == "darwin":
        return (" Python from python.org on macOS needs its certificates installed once: "
                "open /Applications/Python 3.x and run 'Install Certificates.command'.")
    if "CERTIFICATE_VERIFY_FAILED" in text:
        return " This Python does not trust owl's certificate (a proxy that inspects TLS?)."
    return ""


def request_owl(opener, method, url, token, body):
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = urllib.request.Request(url, data=data, method=method)
    request.add_header("Authorization", "Bearer " + token)
    request.add_header("Accept", "application/json")
    if data is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with opener.open(request, timeout=120) as response:
            raw = response.read()
            status = response.status
    except urllib.error.HTTPError as error:
        raw = error.read()
        status = error.code
    except (urllib.error.URLError, OSError) as error:
        reason = getattr(error, "reason", error)
        fail("owl could not be reached (%s).%s" % (reason.__class__.__name__, tls_hint(reason)))
    text = raw.decode("utf-8", "replace")
    try:
        parsed = json.loads(text) if text else None
    except json.JSONDecodeError:
        parsed = None
    return status, parsed


def owl_message(status, parsed):
    if isinstance(parsed, dict):
        for key in ("message", "detail", "error"):
            value = parsed.get(key)
            if isinstance(value, str) and value and "owl_pat_" not in value:
                return value
    if status in (401, 403):
        message = ("owl refused the call (%d): the token is wrong, expired or revoked, lacks "
                   "the scope, or the account may not open this database" % status)
        if status == 401 and CREDENTIAL_SOURCE == "plugin":
            message += ". A new token goes in with %s" % CONFIGURE
        return message
    return "owl answered HTTP %d" % status


# --- check -------------------------------------------------------------------


def check_tls(url):
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https":
        return "skipped (loopback)"
    proxy = proxy_for(parts.hostname)
    if proxy:
        return "skipped (proxy %s:%d)" % (proxy[0], proxy[1])
    try:
        raw = socket.create_connection((parts.hostname, parts.port or 443), timeout=10)
    except OSError as error:
        return "cannot reach %s (%s)" % (parts.hostname, error.__class__.__name__)
    try:
        with ssl.create_default_context().wrap_socket(raw, server_hostname=parts.hostname):
            return "ok"
    except (ssl.SSLError, OSError) as error:
        return "TLS failed (%s).%s" % (error.__class__.__name__, tls_hint(error))
    finally:
        raw.close()


def run_check():
    url, token, source, problem = find_credentials()
    clients = {name: bool(shutil.which(name)) for name in sorted(set(CLIENTS.values()))}
    try:
        state = str(state_dir())
        state_ok = True
    except SystemExit:
        state = str(state_root())
        state_ok = False
    report = {
        "python": "%d.%d.%d" % sys.version_info[:3],
        "pythonOk": sys.version_info[:2] >= MIN_PYTHON,
        "platform": platform_name(),
        "credentials": source or "missing",
        "pluginSettings": plugin_state(),
        "configFile": str(config_file()),
        "configProblem": problem,
        "stateDir": state,
        "stateDirOk": state_ok,
        "clients": clients,
    }
    if not source and not problem:
        report["fix"] = missing_message()
    if url and token:
        try:
            checked, _ = owl_mcp.endpoint(url)
            report["owl"] = urllib.parse.urlsplit(checked).netloc
            report["tls"] = check_tls(checked)
        except ValueError as error:
            report["owl"] = None
            report["tls"] = str(error)
    tls = str(report.get("tls", ""))
    report["ready"] = bool(report["pythonOk"] and source and state_ok
                           and (tls == "ok" or tls.startswith("skipped")))
    emit(report)


# --- targets -----------------------------------------------------------------


def targets(args):
    application = None
    service = None
    index = 0
    while index < len(args):
        flag, index = args[index], index + 1
        if index >= len(args) or flag not in ("--application-id", "--service-id"):
            fail("targets needs --application-id <uuid> or --service-id <uuid>")
        if flag == "--application-id":
            application = args[index]
        else:
            service = args[index]
        index += 1
    if (application is None) == (service is None):
        fail("targets needs exactly one of --application-id and --service-id")
    url, token, opener = session()
    query = urllib.parse.urlencode(
        {"applicationId": application} if application else {"infraServiceId": service})
    status, parsed = request_owl(opener, "GET", url + "/api/database-access/targets?" + query, token, None)
    if status != 200 or not isinstance(parsed, list):
        fail(owl_message(status, parsed))
    emit(parsed)


# --- the WebSocket bridge ----------------------------------------------------


class TunnelRefused(Exception):
    def __init__(self, status):
        super().__init__("owl answered HTTP %s to the tunnel" % status)
        self.status = status


def proxy_for(host):
    """(host, port, authorization or None) of an http proxy for wss, or None."""
    if not host or host in ("127.0.0.1", "localhost", "::1"):
        return None
    proxy = urllib.request.getproxies().get("https")
    if not proxy:
        return None
    try:
        if urllib.request.proxy_bypass(host):
            return None
    except OSError:
        pass
    parts = urllib.parse.urlsplit(proxy if "://" in proxy else "http://" + proxy)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    authorization = None
    if parts.username:
        pair = "%s:%s" % (urllib.parse.unquote(parts.username), urllib.parse.unquote(parts.password or ""))
        authorization = "Basic " + base64.b64encode(pair.encode("utf-8")).decode("ascii")
    return parts.hostname, parts.port or (443 if parts.scheme == "https" else 8080), authorization


def _read_head(sock, limit=16384):
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = sock.recv(4096)
        if not chunk:
            raise ConnectionError("the connection closed during the handshake")
        data += chunk
        if len(data) > limit:
            raise ConnectionError("the handshake answer is too long")
    head, rest = data.split(b"\r\n\r\n", 1)
    lines = head.decode("iso-8859-1").split("\r\n")
    parts = lines[0].split(" ", 2)
    status = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
    headers = {}
    for line in lines[1:]:
        if ":" in line:
            name, value = line.split(":", 1)
            headers[name.strip().lower()] = value.strip()
    return status, headers, rest


def ws_connect(endpoint, bearer, timeout=20):
    """Open the WebSocket and return (socket, bytes already read past the handshake)."""
    parts = urllib.parse.urlsplit(endpoint)
    secure = parts.scheme == "wss"
    host = parts.hostname
    port = parts.port or (443 if secure else 80)
    proxy = proxy_for(host) if secure else None
    if proxy:
        raw = socket.create_connection((proxy[0], proxy[1]), timeout=timeout)
        target = "[%s]:%d" % (host, port) if ":" in host else "%s:%d" % (host, port)
        lines = ["CONNECT %s HTTP/1.1" % target, "Host: %s" % target]
        if proxy[2]:
            lines.append("Proxy-Authorization: " + proxy[2])
        raw.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("ascii"))
        status, _, _ = _read_head(raw)
        if status != 200:
            raw.close()
            raise ConnectionError("the proxy refused CONNECT (HTTP %d)" % status)
    else:
        raw = socket.create_connection((host, port), timeout=timeout)
    sock = ssl.create_default_context().wrap_socket(raw, server_hostname=host) if secure else raw
    key = base64.b64encode(os.urandom(16)).decode("ascii")
    path = (parts.path or "/") + ("?" + parts.query if parts.query else "")
    netloc = parts.netloc.rsplit("@", 1)[-1]
    request = (
        "GET %s HTTP/1.1\r\n"
        "Host: %s\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        "Sec-WebSocket-Key: %s\r\n"
        "Sec-WebSocket-Version: 13\r\n"
        "Authorization: Bearer %s\r\n"
        "User-Agent: owl-db-tunnel\r\n"
        "\r\n" % (path, netloc, key, bearer)
    )
    try:
        sock.sendall(request.encode("utf-8"))
        status, headers, rest = _read_head(sock)
    except BaseException:
        sock.close()
        raise
    # RFC 6455 fixes SHA-1 for Sec-WebSocket-Accept; it proves an upgrade, not a secret.
    digest = hashlib.sha1((key + WS_GUID).encode("ascii")).digest()  # nosemgrep: RFC 6455 handshake, not a secret
    expected = base64.b64encode(digest).decode("ascii")
    if status != 101 or headers.get("sec-websocket-accept") != expected:
        sock.close()
        raise TunnelRefused(status)
    sock.settimeout(None)
    return sock, rest


def _mask(payload, key):
    if not payload:
        return b""
    length = len(payload)
    stream = (key * (length // 4 + 1))[:length]
    return (int.from_bytes(payload, "big") ^ int.from_bytes(stream, "big")).to_bytes(length, "big")


def ws_frame(opcode, payload):
    """One final client frame; a client masks every frame (RFC 6455, 5.3)."""
    length = len(payload)
    head = bytearray([0x80 | opcode])
    if length < 126:
        head.append(0x80 | length)
    elif length < 65536:
        head.append(0x80 | 126)
        head += length.to_bytes(2, "big")
    else:
        head.append(0x80 | 127)
        head += length.to_bytes(8, "big")
    key = os.urandom(4)
    return bytes(head) + key + _mask(payload, key)


class FrameReader:
    """Splits the bytes owl sends into (opcode, payload) frames."""

    def __init__(self, data=b""):
        self.buffer = bytearray(data)

    def feed(self, data):
        self.buffer += data
        frames = []
        while True:
            if len(self.buffer) < 2:
                return frames
            opcode = self.buffer[0] & 0x0F
            masked = self.buffer[1] & 0x80
            length = self.buffer[1] & 0x7F
            offset = 2
            if length == 126:
                if len(self.buffer) < 4:
                    return frames
                length = int.from_bytes(self.buffer[2:4], "big")
                offset = 4
            elif length == 127:
                if len(self.buffer) < 10:
                    return frames
                length = int.from_bytes(self.buffer[2:10], "big")
                offset = 10
            if length > MAX_FRAME_BYTES:
                raise ConnectionError("owl sent a frame larger than %d bytes" % MAX_FRAME_BYTES)
            key = b""
            if masked:
                if len(self.buffer) < offset + 4:
                    return frames
                key = bytes(self.buffer[offset:offset + 4])
                offset += 4
            if len(self.buffer) < offset + length:
                return frames
            payload = bytes(self.buffer[offset:offset + length])
            del self.buffer[:offset + length]
            frames.append((opcode, _mask(payload, key) if masked else payload))


def pump(local, remote, pending, log):
    """Copy bytes both ways until either side ends. One thread per connection."""
    reader = FrameReader()
    queued = reader.feed(pending) if pending else []
    last = time.monotonic()
    try:
        while True:
            for opcode, payload in queued:
                if opcode in (0x0, 0x2):
                    local.sendall(payload)
                elif opcode == 0x9:
                    remote.sendall(ws_frame(0xA, payload))
                elif opcode == 0x8:
                    code = int.from_bytes(payload[:2], "big") if len(payload) >= 2 else 1005
                    if code != 1000:
                        # 1013: owl's limit of connections per access (8 by default) is reached.
                        log("owl closed a connection (%d %s)" % (code, payload[2:].decode("utf-8", "replace")[:120]))
                    try:
                        remote.sendall(ws_frame(0x8, payload[:2]))
                    except OSError:
                        pass
                    return
                elif opcode == 0x1:
                    log("owl sent a text frame; the tunnel carries binary frames only")
                    return
            queued = []
            if isinstance(remote, ssl.SSLSocket) and remote.pending():
                ready = [remote]
            else:
                ready, _, _ = select.select([local, remote], [], [], IDLE_PING_SECONDS)
            if not ready:
                if time.monotonic() - last >= IDLE_PING_SECONDS:
                    remote.sendall(ws_frame(0x9, b"owl"))
                    last = time.monotonic()
                continue
            last = time.monotonic()
            if local in ready:
                data = local.recv(FRAME_BYTES)
                if not data:
                    try:
                        remote.sendall(ws_frame(0x8, (1000).to_bytes(2, "big")))
                    except OSError:
                        pass
                    return
                remote.sendall(ws_frame(0x2, data))
            if remote in ready:
                data = remote.recv(65536)
                if not data:
                    return
                queued = reader.feed(data)
    except (OSError, ConnectionError, ssl.SSLError) as error:
        log("a connection ended: %s" % error.__class__.__name__)
    finally:
        for sock in (local, remote):
            try:
                sock.close()
            except OSError:
                pass


def _parse_time(value):
    if not isinstance(value, str) or not value:
        return None
    text = value.strip().replace("Z", "+00:00")
    if "." in text:
        head, tail = text.split(".", 1)
        digits = ""
        while tail and tail[0].isdigit():
            digits, tail = digits + tail[0], tail[1:]
        # Python before 3.11 reads exactly 3 or 6 digits of a fraction.
        text = head + "." + (digits[:6] or "0").ljust(6, "0") + tail
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.timestamp()


def _write_atomic(path, text):
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(text)
    os.replace(str(temporary), str(path))


def serve(args):
    """The bridge itself, started detached by `open`. The secret arrives on stdin."""
    if len(args) != 1:
        fail("serve needs the access's state directory")
    directory = Path(args[0])
    try:
        order = json.loads(sys.stdin.readline())
    except (json.JSONDecodeError, ValueError):
        fail("serve needs its order on stdin")
    sys.stdin.close()
    endpoint, bearer = order["endpoint"], order["tunnelToken"]
    deadline = _parse_time(order.get("expiresAt"))
    stop_file = directory / "stop"
    alive_file = directory / "alive"
    stopping = threading.Event()

    def log(message):
        sys.stdout.write("%s %s\n" % (time.strftime("%Y-%m-%dT%H:%M:%S"), message))
        sys.stdout.flush()

    def finish(*_):
        stopping.set()

    for name in ("SIGTERM", "SIGINT", "SIGBREAK", "SIGHUP"):
        if hasattr(signal, name):
            try:
                signal.signal(getattr(signal, name), finish)
            except (OSError, ValueError):
                pass

    listener = None
    start = int(order.get("port") or 15432)
    for port in range(start, start + 50):
        candidate = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if WINDOWS and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            candidate.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            candidate.bind(("127.0.0.1", port))
            candidate.listen(16)
            listener = candidate
            break
        except OSError:
            candidate.close()
    if listener is None:
        _write_atomic(directory / "ready.json", json.dumps({"error": "no free local port from %d" % start}))
        return 1

    # One handshake before reporting ready: a refused token, TLS or a proxy
    # shows here, at open, rather than at the first connect.
    try:
        probe, _ = ws_connect(endpoint, bearer)
        try:
            probe.sendall(ws_frame(0x8, (1000).to_bytes(2, "big")))
        finally:
            probe.close()
    except TunnelRefused as error:
        _write_atomic(directory / "ready.json", json.dumps({"error": "owl refused the tunnel (HTTP %s)" % error.status}))
        return 1
    except (OSError, ConnectionError, ssl.SSLError) as error:
        _write_atomic(directory / "ready.json", json.dumps(
            {"error": "the tunnel could not reach owl (%s).%s" % (error.__class__.__name__, tls_hint(error))}))
        return 1

    alive_file.touch()
    _write_atomic(directory / "ready.json", json.dumps({"pid": os.getpid(), "localPort": listener.getsockname()[1]}))
    log("listening on 127.0.0.1:%d" % listener.getsockname()[1])
    listener.settimeout(1.0)
    beat = time.monotonic()

    def connection(local):
        try:
            remote, pending = ws_connect(endpoint, bearer)
        except TunnelRefused as error:
            log("owl refused the tunnel (HTTP %s); the access has ended or was revoked" % error.status)
            local.close()
            if error.status == 401:
                stopping.set()
            return
        except (OSError, ConnectionError, ssl.SSLError) as error:
            log("the tunnel could not reach owl (%s)" % error.__class__.__name__)
            local.close()
            return
        log("a connection opened")
        pump(local, remote, pending, log)
        log("a connection closed")

    try:
        while not stopping.is_set():
            if stop_file.exists():
                log("closed on request")
                break
            if deadline is not None and time.time() > deadline + 5:
                log("the access has expired")
                break
            if time.monotonic() - beat >= HEARTBEAT_SECONDS:
                try:
                    os.utime(str(alive_file), None)
                except OSError:
                    break
                beat = time.monotonic()
            try:
                local, _ = listener.accept()
            except socket.timeout:
                continue
            except OSError:
                if stopping.is_set():
                    break
                continue
            local.settimeout(None)
            threading.Thread(target=connection, args=(local,), daemon=True).start()
    finally:
        listener.close()
        try:
            (directory / "exited").touch()
        except OSError:
            pass
    return 0


def spawn_bridge(directory):
    command = [sys.executable, "-I", str(Path(__file__).resolve()), "serve", str(directory)]
    log_file = open(str(directory / "bridge.log"), "ab")
    options = {"stdin": subprocess.PIPE, "stdout": log_file, "stderr": subprocess.STDOUT, "close_fds": True}
    try:
        if WINDOWS:
            detached = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
            try:
                # Out of the harness's job object, so the bridge outlives the command.
                return subprocess.Popen(command, creationflags=detached | 0x01000000, **options)
            except OSError:
                return subprocess.Popen(command, creationflags=detached, **options)
        return subprocess.Popen(command, start_new_session=True, **options)
    finally:
        log_file.close()


def bridge_alive(directory):
    alive = directory / "alive"
    if (directory / "exited").exists() or not alive.exists():
        return False
    try:
        return time.time() - alive.stat().st_mtime < HEARTBEAT_SECONDS * 4
    except OSError:
        return False


# --- connect commands ----------------------------------------------------------


def write_private(path, text, mode):
    # Bytes, so Windows does not turn the .cmd file's \r\n into \r\r\n.
    path.write_bytes(text.encode("utf-8"))
    if not WINDOWS:
        os.chmod(str(path), mode)


def pgpass_field(value):
    return value.replace("\\", "\\\\").replace(":", "\\:")


def shell_quote(value):
    return "'" + value.replace("'", "'\\''") + "'"


def ps_quote(value):
    return "'" + value.replace("'", "''") + "'"


def python_command():
    """This Python, quoted for a shell and for PowerShell."""
    return shell_quote(sys.executable), "& " + ps_quote(sys.executable)


def storage_commands(directory, port, bucket, key_id, secret_key):
    """Garage (S3): the built-in client owl_s3.py, and the AWS CLI with files of this access only."""
    endpoint = "http://127.0.0.1:%d" % port
    if not secret_key:
        line = "aws --endpoint-url %s s3 ls" % endpoint
        return {"connect": line, "awsCli": line}, None
    access = {"host": "127.0.0.1", "port": port, "region": GARAGE_REGION, "bucket": bucket or "",
              "accessKeyId": key_id, "secretAccessKey": secret_key}
    secret = directory / "s3.json"
    write_private(secret, json.dumps(access) + "\n", 0o600)
    credentials = directory / "aws-credentials"
    write_private(credentials, "[default]\naws_access_key_id = %s\naws_secret_access_key = %s\n"
                  % (key_id, secret_key), 0o600)
    config = directory / "aws-config"
    write_private(config, "[default]\nregion = %s\ns3 =\n    addressing_style = path\n" % GARAGE_REGION, 0o600)
    grant_id = directory.name
    sh_python, ps_python = python_command()
    listing = (" s3://%s" % bucket) if bucket else ""
    commands = {
        "connect": "%s -I %s %s ls" % (sh_python, shell_quote(str(S3_SCRIPT)), grant_id),
        "awsCli": "AWS_SHARED_CREDENTIALS_FILE=%s AWS_CONFIG_FILE=%s aws --endpoint-url %s s3 ls%s" % (
            shell_quote(str(credentials)), shell_quote(str(config)), endpoint, listing),
    }
    if WINDOWS:
        commands["connectPowerShell"] = "%s -I %s %s ls" % (ps_python, ps_quote(str(S3_SCRIPT)), grant_id)
        commands["awsCliPowerShell"] = (
            "$env:AWS_SHARED_CREDENTIALS_FILE=%s; $env:AWS_CONFIG_FILE=%s; aws --endpoint-url %s s3 ls%s" % (
                ps_quote(str(credentials)), ps_quote(str(config)), endpoint, listing))
    return commands, secret


def redis_commands(directory, port, user, password):
    """Redis: the built-in client owl_redis.py, and redis-cli through a wrapper holding this access's password."""
    if not password:
        line = "redis-cli -h 127.0.0.1 -p %d --askpass" % port
        return {"connect": line, "redisCli": line}, None
    secret = directory / "redis.json"
    write_private(secret, json.dumps({"host": "127.0.0.1", "port": port, "user": user,
                                      "password": password}) + "\n", 0o600)
    grant_id = directory.name
    sh_python, ps_python = python_command()
    commands = {"connect": "%s -I %s %s PING" % (sh_python, shell_quote(str(REDIS_SCRIPT)), grant_id)}
    if WINDOWS:
        wrapper = directory / "redis-cli.cmd"
        script = '@echo off\r\nset "REDISCLI_AUTH=%s"\r\nredis-cli -h 127.0.0.1 -p %d --user "%s" --no-auth-warning %%*\r\n' % (
            password.replace("%", "%%"), port, user)
        write_private(wrapper, script, 0o700)
        commands["redisCli"] = shell_quote(str(wrapper))
        commands["connectPowerShell"] = "%s -I %s %s PING" % (ps_python, ps_quote(str(REDIS_SCRIPT)), grant_id)
        commands["redisCliPowerShell"] = "& " + ps_quote(str(wrapper))
    else:
        wrapper = directory / "redis-cli.sh"
        script = ("#!/bin/sh\nexport REDISCLI_AUTH=%s\nexec redis-cli -h 127.0.0.1 -p %d --user %s "
                  "--no-auth-warning \"$@\"\n" % (shell_quote(password), port, shell_quote(user)))
        write_private(wrapper, script, 0o700)
        commands["redisCli"] = shell_quote(str(wrapper))
    return commands, secret


def rabbitmq_commands(directory, port, user, password, endpoint):
    """RabbitMQ: owl_rabbitmq.py on either endpoint; the browser address, or an AMQP URL file for the user's client."""
    management = endpoint == "MANAGEMENT"
    commands = {}
    if management:
        commands["web"] = "http://127.0.0.1:%d/" % port
    else:
        commands["amqpUrl"] = "amqp://%s@127.0.0.1:%d/%%2F" % (user or "<user>", port)
    if not password:
        commands["connect"] = commands.get("web") or commands["amqpUrl"]
        return commands, None
    secret = directory / "rabbitmq.json"
    write_private(secret, json.dumps({"host": "127.0.0.1", "port": port, "user": user, "password": password,
                                      "endpoint": "MANAGEMENT" if management else "SERVICE"}) + "\n", 0o600)
    grant_id = directory.name
    sh_python, ps_python = python_command()
    commands["connect"] = "%s -I %s %s ping" % (sh_python, shell_quote(str(RABBITMQ_SCRIPT)), grant_id)
    if WINDOWS:
        commands["connectPowerShell"] = "%s -I %s %s ping" % (ps_python, ps_quote(str(RABBITMQ_SCRIPT)), grant_id)
    if not management:
        # the full URL, password included, for the user's own AMQP client — in a file, never printed
        url_file = directory / "amqp-url"
        write_private(url_file, "amqp://%s:%s@127.0.0.1:%d/%%2F\n" % (
            urllib.parse.quote(user, safe=""), urllib.parse.quote(password, safe=""), port), 0o600)
        commands["amqpUrlFile"] = str(url_file)
    return commands, secret


def server_name_of(tls):
    """The certificate's name from owl's tls answer, when it is a plain DNS name; else None."""
    name = tls.get("serverName") if isinstance(tls, dict) else None
    if not isinstance(name, str) or not 0 < len(name) <= 253:
        return None
    labels = name.split(".")
    for label in labels:
        if not 0 < len(label) <= 63 or label[0] == "-" or label[-1] == "-" \
                or not all(ch.isascii() and (ch.isalnum() or ch == "-") for ch in label):
            return None
    return name.lower()


def ca_of(tls):
    """The authority's PEM from owl's tls answer, when it is one; else None."""
    pem = tls.get("caCertificate") if isinstance(tls, dict) else None
    if not isinstance(pem, str) or "-----BEGIN CERTIFICATE-----" not in pem or len(pem) > 256 * 1024:
        return None
    return pem if pem.endswith("\n") else pem + "\n"


def elasticsearch_commands(directory, port, user, password, tls):
    """Elasticsearch: owl_es.py, and curl with a config file of this access (the key, the authority, the name)."""
    server_name = server_name_of(tls)
    ca = ca_of(tls)
    ca_file = None
    if ca:
        ca_file = directory / "ca.pem"
        write_private(ca_file, ca, 0o600)
    checked = bool(server_name and ca_file)
    base = "https://%s:%d/" % (server_name, port) if checked else "https://127.0.0.1:%d/" % port
    commands = {"url": base}
    if checked:
        commands["serverName"] = server_name
        commands["caFile"] = str(ca_file)
    if not password:
        check = ("--cacert %s --resolve %s:%d:127.0.0.1 " % (shell_quote(str(ca_file)), server_name, port)
                 if checked else "")
        commands["connect"] = "curl %s-u <your-user> %s" % (check, base)
        return commands, None
    if not checked:
        # no authority or no name from owl: nothing here could check the cluster, so no key is written
        commands["connect"] = "curl -u <your-user> %s" % base
        commands["unchecked"] = True
        return commands, None
    secret = directory / "es.json"
    write_private(secret, json.dumps({"host": "127.0.0.1", "port": port, "serverName": server_name,
                                      "caFile": str(ca_file), "keyName": user, "apiKey": password}) + "\n", 0o600)
    # curl reads the key from this file (-K), never from its command line
    curl_config = directory / "curl.cfg"
    write_private(curl_config, 'header = "Authorization: ApiKey %s"\ncacert = "%s"\nresolve = "%s:%d:127.0.0.1"\n' % (
        password, str(ca_file).replace("\\", "\\\\"), server_name, port), 0o600)
    grant_id = directory.name
    sh_python, ps_python = python_command()
    commands["connect"] = "%s -I %s %s ping" % (sh_python, shell_quote(str(ES_SCRIPT)), grant_id)
    commands["curl"] = "curl -K %s %s" % (shell_quote(str(curl_config)), base)
    if WINDOWS:
        commands["connectPowerShell"] = "%s -I %s %s ping" % (ps_python, ps_quote(str(ES_SCRIPT)), grant_id)
        commands["curlPowerShell"] = "curl.exe -K %s %s" % (ps_quote(str(curl_config)), base)
    return commands, secret


def mailpit_commands(port):
    """Mailpit: its web UI in a browser and a curl of its HTTP API. No account, so nothing secret to keep."""
    base = "http://127.0.0.1:%d/" % port
    commands = {"web": base, "connect": 'curl -s "%sapi/v1/messages?limit=20"' % base}
    if WINDOWS:
        commands["connectPowerShell"] = 'curl.exe -s "%sapi/v1/messages?limit=20"' % base
    return commands, None


def connect_commands(directory, engine, port, database, user, password, endpoint="SERVICE", tls=None):
    """({"connect": sh, "connectPowerShell": ps or absent}, secret file or None)."""
    if engine == "MAILPIT":
        return mailpit_commands(port)
    if password and (not user or "\n" in password or "\r" in password):
        fail("owl's sealed password cannot be stored for the client")
    if engine == "ELASTICSEARCH":
        if password and any(ch in password for ch in '"\\'):
            fail("owl's API key cannot be stored for the client")
        return elasticsearch_commands(directory, port, user, password, tls)
    if engine == "GARAGE":
        return storage_commands(directory, port, database, user, password)
    if engine == "REDIS":
        return redis_commands(directory, port, user, password)
    if engine == "RABBITMQ":
        return rabbitmq_commands(directory, port, user, password, endpoint)
    if not password:
        account = user or "<your-database-user>"
        name = database or "<database>"
        if engine == "MYSQL":
            line = "mysql -h 127.0.0.1 -P %d -u %s -p %s" % (port, account, name)
        elif engine == "MSSQL":
            line = "sqlcmd -S tcp:127.0.0.1,%d -U %s -C -d %s" % (port, account, name)
        else:
            line = 'psql "host=127.0.0.1 port=%d dbname=%s user=%s sslmode=require"' % (port, name, account)
        return {"connect": line, "connectPowerShell": line} if WINDOWS else {"connect": line}, None
    if engine == "POSTGRES":
        secret = directory / "pgpass"
        entry = "%s:%d:%s:%s:%s\n" % (
            "127.0.0.1", port, pgpass_field(database or "*"), pgpass_field(user), pgpass_field(password))
        write_private(secret, entry, 0o600)
        target = '"host=127.0.0.1 port=%d dbname=%s user=%s sslmode=require"' % (port, database or "<database>", user)
        commands = {"connect": "PGPASSFILE=%s psql %s" % (shell_quote(str(secret)), target)}
        if WINDOWS:
            commands["connectPowerShell"] = "$env:PGPASSFILE=%s; psql %s" % (ps_quote(str(secret)), target)
        return commands, secret
    if engine == "MYSQL":
        secret = directory / "my.cnf"
        lines = ["[client]", "protocol=TCP", "host=127.0.0.1", "port=%d" % port, "user=%s" % user,
                 "password=%s" % password]
        if database:
            lines.append("database=%s" % database)
        write_private(secret, "\n".join(lines) + "\n", 0o600)
        commands = {"connect": "mysql --defaults-extra-file=%s" % shell_quote(str(secret))}
        if WINDOWS:
            commands["connectPowerShell"] = "mysql --defaults-extra-file=%s" % ps_quote(str(secret))
        return commands, secret
    if WINDOWS:
        secret = directory / "sqlcmd.cmd"
        database_arg = (' -d "%s"' % database) if database else ""
        script = '@echo off\r\nset "SQLCMDPASSWORD=%s"\r\nsqlcmd -S tcp:127.0.0.1,%d -U "%s" -C%s %%*\r\n' % (
            password.replace("%", "%%"), port, user, database_arg)
        write_private(secret, script, 0o700)
        return {"connect": shell_quote(str(secret)), "connectPowerShell": "& " + ps_quote(str(secret))}, secret
    secret = directory / "sqlcmd.sh"
    database_arg = (" -d " + shell_quote(database)) if database else ""
    script = "#!/bin/sh\nexport SQLCMDPASSWORD=%s\nexec sqlcmd -S tcp:127.0.0.1,%d -U %s -C%s \"$@\"\n" % (
        shell_quote(password), port, shell_quote(user), database_arg)
    write_private(secret, script, 0o700)
    return {"connect": shell_quote(str(secret))}, secret


# --- open, status, close -------------------------------------------------------


def revoke(opener, url, token, grant_id):
    return request_owl(opener, "POST", url + "/api/database-access/" + grant_id + "/revoke", token, {})


def tunnel_url(base, path):
    lower = base.lower()
    if lower.startswith("https://"):
        scheme = "wss://" + base[len("https://"):]
    else:
        # http is accepted only for this machine's loopback (owl_mcp.endpoint).
        # The tunnel then uses the matching non-TLS scheme, the same rule as owl's own UI.
        scheme = "ws://" + base[len("http://"):]  # nosemgrep: javascript.lang.security.detect-insecure-websocket.detect-insecure-websocket
    return scheme + (path if path.startswith("/") else "/" + path)


def remove_local(directory, wait=0.0):
    """Remove the access's folder. Windows keeps a file a process still holds (the bridge's log until
    the bridge has ended), so a caller that just stopped the bridge waits up to `wait` seconds."""
    deadline = time.monotonic() + wait
    while directory.is_dir():
        for child in directory.iterdir():
            try:
                child.unlink()
            except OSError:
                pass
        try:
            directory.rmdir()
        except OSError:
            pass
        if not directory.is_dir() or time.monotonic() >= deadline:
            return
        time.sleep(0.1)


def open_access():
    try:
        requested = json.load(sys.stdin)
    except json.JSONDecodeError:
        fail("the request on stdin is not JSON")
    if not isinstance(requested, dict):
        fail("the request on stdin must be an object")
    if sys.version_info[:2] < MIN_PYTHON:
        fail("the tunnel needs Python %d.%d or newer" % MIN_PYTHON)
    root = state_dir()
    url, token, opener = session()
    if requested.get("chartComponentId") and requested.get("appInstanceId"):
        path = "/api/database-access/chart-components"
        body = {
            "appInstanceId": requested["appInstanceId"],
            "chartComponentId": requested["chartComponentId"],
            "reason": requested.get("reason"),
        }
    else:
        path = "/api/database-access"
        body = {
            "targetType": requested.get("targetType"),
            "targetId": requested.get("targetId"),
            "reason": requested.get("reason"),
        }
        if requested.get("level"):
            body["level"] = requested["level"]
        if requested.get("endpoint"):
            body["endpoint"] = requested["endpoint"]
    if requested.get("ttlMinutes") is not None:
        body["ttlMinutes"] = requested["ttlMinutes"]
    status, parsed = request_owl(opener, "POST", url + path, token, body)
    if status not in (200, 201) or not isinstance(parsed, dict):
        fail(owl_message(status, parsed))
    grant = parsed.get("grant") if isinstance(parsed.get("grant"), dict) else {}
    grant_id = grant.get("id")
    if not isinstance(grant_id, str) or not grant_id.replace("-", "").isalnum():
        fail("owl's answer had no access id")

    def abort(message):
        revoke(opener, url, token, grant_id)
        fail(message + " The access was closed.")

    credentials = parsed.get("credentials")
    if not isinstance(credentials, dict):
        abort("this owl did not seal the credentials. Open the access in owl's web interface instead.")
    try:
        opened = owl_seal.open_credentials(token, grant_id, credentials)
    except ValueError as error:
        abort("%s." % error)
    engine = grant.get("engine") or "POSTGRES"
    # an owl that knows no endpoint sends none: its access is the service's own port
    endpoint_kind = "MANAGEMENT" if grant.get("endpoint") == "MANAGEMENT" else "SERVICE"
    if requested.get("endpoint") == "MANAGEMENT" and endpoint_kind != "MANAGEMENT":
        # an owl without the choice ignores the field and opens the service's own port
        abort("this owl opened the service's own port, not the web management (it is older, or the target "
              "has no web management). Open without \"endpoint\" for the service's port.")
    if engine == "ELASTICSEARCH" and opened["rolePassword"] and not (
            server_name_of(parsed.get("tls")) and ca_of(parsed.get("tls"))):
        # a key nothing here could use safely: without the authority and the name no client can check the cluster
        abort("owl gave no certificate authority or name for this Elasticsearch, so its certificate cannot be "
              "checked here and the API key is not kept (owl's Kubernetes integration may be off).")
    directory = root / grant_id
    try:
        directory.mkdir(mode=0o700)
    except OSError:
        abort("%s already exists or cannot be made." % directory)
    endpoint = tunnel_url(url, grant.get("tunnelPath") or ("/api/database-access/%s/tunnel" % grant_id))
    try:
        process = spawn_bridge(directory)
        process.stdin.write((json.dumps({
            "endpoint": endpoint,
            "tunnelToken": opened["tunnelToken"],
            "port": MANAGEMENT_PORT if endpoint_kind == "MANAGEMENT" else DEFAULT_PORTS.get(engine, 15432),
            "expiresAt": grant.get("expiresAt"),
        }) + "\n").encode("utf-8"))
        process.stdin.close()
    except OSError as error:
        remove_local(directory)
        abort("the bridge did not start (%s)." % error.__class__.__name__)
    ready = None
    waited = 0.0
    while waited < READY_WAIT_SECONDS:
        marker = directory / "ready.json"
        if marker.exists():
            try:
                ready = json.loads(marker.read_text())
                break
            except (OSError, json.JSONDecodeError):
                pass
        if process.poll() is not None:
            break
        time.sleep(0.1)
        waited += 0.1
    if not isinstance(ready, dict) or not ready.get("localPort"):
        reason = ready.get("error") if isinstance(ready, dict) else None
        # Wait for the bridge to end: Windows keeps an open log file from deletion.
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            stop_process(process.pid)
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        log_path = directory / "bridge.log"
        detail = reason or ("the bridge did not report ready; see %s" % log_path)
        if reason:
            remove_local(directory)
        abort("%s." % detail.rstrip("."))
    port = int(ready["localPort"])
    user = grant.get("roleName") if isinstance(grant.get("roleName"), str) else None
    database = grant.get("targetDatabase") if isinstance(grant.get("targetDatabase"), str) else None
    commands, secret = connect_commands(directory, engine, port, database, user, opened["rolePassword"],
                                        endpoint_kind, parsed.get("tls"))
    client = ({"RABBITMQ": "owl_rabbitmq.py", "ELASTICSEARCH": "owl_es.py", "MAILPIT": "curl"}.get(engine)
              or CLIENTS.get(engine, "psql"))
    record = {
        "grantId": grant_id,
        "pid": ready.get("pid"),
        "localPort": port,
        "engine": engine,
        "database": database,
        "user": user,
        "level": grant.get("level"),
        "expiresAt": grant.get("expiresAt"),
        "targetLabel": grant.get("targetLabel"),
        "client": client,
        "clientFound": bool(shutil.which(client)),
        "endpoint": endpoint_kind,
    }
    record.update(commands)
    if engine == "GARAGE":
        record["bucket"] = database
        record["endpoint"] = "http://127.0.0.1:%d" % port
        record["region"] = GARAGE_REGION
        record["clientFound"] = True
        record["awsFound"] = bool(shutil.which("aws"))
    if engine == "REDIS":
        record["redisCliFound"] = bool(shutil.which("redis-cli"))
        # with a user, connect is owl_redis.py (Python only); without one, it is redis-cli --askpass
        record["clientFound"] = True if opened["rolePassword"] else record["redisCliFound"]
    if engine == "RABBITMQ":
        # owl_rabbitmq.py needs only Python; without a user there is nothing of ours to run, and on the
        # AMQP port it would have nothing to speak to (it is a client of the web management)
        record["clientFound"] = bool(opened["rolePassword"])
        if not opened["rolePassword"] and endpoint_kind != "MANAGEMENT":
            record["client"] = None
    if engine == "ELASTICSEARCH":
        # owl_es.py needs only Python; it runs only with a key and an authority to check the cluster with
        record["clientFound"] = secret is not None
        record["curlFound"] = bool(shutil.which("curl"))
    write_private(directory / "state.json", json.dumps(record) + "\n", 0o600)
    public = dict(record)
    # no account from owl: whose credentials log in — a component of the project's own chart has the project's
    own = ("the project's own credentials (the user and password its chart gives the application)"
           if isinstance(grant.get("chartComponentId"), str) else "credentials you already have")
    if engine == "MAILPIT":
        public["note"] = (
            "Mailpit has no account: owl created none and nobody logs in. web is its web UI in a browser; open it "
            "as http://127.0.0.1:%d/ or http://localhost:%d/, because Mailpit answers only those names (another "
            "name gets 403). connect lists the latest messages through its HTTP API. Everyone who holds this "
            "tunnel can read and delete every caught message. When finished, close this access." % (port, port))
    elif engine == "GARAGE":
        public["note"] = (
            "The secret key is not in this output. connect lists the bucket with owl_s3.py (ls, get, put, rm, "
            "head, buckets — see its --help); awsCli uses the AWS CLI with this access's own files. Any S3 "
            "client works at %s with path-style addressing and region %s. When finished, close this access."
            % (public["endpoint"], GARAGE_REGION))
    elif engine == "ELASTICSEARCH" and secret is not None:
        public["note"] = (
            "The API key is not in this output. connect checks the key with owl_es.py, which also lists indices, "
            "searches, reads, counts and loads documents in bulk — see its --help; curl reads the key, the "
            "authority (caFile) and the address from this access's own config file. The cluster's certificate "
            "names %s, not 127.0.0.1: a client trusts caFile, connects to 127.0.0.1:%d and checks the "
            "certificate against that name. Never turn the check off. When finished, close this access."
            % (record.get("serverName"), port))
    elif engine == "ELASTICSEARCH":
        public["note"] = (
            "owl created no API key. Log in with %s%s. When finished, close this access."
            % (own, " — caFile is the cluster's authority, serverName the name its certificate carries"
               if record.get("caFile") else ""))
    elif engine == "RABBITMQ" and not opened["rolePassword"]:
        if endpoint_kind == "MANAGEMENT":
            how = "web is the management in a browser; log in with %s. " % own
        else:
            how = ("Log in with %s: put the user and the password into the URL (amqp://user:password@127.0.0.1:%d/%%2F) "
                   "where your AMQP client reads it, or give them separately. owl_rabbitmq.py speaks only the web "
                   "management, which this access does not lead to. " % (own, port))
        public["note"] = "owl created no user. " + how + "When finished, close this access."
    elif engine == "RABBITMQ" and endpoint_kind == "MANAGEMENT":
        public["note"] = (
            "The password is not in this output. web is the management in a browser (log in as user; the "
            "password is in this access's rabbitmq.json, which you do not print). connect checks the login with "
            "owl_rabbitmq.py, which also lists queues, exchanges and bindings, peeks (the messages are put back), "
            "publishes and purges — see its --help. When finished, close this access.")
    elif engine == "RABBITMQ":
        public["note"] = (
            "The password is not in this output. amqpUrl has none; the full URL for an AMQP client is in the "
            "file amqpUrlFile (readable only by you; give it to the client, do not print it). connect checks "
            "that the broker answers. Queues and messages need an access with \"endpoint\":\"MANAGEMENT\". "
            "When finished, close this access.")
    elif engine == "REDIS" and not opened["rolePassword"]:
        public["note"] = (
            "owl created no user. connect is redis-cli, which asks for the password: log in with %s (add "
            "--user <name> for a named user; leave --askpass out for a Redis without a password). Redis has "
            "numbered databases: SELECT <number> after login. When finished, close this access." % own)
    elif engine == "REDIS":
        public["note"] = (
            "The password is not in this output. connect sends PING with owl_redis.py, which sends any one "
            "Redis command (owl_redis.py <access-id> GET <key>) and walks the keys with scan; redisCli starts "
            "redis-cli as this access's user. Redis has numbered databases: --db N selects one. When finished, "
            "close this access.")
    elif not opened["rolePassword"]:
        public["note"] = (
            "owl created no account. Log in with %s. Run connect as printed%s, or point any client at "
            "127.0.0.1:%d. When finished, close this access."
            % (own, " (connectPowerShell in PowerShell)" if WINDOWS else "", port))
    else:
        public["note"] = (
            "The password is not in this output. Run connect as printed%s, or point any "
            "client at 127.0.0.1:%d. When finished, close this access."
            % (" (connectPowerShell in PowerShell)" if WINDOWS else "", port)
        )
    emit(public)


def read_state(directory):
    path = directory / "state.json"
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return None


def stop_process(pid):
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        if WINDOWS:
            os.kill(pid, signal.SIGTERM)  # TerminateProcess on Windows
        else:
            os.killpg(pid, signal.SIGTERM)
        return True
    except (OSError, AttributeError):
        return False


def stop_bridge(directory, record):
    """Ask the bridge to stop through its directory; end the process if it does not."""
    if not directory.is_dir():
        return False
    was_alive = bridge_alive(directory)
    try:
        (directory / "stop").touch()
    except OSError:
        pass
    for _ in range(40):
        if (directory / "exited").exists() or not was_alive:
            return was_alive
        time.sleep(0.1)
    # Only a process that still beats is ours: a stale pid may name another one.
    if bridge_alive(directory) and record:
        return stop_process(record.get("pid"))
    return was_alive


def close_access(args):
    if len(args) != 1 or not args[0].replace("-", "").isalnum():
        fail("close needs the access id")
    grant_id = args[0]
    directory = state_dir() / grant_id
    record = read_state(directory)
    url, token, opener = session()
    status, parsed = revoke(opener, url, token, grant_id)
    stopped = stop_bridge(directory, record)
    # the bridge touches "exited" before its process ends and lets go of its log
    remove_local(directory, wait=CLOSE_WAIT_SECONDS)
    if status not in (200, 204):
        fail(owl_message(status, parsed) + (". The local bridge was stopped." if stopped else "."))
    emit({"grantId": grant_id, "closed": True, "bridgeStopped": stopped})


def show_status():
    root = state_dir()
    rows = []
    for child in sorted(root.iterdir()):
        if not child.is_dir():
            continue
        record = read_state(child)
        if not record:
            continue
        row = {key: record.get(key) for key in (
            "grantId", "localPort", "engine", "targetLabel", "expiresAt", "user", "bucket", "connect",
            "connectPowerShell", "awsCli", "awsCliPowerShell", "redisCli", "redisCliPowerShell", "endpoint", "web",
            "amqpUrl", "url", "serverName", "caFile", "curl", "curlPowerShell")
            if key in record}
        row["bridgeRunning"] = bridge_alive(child)
        rows.append(row)
    emit(rows)


def take_plugin_data(argv):
    """Remove --plugin-data <dir> (anywhere) from argv; an unfilled placeholder counts as unset."""
    global PLUGIN_DATA
    rest = [argv[0]]
    index = 1
    while index < len(argv):
        arg = argv[index]
        if arg == "--plugin-data" and index + 1 < len(argv):
            value = argv[index + 1]
            index += 2
        elif arg.startswith("--plugin-data="):
            value = arg.split("=", 1)[1]
            index += 1
        else:
            rest.append(arg)
            index += 1
            continue
        value = owl_mcp._real(value)
        # an unfilled ${CLAUDE_PLUGIN_DATA} that a shell expanded to nothing
        PLUGIN_DATA = value if value and value not in ("/", "\\") else None
    return rest


def main(argv):
    argv = take_plugin_data(argv)
    if len(argv) < 2 or argv[1] in ("-h", "--help"):
        sys.stderr.write(__doc__)
        return 0 if len(argv) > 1 else 1
    command, args = argv[1], argv[2:]
    if command == "check":
        run_check()
    elif command == "targets":
        targets(args)
    elif command == "open":
        open_access()
    elif command == "close":
        close_access(args)
    elif command == "status":
        show_status()
    elif command == "serve":
        return serve(args)
    else:
        fail("unknown command %s" % command)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv))
    except BrokenPipeError:
        raise SystemExit(1)
