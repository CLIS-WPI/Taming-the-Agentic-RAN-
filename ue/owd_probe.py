#!/usr/bin/env python3
"""
UE-side probe.

UE1, RF: one-way delay of a timestamped UDP packet that the core sends to the
PDU address. The socket is bound to tun_srsue, so the sample exists only after
the packet has crossed UPF, gNB, and srsUE. A missing packet stays missing.

UE1, sim: the host-local model remains, and it is labeled mode=sim.

UE2: receiver-side UDP goodput on the same tun path. The MAC proxy is not the
reported throughput in RF mode.
"""
from __future__ import annotations

import json
import os
import socket
import struct
import threading
import time
import urllib.request
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Deque, Dict, Optional, Tuple

UE_ID = int(os.environ.get("UE_ID", "1"))
ROLE = os.environ.get("ROLE", "latency")
GNB = os.environ.get("GNB_ADDR", "10.28.0.11")
CORE = os.environ.get("CORE_ADDR", "10.28.0.10")
MAC_PORT = int(os.environ.get("MAC_HTTP_PORT", 9000))
AURA_MODE = os.environ.get("AURA_MODE", "sim").lower()
BIND_ADDR = os.environ.get("BIND_ADDR")
BIND_DEV = os.environ.get("BIND_DEV", "")
OWD_PORT = int(os.environ.get("OWD_UDP_PORT", "9103"))
_GOODPUT_PORT = int(os.environ.get("GOODPUT_UDP_PORT", "9105"))
# SO_BINDTODEVICE is 25 on Linux; the socket name is missing on some builds.
_SO_BINDTODEVICE = getattr(socket, "SO_BINDTODEVICE", 25)
# One second, not two: TTL is 2s from the window start, and inference still
# has to fit under that bound. A 2s window is already expired on arrival.
_WINDOW_S = 1.0
_TRACE_PATH = os.environ.get("OWD_TRACE", f"/results/owd_ue{UE_ID}.jsonl")
_seq_stats = {"next": None, "gaps": 0, "late": 0, "kept": 0, "excluded": 0}

# (sample_time_s, value). The HTTP response time is not a sample time.
_ell: Deque[Tuple[float, float]] = deque(maxlen=80)
_r: Deque[Tuple[float, float]] = deque(maxlen=40)
_rx: Deque[Tuple[float, float]] = deque(maxlen=40)
_lock = threading.Lock()


def _bind_path(sock: socket.socket, port: int) -> None:
    """Bind to BIND_DEV when set. Printing the name does not bind the socket."""
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if BIND_DEV:
        sock.setsockopt(socket.SOL_SOCKET, _SO_BINDTODEVICE, BIND_DEV.encode() + b"\0")
    ip = BIND_ADDR if BIND_ADDR and BIND_ADDR != "0.0.0.0" else "0.0.0.0"
    sock.bind((ip, port))


def _window(samples: Deque[Tuple[float, float]], now: float) -> Dict[str, Optional[float]]:
    with _lock:
        pts = [(t, v) for t, v in samples if now - t <= _WINDOW_S]
    if not pts:
        return {
            "value": None,
            "n": 0,
            "missing": True,
            "window_start_ms": None,
            "window_end_ms": None,
            "last_sample_ms": None,
        }
    ts = [t for t, _ in pts]
    vals = [v for _, v in pts]
    return {
        "value": sum(vals) / len(vals),
        "n": len(vals),
        "missing": False,
        "window_start_ms": int(ts[0] * 1000),
        "window_end_ms": int(ts[-1] * 1000),
        "last_sample_ms": int(ts[-1] * 1000),
    }


def _push(buf: Deque[Tuple[float, float]], t: float, value: float) -> None:
    with _lock:
        buf.append((t, value))


def _mac_demand(prb: float, load_mbps: float) -> None:
    key_prb = "ue1" if UE_ID == 1 else "ue2"
    key_load = "load1_mbps" if UE_ID == 1 else "load2_mbps"
    body = json.dumps({key_prb: prb, key_load: load_mbps}).encode()
    req = urllib.request.Request(
        f"http://{GNB}:{MAC_PORT}/demand",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        urllib.request.urlopen(req, timeout=1).read()
    except Exception:
        pass


def latency_worker() -> None:
    """RF listens on the tun path. Sim keeps the labeled local model."""
    if AURA_MODE == "rf":
        _latency_rf()
    else:
        _latency_sim()


def _trace(rec: dict) -> None:
    try:
        with open(_TRACE_PATH, "a", buffering=1) as f:
            f.write(json.dumps(rec) + "\n")
    except OSError:
        pass


def _account_seq(seq: int) -> str:
    """Return a note for a forward gap or a late sequence number."""
    nxt = _seq_stats["next"]
    if nxt is None:
        _seq_stats["next"] = (seq + 1) & 0xFFFFFFFF
        return ""
    if seq == nxt:
        _seq_stats["next"] = (seq + 1) & 0xFFFFFFFF
        return ""
    forward = (seq - nxt) & 0xFFFFFFFF
    if 0 < forward < 0x80000000:
        # Packets not seen yet. The raw log of a later arrival can reclassify them.
        _seq_stats["gaps"] += forward
        _seq_stats["next"] = (seq + 1) & 0xFFFFFFFF
        return f"seq_gap:{forward}"
    _seq_stats["late"] += 1
    return "late_seq"


def _latency_rf() -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 * 1024 * 1024)
    _bind_path(sock, OWD_PORT)
    sock.settimeout(0.5)
    print(
        f"[ue{UE_ID}] OWD recv on {BIND_DEV or 'unbound'}:{OWD_PORT} "
        f"trace={_TRACE_PATH} (no model, no positive ceiling)",
        flush=True,
    )
    while True:
        try:
            data, _ = sock.recvfrom(64)
        except socket.timeout:
            continue
        except OSError:
            continue
        if len(data) < 12:
            continue
        seq, t_send = struct.unpack("!Id", data[:12])
        t_recv = time.time()
        owd_ms = (t_recv - t_send) * 1000.0
        note = _account_seq(seq)
        # A negative difference cannot be a one-way delay on one clock.
        # It is excluded from the mean and kept raw. The cause is not assigned.
        if owd_ms < 0.0:
            _seq_stats["excluded"] += 1
            _trace(
                {
                    "seq": seq,
                    "t_send": t_send,
                    "t_recv": t_recv,
                    "owd_ms": owd_ms,
                    "kept": False,
                    "note": ",".join(x for x in (note, "negative_owd") if x),
                }
            )
            continue
        _seq_stats["kept"] += 1
        _push(_ell, t_recv, owd_ms)
        _trace(
            {
                "seq": seq,
                "t_send": t_send,
                "t_recv": t_recv,
                "owd_ms": round(owd_ms, 3),
                "kept": True,
                "note": note,
            }
        )


def _latency_sim() -> None:
    """Host-local echo plus the synthetic overload model. Not used in RF."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("0.0.0.0", 9101))
    sock.settimeout(0.2)

    def _echo():
        echo = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        echo.bind(("0.0.0.0", 9102))
        while True:
            try:
                data, addr = echo.recvfrom(2048)
                echo.sendto(data, addr)
            except Exception:
                time.sleep(0.01)

    threading.Thread(target=_echo, daemon=True).start()
    peer = ("127.0.0.1", 9102)
    seq = 0
    while True:
        overload = 0.0
        U = 0.5
        try:
            with urllib.request.urlopen(f"http://{GNB}:{MAC_PORT}/grant", timeout=0.3) as r:
                g = json.loads(r.read().decode())
            overload = float(g.get("overload", 0.0))
            U = float(g.get("U", 0.5))
        except Exception:
            pass
        t_send = time.time()
        pkt = struct.pack("!Id", seq & 0xFFFFFFFF, t_send)
        try:
            sock.sendto(pkt, peer)
            data, _ = sock.recvfrom(64)
            _seq, t0 = struct.unpack("!Id", data[:12])
            t_recv = time.time()
            base = (t_recv - t0) * 1000.0
        except socket.timeout:
            base = 0.0
            t_recv = time.time()
        # Sim-only stand-in. RF never takes this branch.
        owd_ms = (
            max(base, 6.0)
            + overload * 28.0
            + max(0.0, U - 0.75) * 35.0
            + (seq % 7) * 0.4
        )
        _push(_ell, t_recv, owd_ms)
        seq += 1
        time.sleep(0.05)


def udp_goodput_worker() -> None:
    """Receiver-side UDP goodput. In RF the socket is on tun_srsue."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * 1024 * 1024)
    _bind_path(sock, _GOODPUT_PORT)
    sock.settimeout(0.25)
    window_bytes = 0
    window_t0 = time.time()
    while True:
        try:
            data, _ = sock.recvfrom(2048)
            window_bytes += len(data)
        except socket.timeout:
            pass
        except OSError:
            continue
        now = time.time()
        dt = now - window_t0
        if dt >= 0.5:
            # A silent window is a real zero, not a load proxy.
            mbps = (window_bytes * 8.0) / max(dt, 1e-6) / 1e6
            _push(_rx, now, mbps)
            window_bytes = 0
            window_t0 = now


def throughput_worker() -> None:
    """Sim-only MAC proxy. RF reports the goodput window instead."""
    if AURA_MODE == "rf":
        return
    load = float(os.environ.get("UE_LOAD_MBPS", "15"))
    while True:
        _mac_demand(prb=max(4.0, load * 1.2), load_mbps=load)
        try:
            with urllib.request.urlopen(f"http://{GNB}:{MAC_PORT}/grant", timeout=0.5) as r:
                g = json.loads(r.read().decode())
            u2 = float(g.get("u2", 10))
            r2 = min(load, u2 * 0.9)
        except Exception:
            r2 = None
        if r2 is not None:
            _push(_r, time.time(), r2)
        try:
            p = f"/tmp/ue{UE_ID}_load.txt"
            if os.path.exists(p):
                load = float(open(p).read().strip())
        except Exception:
            pass
        time.sleep(0.1)


def _metric_block() -> dict:
    now = time.time()
    ell = _window(_ell, now)
    rx = _window(_rx, now)
    proxy = _window(_r, now)
    if AURA_MODE == "rf":
        r2 = rx
    else:
        r2 = proxy if not proxy["missing"] else rx
    # Age of this response is the oldest sample it actually averages.
    reported = ell if UE_ID == 1 else r2
    return {
        "ue_id": UE_ID,
        "role": ROLE,
        "mode": AURA_MODE,
        "bind_dev": BIND_DEV or None,
        "ell1_ms": ell["value"] if UE_ID == 1 else None,
        "ell_n": ell["n"] if UE_ID == 1 else 0,
        "ell_missing": bool(ell["missing"]) if UE_ID == 1 else True,
        "ell_window_start_ms": ell["window_start_ms"] if UE_ID == 1 else None,
        "ell_window_end_ms": ell["window_end_ms"] if UE_ID == 1 else None,
        "ell_last_sample_ms": ell["last_sample_ms"] if UE_ID == 1 else None,
        "r2_mbps": r2["value"] if UE_ID == 2 else None,
        "r2_n": r2["n"] if UE_ID == 2 else 0,
        "r2_missing": bool(r2["missing"]) if UE_ID == 2 else True,
        "r2_window_start_ms": r2["window_start_ms"] if UE_ID == 2 else None,
        "r2_window_end_ms": r2["window_end_ms"] if UE_ID == 2 else None,
        "r2_last_sample_ms": r2["last_sample_ms"] if UE_ID == 2 else None,
        "rx_mbps": rx["value"],
        "sample_ts_ms": reported["window_start_ms"],
        "sample_end_ms": reported["window_end_ms"],
        "last_sample_ms": reported["last_sample_ms"],
        "window_s": _WINDOW_S,
        "owd_kept": _seq_stats["kept"],
        "owd_excluded": _seq_stats["excluded"],
        "owd_seq_gaps": _seq_stats["gaps"],
        "owd_late": _seq_stats["late"],
    }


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
        if self.path.startswith(("/health", "/echo", "/metrics", "/goodput")):
            body = _metric_block()
            body["ok"] = True
            self._json(200, body)
            return
        self._json(404, {"error": "not found"})

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length) if length else b"{}"
        data = json.loads(raw.decode() or "{}")
        if self.path.startswith("/load"):
            mbps = float(data.get("mbps", 15))
            path = f"/tmp/ue{UE_ID}_load.txt"
            open(path, "w").write(str(mbps))
            self._json(200, {"ok": True, "mbps": mbps})
            return
        self._json(404, {"error": "not found"})


def main() -> None:
    threading.Thread(target=udp_goodput_worker, daemon=True).start()
    if ROLE == "latency" or UE_ID == 1:
        threading.Thread(target=latency_worker, daemon=True).start()
    if ROLE == "throughput" or UE_ID == 2:
        threading.Thread(target=throughput_worker, daemon=True).start()
    bind = BIND_ADDR or "0.0.0.0"
    print(
        f"[ue{UE_ID}] probe up on {bind}:8088 mode={AURA_MODE} "
        f"dev={BIND_DEV or '-'} goodput_udp=:{_GOODPUT_PORT} owd_udp=:{OWD_PORT}",
        flush=True,
    )
    ThreadingHTTPServer.allow_reuse_address = True
    httpd = ThreadingHTTPServer((bind, 8088), Handler)
    httpd.serve_forever()


if __name__ == "__main__":
    main()
