"""A tiny stand-in for owl's POST /api/manifest/validate, for tests/hook-test.sh only.

Usage: python3 -I stub_owl.py <port> <received-file>

- token owl_pat_test_401 -> 401, owl_pat_test_403 -> 403, owl_pat_test_500 -> 500
- a body whose content contains the word INVALID -> a 200 answer with valid false and two errors
- anything else -> a 200 answer with valid true
The content it received is written to <received-file>, so the test can compare it.
"""
import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

PORT = int(sys.argv[1])
RECEIVED = sys.argv[2]


class Handler(BaseHTTPRequestHandler):
    def _send(self, status, body=None):
        data = b"" if body is None else json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        if self.path != "/api/manifest/validate":
            self._send(404)
            return
        auth = self.headers.get("Authorization", "")
        for code in (401, 403, 500):
            if auth == "Bearer owl_pat_test_%d" % code:
                self._send(code)
                return
        if not auth.startswith("Bearer owl_pat_"):
            self._send(401)
            return
        length = int(self.headers.get("Content-Length", "0"))
        try:
            content = json.loads(self.rfile.read(length))["content"]
        except Exception:
            self._send(400)
            return
        with open(RECEIVED, "w", encoding="utf-8") as f:
            f.write(content)
        if "INVALID" in content:
            self._send(200, {
                "valid": False,
                "errors": [
                    {"path": "/spec/apps/0/port", "line": 9, "message": "port is required unless exposure is none."},
                    {"path": "", "line": None, "message": "a whole-file problem."},
                ],
                "summary": None,
                "onboardingStartable": True,
                "platformRefusal": None,
            })
            return
        self._send(200, {
            "valid": True,
            "errors": [],
            "summary": {"project": "shop", "apps": ["shop-api"], "services": [], "stack": None,
                        "secrets": 0, "gaps": []},
            "onboardingStartable": True,
            "platformRefusal": None,
        })

    def log_message(self, *args):
        pass


HTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
