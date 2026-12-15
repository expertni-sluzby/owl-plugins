#!/usr/bin/env python3
"""Read and write the files of an owl Garage (S3) storage through an open access.

`owl_db_tunnel.py open` opens an access to a Garage service: a local port that
leads to the storage's S3 API, and a temporary access key. This script uses
both. Python 3.8 or newer, standard library only; run with -I. The secret key
stays in the access's own folder; nothing secret is printed.

  python3 -I owl_s3.py <access-id> buckets
  python3 -I owl_s3.py <access-id> ls [<prefix> | s3://<bucket>/<prefix>] [--max N]
  python3 -I owl_s3.py <access-id> get <key> [<local file> | -]
  python3 -I owl_s3.py <access-id> put <local file | -> <key>
  python3 -I owl_s3.py <access-id> rm <key>
  python3 -I owl_s3.py <access-id> head <key>

A <key> is an object of the storage's own bucket (the one named after the
service), or s3://<bucket>/<key> for another bucket the access may use. `get`
without a local file saves into the current folder under the key's last part;
`-` writes the bytes to stdout. `put -` reads stdin. Every other answer is JSON.

What the key may do is the access's level: READ reads, WRITE also writes and
deletes, OWNER also changes bucket settings. No level creates a bucket.
"""

import datetime
import hashlib
import hmac
import http.client
import json
import os
import sys
import urllib.parse
import xml.etree.ElementTree as ElementTree
from pathlib import Path

# python3 -I does not put the script's directory on sys.path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import owl_db_tunnel  # noqa: E402

EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()
CHUNK = 1024 * 1024
TIMEOUT_SECONDS = 60
S3_NS = "{http://s3.amazonaws.com/doc/2006-03-01/}"


def fail(message, code=1):
    owl_db_tunnel.fail(message, code)


def emit(payload):
    owl_db_tunnel.emit(payload)


# --- the access ----------------------------------------------------------------


def load_access(grant_id):
    """The access's S3 file, written by owl_db_tunnel.py open (readable only by this user)."""
    if not grant_id.replace("-", "").isalnum():
        fail("the first argument must be the access id that open printed")
    directory = owl_db_tunnel.state_dir() / grant_id
    path = directory / "s3.json"
    if not path.is_file():
        fail("no open storage access %s on this computer. Open one first (owl_db_tunnel.py open)." % grant_id)
    try:
        access = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        fail("%s cannot be read." % path)
    for key in ("host", "port", "region", "accessKeyId", "secretAccessKey"):
        if not access.get(key):
            fail("%s has no %s." % (path, key))
    if not owl_db_tunnel.bridge_alive(directory):
        fail("the local bridge of access %s is not running (the access ended, or the bridge stopped). "
             "Close it and open a new one." % grant_id)
    return access


def split_target(access, value, allow_empty_key=False):
    """(bucket, key) of a value: s3://bucket/key, or a key of the access's own bucket."""
    if value is None:
        value = ""
    if value.startswith("s3://"):
        rest = value[len("s3://"):]
        bucket, _, key = rest.partition("/")
        if not bucket:
            fail("%s names no bucket" % value)
    else:
        bucket = access.get("bucket")
        key = value
        if not bucket:
            fail("this access has no bucket of its own; write s3://<bucket>/<key>")
    if not key and not allow_empty_key:
        fail("name the object's key")
    return bucket, key


# --- signature version 4 ---------------------------------------------------------


def _quote(value, safe):
    return urllib.parse.quote(value, safe=safe)


def _sign(key, message):
    return hmac.new(key, message.encode("utf-8"), hashlib.sha256).digest()


def signed_headers(access, method, path, query, payload_hash, extra=None, now=None):
    """The request's headers, with Authorization (AWS SigV4, service s3, path-style)."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    day = now.strftime("%Y%m%d")
    host = access["host"] if not access.get("port") else "%s:%d" % (access["host"], int(access["port"]))
    headers = {"host": host, "x-amz-content-sha256": payload_hash, "x-amz-date": amz_date}
    for name, value in (extra or {}).items():
        headers[name.lower()] = value
    names = sorted(headers)
    canonical_headers = "".join("%s:%s\n" % (name, str(headers[name]).strip()) for name in names)
    signed = ";".join(names)
    canonical_query = "&".join(
        "%s=%s" % (_quote(k, "-_.~"), _quote(v, "-_.~")) for k, v in sorted(query.items()))
    canonical = "\n".join([method, path, canonical_query, canonical_headers, signed, payload_hash])
    scope = "%s/%s/s3/aws4_request" % (day, access["region"])
    to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical.encode()).hexdigest()])
    key = _sign(("AWS4" + access["secretAccessKey"]).encode("utf-8"), day)
    key = _sign(key, access["region"])
    key = _sign(key, "s3")
    key = _sign(key, "aws4_request")
    signature = hmac.new(key, to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    headers["authorization"] = "AWS4-HMAC-SHA256 Credential=%s/%s, SignedHeaders=%s, Signature=%s" % (
        access["accessKeyId"], scope, signed, signature)
    return headers


def object_path(bucket, key=""):
    path = "/" + _quote(bucket, "-_.~")
    if key:
        path += "/" + _quote(key, "-_.~/")
    return path


def request(access, method, bucket, key="", query=None, body=None, payload_hash=EMPTY_SHA256, length=None):
    """One S3 request; returns (status, headers, response). The caller reads and closes the response."""
    query = query or {}
    path = object_path(bucket, key) if bucket else "/"
    extra = {}
    if length is not None:
        extra["content-length"] = str(length)
    headers = signed_headers(access, method, path, query, payload_hash, extra)
    target = path + ("?" + "&".join("%s=%s" % (_quote(k, "-_.~"), _quote(v, "-_.~"))
                                    for k, v in sorted(query.items())) if query else "")
    connection = http.client.HTTPConnection(access["host"], int(access["port"]), timeout=TIMEOUT_SECONDS)
    try:
        connection.putrequest(method, target, skip_host=True, skip_accept_encoding=True)
        for name, value in headers.items():
            connection.putheader(name, value)
        connection.endheaders()
        if body is not None:
            while True:
                chunk = body.read(CHUNK)
                if not chunk:
                    break
                connection.send(chunk)
        response = connection.getresponse()
    except (OSError, http.client.HTTPException) as error:
        connection.close()
        fail("the storage did not answer through the tunnel (%s). Is the access still open?"
             % error.__class__.__name__)
    return response.status, response, connection


def error_text(response):
    """S3's error code and message — never the request's signature or key."""
    try:
        data = response.read(65536)
        root = ElementTree.fromstring(data)
        code = root.findtext("Code") or ""
        message = root.findtext("Message") or ""
        return ("%s: %s" % (code, message)).strip(": ") or "HTTP %d" % response.status
    except (ElementTree.ParseError, OSError, ValueError):
        return "HTTP %d" % response.status


def refused(response, what):
    text = error_text(response)
    hint = ""
    if response.status == 403:
        hint = " The access's level does not allow this, or the access has ended."
    fail("the storage refused to %s: %s.%s" % (what, text, hint))


def _find(node, name):
    found = node.find(S3_NS + name)
    return found if found is not None else node.find(name)


def _findall(node, name):
    return node.findall(S3_NS + name) or node.findall(name)


def _text(node, name):
    found = _find(node, name)
    return found.text if found is not None and found.text is not None else ""


# --- commands --------------------------------------------------------------------


def cmd_buckets(access):
    status, response, connection = request(access, "GET", "")
    try:
        if status != 200:
            refused(response, "list the buckets")
        root = ElementTree.fromstring(response.read())
    finally:
        connection.close()
    buckets = _find(root, "Buckets")
    names = [_text(item, "Name") for item in _findall(buckets, "Bucket")] if buckets is not None else []
    emit([{"bucket": name, "own": name == access.get("bucket")} for name in names])


def cmd_ls(access, args):
    limit = 1000
    rest = []
    index = 0
    while index < len(args):
        if args[index] == "--max" and index + 1 < len(args):
            try:
                limit = max(1, int(args[index + 1]))
            except ValueError:
                fail("--max needs a number")
            index += 2
            continue
        rest.append(args[index])
        index += 1
    bucket, prefix = split_target(access, rest[0] if rest else "", allow_empty_key=True)
    objects = []
    token = None
    truncated = False
    while True:
        query = {"list-type": "2", "max-keys": str(min(1000, limit - len(objects)))}
        if prefix:
            query["prefix"] = prefix
        if token:
            query["continuation-token"] = token
        status, response, connection = request(access, "GET", bucket, query=query)
        try:
            if status != 200:
                refused(response, "list %s" % bucket)
            root = ElementTree.fromstring(response.read())
        finally:
            connection.close()
        for item in _findall(root, "Contents"):
            size = _text(item, "Size")
            objects.append({"key": _text(item, "Key"), "size": int(size) if size.isdigit() else size,
                            "lastModified": _text(item, "LastModified")})
        more = _text(root, "IsTruncated") == "true"
        token = _text(root, "NextContinuationToken")
        if not more or not token:
            break
        if len(objects) >= limit:
            truncated = True
            break
    emit({"bucket": bucket, "prefix": prefix, "objects": objects, "truncated": truncated})


def cmd_get(access, args):
    if not args:
        fail("get needs the object's key")
    bucket, key = split_target(access, args[0])
    destination = args[1] if len(args) > 1 else Path(key).name
    if not destination:
        fail("name the local file to save into")
    status, response, connection = request(access, "GET", bucket, key)
    try:
        if status != 200:
            refused(response, "read %s/%s" % (bucket, key))
        written = 0
        if destination == "-":
            out = sys.stdout.buffer
            while True:
                chunk = response.read(CHUNK)
                if not chunk:
                    break
                out.write(chunk)
                written += len(chunk)
            out.flush()
            return
        target = Path(destination)
        if target.is_dir():
            target = target / Path(key).name
        partial = target.with_name(target.name + ".part")
        with open(str(partial), "wb") as out:
            while True:
                chunk = response.read(CHUNK)
                if not chunk:
                    break
                out.write(chunk)
                written += len(chunk)
        os.replace(str(partial), str(target))
    finally:
        connection.close()
    emit({"bucket": bucket, "key": key, "savedTo": str(target), "bytes": written})


def cmd_put(access, args):
    if len(args) != 2:
        fail("put needs a local file (or -) and the object's key")
    source, value = args
    bucket, key = split_target(access, value)
    if source == "-":
        data = sys.stdin.buffer.read()
        digest = hashlib.sha256(data).hexdigest()
        length = len(data)
        import io
        body = io.BytesIO(data)
    else:
        path = Path(source)
        if not path.is_file():
            fail("%s is not a file" % source)
        sha = hashlib.sha256()
        with open(str(path), "rb") as handle:
            while True:
                chunk = handle.read(CHUNK)
                if not chunk:
                    break
                sha.update(chunk)
        digest = sha.hexdigest()
        length = path.stat().st_size
        body = open(str(path), "rb")
    try:
        status, response, connection = request(access, "PUT", bucket, key, body=body, payload_hash=digest,
                                               length=length)
        try:
            if status not in (200, 201):
                refused(response, "write %s/%s" % (bucket, key))
            response.read()
        finally:
            connection.close()
    finally:
        body.close()
    emit({"bucket": bucket, "key": key, "bytes": length, "sha256": digest})


def cmd_rm(access, args):
    if len(args) != 1:
        fail("rm needs the object's key")
    bucket, key = split_target(access, args[0])
    status, response, connection = request(access, "DELETE", bucket, key)
    try:
        if status not in (200, 204):
            refused(response, "delete %s/%s" % (bucket, key))
        response.read()
    finally:
        connection.close()
    emit({"bucket": bucket, "key": key, "deleted": True})


def cmd_head(access, args):
    if len(args) != 1:
        fail("head needs the object's key")
    bucket, key = split_target(access, args[0])
    status, response, connection = request(access, "HEAD", bucket, key)
    try:
        response.read()
        if status == 404:
            emit({"bucket": bucket, "key": key, "exists": False})
            return
        if status != 200:
            fail("the storage refused to read %s/%s: HTTP %d" % (bucket, key, status))
        length = response.getheader("Content-Length")
        emit({"bucket": bucket, "key": key, "exists": True,
              "size": int(length) if length and length.isdigit() else length,
              "contentType": response.getheader("Content-Type"),
              "lastModified": response.getheader("Last-Modified")})
    finally:
        connection.close()


COMMANDS = {"ls": cmd_ls, "get": cmd_get, "put": cmd_put, "rm": cmd_rm, "head": cmd_head}


def main(argv):
    argv = owl_db_tunnel.take_plugin_data(argv)
    if len(argv) < 3 or argv[1] in ("-h", "--help"):
        sys.stderr.write(__doc__)
        return 0 if len(argv) > 1 and argv[1] in ("-h", "--help") else 1
    access = load_access(argv[1])
    command, args = argv[2], argv[3:]
    if command == "buckets":
        cmd_buckets(access)
    elif command in COMMANDS:
        COMMANDS[command](access, args)
    else:
        fail("unknown command %s (buckets, ls, get, put, rm, head)" % command)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv))
    except BrokenPipeError:
        raise SystemExit(1)
