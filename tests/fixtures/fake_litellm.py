#!/usr/bin/env python3
"""Minimal stand-in for the LiteLLM proxy used by the test suite.

GET  /health/liveliness   -> 200
POST /v1/chat/completions -> OpenAI-shaped reply; content is the next string from
                             the --script JSON list (the last one repeats).
Every POST body is appended to --log as one JSON line.
"""

import argparse
import http.server
import json
import threading
from pathlib import Path


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--script", required=True)
    ap.add_argument("--log", required=True)
    ap.add_argument("--portfile", required=True)
    args = ap.parse_args()

    contents = json.loads(Path(args.script).read_text())
    state = {"i": 0}
    lock = threading.Lock()

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, obj):
            raw = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            if self.path.startswith("/health"):
                self._send(200, {"status": "ok"})
            else:
                self._send(404, {})

        def do_POST(self):
            n = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(n) or b"{}")
            with lock:
                with open(args.log, "a") as f:
                    f.write(json.dumps(body) + "\n")
                idx = min(state["i"], len(contents) - 1)
                state["i"] += 1
                content = contents[idx] if contents else "{}"
            self._send(200, {
                "model": body.get("model"),
                "choices": [{"message": {"role": "assistant", "content": content}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1},
            })

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    Path(args.portfile).write_text(str(srv.server_address[1]))
    srv.serve_forever()


if __name__ == "__main__":
    main()
