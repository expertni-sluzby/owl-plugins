#!/usr/bin/env python3
"""Send commands to an owl Redis through an open access.

`owl_db_tunnel.py open` opens an access to a Redis service: a local port that
leads to Redis, and a temporary Redis user. This script uses both. Python 3.8
or newer, standard library only; run with -I. The password stays in the
access's own folder; nothing secret is printed.

  python3 -I owl_redis.py <access-id> [--db N] [--raw] <COMMAND> [<argument> ...]
  python3 -I owl_redis.py <access-id> [--db N] scan [--match <pattern>] [--type <type>] [--max N]

One Redis command per call; its reply is printed as JSON (a value that is not
UTF-8 text as {"base64": "..."}). --raw writes a single string reply as bytes
to stdout instead (for a binary value: ... --raw GET <key> > file). One
argument may be `-`: it is read from stdin as bytes (SET <key> - < file).
--db N selects Redis database N first (database 0 otherwise). `scan` walks the
keys with SCAN (never KEYS) and prints at most --max of them (1000).

Commands that wait for pushes (SUBSCRIBE, PSUBSCRIBE, SSUBSCRIBE, MONITOR) are
refused: use redis-cli for those (owl_db_tunnel.py prints a redisCli wrapper).

What the user may do is the access's level: READ reads and scans, WRITE also
writes and deletes keys (no scripts, no FLUSHDB), OWNER every data command.
No level reaches the server's administration.
"""

import base64
import json
import socket
import sys
from pathlib import Path

# python3 -I does not put the script's directory on sys.path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import owl_db_tunnel  # noqa: E402

TIMEOUT_SECONDS = 60
MAX_LINE = 64 * 1024
MAX_BULK = 512 * 1024 * 1024
MAX_ARRAY = 1_000_000
MAX_DEPTH = 8
DEFAULT_SCAN_MAX = 1000
PUSH_COMMANDS = {"SUBSCRIBE", "PSUBSCRIBE", "SSUBSCRIBE", "MONITOR", "SYNC", "PSYNC"}


def fail(message, code=1):
    owl_db_tunnel.fail(message, code)


def emit(payload):
    owl_db_tunnel.emit(payload)


class RedisError(Exception):
    """An error reply (-ERR ..., -NOPERM ...)."""


# --- the access ----------------------------------------------------------------


def load_access(grant_id):
    """The access's Redis file, written by owl_db_tunnel.py open (readable only by this user)."""
    if not grant_id.replace("-", "").isalnum():
        fail("the first argument must be the access id that open printed")
    directory = owl_db_tunnel.state_dir() / grant_id
    path = directory / "redis.json"
    if not path.is_file():
        fail("no open Redis access %s with a user on this computer. Open one with a level first "
             "(owl_db_tunnel.py open)." % grant_id)
    try:
        access = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        fail("%s cannot be read." % path)
    for key in ("host", "port", "user", "password"):
        if not access.get(key):
            fail("%s has no %s." % (path, key))
    if not owl_db_tunnel.bridge_alive(directory):
        fail("the local bridge of access %s is not running (the access ended, or the bridge stopped). "
             "Close it and open a new one." % grant_id)
    return access


# --- RESP2 ---------------------------------------------------------------------


def encode(arguments):
    """One command as a RESP array of bulk strings; str is sent as UTF-8, bytes as they are."""
    parts = [b"*%d\r\n" % len(arguments)]
    for argument in arguments:
        data = argument if isinstance(argument, bytes) else str(argument).encode("utf-8")
        parts.append(b"$%d\r\n" % len(data))
        parts.append(data)
        parts.append(b"\r\n")
    return b"".join(parts)


class Connection:
    def __init__(self, host, port, timeout=TIMEOUT_SECONDS):
        self.sock = socket.create_connection((host, int(port)), timeout=timeout)
        self.reader = self.sock.makefile("rb")

    def close(self):
        try:
            self.reader.close()
        finally:
            self.sock.close()

    def call(self, *arguments):
        self.sock.sendall(encode(arguments))
        reply = self.read()
        if isinstance(reply, RedisError):
            raise reply
        return reply

    def line(self):
        data = self.reader.readline(MAX_LINE + 2)
        if not data:
            raise ConnectionError("Redis closed the connection")
        if not data.endswith(b"\r\n"):
            raise ConnectionError("Redis sent a line owl_redis.py does not read")
        return data[:-2]

    def read(self, depth=0):
        line = self.line()
        if not line:
            raise ConnectionError("Redis sent an empty reply")
        kind, rest = line[:1], line[1:]
        if kind == b"+":
            return rest
        if kind == b"-":
            return RedisError(rest.decode("utf-8", "replace"))
        if kind == b":":
            return number(rest)
        if kind == b"$":
            length = number(rest)
            if length < 0:
                return None
            if length > MAX_BULK:
                raise ConnectionError("Redis sent a value over %d bytes" % MAX_BULK)
            data = self.reader.read(length + 2)
            if len(data) != length + 2 or not data.endswith(b"\r\n"):
                raise ConnectionError("Redis sent a malformed value")
            return data[:-2]
        if kind == b"*":
            length = number(rest)
            if length < 0:
                return None
            if length > MAX_ARRAY or depth >= MAX_DEPTH:
                raise ConnectionError("Redis sent a reply owl_redis.py does not read")
            items = []
            for _ in range(length):
                item = self.read(depth + 1)
                # an error inside an array (EXEC) stays a value of the array
                items.append({"error": str(item)} if isinstance(item, RedisError) else item)
            return items
        raise ConnectionError("Redis sent a reply of an unknown type")


def number(data):
    try:
        return int(data)
    except ValueError:
        raise ConnectionError("Redis sent a number owl_redis.py does not read") from None


def connect(access, database):
    connection = Connection(access["host"], access["port"])
    try:
        connection.call("AUTH", access["user"], access["password"])
        if database is not None:
            connection.call("SELECT", str(database))
    except BaseException:
        connection.close()
        raise
    return connection


def to_json(value):
    """A reply as JSON: bytes as text when they are UTF-8, else {"base64": ...}."""
    if isinstance(value, bytes):
        try:
            return value.decode("utf-8")
        except UnicodeDecodeError:
            return {"base64": base64.b64encode(value).decode("ascii")}
    if isinstance(value, list):
        return [to_json(item) for item in value]
    return value


# --- commands ------------------------------------------------------------------


def parse_options(args):
    """(database or None, raw, rest)."""
    database = None
    raw = False
    while args and args[0].startswith("--"):
        option = args[0]
        if option == "--db":
            if len(args) < 2 or not args[1].isdigit():
                fail("--db needs a database number")
            database = int(args[1])
            args = args[2:]
        elif option == "--raw":
            raw = True
            args = args[1:]
        else:
            break
    return database, raw, args


def with_stdin(arguments):
    """The one `-` argument replaced by stdin's bytes."""
    if arguments.count("-") > 1:
        fail("only one argument may be - (stdin)")
    return [sys.stdin.buffer.read() if argument == "-" else argument for argument in arguments]


def cmd_scan(connection, args):
    match = None
    kind = None
    limit = DEFAULT_SCAN_MAX
    index = 0
    while index < len(args):
        option = args[index]
        if option in ("--match", "--type", "--max") and index + 1 < len(args):
            value = args[index + 1]
            if option == "--match":
                match = value
            elif option == "--type":
                kind = value
            else:
                if not value.isdigit() or int(value) < 1:
                    fail("--max needs a positive number")
                limit = int(value)
            index += 2
        else:
            fail("scan takes --match <pattern>, --type <type> and --max N")
    cursor = b"0"
    keys = []
    complete = False
    while len(keys) < limit:
        command = ["SCAN", cursor, "COUNT", "500"]
        if match is not None:
            command += ["MATCH", match]
        if kind is not None:
            command += ["TYPE", kind]
        reply = connection.call(*command)
        if not isinstance(reply, list) or len(reply) != 2 or not isinstance(reply[1], list):
            fail("Redis answered SCAN with something unexpected")
        cursor = reply[0]
        keys.extend(reply[1])
        if cursor == b"0":
            complete = True
            break
    emit({"keys": to_json(keys[:limit]), "count": min(len(keys), limit),
          "complete": complete and len(keys) <= limit})


def main(argv):
    argv = owl_db_tunnel.take_plugin_data(argv)
    if len(argv) < 3 or argv[1] in ("-h", "--help"):
        sys.stderr.write(__doc__)
        return 0 if len(argv) > 1 and argv[1] in ("-h", "--help") else 1
    access = load_access(argv[1])
    database, raw, args = parse_options(argv[2:])
    if not args:
        fail("name a Redis command (PING, GET <key>, ...) or scan")
    name = args[0].upper()
    if name in PUSH_COMMANDS:
        fail("%s waits for pushes and is not supported here; use redis-cli (the redisCli command that open "
             "printed)" % name)
    if name in ("AUTH", "HELLO", "QUIT", "RESET"):
        fail("%s is not needed: owl_redis.py logs in as the access's user by itself" % name)
    try:
        connection = connect(access, database)
    except RedisError as error:
        fail("Redis refused the login: %s" % error)
    except OSError as error:
        fail("cannot reach Redis through the local bridge (%s)" % error.__class__.__name__)
    try:
        if args[0] == "scan":
            cmd_scan(connection, args[1:])
            return 0
        reply = connection.call(*with_stdin(args))
    except RedisError as error:
        fail(str(error))
    except OSError as error:
        fail("the connection to Redis failed (%s)" % error.__class__.__name__)
    finally:
        connection.close()
    if raw:
        if not isinstance(reply, bytes):
            fail("--raw needs a single string reply")
        sys.stdout.buffer.write(reply)
        sys.stdout.buffer.flush()
        return 0
    emit(to_json(reply))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv))
    except BrokenPipeError:
        raise SystemExit(1)
