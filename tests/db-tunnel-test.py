#!/usr/bin/env python3
"""The database tunnel script against a local stand-in of owl, WebSocket included.

It opens owl's seal, starts its own bridge, carries bytes both ways, and its
output holds no secret. Nothing leaves 127.0.0.1. Standard library only.
"""

import base64
import contextlib
import hashlib
import importlib
import io
import json
import os
import shutil
import socket
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import owl_seal  # noqa: E402
import owl_db_tunnel  # noqa: E402
import owl_s3  # noqa: E402
import owl_redis  # noqa: E402
import owl_rabbitmq  # noqa: E402
import owl_es  # noqa: E402

SCRIPT = ROOT / "scripts" / "owl_db_tunnel.py"
TOKEN = "owl_pat_test-vector"
TUNNEL = "tunnel-token-value"
PASSWORD = "secret-password"
GRANT = "11111111-1111-4111-8111-111111111111"
SEALED = {
    "v": 1,
    "salt": "AAECAwQFBgcICQoLDA0ODw==",
    "nonce": "EBESExQVFhcYGRob",
    "ciphertext": (
        "Nmyo91eqqmSvQQwCS8m86BY/iQlqx5BPqIGHyr2BR3jFBcva9NCvl6TO6yC9V0CYjbb6qHPY76xZmAojwRhIjyxjusFuuiFNBzm8AQBiBdsqPQKP0g=="
    ),
}
GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def seal(credentials, grant_id=GRANT, token=TOKEN):
    """owl's sealing (HKDF-SHA256 + AES-256-GCM, the grant id as AAD) for a test value, built from owl_seal's
    own primitives so a seal can carry what the one fixed SEALED does not (no password)."""
    salt = bytes(range(16))
    nonce = bytes(range(16, 28))
    key = owl_seal.hkdf(token.encode("utf-8"), salt)
    words = owl_seal._expand(key)
    plain = json.dumps(credentials).encode("utf-8")
    counter = nonce + b"\x00\x00\x00\x02"
    body = bytearray()
    for offset in range(0, len(plain), 16):
        stream = owl_seal._encrypt_block(counter, words)
        body.extend(a ^ b for a, b in zip(plain[offset:offset + 16], stream))
        counter = owl_seal._inc32(counter)
    hash_key = int.from_bytes(owl_seal._encrypt_block(b"\x00" * 16, words), "big")
    tag = bytes(a ^ b for a, b in zip(owl_seal._encrypt_block(nonce + b"\x00\x00\x00\x01", words),
                                      owl_seal._ghash(hash_key, grant_id.encode("utf-8"), bytes(body))))
    return {"v": 1, "salt": base64.b64encode(salt).decode(), "nonce": base64.b64encode(nonce).decode(),
            "ciphertext": base64.b64encode(bytes(body) + tag).decode()}


def check(name, ok, detail):
    print(("ok   " if ok else "FAIL ") + name)
    if not ok:
        print("      " + detail)
    return ok


def server_frame(opcode, payload):
    head = bytearray([0x80 | opcode])
    if len(payload) < 126:
        head.append(len(payload))
    elif len(payload) < 65536:
        head.append(126)
        head += len(payload).to_bytes(2, "big")
    else:
        head.append(127)
        head += len(payload).to_bytes(8, "big")
    return bytes(head) + payload


class Owl(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def _json(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.server.paths.append(self.path)
        if self.path.startswith("/api/database-access/targets"):
            authorized = self.headers.get("Authorization") == "Bearer " + TOKEN
            self.server.auth_ok.append(authorized)
            if not authorized:
                self._json(401, {})
                return
            self._json(200, [{"label": "app database", "engine": "POSTGRES"}])
            return
        if not self.path.endswith("/tunnel"):
            self._json(404, {})
            return
        self.server.tunnel_auth.append(self.headers.get("Authorization", ""))
        self.server.tunnel_origin.append(self.headers.get("Origin"))
        if self.server.refuse_tunnel or self.headers.get("Authorization") != "Bearer " + TUNNEL:
            self._json(401, {})
            return
        key = self.headers.get("Sec-WebSocket-Key", "")
        accept = base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()  # nosemgrep: RFC 6455 handshake
        self.send_response(101)
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", accept)
        self.end_headers()
        self.wfile.flush()
        self.close_connection = True
        reader = owl_db_tunnel.FrameReader()
        sock = self.connection
        while True:
            data = sock.recv(65536)
            if not data:
                return
            for opcode, payload in reader.feed(data):
                if opcode in (0x0, 0x2):
                    # The stand-in database echoes, in two frames to test reassembly.
                    half = len(payload) // 2
                    sock.sendall(server_frame(0x2, b"echo:" + payload[:half]))
                    sock.sendall(server_frame(0x2, payload[half:]))
                elif opcode == 0x8:
                    sock.sendall(server_frame(0x8, payload[:2]))
                    return

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length)
        if self.path == "/api/database-access":
            try:
                self.server.bodies.append(json.loads(raw.decode("utf-8")))
            except (UnicodeDecodeError, json.JSONDecodeError):
                self.server.bodies.append(None)
        self.server.paths.append(self.path)
        self.server.auth_ok.append(self.headers.get("Authorization") == "Bearer " + TOKEN)
        if self.path.endswith("/revoke"):
            self._json(200, {"status": "ENDED"})
            return
        self._json(201 if self.path == "/api/database-access" else 200, self.server.create_body)


def serve(create_body):
    server = ThreadingHTTPServer(("127.0.0.1", 0), Owl)
    server.daemon_threads = True
    server.paths = []
    server.auth_ok = []
    server.bodies = []
    server.tunnel_auth = []
    server.tunnel_origin = []
    server.refuse_tunnel = False
    server.create_body = create_body
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def run(args, env, stdin=""):
    return subprocess.run(
        [sys.executable, "-I", str(SCRIPT), *args],
        input=stdin.encode(), capture_output=True, env=env, timeout=60,
    )


def clean_env(home):
    env = os.environ.copy()
    for name in (
        "OWL_CONFIG_URL", "OWL_CONFIG_TOKEN", "CLAUDE_PLUGIN_OPTION_OWL_URL",
        "CLAUDE_PLUGIN_OPTION_OWL_TOKEN", "OWL_URL", "OWL_TOKEN", "OWL_CONFIG_FILE",
        "OWL_TUNNEL_STATE_DIR", "XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_RUNTIME_DIR",
        "HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy",
    ):
        env.pop(name, None)
    env["HOME"] = str(home)
    return env


def unit_checks():
    failed = 0
    opened = owl_seal.open_credentials(TOKEN, GRANT, SEALED)
    failed += not check(
        "the pinned seal from owl opens to the tunnel token and the password",
        opened == {"tunnelToken": TUNNEL, "rolePassword": PASSWORD},
        "opened %r" % {key: "set" for key in opened},
    )
    try:
        owl_seal.open_credentials("owl_pat_other", GRANT, SEALED)
        wrong = False
    except ValueError:
        wrong = True
    failed += not check("a different personal token does not open the seal", wrong, "it opened")

    sizes = [0, 1, 125, 126, 65535, 65536, 70000]
    stream = b"".join(owl_db_tunnel.ws_frame(0x2, bytes([n % 251]) * n) for n in sizes)
    reader = owl_db_tunnel.FrameReader()
    frames = []
    for offset in range(0, len(stream), 997):
        frames += reader.feed(stream[offset:offset + 997])
    failed += not check(
        "masked frames of every length class read back whole, fed in pieces",
        [len(payload) for _, payload in frames] == sizes
        and all(payload == bytes([len(payload) % 251]) * len(payload) for _, payload in frames),
        "lengths %s" % [len(payload) for _, payload in frames],
    )

    failed += not check(
        "an owl time with nanoseconds is read",
        owl_db_tunnel._parse_time("2026-12-14T18:00:00.123456789Z") == owl_db_tunnel._parse_time("2026-12-14T18:00:00.123456Z")
        and owl_db_tunnel._parse_time("nonsense") is None,
        "parse failed",
    )

    # Signature V4 against the two GET examples in AWS's S3 documentation (a header, a query).
    import datetime
    example = {"host": "examplebucket.s3.amazonaws.com", "port": None, "region": "us-east-1",
               "accessKeyId": "AKIAIOSFODNN7EXAMPLE",
               "secretAccessKey": "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"}
    when = datetime.datetime(2013, 5, 24, tzinfo=datetime.timezone.utc)
    get = owl_s3.signed_headers(example, "GET", "/test.txt", {}, owl_s3.EMPTY_SHA256, {"Range": "bytes=0-9"}, when)
    listing = owl_s3.signed_headers(example, "GET", "/", {"max-keys": "2", "prefix": "J"}, owl_s3.EMPTY_SHA256,
                                    None, when)
    failed += not check(
        "the S3 client signs AWS's documented GET Object and list examples to their signatures",
        get["authorization"].endswith("f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41")
        and listing["authorization"].endswith("34b48302e7b5fa45bde8084f4b7868a86f0a534bc59db6670ed5711ef69dc6f7"),
        "%s %s" % (get["authorization"][-64:], listing["authorization"][-64:]),
    )
    failed += not check(
        "object paths are path-style and encoded once, slashes kept",
        owl_s3.object_path("files", "dir one/ž.txt") == "/files/dir%20one/%C5%BE.txt"
        and owl_s3.object_path("files") == "/files",
        owl_s3.object_path("files", "dir one/ž.txt"),
    )
    own = {"bucket": "files"}
    failed += not check(
        "a plain key is the access's own bucket, s3:// names another",
        owl_s3.split_target(own, "a/b.txt") == ("files", "a/b.txt")
        and owl_s3.split_target(own, "s3://other/x/y") == ("other", "x/y")
        and owl_s3.split_target(own, "", allow_empty_key=True) == ("files", ""),
        "split failed",
    )

    # Windows paths and commands, computed here with the module switched to Windows.
    saved = dict(os.environ)
    work = Path(tempfile.mkdtemp(prefix="owl-win-"))
    try:
        owl_db_tunnel.WINDOWS = True
        os.environ["LOCALAPPDATA"] = str(work / "Local")
        os.environ["APPDATA"] = str(work / "Roaming")
        os.environ.pop("OWL_TUNNEL_STATE_DIR", None)
        os.environ.pop("OWL_CONFIG_FILE", None)
        failed += not check(
            "on Windows state goes under %LOCALAPPDATA% and settings under %APPDATA%",
            owl_db_tunnel.state_root() == work / "Local" / "owl" / "db-tunnels"
            and owl_db_tunnel.config_file() == work / "Roaming" / "owl" / "env",
            "%s %s" % (owl_db_tunnel.state_root(), owl_db_tunnel.config_file()),
        )
        pg, pg_secret = owl_db_tunnel.connect_commands(work, "POSTGRES", 15432, "app", "reader", "p'w")
        my, _ = owl_db_tunnel.connect_commands(work, "MYSQL", 13306, "app", "reader", "pw")
        ms, ms_secret = owl_db_tunnel.connect_commands(work, "MSSQL", 11433, "app", "reader", 'p%w"&x')
        script = ms_secret.read_bytes().decode("utf-8")
        failed += not check(
            "on Windows each engine gets a Git Bash and a PowerShell command and no password in either",
            pg["connectPowerShell"].startswith("$env:PGPASSFILE='") and "psql" in pg["connectPowerShell"]
            and my["connectPowerShell"].startswith("mysql --defaults-extra-file='")
            and ms["connectPowerShell"].startswith("& '") and ms_secret.name == "sqlcmd.cmd"
            and 'set "SQLCMDPASSWORD=p%%w"&x"' in script and "\r\n" in script
            and all("p'w" not in value and "p%w" not in value for value in list(pg.values()) + list(ms.values()))
            and "p'w" in pg_secret.read_text(),
            "%r %r %r %r" % (pg, my, ms, script),
        )
        storage = work / GRANT
        storage.mkdir()
        s3, s3_secret = owl_db_tunnel.connect_commands(storage, "GARAGE", 13900, "files", "owl-access-a-1", "S3CRET")
        failed += not check(
            "on Windows a Garage access gets the built-in client and the AWS CLI in both shells, no secret in them",
            s3_secret.name == "s3.json" and json.loads(s3_secret.read_text())["secretAccessKey"] == "S3CRET"
            and s3["connectPowerShell"].startswith("& '") and "owl_s3.py" in s3["connectPowerShell"]
            and GRANT in s3["connect"] and "$env:AWS_CONFIG_FILE=" in s3["awsCliPowerShell"]
            and "s3://files" in s3["awsCli"] and all("S3CRET" not in value for value in s3.values())
            and "S3CRET" in (storage / "aws-credentials").read_text()
            and "addressing_style = path" in (storage / "aws-config").read_text(),
            "%r" % s3,
        )
        cache = work / "33333333-3333-4333-8333-333333333333"
        cache.mkdir()
        rc, rc_secret = owl_db_tunnel.connect_commands(cache, "REDIS", 16379, None, "owl-redis-a-0a1b2c3d", 'r%e"d')
        wrapper = (cache / "redis-cli.cmd").read_bytes().decode("utf-8")
        failed += not check(
            "on Windows a Redis access gets the built-in client and a redis-cli wrapper in both shells, no password",
            rc_secret.name == "redis.json" and json.loads(rc_secret.read_text())["password"] == 'r%e"d'
            and "owl_redis.py" in rc["connectPowerShell"] and rc["connectPowerShell"].startswith("& '")
            and cache.name in rc["connect"] and rc["redisCliPowerShell"].startswith("& '")
            and 'set "REDISCLI_AUTH=r%%e"d"' in wrapper and "--user \"owl-redis-a-0a1b2c3d\"" in wrapper
            and "-p 16379" in wrapper and "\r\n" in wrapper
            and all('r%e"d' not in value for value in rc.values()),
            "%r %r" % (rc, wrapper),
        )
    finally:
        owl_db_tunnel.WINDOWS = sys.platform.startswith("win")
        os.environ.clear()
        os.environ.update(saved)
        shutil.rmtree(str(work), ignore_errors=True)
    return failed


class FakeRedis(threading.Thread):
    """A loopback stand-in of Redis: answers each RESP command from a script."""

    def __init__(self, answer):
        super().__init__(daemon=True)
        self.server = socket.socket()
        self.server.bind(("127.0.0.1", 0))
        self.server.listen(4)
        self.port = self.server.getsockname()[1]
        self.answer = answer
        self.received = []

    def run(self):
        while True:
            try:
                sock, _ = self.server.accept()
            except OSError:
                return
            with sock:
                reader = sock.makefile("rb")
                while True:
                    header = reader.readline()
                    if not header:
                        break
                    parts = []
                    for _ in range(int(header[1:])):
                        length = int(reader.readline()[1:])
                        parts.append(reader.read(length + 2)[:-2])
                    self.received.append(parts)
                    sock.sendall(self.answer(parts))

    def stop(self):
        self.server.close()


def redis_checks():
    """owl_redis.py's RESP client against a loopback stand-in of Redis."""
    failed = 0

    def answer(parts):
        command = parts[0].upper()
        if command == b"AUTH":
            return b"+OK\r\n" if parts[2] == b"pw" else b"-WRONGPASS invalid username-password pair\r\n"
        if command == b"SELECT":
            return b"+OK\r\n"
        if command == b"SCAN":
            if parts[1] == b"0":
                return b"*2\r\n$1\r\n7\r\n*2\r\n$1\r\na\r\n$1\r\nb\r\n"
            return b"*2\r\n$1\r\n0\r\n*1\r\n$1\r\nc\r\n"
        if command == b"GET":
            return b"$3\r\n\xff\x00z\r\n"
        if command == b"SET":
            return b"+OK\r\n"
        return b"-NOPERM User owl-redis-a has no permissions to run the 'flushall' command\r\n"

    fake = FakeRedis(answer)
    fake.start()
    access = {"host": "127.0.0.1", "port": fake.port, "user": "owl-redis-a-0a1b2c3d", "password": "pw"}
    try:
        connection = owl_redis.connect(access, 2)
        value = connection.call("GET", "k")
        stored = connection.call("SET", "k", b"\x00bin")
        try:
            connection.call("FLUSHALL")
            refused = None
        except owl_redis.RedisError as error:
            refused = str(error)
        import contextlib
        import io
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            owl_redis.cmd_scan(connection, ["--match", "*", "--max", "10"])
        connection.close()
        scanned = json.loads(printed.getvalue())
        failed += not check(
            "the Redis client logs in as the access's user, selects the database and reads every reply kind",
            fake.received[0] == [b"AUTH", b"owl-redis-a-0a1b2c3d", b"pw"] and fake.received[1] == [b"SELECT", b"2"]
            and owl_redis.to_json(value) == {"base64": base64.b64encode(b"\xff\x00z").decode()}
            and stored == b"OK" and [b"SET", b"k", b"\x00bin"] in fake.received
            and refused is not None and refused.startswith("NOPERM")
            and scanned == {"keys": ["a", "b", "c"], "count": 3, "complete": True},
            "%r %r %r %r" % (fake.received, value, refused, printed.getvalue()),
        )
        try:
            owl_redis.connect(dict(access, password="wrong"), None)
            login = None
        except owl_redis.RedisError as error:
            login = str(error)
        failed += not check(
            "a refused login is an error, and the password is in no command but AUTH",
            login is not None and login.startswith("WRONGPASS")
            and all(b"pw" not in part for parts in fake.received if parts[0] != b"AUTH" for part in parts),
            "%r" % login,
        )
        failed += not check(
            "the encoding is RESP arrays of bulk strings",
            owl_redis.encode(["GET", b"k\x00"]) == b"*2\r\n$3\r\nGET\r\n$2\r\nk\x00\r\n",
            "%r" % owl_redis.encode(["GET", b"k\x00"]),
        )
    finally:
        fake.stop()
    return failed


class FakeManagement(BaseHTTPRequestHandler):
    """A loopback stand-in of RabbitMQ's management API; answers from the class's table."""

    calls = []
    answers = {}

    def log_message(self, *args):
        pass

    def _answer(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        FakeManagement.calls.append((self.command, self.path, body, self.headers.get("Authorization")))
        status, payload = FakeManagement.answers.get((self.command, self.path.split("?")[0]),
                                                     (404, {"error": "Object Not Found", "reason": "Not Found"}))
        data = b"" if payload is None else json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_PUT = do_POST = do_DELETE = _answer


def rabbitmq_checks():
    """owl_rabbitmq.py's management client against a loopback stand-in, and the access files open writes."""
    failed = 0
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeManagement)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    access = {"host": "127.0.0.1", "port": server.server_address[1], "user": "owl-rabbitmq-a-0a1b2c3d",
              "password": "p@ss/word", "endpoint": "MANAGEMENT"}
    FakeManagement.answers = {
        ("GET", "/api/queues/%2F"): (200, [{"name": "orders", "messages": 3}]),
        ("POST", "/api/queues/%2F/orders/get"): (200, [{"payload": "m1", "redelivered": False}]),
        ("POST", "/api/exchanges/%2F/amq.default/publish"): (200, {"routed": True}),
        ("DELETE", "/api/queues/orders%20v2/q%2Fx/contents"): (403, {"error": "access_refused",
                                                                     "reason": "ACCESS_REFUSED - read access"}),
    }
    work = Path(tempfile.mkdtemp(prefix="owl-rabbitmq-test-"))
    try:
        listed = owl_rabbitmq.cmd_list(access, "queues", [])
        peeked = owl_rabbitmq.cmd_peek(access, ["orders", "--count", "2"])
        published = owl_rabbitmq.cmd_publish(access, ["", "orders", "hello"])
        expected_auth = "Basic " + base64.b64encode(b"owl-rabbitmq-a-0a1b2c3d:p@ss/word").decode()
        peek_body = json.loads(FakeManagement.calls[1][2])
        failed += not check(
            "the RabbitMQ client calls the management API as the access's user, escapes the default vhost and "
            "puts peeked messages back",
            listed == [{"name": "orders", "messages": 3}] and peeked[0]["payload"] == "m1"
            and published == {"routed": True}
            and all(call[3] == expected_auth for call in FakeManagement.calls)
            and FakeManagement.calls[0][1].startswith("/api/queues/%2F?columns=")
            and peek_body == {"count": 2, "ackmode": "ack_requeue_true", "encoding": "auto", "truncate": 50000}
            and json.loads(FakeManagement.calls[2][2])["routing_key"] == "orders",
            "%r" % FakeManagement.calls,
        )
        refused = subprocess.run([sys.executable, "-I", "-c", (
            "import sys; sys.path.insert(0, %r); import owl_rabbitmq; "
            "owl_rabbitmq.cmd_purge(%r, ['q/x', '--vhost', 'orders v2'])") % (str(ROOT / "scripts"), access)],
            capture_output=True, timeout=60)
        failed += not check(
            "a refusal names the level, escapes the names and never prints the password",
            refused.returncode == 1 and b"level does not allow" in refused.stderr
            and b"p@ss/word" not in refused.stdout + refused.stderr,
            "code %s err %r" % (refused.returncode, refused.stderr),
        )
        management = work / "44444444-4444-4444-8444-444444444444"
        management.mkdir()
        web, web_secret = owl_db_tunnel.connect_commands(management, "RABBITMQ", 16672, None,
                                                         "owl-rabbitmq-a-0a1b2c3d", "p@ss/word", "MANAGEMENT")
        amqp_dir = work / "55555555-5555-4555-8555-555555555555"
        amqp_dir.mkdir()
        amqp, amqp_secret = owl_db_tunnel.connect_commands(amqp_dir, "RABBITMQ", 15673, None,
                                                           "owl-rabbitmq-a-0a1b2c3d", "p@ss/word", "SERVICE")
        url_file = Path(amqp.get("amqpUrlFile", "/nonexistent"))
        failed += not check(
            "a RabbitMQ access keeps the password in its own files: the management address, or an AMQP URL file",
            web.get("web") == "http://127.0.0.1:16672/" and "owl_rabbitmq.py" in web["connect"]
            and "amqpUrlFile" not in web and json.loads(web_secret.read_text())["endpoint"] == "MANAGEMENT"
            and amqp.get("amqpUrl") == "amqp://owl-rabbitmq-a-0a1b2c3d@127.0.0.1:15673/%2F"
            and json.loads(amqp_secret.read_text())["endpoint"] == "SERVICE"
            and url_file.read_text().strip() == "amqp://owl-rabbitmq-a-0a1b2c3d:p%40ss%2Fword@127.0.0.1:15673/%2F"
            and all("p@ss/word" not in value and "p%40ss" not in value for value in list(web.values()) + list(amqp.values()))
            and (sys.platform.startswith("win") or stat.S_IMODE(url_file.stat().st_mode) == 0o600),
            "%r %r" % (web, amqp),
        )
        bare, bare_secret = owl_db_tunnel.connect_commands(work, "RABBITMQ", 15673, None, None, None, "SERVICE")
        failed += not check(
            "a RabbitMQ access without a level writes nothing and offers the URL with a placeholder",
            bare_secret is None and bare["connect"] == "amqp://<user>@127.0.0.1:15673/%2F",
            "%r" % bare,
        )
    finally:
        server.shutdown()
        shutil.rmtree(str(work), ignore_errors=True)
    return failed


ES_NAME = "es1-es-http.owl-infra-es.svc"
# a PEM-shaped authority for the open check; owl_es.py's TLS checks use certificates made by make_es_tls
PLACEHOLDER_CA = "-----BEGIN CERTIFICATE-----\nMIIBtest\n-----END CERTIFICATE-----\n"


def make_es_tls(directory):
    """A stand-in of ECK's chain, made now with openssl (no key is kept in the repository): the cluster's CA,
    a certificate for ES_NAME, one for another name, and an unrelated CA. None when openssl is missing."""
    openssl = shutil.which("openssl")
    if not openssl:
        return None
    ext = directory / "ext.cnf"
    ext.write_text("[server]\nsubjectAltName = DNS:%s, DNS:es1-es-http\nbasicConstraints = CA:FALSE\n"
                   "extendedKeyUsage = serverAuth\n[wrong]\nsubjectAltName = DNS:es1-es-http.elsewhere.svc\n"
                   "basicConstraints = CA:FALSE\nextendedKeyUsage = serverAuth\n" % ES_NAME)

    def run_openssl(*args):
        subprocess.run([openssl, *args], cwd=str(directory), capture_output=True, check=True, timeout=120)

    try:
        for name, subject in (("ca", "/OU=es1/CN=es1-http"), ("other-ca", "/CN=another-ca")):
            run_openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", name + ".key", "-out",
                        name + ".crt", "-days", "2", "-subj", subject,
                        "-addext", "basicConstraints=critical,CA:TRUE",
                        "-addext", "keyUsage=critical,keyCertSign,cRLSign")
        for name in ("server", "wrong"):
            run_openssl("req", "-newkey", "rsa:2048", "-nodes", "-keyout", name + ".key", "-out", name + ".csr",
                        "-subj", "/OU=es1/CN=es1-es-http")
            run_openssl("x509", "-req", "-in", name + ".csr", "-CA", "ca.crt", "-CAkey", "ca.key",
                        "-CAcreateserial", "-out", name + ".crt", "-days", "2", "-extfile", "ext.cnf",
                        "-extensions", name)
    except (subprocess.SubprocessError, OSError):
        return None
    return directory


class FakeElasticsearch(BaseHTTPRequestHandler):
    """A loopback stand-in of Elasticsearch over TLS (a test CA's certificate); answers from the class's table."""

    calls = []
    answers = {}

    def log_message(self, *args):
        pass

    def _answer(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        FakeElasticsearch.calls.append((self.command, self.path, body, self.headers.get("Authorization"),
                                        self.headers.get("Content-Type"), self.headers.get("Host")))
        status, payload = FakeElasticsearch.answers.get((self.command, self.path.split("?")[0]),
                                                        (404, {"error": {"type": "index_not_found_exception",
                                                                         "reason": "no such index"}}))
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_PUT = do_POST = do_DELETE = _answer


def tls_server(tls, certificate):
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeElasticsearch)
    server.daemon_threads = True
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(str(tls / (certificate + ".crt")), str(tls / (certificate + ".key")))
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def refused(function, *args):
    """(stderr text, exit code) of a call that must end with owl's fail()."""
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        try:
            function(*args)
        except SystemExit as stop:
            return err.getvalue(), stop.code
    return err.getvalue(), None


def elasticsearch_checks():
    """owl_es.py's TLS client against loopback stand-ins, and the access files open writes."""
    failed = 0
    work = Path(tempfile.mkdtemp(prefix="owl-es-test-"))
    ES_TLS = make_es_tls(work)
    if ES_TLS is None:
        print("skip the Elasticsearch TLS client checks (no openssl to make test certificates)")
        shutil.rmtree(str(work), ignore_errors=True)
        return 0
    good = tls_server(ES_TLS, "server")
    wrong = tls_server(ES_TLS, "wrong")
    key = "ZW5jb2RlZDprZXk="  # base64 of "encoded:key", a made-up test value  gitleaks:allow
    access = {"host": "127.0.0.1", "port": good.server_address[1], "serverName": ES_NAME,
              "caFile": str(ES_TLS / "ca.crt"), "apiKey": key}
    FakeElasticsearch.answers = {
        ("GET", "/"): (200, {"cluster_name": "es1", "version": {"number": "9.4.3"}}),
        ("GET", "/_cat/indices"): (200, [{"index": "orders", "docs.count": "3"}]),
        ("POST", "/orders/_search"): (200, {"hits": {"total": {"value": 3}, "hits": []}}),
        ("POST", "/_bulk"): (200, {"errors": True, "took": 4, "items": [
            {"index": {"_index": "orders", "_id": "1", "status": 201}},
            {"index": {"_index": "new", "_id": "2", "status": 403, "error": {
                "type": "security_exception", "reason": "action [indices:admin/auto_create] is unauthorized"}}}]}),
        ("DELETE", "/orders"): (403, {"error": {"type": "security_exception",
                                                "reason": "action [indices:admin/delete] is unauthorized"}}),
        ("GET", "/_security/user"): (401, {"error": {"type": "security_exception", "reason": "unable to authenticate"}}),
    }
    try:
        pinged = owl_es.cmd_ping(access)
        listed = owl_es.cmd_indices(access, [])
        searched = owl_es.cmd_search(access, ["orders", "--size", "5"])
        ndjson = work / "load.ndjson"
        ndjson.write_text('{"index":{"_index":"orders","_id":"1"}}\n{"a":1}\n{"index":{"_index":"new","_id":"2"}}\n{"a":2}')
        bulk = owl_es.cmd_bulk(access, [str(ndjson)])
        calls = FakeElasticsearch.calls
        failed += not check(
            "the Elasticsearch client speaks TLS to the cluster's name through 127.0.0.1, sends the API key, "
            "and reports bulk failures",
            pinged == {"ok": True, "cluster": "es1", "version": "9.4.3", "serverName": ES_NAME}
            and listed == [{"index": "orders", "docs.count": "3"}]
            and searched["hits"]["total"]["value"] == 3
            and json.loads(calls[2][2]) == {"query": {"match_all": {}}, "size": 5}
            and calls[3][4] == "application/x-ndjson" and calls[3][2].endswith(b"\n")
            and bulk["errors"] is True and bulk["items"] == 2 and len(bulk["failures"]) == 1
            and "auto_create" in bulk["failures"][0]["error"]
            and all(call[3] == "ApiKey " + key for call in calls)
            and all(call[5].startswith(ES_NAME + ":") for call in calls),
            "%r" % calls,
        )
        before = len(FakeElasticsearch.calls)
        other_ca = dict(access, caFile=str(ES_TLS / "other-ca.crt"))
        err_ca, code_ca = refused(owl_es.cmd_ping, other_ca)
        err_name, code_name = refused(owl_es.cmd_ping, dict(access, port=wrong.server_address[1]))
        failed += not check(
            "the client refuses another authority and a certificate for another name, before sending the key",
            code_ca == 1 and code_name == 1 and "did not verify" in err_ca and "did not verify" in err_name
            and len(FakeElasticsearch.calls) == before and key not in err_ca + err_name,
            "%r %r / %r %r" % (code_ca, err_ca, code_name, err_name),
        )
        err_level, code_level = refused(owl_es.cmd_api, access, ["DELETE", "/orders"])
        err_key, code_key = refused(owl_es.cmd_api, access, ["GET", "/_security/user"])
        failed += not check(
            "a 403 names the level and Elasticsearch's reason, a 401 the key, and neither prints the key",
            code_level == 1 and "level does not allow" in err_level and "indices:admin/delete" in err_level
            and code_key == 1 and "refused the API key" in err_key and key not in err_level + err_key,
            "%r / %r" % (err_level, err_key),
        )

        tls = {"serverName": ES_NAME, "caCertificate": (ES_TLS / "ca.crt").read_text()}
        directory = work / "66666666-6666-4666-8666-666666666666"
        directory.mkdir()
        commands, secret = owl_db_tunnel.connect_commands(directory, "ELASTICSEARCH", 19200, None,
                                                          "owl-es-a-0a1b2c3d", key, "SERVICE", tls)
        stored = json.loads(secret.read_text()) if secret else {}
        curl_config = (directory / "curl.cfg").read_text() if (directory / "curl.cfg").is_file() else ""
        failed += not check(
            "an Elasticsearch access keeps the key in its own files: es.json, the CA and curl's config",
            stored.get("apiKey") == key and stored.get("serverName") == ES_NAME
            and Path(stored.get("caFile", "/nonexistent")).read_text() == tls["caCertificate"]
            and commands["url"] == "https://%s:19200/" % ES_NAME and "owl_es.py" in commands["connect"]
            and "curl.cfg" in commands["curl"] and "ApiKey " + key in curl_config
            and "resolve = \"%s:19200:127.0.0.1\"" % ES_NAME in curl_config
            and all(key not in value for value in commands.values() if isinstance(value, str))
            and (sys.platform.startswith("win") or stat.S_IMODE(secret.stat().st_mode) == 0o600),
            "%r %r" % (commands, curl_config),
        )
        bare_dir = work / "77777777-7777-4777-8777-777777777777"
        bare_dir.mkdir()
        bare, bare_secret = owl_db_tunnel.connect_commands(bare_dir, "ELASTICSEARCH", 19200, None, None, None,
                                                           "SERVICE", tls)
        none_dir = work / "88888888-8888-4888-8888-888888888888"
        none_dir.mkdir()
        unchecked, unchecked_secret = owl_db_tunnel.connect_commands(
            none_dir, "ELASTICSEARCH", 19200, None, "owl-es-a-0a1b2c3d", key, "SERVICE",
            {"serverName": "bad name;rm", "caCertificate": None})
        failed += not check(
            "without a key the access gives curl with the CA and the name; without them no key is written",
            bare_secret is None and "--cacert" in bare["connect"] and "--resolve %s:19200:127.0.0.1" % ES_NAME
            in bare["connect"] and unchecked_secret is None and unchecked.get("unchecked") is True
            and not any(none_dir.iterdir()),
            "%r %r" % (bare, unchecked),
        )
    finally:
        good.shutdown()
        wrong.shutdown()
        shutil.rmtree(str(work), ignore_errors=True)
    return failed


def hook_checks(work, env, url):
    """The two PreToolUse hooks of hooks/hooks.json write what the script reads."""
    failed = 0
    windows = sys.platform.startswith("win")
    hooks = json.loads((ROOT / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
    by_matcher = {entry["matcher"]: entry["hooks"][0] for entry in hooks}
    tool_input = json.dumps({"tool_name": "PowerShell", "tool_input": {
        "command": "py -3 -I C:/plugin/scripts/owl_db_tunnel.py --plugin-data C:/d check"}})
    other_input = json.dumps({"tool_name": "PowerShell", "tool_input": {"command": "Get-ChildItem"}})
    expected = "OWL_URL=%s\nOWL_TOKEN=%s\n" % (url, TOKEN)

    def hook_env(data):
        changed = dict(env)
        # pwsh makes a missing XDG_RUNTIME_DIR, which the later checks need missing
        changed.pop("XDG_RUNTIME_DIR", None)
        changed.update({"CLAUDE_PLUGIN_DATA": str(data), "CLAUDE_PLUGIN_OPTION_OWL_URL": url,
                        "CLAUDE_PLUGIN_OPTION_OWL_TOKEN": TOKEN})
        return changed

    def verdict(name, data, done):
        target = data / "credentials.env"
        content = target.read_bytes().decode() if target.is_file() else None
        checked = run(["--plugin-data", str(data), "check"], env)
        report = json.loads(checked.stdout) if checked.returncode == 0 else {}
        return check(
            name,
            done.returncode == 0 and not done.stdout.strip() and content == expected
            and report.get("credentials") == "plugin" and report.get("ready") is True
            and [path.name for path in data.iterdir()] == ["credentials.env"],
            "code %s out %r err %r content-ok %s report %r" % (
                done.returncode, done.stdout, done.stderr[-300:], content == expected, report),
        )

    shell = shutil.which("pwsh") or shutil.which("powershell")
    if shell:
        command = by_matcher["PowerShell"]["command"]
        data = work / "ps plugin data"
        done = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-Command", command],
                              input=tool_input.encode(), capture_output=True, env=hook_env(data), timeout=120)
        failed += not verdict("the PowerShell hook writes the plugin's settings for the script, LF and no BOM", data, done)
        skipped = work / "ps other"
        subprocess.run([shell, "-NoProfile", "-NonInteractive", "-Command", command],
                       input=other_input.encode(), capture_output=True, env=hook_env(skipped), timeout=120)
        failed += not check("the PowerShell hook writes nothing for another command", not skipped.exists(), "")
    elif windows:
        failed += not check("PowerShell is found on Windows", False, "neither pwsh nor powershell on PATH")
    else:
        print("skip the PowerShell hook (no pwsh here)")

    if windows:
        git_sh = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git" / "bin" / "sh.exe"
        if git_sh.is_file():
            data = work / "git bash data"
            done = subprocess.run([str(git_sh), str(ROOT / "scripts" / "tunnel-credentials.sh")],
                                  input=tool_input.encode(), capture_output=True, env=hook_env(data), timeout=120)
            failed += not verdict("the sh hook in Git Bash takes a Windows path and writes the settings", data, done)
        else:
            print("skip the sh hook in Git Bash (no %s)" % git_sh)
    return failed


def main():
    failed = unit_checks()
    failed += redis_checks()
    failed += rabbitmq_checks()
    failed += elasticsearch_checks()
    windows = sys.platform.startswith("win")
    work = Path(tempfile.mkdtemp(prefix="owl-db-tunnel-test-"))
    home = work / "home"
    home.mkdir()
    created = {
        "grant": {
            "id": GRANT,
            "engine": "POSTGRES",
            "roleName": "owl_reader",
            "targetDatabase": "app",
            "level": "READ",
            "expiresAt": "2099-12-14T18:00:00Z",
            "targetLabel": "app database",
            "tunnelPath": "/api/database-access/%s/tunnel" % GRANT,
        },
        "credentials": SEALED,
    }
    owl = serve(created)
    url = "http://127.0.0.1:%d" % owl.server_address[1]
    try:
        env = clean_env(home)
        if windows:
            env["APPDATA"] = str(home / "Roaming")
            env["LOCALAPPDATA"] = str(home / "Local")
            settings = home / "Roaming" / "owl" / "env"
            states = home / "Local" / "owl" / "db-tunnels"
        else:
            env["XDG_RUNTIME_DIR"] = str(work / "no-such-runtime-dir")
            settings = home / ".config" / "owl" / "env"
            states = home / ".local" / "state" / "owl" / "db-tunnels"
        nothing = run(["status"], env)
        failed += not check(
            "the state directory is made where this system keeps it (WSL: a missing runtime dir falls back)",
            nothing.returncode == 0 and nothing.stdout.strip() == b"[]" and states.is_dir(),
            "code %s stderr %r" % (nothing.returncode, nothing.stderr),
        )

        missing = run(["targets", "--application-id", "a"], env)
        failed += not check(
            "with no address and token the message names the settings file, not /plugin configure",
            missing.returncode == 1 and str(settings).encode() in missing.stderr
            and b"/plugin configure" not in missing.stderr and owl.paths == [],
            "code %s stderr %r" % (missing.returncode, missing.stderr),
        )

        # Claude Code: the hook copies the plugin's settings into <plugin data>/credentials.env
        plugin_data = work / "plugin data's"
        plugin_data.mkdir()
        plugin_file = plugin_data / "credentials.env"
        no_hook = run(["--plugin-data", str(plugin_data), "targets", "--application-id", "a"], env)
        failed += not check(
            "with --plugin-data and no file from the hook the message says the hook did not run",
            no_hook.returncode == 1 and b"hook did" in no_hook.stderr and b"Configure options" in no_hook.stderr
            and str(settings).encode() in no_hook.stderr and owl.paths == [],
            "code %s stderr %r" % (no_hook.returncode, no_hook.stderr),
        )
        plugin_file.write_text("# the owl plugin has no address and token in Claude Code\n")
        if not windows:
            plugin_file.chmod(0o600)
        unset = run(["targets", "--application-id", "a", "--plugin-data=%s" % plugin_data], env)
        failed += not check(
            "with the hook's empty file the message sends the user to the plugin settings only",
            unset.returncode == 1 and b"no address and token in Claude Code" in unset.stderr
            and b"Configure options" in unset.stderr and str(settings).encode() not in unset.stderr
            and owl.paths == [],
            "code %s stderr %r" % (unset.returncode, unset.stderr),
        )
        unset_check = run(["--plugin-data", str(plugin_data), "check"], env)
        unset_report = json.loads(unset_check.stdout) if unset_check.returncode == 0 else {}
        failed += not check(
            "check reports the plugin settings as unset and says how to fix it",
            unset_report.get("credentials") == "missing" and unset_report.get("pluginSettings") == "unset"
            and "Configure options" in unset_report.get("fix", "") and unset_report.get("ready") is False,
            "code %s out %r" % (unset_check.returncode, unset_check.stdout),
        )

        settings.parent.mkdir(parents=True)
        settings.write_text('export OWL_URL="%s"\nOWL_TOKEN=%s\n' % (url, TOKEN))
        if not windows:
            settings.chmod(0o644)
            loose = run(["targets", "--application-id", "a"], env)
            failed += not check(
                "a settings file other users can read is refused and nothing is sent",
                loose.returncode == 1 and b"chmod 600" in loose.stderr and owl.paths == [] and TOKEN.encode() not in loose.stderr,
                "code %s stderr %r paths %s" % (loose.returncode, loose.stderr, owl.paths),
            )
            settings.chmod(0o600)
        listed = run(["targets", "--application-id", "a"], env)
        failed += not check(
            "the address and the token come from the settings file when the environment has none",
            listed.returncode == 0 and json.loads(listed.stdout)[0]["label"] == "app database" and all(owl.auth_ok),
            "code %s stderr %r" % (listed.returncode, listed.stderr),
        )

        checked = run(["check"], env)
        report = json.loads(checked.stdout) if checked.returncode == 0 else {}
        failed += not check(
            "check reports Python, the settings source and the clients without the token",
            report.get("pythonOk") is True and report.get("credentials") == "file" and report.get("ready") is True
            and set(report.get("clients", {})) == {"psql", "mysql", "sqlcmd", "aws", "redis-cli"} and TOKEN not in checked.stdout.decode(),
            "code %s out %r err %r" % (checked.returncode, checked.stdout, checked.stderr),
        )

        # the plugin's settings win over the user's file, which now holds a wrong token
        settings.write_text("OWL_URL=%s\nOWL_TOKEN=owl_pat_wrong\n" % url)
        plugin_file.write_text("OWL_URL=%s\nOWL_TOKEN=%s\n" % (url, TOKEN))
        if not windows:
            settings.chmod(0o600)
            plugin_file.chmod(0o600)
        owl.auth_ok.clear()
        from_plugin = run(["--plugin-data", str(plugin_data), "targets", "--application-id", "a"], env)
        plugin_check = run(["--plugin-data", str(plugin_data), "check"], env)
        plugin_report = json.loads(plugin_check.stdout) if plugin_check.returncode == 0 else {}
        failed += not check(
            "with --plugin-data the address and the token come from the plugin's settings",
            from_plugin.returncode == 0 and owl.auth_ok and all(owl.auth_ok)
            and plugin_report.get("credentials") == "plugin" and plugin_report.get("pluginSettings") == "set"
            and plugin_report.get("ready") is True and TOKEN not in plugin_check.stdout.decode()
            and "fix" not in plugin_report,
            "code %s stderr %r report %r" % (from_plugin.returncode, from_plugin.stderr, plugin_report),
        )
        owl.auth_ok.clear()
        placeholder = run(["--plugin-data", "$" + "{CLAUDE_PLUGIN_DATA}", "targets", "--application-id", "a"], env)
        failed += not check(
            "an unfilled --plugin-data is ignored and the user's file is used",
            placeholder.returncode == 1 and owl.auth_ok == [False] and b"A new token goes in" not in placeholder.stderr,
            "code %s stderr %r auth %s" % (placeholder.returncode, placeholder.stderr, owl.auth_ok),
        )
        plugin_file.write_text("OWL_URL=%s\nOWL_TOKEN=owl_pat_wrong\n" % url)
        refused = run(["--plugin-data", str(plugin_data), "targets", "--application-id", "a"], env)
        failed += not check(
            "a token from the plugin's settings that owl refuses points at the plugin settings",
            refused.returncode == 1 and b"Configure options" in refused.stderr,
            "code %s stderr %r" % (refused.returncode, refused.stderr),
        )
        settings.write_text("OWL_URL=%s\nOWL_TOKEN=%s\n" % (url, TOKEN))
        plugin_file.unlink()
        failed += hook_checks(work, env, url)

        owl.paths.clear()
        request = '{"targetType":"APP_INSTANCE","targetId":"%s","level":"READ","ttlMinutes":60,"reason":"look"}' % GRANT
        opened_run = run(["open"], env, request)
        stdout, stderr = opened_run.stdout.decode(), opened_run.stderr.decode()
        answer = json.loads(stdout) if opened_run.returncode == 0 and stdout else {}
        state = states / GRANT
        secret = state / "pgpass"
        failed += not check(
            "open starts the bridge and prints no tunnel token and no password",
            opened_run.returncode == 0 and answer.get("grantId") == GRANT and answer.get("localPort")
            and TUNNEL not in stdout + stderr and PASSWORD not in stdout + stderr and TOKEN not in stdout + stderr
            and secret.is_file() and PASSWORD in secret.read_text()
            and (windows or stat.S_IMODE(secret.stat().st_mode) == 0o600) and "PGPASSFILE=" in answer.get("connect", "")
            and (not windows or answer.get("connectPowerShell", "").startswith("$env:PGPASSFILE=")),
            "code %s stdout %r stderr %r" % (opened_run.returncode, stdout, stderr),
        )

        port = answer.get("localPort")
        echoed = b""
        if port:
            with socket.create_connection(("127.0.0.1", port), timeout=10) as client:
                message = b"x" * 100000
                client.sendall(message)
                expected = b"echo:" * ((len(message) + 32767) // 32768) + message
                while len(echoed) < len(expected):
                    chunk = client.recv(65536)
                    if not chunk:
                        break
                    echoed += chunk
        failed += not check(
            "bytes cross the tunnel both ways, with the tunnel token and no Origin header",
            echoed.replace(b"echo:", b"") == b"x" * 100000
            and owl.tunnel_auth and all(item == "Bearer " + TUNNEL for item in owl.tunnel_auth)
            and all(item is None for item in owl.tunnel_origin),
            "echoed %d bytes, auth %s" % (len(echoed), owl.tunnel_auth[:2]),
        )
        log_text = (state / "bridge.log").read_text() if (state / "bridge.log").exists() else ""
        failed += not check(
            "the bridge's log holds no secret",
            TUNNEL not in log_text and PASSWORD not in log_text and TOKEN not in log_text and "listening" in log_text,
            log_text[:300],
        )

        status = run(["status"], env)
        rows = json.loads(status.stdout) if status.returncode == 0 else []
        failed += not check(
            "status shows the running bridge and does not stop it",
            len(rows) == 1 and rows[0].get("bridgeRunning") is True and PASSWORD not in status.stdout.decode(),
            "code %s out %r" % (status.returncode, status.stdout),
        )

        closed = run(["close", GRANT], env)
        time.sleep(0.5)
        refused = False
        try:
            socket.create_connection(("127.0.0.1", port), timeout=2).close()
        except OSError:
            refused = True
        failed += not check(
            "close revokes the access, stops the bridge and removes the password",
            closed.returncode == 0 and json.loads(closed.stdout).get("bridgeStopped") is True
            and any(path.endswith("/revoke") for path in owl.paths) and refused and not state.exists(),
            "code %s out %r err %r refused %s" % (closed.returncode, closed.stdout, closed.stderr, refused),
        )

        owl.paths.clear()
        owl.refuse_tunnel = True
        bad = run(["open"], env, request)
        failed += not check(
            "a tunnel owl refuses is reported at open, and the access is closed",
            bad.returncode == 1 and b"refused the tunnel" in bad.stderr
            and any(path.endswith("/revoke") for path in owl.paths) and not state.exists(),
            "code %s err %r paths %s" % (bad.returncode, bad.stderr, owl.paths),
        )
        owl.refuse_tunnel = False

        owl.create_body = {"grant": created["grant"], "tunnelToken": "LEAKED-TOKEN", "rolePassword": PASSWORD}
        owl.paths.clear()
        leaked = run(["open"], env, '{"targetType":"APP_INSTANCE","targetId":"%s","reason":"look"}' % GRANT)
        failed += not check(
            "a cleartext answer is refused and the token is not repeated",
            leaked.returncode == 1 and b"LEAKED-TOKEN" not in leaked.stdout + leaked.stderr
            and any(path.endswith("/revoke") for path in owl.paths),
            "code %s stdout %r stderr %r paths %s" % (leaked.returncode, leaked.stdout, leaked.stderr, owl.paths),
        )

        # a Garage (S3) access: the key and its secret go into files of this access only
        garage_grant = dict(created["grant"], engine="GARAGE", roleName="owl-access-reader-0a1b2c3d",
                            targetDatabase="files", targetLabel="files")
        owl.create_body = {"grant": garage_grant, "credentials": SEALED}
        owl.paths.clear()
        storage_run = run(["open"], env, '{"targetType":"INFRA_SERVICE","targetId":"%s","level":"READ",'
                                         '"reason":"look"}' % GRANT)
        out, err = storage_run.stdout.decode(), storage_run.stderr.decode()
        storage = json.loads(out) if storage_run.returncode == 0 and out else {}
        s3_file = state / "s3.json"
        s3_access = json.loads(s3_file.read_text()) if s3_file.is_file() else {}
        failed += not check(
            "a Garage access prints the endpoint, the bucket and the commands, and keeps the secret key in files",
            storage_run.returncode == 0 and storage.get("engine") == "GARAGE" and storage.get("bucket") == "files"
            and storage.get("endpoint") == "http://127.0.0.1:%s" % storage.get("localPort")
            and storage.get("region") == "garage" and "owl_s3.py" in storage.get("connect", "")
            and "aws --endpoint-url" in storage.get("awsCli", "")
            and PASSWORD not in out + err and TUNNEL not in out + err and TOKEN not in out + err
            and s3_access.get("secretAccessKey") == PASSWORD and s3_access.get("accessKeyId") == "owl-access-reader-0a1b2c3d"
            and s3_access.get("port") == storage.get("localPort")
            and (windows or stat.S_IMODE(s3_file.stat().st_mode) == 0o600),
            "code %s stdout %r stderr %r" % (storage_run.returncode, out, err),
        )
        missing_access = subprocess.run([sys.executable, "-I", str(ROOT / "scripts" / "owl_s3.py"),
                                         "22222222-2222-4222-8222-222222222222", "ls"],
                                        capture_output=True, env=env, timeout=60)
        failed += not check(
            "the S3 client refuses an access this computer has not opened",
            missing_access.returncode == 1 and b"no open storage access" in missing_access.stderr,
            "code %s err %r" % (missing_access.returncode, missing_access.stderr),
        )
        closed_storage = run(["close", GRANT], env)
        failed += not check(
            "closing the Garage access removes its key files",
            closed_storage.returncode == 0 and not state.exists(),
            "code %s err %r" % (closed_storage.returncode, closed_storage.stderr),
        )

        # a Redis access: the user's password goes into files of this access only
        redis_grant = dict(created["grant"], engine="REDIS", roleName="owl-redis-reader-0a1b2c3d",
                           targetDatabase=None, targetLabel="cache")
        owl.create_body = {"grant": redis_grant, "credentials": SEALED}
        owl.paths.clear()
        redis_run = run(["open"], env, '{"targetType":"INFRA_SERVICE","targetId":"%s","level":"READ",'
                                       '"reason":"look"}' % GRANT)
        out, err = redis_run.stdout.decode(), redis_run.stderr.decode()
        opened_redis = json.loads(out) if redis_run.returncode == 0 and out else {}
        redis_file = state / "redis.json"
        redis_access = json.loads(redis_file.read_text()) if redis_file.is_file() else {}
        wrapper = state / ("redis-cli.cmd" if windows else "redis-cli.sh")
        failed += not check(
            "a Redis access prints the commands and keeps the password in its own files",
            redis_run.returncode == 0 and opened_redis.get("engine") == "REDIS"
            and bool(opened_redis.get("localPort"))
            and "owl_redis.py" in opened_redis.get("connect", "") and opened_redis.get("redisCli")
            and opened_redis.get("clientFound") is True
            and PASSWORD not in out + err and TUNNEL not in out + err and TOKEN not in out + err
            and redis_access.get("password") == PASSWORD and redis_access.get("user") == "owl-redis-reader-0a1b2c3d"
            and redis_access.get("port") == opened_redis.get("localPort") and wrapper.is_file()
            and (windows or stat.S_IMODE(redis_file.stat().st_mode) == 0o600)
            and (windows or stat.S_IMODE(wrapper.stat().st_mode) == 0o700),
            "code %s stdout %r stderr %r" % (redis_run.returncode, out, err),
        )
        missing_redis = subprocess.run([sys.executable, "-I", str(ROOT / "scripts" / "owl_redis.py"),
                                        "22222222-2222-4222-8222-222222222222", "PING"],
                                       capture_output=True, env=env, timeout=60)
        pushed = subprocess.run([sys.executable, "-I", str(ROOT / "scripts" / "owl_redis.py"), GRANT, "SUBSCRIBE",
                                 "c"], capture_output=True, env=env, timeout=60)
        failed += not check(
            "the Redis client refuses an access this computer has not opened, and a command that waits for pushes",
            missing_redis.returncode == 1 and b"no open Redis access" in missing_redis.stderr
            and pushed.returncode == 1 and b"redis-cli" in pushed.stderr,
            "code %s err %r / %s %r" % (missing_redis.returncode, missing_redis.stderr, pushed.returncode,
                                       pushed.stderr),
        )
        closed_redis = run(["close", GRANT], env)
        failed += not check(
            "closing the Redis access removes its password files",
            closed_redis.returncode == 0 and not state.exists(),
            "code %s err %r" % (closed_redis.returncode, closed_redis.stderr),
        )

        # a RabbitMQ access to the web management: the endpoint goes to owl, the port is the management's
        rabbit_grant = dict(created["grant"], engine="RABBITMQ", roleName="owl-rabbitmq-reader-0a1b2c3d",
                            targetDatabase=None, targetLabel="queue", endpoint="MANAGEMENT", targetPort=15672)
        owl.create_body = {"grant": rabbit_grant, "credentials": SEALED}
        owl.bodies.clear()
        rabbit_run = run(["open"], env, '{"targetType":"INFRA_SERVICE","targetId":"%s","level":"READ",'
                                        '"endpoint":"MANAGEMENT","reason":"look"}' % GRANT)
        out, err = rabbit_run.stdout.decode(), rabbit_run.stderr.decode()
        opened_rabbit = json.loads(out) if rabbit_run.returncode == 0 and out else {}
        rabbit_file = state / "rabbitmq.json"
        rabbit_access = json.loads(rabbit_file.read_text()) if rabbit_file.is_file() else {}
        sent = owl.bodies[0] if owl.bodies else {}
        failed += not check(
            "a RabbitMQ management access asks owl for the endpoint and prints the address, never the password",
            rabbit_run.returncode == 0 and sent.get("endpoint") == "MANAGEMENT"
            and opened_rabbit.get("endpoint") == "MANAGEMENT"
            and opened_rabbit.get("web") == "http://127.0.0.1:%s/" % opened_rabbit.get("localPort")
            and "owl_rabbitmq.py" in opened_rabbit.get("connect", "") and opened_rabbit.get("clientFound") is True
            and PASSWORD not in out + err and TUNNEL not in out + err and TOKEN not in out + err
            and rabbit_access.get("password") == PASSWORD and rabbit_access.get("endpoint") == "MANAGEMENT"
            and (windows or stat.S_IMODE(rabbit_file.stat().st_mode) == 0o600),
            "code %s stdout %r stderr %r sent %r" % (rabbit_run.returncode, out, err, sent),
        )
        closed_rabbit = run(["close", GRANT], env)
        failed += not check(
            "closing the RabbitMQ access removes its password files",
            closed_rabbit.returncode == 0 and not state.exists(),
            "code %s err %r" % (closed_rabbit.returncode, closed_rabbit.stderr),
        )

        # an owl without the choice ignores "endpoint" and answers a grant to the service's own port
        owl.create_body = {"grant": dict(rabbit_grant, endpoint=None), "credentials": SEALED}
        owl.paths.clear()
        ignored = run(["open"], env, '{"targetType":"INFRA_SERVICE","targetId":"%s","level":"READ",'
                                     '"endpoint":"MANAGEMENT","reason":"look"}' % GRANT)
        failed += not check(
            "a management access an owl answered with the service's port is closed again, never used",
            ignored.returncode != 0 and b"not the web management" in ignored.stderr
            and any(path.endswith("/revoke") for path in owl.paths) and not state.exists(),
            "code %s err %r paths %r" % (ignored.returncode, ignored.stderr, owl.paths),
        )

        # a Redis and a RabbitMQ the project's own chart runs: the tunnel only, no user, the project's credentials
        no_password = seal({"tunnelToken": TUNNEL, "rolePassword": None})
        component_open = ('{"appInstanceId":"33333333-3333-4333-8333-333333333333",'
                          '"chartComponentId":"c00000004","ttlMinutes":60,"reason":"look"}')
        owl.create_body = {"grant": dict(created["grant"], engine="REDIS", roleName=None, level=None,
                                         targetDatabase=None, chartComponentId="c00000004"),
                           "credentials": no_password}
        owl.paths.clear()
        component_redis = run(["open"], env, component_open)
        out, err = component_redis.stdout.decode(), component_redis.stderr.decode()
        opened_component = json.loads(out) if component_redis.returncode == 0 and out else {}
        failed += not check(
            "a Redis of the project's chart opens the tunnel only: redis-cli asks, the note names the project's "
            "credentials, no password file",
            component_redis.returncode == 0 and "/api/database-access/chart-components" in owl.paths
            and opened_component.get("connect") == "redis-cli -h 127.0.0.1 -p %s --askpass"
            % opened_component.get("localPort")
            and "the project's own credentials" in opened_component.get("note", "")
            and "as this access's user" not in opened_component.get("note", "")
            and not (state / "redis.json").exists() and TUNNEL not in out + err,
            "code %s stdout %r stderr %r paths %r" % (component_redis.returncode, out, err, owl.paths),
        )
        run(["close", GRANT], env)
        owl.create_body = {"grant": dict(created["grant"], engine="RABBITMQ", roleName=None, level=None,
                                         targetDatabase=None, endpoint="SERVICE", chartComponentId="c00000005"),
                           "credentials": no_password}
        component_rabbit = run(["open"], env, component_open.replace("c00000004", "c00000005"))
        out, err = component_rabbit.stdout.decode(), component_rabbit.stderr.decode()
        opened_component = json.loads(out) if component_rabbit.returncode == 0 and out else {}
        note = opened_component.get("note", "")
        failed += not check(
            "a RabbitMQ of the project's chart opens its AMQP port only: no client of ours, no URL file, the "
            "project's credentials",
            component_rabbit.returncode == 0 and opened_component.get("endpoint") == "SERVICE"
            and opened_component.get("client") is None and opened_component.get("clientFound") is False
            and opened_component.get("amqpUrl") == "amqp://<user>@127.0.0.1:%s/%%2F" % opened_component.get("localPort")
            and "amqpUrlFile" not in opened_component and "the project's own credentials" in note
            and "amqpUrlFile" not in note and not (state / "rabbitmq.json").exists(),
            "code %s stdout %r stderr %r" % (component_rabbit.returncode, out, err),
        )
        closed_component = run(["close", GRANT], env)
        failed += not check(
            "closing the component's access removes its folder",
            closed_component.returncode == 0 and not state.exists(),
            "code %s err %r" % (closed_component.returncode, closed_component.stderr),
        )

        # a Mailpit access: the path to its web UI, no account and no level (owl 1.0.85)
        owl.create_body = {"grant": dict(created["grant"], engine="MAILPIT", roleName=None, level=None,
                                         targetDatabase=None, targetLabel="mail", endpoint="SERVICE",
                                         targetPort=8025),
                           "credentials": no_password}
        mailpit = run(["open"], env, '{"targetType":"INFRA_SERVICE","targetId":"%s","reason":"read mail"}' % GRANT)
        out, err = mailpit.stdout.decode(), mailpit.stderr.decode()
        opened_mailpit = json.loads(out) if mailpit.returncode == 0 and out else {}
        mail_port = opened_mailpit.get("localPort") or 0
        note = opened_mailpit.get("note", "")
        failed += not check(
            "a Mailpit access listens from 18025 and gives the browser address and a curl of its API, never psql",
            mailpit.returncode == 0 and 18025 <= mail_port < 18075
            and opened_mailpit.get("web") == "http://127.0.0.1:%d/" % mail_port
            and opened_mailpit.get("connect") == 'curl -s "http://127.0.0.1:%d/api/v1/messages?limit=20"' % mail_port
            and opened_mailpit.get("client") == "curl" and "psql" not in out
            and "no account" in note and "read and delete" in note and "localhost" in note
            and "credentials you already have" not in note and TUNNEL not in out + err,
            "code %s stdout %r stderr %r" % (mailpit.returncode, out, err),
        )
        closed_mailpit = run(["close", GRANT], env)
        failed += not check(
            "closing the Mailpit access removes its folder",
            closed_mailpit.returncode == 0 and not state.exists(),
            "code %s err %r" % (closed_mailpit.returncode, closed_mailpit.stderr),
        )

        # an Elasticsearch access: owl's tls answer becomes the access's CA file and name
        es_grant = dict(created["grant"], engine="ELASTICSEARCH", roleName="owl-es-reader-0a1b2c3d",
                        targetDatabase=None, targetLabel="search", endpoint="SERVICE", targetPort=9200)
        owl.create_body = {"grant": es_grant, "credentials": SEALED,
                           "tls": {"serverName": ES_NAME, "caCertificate": PLACEHOLDER_CA}}
        es_run = run(["open"], env, '{"targetType":"INFRA_SERVICE","targetId":"%s","level":"READ",'
                                    '"reason":"look"}' % GRANT)
        out, err = es_run.stdout.decode(), es_run.stderr.decode()
        opened_es = json.loads(out) if es_run.returncode == 0 and out else {}
        es_file = state / "es.json"
        es_access = json.loads(es_file.read_text()) if es_file.is_file() else {}
        failed += not check(
            "an Elasticsearch access writes the key, the CA and the name, and prints none of the key",
            es_run.returncode == 0 and opened_es.get("serverName") == ES_NAME
            and opened_es.get("url") == "https://%s:%s/" % (ES_NAME, opened_es.get("localPort"))
            and "owl_es.py" in opened_es.get("connect", "") and opened_es.get("clientFound") is True
            and PASSWORD not in out + err and TUNNEL not in out + err and TOKEN not in out + err
            and es_access.get("apiKey") == PASSWORD and (state / "ca.pem").is_file()
            and (windows or stat.S_IMODE(es_file.stat().st_mode) == 0o600),
            "code %s stdout %r stderr %r" % (es_run.returncode, out, err),
        )
        closed_es = run(["close", GRANT], env)
        failed += not check(
            "closing the Elasticsearch access removes its key files",
            closed_es.returncode == 0 and not state.exists(),
            "code %s err %r" % (closed_es.returncode, closed_es.stderr),
        )

        # owl answers a key without TLS details (its Kubernetes integration off): nothing could check the cluster
        owl.create_body = {"grant": es_grant, "credentials": SEALED, "tls": {"serverName": ES_NAME,
                                                                             "caCertificate": None}}
        owl.paths.clear()
        unchecked = run(["open"], env, '{"targetType":"INFRA_SERVICE","targetId":"%s","level":"READ",'
                                       '"reason":"look"}' % GRANT)
        failed += not check(
            "a key without an authority to check the cluster with is never kept: the access is closed again",
            unchecked.returncode != 0 and b"cannot be checked" in unchecked.stderr
            and any(path.endswith("/revoke") for path in owl.paths) and not state.exists()
            and PASSWORD.encode() not in unchecked.stdout + unchecked.stderr,
            "code %s err %r paths %r" % (unchecked.returncode, unchecked.stderr, owl.paths),
        )
    finally:
        owl.shutdown()
        shutil.rmtree(str(work), ignore_errors=True)
    if failed:
        print("%d db tunnel test(s) failed" % failed)
        return 1
    print("all db tunnel tests passed")
    return 0


if __name__ == "__main__":
    importlib.invalidate_caches()
    raise SystemExit(main())
