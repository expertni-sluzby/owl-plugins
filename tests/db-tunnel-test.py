#!/usr/bin/env python3
"""The database tunnel script: it opens owl's seal, and its own output has no secret."""

import json
import os
import stat
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import owl_seal  # noqa: E402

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


def check(name, ok, detail):
    print(("ok   " if ok else "FAIL ") + name)
    if not ok:
        print("      " + detail)
    return ok


class Owl(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(length)
        self.server.paths.append(self.path)
        self.server.auth_ok.append(self.headers.get("Authorization") == "Bearer " + TOKEN)
        if self.path.endswith("/revoke"):
            body = b'{"status":"ENDED"}'
        else:
            body = json.dumps(self.server.create_body).encode()
        self.send_response(201 if self.path == "/api/database-access" else 200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def serve(create_body):
    server = ThreadingHTTPServer(("127.0.0.1", 0), Owl)
    server.paths = []
    server.auth_ok = []
    server.create_body = create_body
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


def run(args, env, stdin=""):
    return subprocess.run(
        [sys.executable, "-I", str(SCRIPT), *args],
        input=stdin.encode(),
        capture_output=True,
        env=env,
        timeout=15,
    )


def base_env(url, path, state, system_path=False):
    env = os.environ.copy()
    for name in (
        "OWL_CONFIG_URL", "OWL_CONFIG_TOKEN",
        "CLAUDE_PLUGIN_OPTION_OWL_URL", "CLAUDE_PLUGIN_OPTION_OWL_TOKEN",
    ):
        env.pop(name, None)
    # The fake websocat is a Python program. Its shebang needs python3, which a
    # PATH of only the fake directory does not have. The missing-websocat case
    # keeps the empty directory so a real websocat elsewhere is not used.
    env["PATH"] = path + (os.pathsep + "/usr/bin:/bin" if system_path else "")
    env["OWL_URL"] = url
    env["OWL_TOKEN"] = TOKEN
    env["OWL_TUNNEL_STATE_DIR"] = state
    env["PYTHONPATH"] = str(ROOT / "scripts")
    return env


def main():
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

    work = Path(os.environ.get("TMPDIR", "/tmp")) / "owl-db-tunnel-test"
    if work.exists():
        subprocess.run(["rm", "-rf", str(work)], check=True)
    bindir = work / "bin"
    state = work / "state"
    bindir.mkdir(parents=True)
    fake = bindir / "websocat"
    argv_file = work / "argv"
    fake.write_text(
        "#!/usr/bin/env python3\n"
        "import os, sys, time\n"
        "if '--version' in sys.argv:\n"
        "    print('websocat 1.14.0')\n"
        "    raise SystemExit(0)\n"
        "open(os.environ['OWL_TEST_ARGV'], 'w').write('\\n'.join(sys.argv))\n"
        "time.sleep(30)\n"
    )
    fake.chmod(0o755)
    empty = work / "empty"
    empty.mkdir()

    created = {
        "grant": {
            "id": GRANT,
            "engine": "POSTGRES",
            "roleName": "owl_reader",
            "targetDatabase": "app",
            "level": "READ",
            "expiresAt": "2026-12-14T18:00:00Z",
            "targetLabel": "app database",
            "tunnelPath": "/api/database-access/%s/tunnel" % GRANT,
        },
        "credentials": SEALED,
    }
    owl = serve(created)
    url = "http://127.0.0.1:%d" % owl.server_address[1]
    env = base_env(url, str(bindir), str(state), system_path=True)
    env["OWL_TEST_ARGV"] = str(argv_file)

    missing = run(["open"], base_env(url, str(empty), str(state)), '{"targetType":"APP_INSTANCE","targetId":"%s","level":"READ","reason":"look"}' % GRANT)
    failed += not check(
        "a missing websocat is reported with the pinned build and owl is not called",
        missing.returncode == 2 and b"33a80fcbf2313e3c6e816ddafec333c1a04cc34464d4ba4970d938275775a12f" in missing.stderr
        and b"v1.14.0" in missing.stderr and owl.paths == [],
        "code %s stderr %r paths %s" % (missing.returncode, missing.stderr, owl.paths),
    )

    opened_run = run(
        ["open"], env,
        '{"targetType":"APP_INSTANCE","targetId":"%s","level":"READ","ttlMinutes":60,"reason":"look"}' % GRANT,
    )
    stdout = opened_run.stdout.decode()
    stderr = opened_run.stderr.decode()
    answer = json.loads(stdout) if opened_run.returncode == 0 and stdout else {}
    password_file = state / GRANT / "password"
    argv = argv_file.read_text() if argv_file.exists() else ""
    failed += not check(
        "open starts the bridge and prints no tunnel token and no password",
        opened_run.returncode == 0 and answer.get("grantId") == GRANT and answer.get("localPort")
        and TUNNEL not in stdout and PASSWORD not in stdout and TUNNEL not in stderr and PASSWORD not in stderr
        and TUNNEL in argv and password_file.is_file() and PASSWORD in password_file.read_text()
        and stat.S_IMODE(password_file.stat().st_mode) == 0o600
        and all(owl.auth_ok),
        "code %s stdout %r stderr %r" % (opened_run.returncode, stdout, stderr),
    )

    closed = run(["close", GRANT], env)
    failed += not check(
        "close revokes the access and does not print the secrets",
        closed.returncode == 0 and any(path.endswith("/revoke") for path in owl.paths)
        and TUNNEL not in closed.stdout.decode() and PASSWORD not in closed.stdout.decode()
        and not password_file.exists(),
        "code %s stdout %r paths %s" % (closed.returncode, closed.stdout, owl.paths),
    )

    owl.create_body = {"grant": created["grant"], "tunnelToken": "LEAKED-TOKEN", "rolePassword": PASSWORD}
    owl.paths.clear()
    leaked = run(["open"], env, '{"targetType":"APP_INSTANCE","targetId":"%s","reason":"look"}' % GRANT)
    failed += not check(
        "a cleartext answer is refused and the token is not repeated",
        leaked.returncode == 1 and b"LEAKED-TOKEN" not in leaked.stdout and b"LEAKED-TOKEN" not in leaked.stderr
        and any(path.endswith("/revoke") for path in owl.paths),
        "code %s stdout %r stderr %r paths %s" % (leaked.returncode, leaked.stdout, leaked.stderr, owl.paths),
    )

    owl.shutdown()
    subprocess.run(["rm", "-rf", str(work)], check=False)
    if failed:
        print("%d db tunnel test(s) failed" % failed)
        return 1
    print("all db tunnel tests passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
