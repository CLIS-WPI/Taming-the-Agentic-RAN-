#!/usr/bin/env python3
import json
import urllib.request
import sys

try:
    with urllib.request.urlopen("http://127.0.0.1:8088/health", timeout=2) as r:
        data = json.loads(r.read().decode())
    sys.exit(0 if data.get("ok") else 1)
except Exception:
    sys.exit(1)
