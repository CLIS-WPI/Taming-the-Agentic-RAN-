#!/usr/bin/env python3
"""Lightweight 5G SA Core/UPF stand-in with two DNNs and bidirectional echo checks."""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

UE1 = os.environ.get("UE1_ADDR", "10.28.0.21")
UE2 = os.environ.get("UE2_ADDR", "10.28.0.22")
DNN1 = os.environ.get("DNN1", "internet-urllc")
DNN2 = os.environ.get("DNN2", "internet-embb")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):  # noqa: N802
        return

    def _json(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        if self.path.startswith("/health"):
            self._json(
                200,
                {
                    "status": "ok",
                    "slices": [
                        {"ue": "UE1", "dnn": DNN1, "addr": UE1, "intent": "latency"},
                        {"ue": "UE2", "dnn": DNN2, "addr": UE2, "intent": "throughput"},
                    ],
                    "ts_ms": int(time.time() * 1000),
                },
            )
            return
        if self.path.startswith("/echo_check"):
            from urllib.parse import parse_qs, urlparse

            qs = parse_qs(urlparse(self.path).query)
            target = qs.get("target", [UE1])[0]
            ok, detail = False, ""
            try:
                with urllib.request.urlopen(f"http://{target}:8088/echo", timeout=2) as r:
                    detail = r.read().decode()
                    ok = '"echo"' in detail or '"ok"' in detail
            except Exception as exc:  # noqa: BLE001
                detail = str(exc)
            self._json(200, {"ok": ok, "target": target, "detail": detail})
            return
        self._json(404, {"error": "not found"})


def main():
    print(f"[core-5g] DNN1={DNN1}@{UE1} DNN2={DNN2}@{UE2}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", 8081), Handler).serve_forever()


if __name__ == "__main__":
    main()
