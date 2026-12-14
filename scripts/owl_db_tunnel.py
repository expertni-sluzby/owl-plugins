#!/usr/bin/env python3
"""Open, use and close a temporary database tunnel on this computer.

owl returns the tunnel token and the temporary password sealed to the personal
API token. This script opens the seal here, starts websocat, and prints only
the local port, the account and a connect command. The password stays in a
file of mode 0600. Nothing secret is written to stdout or stderr.

The address and the token are the same three pairs scripts/owl_mcp.py uses.
Run with python3 -I. Standard library only.

  python3 -I scripts/owl_db_tunnel.py targets --application-id <uuid>
  python3 -I scripts/owl_db_tunnel.py targets --service-id <uuid>
  python3 -I scripts/owl_db_tunnel.py open < request.json
  python3 -I scripts/owl_db_tunnel.py status
  python3 -I scripts/owl_db_tunnel.py close <grant-id>

request.json is either an application or service target:

  {"targetType":"APP_INSTANCE","targetId":"<uuid>","level":"READ","ttlMinutes":60,"reason":"..."}

or a component of the project's own chart (tunnel only, no level):

  {"appInstanceId":"<uuid>","chartComponentId":"<uuid>","ttlMinutes":60,"reason":"..."}

websocat 1.14 or newer must already be on PATH. This script does not download
it. A token limited to selected applications cannot call these paths: owl's
address does not name the application.
"""

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

# python3 -I does not put the script's directory on sys.path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import owl_mcp  # noqa: E402
import owl_seal  # noqa: E402

WEBSOCAT_VERSION = (1, 14, 0)
WEBSOCAT_TAG = "v1.14.0"
WEBSOCAT_BASE = "https://github.com/vi/websocat/releases/download/" + WEBSOCAT_TAG + "/"
# SHA-256 of the file at that tag. linux-arm64 is the websocat_max build: the
# plain aarch64 linux file is not in the 1.14.0 release.
WEBSOCAT_FILES = {
    "linux-x64": (
        "websocat.x86_64-unknown-linux-musl",
        "33a80fcbf2313e3c6e816ddafec333c1a04cc34464d4ba4970d938275775a12f",
    ),
    "linux-arm64": (
        "websocat_max.aarch64-unknown-linux-musl",
        "7b554537b7b046caf598a0db4ee95016e4d2899595c71a403d73ff5ad9f0cbed",
    ),
    "windows": (
        "websocat.x86_64-pc-windows-gnu.exe",
        "9cc7c12b0457b209a8c5c511fc9ca092b88fd806dc3e914259385f6643279311",
    ),
    "macos-arm64": (
        "websocat.aarch64-apple-darwin",
        "2c84822203a57dfbf13c39dd8f3d792c5e693fa69c7b7adfa739fda4fc41207b",
    ),
    "macos-x64": (
        "websocat.x86_64-apple-darwin",
        "ef7d6e913dd38e2ae100cd12de6e0d93a7ed4e3155f839ae7be2d6bce774bc1d",
    ),
}
DEFAULT_PORTS = {"POSTGRES": 15432, "MYSQL": 13306, "MSSQL": 11433}


def fail(message, code=1):
    sys.stderr.write("owl: %s\n" % message)
    raise SystemExit(code)


def emit(payload):
    sys.stdout.write(json.dumps(payload, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def state_dir():
    override = os.environ.get("OWL_TUNNEL_STATE_DIR")
    if override:
        path = Path(override)
    else:
        runtime = os.environ.get("XDG_RUNTIME_DIR")
        path = Path(runtime) / "owl-db-tunnels" if runtime else Path.home() / ".local" / "state" / "owl" / "db-tunnels"
    path.mkdir(parents=True, mode=0o700, exist_ok=True)
    os.chmod(path, 0o700)
    return path


def platform_key():
    system = sys.platform
    machine = os.uname().machine.lower() if hasattr(os, "uname") else ""
    if system.startswith("win"):
        return "windows"
    if system == "darwin":
        return "macos-arm64" if machine in ("arm64", "aarch64") else "macos-x64"
    if machine in ("aarch64", "arm64"):
        return "linux-arm64"
    return "linux-x64"


def install_message():
    name, digest = WEBSOCAT_FILES[platform_key()]
    url = WEBSOCAT_BASE + name
    if platform_key() == "windows":
        command = "Invoke-WebRequest -Uri %s -OutFile websocat.exe" % url
    else:
        command = "curl -fsSL -o websocat %s\necho '%s  websocat' | sha256sum -c\nchmod +x websocat\nmkdir -p ~/.local/bin && mv websocat ~/.local/bin/" % (
            url, digest)
    return (
        "websocat %d.%d or newer is not on PATH. It is not downloaded from here. "
        "After you agree, install this pinned build and check the sum:\n%s"
        % (WEBSOCAT_VERSION[0], WEBSOCAT_VERSION[1], command)
    )


def websocat_program():
    found = shutil.which("websocat")
    if not found:
        fail(install_message(), 2)
    try:
        done = subprocess.run([found, "--version"], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        fail(install_message(), 2)
    text = (done.stdout or "") + (done.stderr or "")
    numbers = []
    for part in text.replace(",", " ").split():
        piece = part.split("-", 1)[0]
        if piece and piece[0].isdigit():
            numbers = [int(item) for item in piece.split(".") if item.isdigit()]
            break
    if tuple(numbers + [0, 0, 0])[:3] < WEBSOCAT_VERSION:
        fail(install_message(), 2)
    return found


def session():
    url, token = owl_mcp.credentials()
    if not url or not token:
        fail(
            "no address and token. In Claude Code set them with /plugin configure "
            "owl@owl-plugins. Otherwise export OWL_URL and OWL_TOKEN."
        )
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
    return "owl answered HTTP %d" % status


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
    query = "applicationId=" + application if application else "infraServiceId=" + service
    status, parsed = request_owl(opener, "GET", url + "/api/database-access/targets?" + query, token, None)
    if status != 200 or not isinstance(parsed, list):
        fail(owl_message(status, parsed))
    emit(parsed)


def pgpass_field(value):
    return value.replace("\\", "\\\\").replace(":", "\\:")


def shell_quote(value):
    return "'" + value.replace("'", "'\\''") + "'"


def free_port(engine):
    start = DEFAULT_PORTS.get(engine, 15432)
    for port in range(start, start + 50):
        with socket.socket() as probe:
            try:
                probe.bind(("127.0.0.1", port))
            except OSError:
                continue
            return port
    fail("no free local port from %d" % start)


def tunnel_url(base, path):
    lower = base.lower()
    if lower.startswith("https://"):
        scheme = "wss://" + base[len("https://"):]
    else:
        # http is accepted only for this machine's loopback (owl_mcp.endpoint).
        # The tunnel then uses the matching non-TLS scheme, the same rule as owl's own UI.
        scheme = "ws://" + base[len("http://"):]  # nosemgrep: javascript.lang.security.detect-insecure-websocket.detect-insecure-websocket
    return scheme + (path if path.startswith("/") else "/" + path)


def write_private(path, text, mode):
    path.write_text(text)
    os.chmod(path, mode)


def connect_command(directory, engine, port, database, user, password):
    if password and (not user or "\n" in password or "\r" in password):
        fail("owl's sealed password cannot be stored for the client")
    if not password:
        account = user or "<your-database-user>"
        database = database or "<database>"
        if engine == "MYSQL":
            return "mysql -h 127.0.0.1 -P %d -u %s -p %s" % (port, account, database), None
        if engine == "MSSQL":
            return "sqlcmd -S tcp:127.0.0.1,%d -U %s -C -d %s" % (port, account, database), None
        return 'psql "host=127.0.0.1 port=%d dbname=%s user=%s sslmode=require"' % (
            port, database, account), None
    secret = directory / "password"
    if engine == "POSTGRES":
        pg_database = database or "*"
        shown = database or "<database>"
        line = "%s:%d:%s:%s:%s\n" % (
            "127.0.0.1", port, pgpass_field(pg_database), pgpass_field(user), pgpass_field(password))
        write_private(secret, line, 0o600)
        command = "PGPASSFILE=%s psql \"host=127.0.0.1 port=%d dbname=%s user=%s sslmode=require\"" % (
            shell_quote(str(secret)), port, shown, user)
        return command, secret
    if engine == "MYSQL":
        lines = ["[client]", "protocol=TCP", "host=127.0.0.1", "port=%d" % port, "user=%s" % user,
                 "password=%s" % password]
        if database:
            lines.append("database=%s" % database)
        write_private(secret, "\n".join(lines) + "\n", 0o600)
        command = "mysql --defaults-extra-file=%s" % shell_quote(str(secret))
        return command, secret
    database_arg = (" -d " + shell_quote(database)) if database else ""
    script = "#!/bin/sh\nexport SQLCMDPASSWORD=%s\nexec sqlcmd -S tcp:127.0.0.1,%d -U %s -C%s \"$@\"\n" % (
        shell_quote(password), port, shell_quote(user), database_arg)
    write_private(secret, script, 0o700)
    return str(secret), secret


def revoke(opener, url, token, grant_id):
    status, parsed = request_owl(
        opener, "POST", url + "/api/database-access/" + grant_id + "/revoke", token, {})
    return status, parsed


def open_access():
    try:
        requested = json.load(sys.stdin)
    except json.JSONDecodeError:
        fail("the request on stdin is not JSON")
    if not isinstance(requested, dict):
        fail("the request on stdin must be an object")
    program = websocat_program()
    url, token, opener = session()
    if requested.get("chartComponentId") and requested.get("appInstanceId"):
        path = "/api/database-access/chart-components"
        body = {
            "appInstanceId": requested["appInstanceId"],
            "chartComponentId": requested["chartComponentId"],
            "reason": requested.get("reason"),
        }
        if requested.get("ttlMinutes") is not None:
            body["ttlMinutes"] = requested["ttlMinutes"]
    else:
        path = "/api/database-access"
        body = {
            "targetType": requested.get("targetType"),
            "targetId": requested.get("targetId"),
            "reason": requested.get("reason"),
        }
        if requested.get("level"):
            body["level"] = requested["level"]
        if requested.get("ttlMinutes") is not None:
            body["ttlMinutes"] = requested["ttlMinutes"]
    status, parsed = request_owl(opener, "POST", url + path, token, body)
    if status not in (200, 201) or not isinstance(parsed, dict):
        fail(owl_message(status, parsed))
    grant = parsed.get("grant") if isinstance(parsed.get("grant"), dict) else {}
    grant_id = grant.get("id")
    if not isinstance(grant_id, str):
        fail("owl's answer had no access id")
    credentials = parsed.get("credentials")
    clear = parsed.get("tunnelToken")
    if not isinstance(credentials, dict):
        if isinstance(clear, str):
            revoke(opener, url, token, grant_id)
        fail("this owl did not seal the credentials. The access was closed. Open it in owl's web interface.")
    try:
        opened = owl_seal.open_credentials(token, grant_id, credentials)
    except ValueError as error:
        revoke(opener, url, token, grant_id)
        fail("%s. The access was closed." % error)
    engine = grant.get("engine") or "POSTGRES"
    port = free_port(engine)
    endpoint = tunnel_url(url, grant.get("tunnelPath") or ("/api/database-access/%s/tunnel" % grant_id))
    directory = state_dir() / grant_id
    directory.mkdir(mode=0o700)
    os.chmod(directory, 0o700)
    log_path = directory / "bridge.log"
    log_file = open(log_path, "ab")
    try:
        process = subprocess.Popen(
            [program, "--binary", "-E", "-H", "Authorization: Bearer " + opened["tunnelToken"],
             "tcp-l:127.0.0.1:%d" % port, endpoint],
            stdin=subprocess.DEVNULL,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    except OSError as error:
        log_file.close()
        revoke(opener, url, token, grant_id)
        fail("the bridge did not start (%s). The access was closed." % error.__class__.__name__)
    time.sleep(0.3)
    if process.poll() is not None:
        log_file.close()
        revoke(opener, url, token, grant_id)
        fail("the bridge exited at once. The access was closed. See %s" % log_path)
    log_file.close()
    user = grant.get("roleName") if isinstance(grant.get("roleName"), str) else None
    database = grant.get("targetDatabase") if isinstance(grant.get("targetDatabase"), str) else None
    command, secret = connect_command(
        directory, engine, port, database, user, opened["rolePassword"])
    record = {
        "grantId": grant_id,
        "pid": process.pid,
        "localPort": port,
        "engine": engine,
        "database": database,
        "user": user,
        "level": grant.get("level"),
        "expiresAt": grant.get("expiresAt"),
        "targetLabel": grant.get("targetLabel"),
        "connect": command,
        "passwordFile": str(secret) if secret else None,
    }
    write_private(directory / "state.json", json.dumps(record) + "\n", 0o600)
    public = {key: record[key] for key in record if key != "passwordFile"}
    public["note"] = (
        "The password is not in this output. Run connect as printed. "
        "When finished, close this access."
    )
    emit(public)


def read_state(grant_id):
    path = state_dir() / grant_id / "state.json"
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return None


def stop_bridge(record):
    pid = record.get("pid") if isinstance(record, dict) else None
    if not isinstance(pid, int):
        return False
    try:
        os.killpg(pid, signal.SIGTERM)
    except (OSError, ProcessLookupError):
        return False
    return True


def remove_local(grant_id):
    directory = state_dir() / grant_id
    if not directory.is_dir():
        return
    for child in directory.iterdir():
        try:
            child.unlink()
        except OSError:
            pass
    try:
        directory.rmdir()
    except OSError:
        pass


def close_access(args):
    if len(args) != 1:
        fail("close needs the access id")
    grant_id = args[0]
    record = read_state(grant_id)
    url, token, opener = session()
    status, parsed = revoke(opener, url, token, grant_id)
    stopped = stop_bridge(record) if record else False
    remove_local(grant_id)
    if status not in (200, 204):
        fail(owl_message(status, parsed) + (". The local bridge was stopped." if stopped else "."))
    emit({"grantId": grant_id, "closed": True, "bridgeStopped": stopped})


def show_status():
    directory = state_dir()
    rows = []
    for child in sorted(directory.iterdir()):
        record = read_state(child.name)
        if not record:
            continue
        pid = record.get("pid")
        alive = False
        if isinstance(pid, int):
            try:
                os.kill(pid, 0)
                alive = True
            except OSError:
                alive = False
        rows.append({
            "grantId": record.get("grantId"),
            "localPort": record.get("localPort"),
            "engine": record.get("engine"),
            "targetLabel": record.get("targetLabel"),
            "expiresAt": record.get("expiresAt"),
            "user": record.get("user"),
            "bridgeRunning": alive,
            "connect": record.get("connect"),
        })
    emit(rows)


def main(argv):
    if len(argv) < 2 or argv[1] in ("-h", "--help"):
        sys.stderr.write(__doc__)
        return 0 if len(argv) > 1 else 1
    command, args = argv[1], argv[2:]
    if command == "targets":
        targets(args)
    elif command == "open":
        open_access()
    elif command == "close":
        close_access(args)
    elif command == "status":
        show_status()
    else:
        fail("unknown command %s" % command)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv))
    except BrokenPipeError:
        raise SystemExit(1)
