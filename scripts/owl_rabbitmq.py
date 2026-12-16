#!/usr/bin/env python3
"""Look at and use an owl RabbitMQ through an open access.

`owl_db_tunnel.py open` opens an access to a RabbitMQ service: a local port
that leads to its web management and HTTP API ("endpoint":"MANAGEMENT") or to
its AMQP port (the default), and a temporary RabbitMQ user. This script uses
both. Python 3.8 or newer, standard library only; run with -I. The password
stays in the access's own folder; nothing secret is printed.

  python3 -I owl_rabbitmq.py <access-id> ping
  python3 -I owl_rabbitmq.py <access-id> queues    [--vhost V]
  python3 -I owl_rabbitmq.py <access-id> exchanges [--vhost V]
  python3 -I owl_rabbitmq.py <access-id> bindings  [--vhost V]
  python3 -I owl_rabbitmq.py <access-id> vhosts
  python3 -I owl_rabbitmq.py <access-id> peek    <queue> [--vhost V] [--count N]
  python3 -I owl_rabbitmq.py <access-id> publish <exchange> <routing-key> <payload | -> [--vhost V]
  python3 -I owl_rabbitmq.py <access-id> purge   <queue> [--vhost V]
  python3 -I owl_rabbitmq.py <access-id> api     <GET|PUT|POST|DELETE> </api/...> [<json body> | -]

`ping` works on both endpoints (on AMQP it checks that a broker answers the
protocol header, without logging in); every other command needs the web
management endpoint. --vhost defaults to "/". `peek` gets messages and PUTS
THEM BACK (they come back marked redelivered, at the head of the queue);
RabbitMQ has no read that leaves a queue untouched. `publish` with the
exchange "" sends to the default exchange (the routing key is the queue's
name). Answers are JSON.

What the user may do is the access's level: READ sees queues, exchanges,
bindings and message counts, never a message; WRITE also peeks, publishes,
purges and binds; OWNER also declares and deletes queues and exchanges (api).
No level reaches the broker's users, policies or definitions.
"""

import base64
import json
import socket
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

# python3 -I does not put the script's directory on sys.path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import owl_db_tunnel  # noqa: E402

TIMEOUT_SECONDS = 30
MAX_ANSWER = 64 * 1024 * 1024
MAX_PEEK = 100
QUEUE_COLUMNS = "vhost,name,type,state,messages,messages_ready,messages_unacknowledged,consumers"
EXCHANGE_COLUMNS = "vhost,name,type,durable,auto_delete,internal"
AMQP_HEADER = b"AMQP\x00\x00\x09\x01"


def fail(message, code=1):
    owl_db_tunnel.fail(message, code)


def emit(payload):
    owl_db_tunnel.emit(payload)


# --- the access ----------------------------------------------------------------


def load_access(grant_id):
    """The access's RabbitMQ file, written by owl_db_tunnel.py open (readable only by this user)."""
    if not grant_id.replace("-", "").isalnum():
        fail("the first argument must be the access id that open printed")
    directory = owl_db_tunnel.state_dir() / grant_id
    path = directory / "rabbitmq.json"
    if not path.is_file():
        fail("no open RabbitMQ access %s with a user on this computer. Open one with a level first "
             "(owl_db_tunnel.py open)." % grant_id)
    try:
        access = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        fail("%s cannot be read." % path)
    for key in ("host", "port", "user", "password", "endpoint"):
        if not access.get(key):
            fail("%s has no %s." % (path, key))
    if not owl_db_tunnel.bridge_alive(directory):
        fail("the local bridge of access %s is not running (the access ended, or the bridge stopped). "
             "Close it and open a new one." % grant_id)
    return access


# --- the management HTTP API ---------------------------------------------------


def segment(value):
    """One path segment, every reserved character escaped ("/" → %2F, the default virtual host)."""
    return urllib.parse.quote(value, safe="")


def call(access, method, path, body=None):
    """(status, parsed JSON or None). Basic authentication as the access's user, no proxy, no redirect."""
    url = "http://%s:%d%s" % (access["host"], int(access["port"]), path)
    data = None
    # "*/*": RabbitMQ answers JSON anyway, and refuses application/json (406) on a call without a body (purge)
    headers = {"Accept": "*/*"}
    if body is not None:
        data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    login = "%s:%s" % (access["user"], access["password"])
    headers["Authorization"] = "Basic " + base64.b64encode(login.encode("utf-8")).decode("ascii")
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)
    try:
        with opener.open(request, timeout=TIMEOUT_SECONDS) as response:
            return response.status, parse(response.read(MAX_ANSWER + 1))
    except urllib.error.HTTPError as error:
        return error.code, parse(error.read(MAX_ANSWER + 1))


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def parse(data):
    if len(data) > MAX_ANSWER:
        fail("RabbitMQ sent an answer over %d bytes" % MAX_ANSWER)
    if not data:
        return None
    try:
        return json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None


def expect(answer, what, *statuses):
    status, parsed = answer
    if status in statuses:
        return parsed
    reason = parsed.get("reason") if isinstance(parsed, dict) else None
    # RabbitMQ answers 401 both to a failed login (reason "Not_Authorized") and to a level that
    # does not allow the call ("ACCESS_REFUSED - …", "Access refused.", "Not administrator user")
    if status == 401 and (not isinstance(reason, str) or reason == "Not_Authorized"):
        fail("RabbitMQ refused the login (the access may have ended).")
    if status in (401, 403):
        fail("the access's level does not allow this (%s): %s" % (what, reason or "HTTP %d" % status))
    fail("RabbitMQ refused to %s: HTTP %d%s" % (what, status, (" (%s)" % reason) if isinstance(reason, str) else ""))


def management_only(access):
    if access["endpoint"] != "MANAGEMENT":
        fail("this access leads to RabbitMQ's AMQP port; only ping works there. Open an access with "
             "\"endpoint\":\"MANAGEMENT\" for this command, or use your own AMQP client.")


def amqp_ping(access):
    """Sends the AMQP 0-9-1 protocol header and reads the broker's first frame (Connection.Start)."""
    try:
        with socket.create_connection((access["host"], int(access["port"])), timeout=10) as sock:
            sock.sendall(AMQP_HEADER)
            head = sock.recv(7)
    except OSError as error:
        fail("cannot reach RabbitMQ through the local bridge (%s)" % error.__class__.__name__)
    # a method frame (type 1) on channel 0 is Connection.Start; anything else is no AMQP 0-9-1 broker
    if len(head) < 7 or head[0] != 1 or head[1:3] != b"\x00\x00":
        fail("the port did not answer as an AMQP 0-9-1 broker")
    return {"ok": True, "endpoint": "SERVICE", "note": "a broker answered; the login is checked by your client"}


# --- commands ------------------------------------------------------------------


def options(args, names):
    """(values by option, positional arguments); every option takes one value."""
    values = {}
    rest = []
    index = 0
    while index < len(args):
        if args[index] in names:
            if index + 1 >= len(args):
                fail("%s needs a value" % args[index])
            values[args[index]] = args[index + 1]
            index += 2
        else:
            rest.append(args[index])
            index += 1
    return values, rest


def vhost_path(values):
    return segment(values.get("--vhost", "/"))


def cmd_list(access, kind, args):
    values, rest = options(args, ("--vhost",))
    if rest:
        fail("%s takes only --vhost" % kind)
    columns = {"queues": QUEUE_COLUMNS, "exchanges": EXCHANGE_COLUMNS}.get(kind)
    path = "/api/%s/%s" % (kind, vhost_path(values))
    if columns:
        path += "?columns=" + columns
    return expect(call(access, "GET", path), "list the " + kind, 200)


def cmd_peek(access, args):
    values, rest = options(args, ("--vhost", "--count"))
    if len(rest) != 1:
        fail("peek takes one queue name")
    count = values.get("--count", "1")
    if not count.isdigit() or not 1 <= int(count) <= MAX_PEEK:
        fail("--count must be 1 to %d" % MAX_PEEK)
    body = {"count": int(count), "ackmode": "ack_requeue_true", "encoding": "auto", "truncate": 50000}
    return expect(call(access, "POST", "/api/queues/%s/%s/get" % (vhost_path(values), segment(rest[0])), body),
                  "get messages", 200)


def cmd_publish(access, args):
    values, rest = options(args, ("--vhost",))
    if len(rest) != 3:
        fail("publish takes an exchange (\"\" = the default), a routing key and a payload (- = stdin)")
    exchange, routing_key, payload = rest
    if payload == "-":
        payload = sys.stdin.buffer.read().decode("utf-8", "replace")
    body = {"properties": {}, "routing_key": routing_key, "payload": payload, "payload_encoding": "string"}
    path = "/api/exchanges/%s/%s/publish" % (vhost_path(values), segment(exchange or "amq.default"))
    return expect(call(access, "POST", path, body), "publish", 200)


def cmd_purge(access, args):
    values, rest = options(args, ("--vhost",))
    if len(rest) != 1:
        fail("purge takes one queue name")
    expect(call(access, "DELETE", "/api/queues/%s/%s/contents" % (vhost_path(values), segment(rest[0]))),
           "purge the queue", 204)
    return {"purged": rest[0]}


def cmd_api(access, args):
    if len(args) not in (2, 3):
        fail("api takes a method, a path under /api/ and an optional JSON body (- = stdin)")
    method, path = args[0].upper(), args[1]
    if method not in ("GET", "PUT", "POST", "DELETE"):
        fail("api takes GET, PUT, POST or DELETE")
    if not path.startswith("/api/") or "\r" in path or "\n" in path or " " in path:
        fail("the path must start with /api/ (escape the default virtual host / as %2F)")
    body = None
    if len(args) == 3:
        text = sys.stdin.read() if args[2] == "-" else args[2]
        try:
            body = json.loads(text)
        except json.JSONDecodeError:
            fail("the body is not JSON")
    status, parsed = call(access, method, path, body)
    if status >= 400:
        expect((status, parsed), "%s %s" % (method, path))
    return {"status": status, "answer": parsed}


def main(argv):
    argv = owl_db_tunnel.take_plugin_data(argv)
    if len(argv) < 3 or argv[1] in ("-h", "--help"):
        sys.stderr.write(__doc__)
        return 0 if len(argv) > 1 and argv[1] in ("-h", "--help") else 1
    access = load_access(argv[1])
    command, args = argv[2], argv[3:]
    if command == "ping" and access["endpoint"] != "MANAGEMENT":
        emit(amqp_ping(access))
        return 0
    management_only(access)
    try:
        if command == "ping":
            whoami = expect(call(access, "GET", "/api/whoami"), "log in", 200)
            emit({"ok": True, "endpoint": "MANAGEMENT", "user": (whoami or {}).get("name"),
                  "tags": (whoami or {}).get("tags")})
        elif command in ("queues", "exchanges", "bindings"):
            emit(cmd_list(access, command, args))
        elif command == "vhosts":
            emit(expect(call(access, "GET", "/api/vhosts?columns=name"), "list the virtual hosts", 200))
        elif command == "peek":
            emit(cmd_peek(access, args))
        elif command == "publish":
            emit(cmd_publish(access, args))
        elif command == "purge":
            emit(cmd_purge(access, args))
        elif command == "api":
            emit(cmd_api(access, args))
        else:
            fail("unknown command %s (see --help)" % command)
    except (urllib.error.URLError, OSError) as error:
        fail("cannot reach RabbitMQ through the local bridge (%s)" % error.__class__.__name__)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv))
    except BrokenPipeError:
        raise SystemExit(1)
