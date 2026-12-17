#!/usr/bin/env python3
"""Search and use an owl Elasticsearch through an open access.

`owl_db_tunnel.py open` opens an access to an Elasticsearch service: a local
port that leads to its HTTPS API, and a temporary API key. This script uses
both. Python 3.8 or newer, standard library only; run with -I. The key stays
in the access's own folder; nothing secret is printed.

  python3 -I owl_es.py <access-id> ping
  python3 -I owl_es.py <access-id> indices  [<pattern>]
  python3 -I owl_es.py <access-id> mapping  <index>
  python3 -I owl_es.py <access-id> count    <index> [<json query> | -]
  python3 -I owl_es.py <access-id> search   <index> [<json body> | -] [--size N]
  python3 -I owl_es.py <access-id> get      <index> <id>
  python3 -I owl_es.py <access-id> bulk     <file.ndjson | ->
  python3 -I owl_es.py <access-id> api      <GET|PUT|POST|DELETE|HEAD> </path> [<json body> | -]

The connection is TLS to the cluster itself, through the tunnel: the script
connects to 127.0.0.1 and checks the cluster's certificate against the
authority owl gave (the access's ca.pem) and the certificate's own name
(serverName, the cluster's Service). It never turns that check off. Answers
are JSON. `search` without a body matches everything; --size defaults to 10.
`bulk` sends newline-delimited JSON (Elasticsearch's _bulk format) as it is.

What the key may do is the access's level: READ searches and reads every
index; WRITE also indexes, updates and deletes documents; OWNER also creates
and deletes indices and changes their mappings and settings. No level reaches
the cluster's users, API keys, settings, snapshots or pipelines.
"""

import http.client
import json
import socket
import ssl
import sys
import urllib.parse
from pathlib import Path

# python3 -I does not put the script's directory on sys.path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import owl_db_tunnel  # noqa: E402

TIMEOUT_SECONDS = 60
MAX_ANSWER = 64 * 1024 * 1024
MAX_SIZE = 10000
METHODS = ("GET", "PUT", "POST", "DELETE", "HEAD")


def fail(message, code=1):
    owl_db_tunnel.fail(message, code)


def emit(payload):
    owl_db_tunnel.emit(payload)


# --- the access ----------------------------------------------------------------


def load_access(grant_id):
    """The access's Elasticsearch file, written by owl_db_tunnel.py open (readable only by this user)."""
    if not grant_id.replace("-", "").isalnum():
        fail("the first argument must be the access id that open printed")
    directory = owl_db_tunnel.state_dir() / grant_id
    path = directory / "es.json"
    if not path.is_file():
        fail("no open Elasticsearch access %s with a key on this computer. Open one with a level first "
             "(owl_db_tunnel.py open)." % grant_id)
    try:
        access = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        fail("%s cannot be read." % path)
    for key in ("host", "port", "serverName", "caFile", "apiKey"):
        if not access.get(key):
            fail("%s has no %s." % (path, key))
    if not owl_db_tunnel.bridge_alive(directory):
        fail("the local bridge of access %s is not running (the access ended, or the bridge stopped). "
             "Close it and open a new one." % grant_id)
    return access


# --- HTTPS to the cluster, through the local bridge -----------------------------


class BridgeConnection(http.client.HTTPSConnection):
    """HTTPS whose TCP goes to the local bridge while TLS checks the certificate against the cluster's name.

    http.client takes the host for the Host header and the certificate's name; connect() only replaces
    WHERE the socket goes. The context's check_hostname stays on, so a certificate that does not name
    serverName, or that the access's authority did not sign, ends the call before a byte of the key is sent.
    """

    def __init__(self, server_name, port, local_host, context, timeout):
        super().__init__(server_name, port, context=context, timeout=timeout)
        self.local_host = local_host

    def connect(self):
        sock = socket.create_connection((self.local_host, self.port), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


def tls_context(ca_file):
    """Trusts ONLY the access's authority; the name check and certificate verification stay on."""
    context = ssl.create_default_context(cafile=ca_file)
    context.check_hostname = True
    context.verify_mode = ssl.CERT_REQUIRED
    return context


def call(access, method, path, body=None, content_type="application/json"):
    """(status, parsed JSON or None). Authorization: ApiKey, no proxy (a direct socket), no redirect followed."""
    data = None
    headers = {"Accept": "application/json", "Authorization": "ApiKey " + access["apiKey"]}
    if body is not None:
        data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        headers["Content-Type"] = content_type
    connection = BridgeConnection(access["serverName"], int(access["port"]), access["host"],
                                  tls_context(access["caFile"]), TIMEOUT_SECONDS)
    try:
        try:
            connection.request(method, path, body=data, headers=headers)
            response = connection.getresponse()
            raw = response.read(MAX_ANSWER + 1) if method != "HEAD" else b""
        except ssl.SSLCertVerificationError as error:
            fail("the cluster's certificate did not verify against the access's authority and the name %s (%s). "
                 "Nothing was sent." % (access["serverName"], error.verify_message or "verification failed"))
        except ssl.SSLError as error:
            fail("TLS to the cluster failed (%s)." % (error.reason or error.__class__.__name__))
    finally:
        connection.close()
    return response.status, parse(raw)


def parse(data):
    if len(data) > MAX_ANSWER:
        fail("Elasticsearch sent an answer over %d bytes" % MAX_ANSWER)
    if not data:
        return None
    try:
        return json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return data.decode("utf-8", "replace")


def reason_of(parsed):
    """Elasticsearch's own "type: reason", at most 300 characters."""
    error = parsed.get("error") if isinstance(parsed, dict) else None
    if isinstance(error, dict):
        text = "%s: %s" % (error.get("type"), error.get("reason"))
    elif isinstance(error, str):
        text = error
    else:
        return None
    return text[:300]


def expect(answer, what, *statuses):
    status, parsed = answer
    if status in statuses:
        return parsed
    reason = reason_of(parsed)
    if status == 401:
        fail("Elasticsearch refused the API key (the access may have ended).")
    if status == 403:
        fail("the access's level does not allow this (%s): %s" % (what, reason or "HTTP 403"))
    fail("Elasticsearch refused to %s: HTTP %d%s" % (what, status, (" (%s)" % reason) if reason else ""))


# --- commands ------------------------------------------------------------------


def segment(value):
    """One path segment (an index name or a document id), every reserved character escaped."""
    if not value:
        fail("an index name or id cannot be empty")
    return urllib.parse.quote(value, safe="*,")


def json_argument(text, what):
    if text == "-":
        text = sys.stdin.read()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        fail("%s is not JSON" % what)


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


def cmd_ping(access):
    root = expect(call(access, "GET", "/"), "read the cluster", 200) or {}
    version = root.get("version") if isinstance(root.get("version"), dict) else {}
    return {"ok": True, "cluster": root.get("cluster_name"), "version": version.get("number"),
            "serverName": access["serverName"]}


def cmd_indices(access, args):
    if len(args) > 1:
        fail("indices takes at most one pattern")
    pattern = ("/" + segment(args[0])) if args else ""
    return expect(call(access, "GET", "/_cat/indices%s?format=json&h=index,health,status,docs.count,store.size"
                       "&s=index" % pattern), "list the indices", 200)


def cmd_search(access, args):
    values, rest = options(args, ("--size",))
    if len(rest) not in (1, 2):
        fail("search takes an index and an optional JSON body (- = stdin)")
    body = json_argument(rest[1], "the body") if len(rest) == 2 else {"query": {"match_all": {}}}
    if not isinstance(body, dict):
        fail("the search body must be a JSON object")
    if "--size" in values:
        size = values["--size"]
        if not size.isdigit() or int(size) > MAX_SIZE:
            fail("--size must be 0 to %d" % MAX_SIZE)
        body["size"] = int(size)
    body.setdefault("size", 10)
    return expect(call(access, "POST", "/%s/_search" % segment(rest[0]), body), "search", 200)


def cmd_count(access, args):
    if len(args) not in (1, 2):
        fail("count takes an index and an optional JSON query (- = stdin)")
    body = json_argument(args[1], "the query") if len(args) == 2 else None
    return expect(call(access, "POST", "/%s/_count" % segment(args[0]), body), "count", 200)


def cmd_bulk(access, args):
    if len(args) != 1:
        fail("bulk takes one file of newline-delimited JSON (- = stdin)")
    if args[0] == "-":
        data = sys.stdin.buffer.read()
    else:
        try:
            data = Path(args[0]).read_bytes()
        except OSError as error:
            fail("%s cannot be read (%s)" % (args[0], error.__class__.__name__))
    if not data.endswith(b"\n"):
        data += b"\n"
    answer = expect(call(access, "POST", "/_bulk", data, "application/x-ndjson"), "load in bulk", 200) or {}
    items = answer.get("items") if isinstance(answer.get("items"), list) else []
    failures = []
    for item in items:
        result = next(iter(item.values()), {}) if isinstance(item, dict) and item else {}
        if isinstance(result, dict) and result.get("error"):
            failures.append({"index": result.get("_index"), "id": result.get("_id"), "status": result.get("status"),
                             "error": reason_of(result)})
    return {"errors": bool(answer.get("errors")), "items": len(items), "took": answer.get("took"),
            "failures": failures[:20], "moreFailures": max(0, len(failures) - 20)}


def cmd_api(access, args):
    if len(args) not in (2, 3):
        fail("api takes a method, a path and an optional JSON body (- = stdin)")
    method, path = args[0].upper(), args[1]
    if method not in METHODS:
        fail("api takes %s" % ", ".join(METHODS))
    if not path.startswith("/") or path.startswith("//") or any(ch in path for ch in "\r\n "):
        fail("the path must start with / and hold no space (escape it)")
    body = json_argument(args[2], "the body") if len(args) == 3 else None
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
    try:
        if command == "ping":
            emit(cmd_ping(access))
        elif command == "indices":
            emit(cmd_indices(access, args))
        elif command == "mapping":
            if len(args) != 1:
                fail("mapping takes one index")
            emit(expect(call(access, "GET", "/%s/_mapping" % segment(args[0])), "read the mapping", 200))
        elif command == "count":
            emit(cmd_count(access, args))
        elif command == "search":
            emit(cmd_search(access, args))
        elif command == "get":
            if len(args) != 2:
                fail("get takes an index and a document id")
            emit(expect(call(access, "GET", "/%s/_doc/%s" % (segment(args[0]), segment(args[1]))),
                        "read the document", 200, 404))
        elif command == "bulk":
            emit(cmd_bulk(access, args))
        elif command == "api":
            emit(cmd_api(access, args))
        else:
            fail("unknown command %s (see --help)" % command)
    except OSError as error:
        fail("cannot reach Elasticsearch through the local bridge (%s)" % error.__class__.__name__)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv))
    except BrokenPipeError:
        raise SystemExit(1)
