#!/usr/bin/env python3
"""
Headless GNU Radio 2-UE ZMQ broker (srsRAN Project multi_ue_scenario topology).

DL: REQ←gNB:2000 → throttle → pathloss → REP→UE1:2100, UE2:2200
UL: REQ←UE1:2101, UE2:2201 → pathloss → add → REP→gNB:2001
"""
from __future__ import annotations

import os
import signal
import time

from gnuradio import blocks, gr, zeromq


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


class MultiUeBroker(gr.top_block):
    def __init__(self) -> None:
        gr.top_block.__init__(self, "aura_multi_ue_broker")

        samp_rate = float(_env("SAMP_RATE", "11520000"))
        slow = float(_env("SLOW_DOWN_RATIO", "1"))
        hwm = int(_env("ZMQ_HWM", "10"))
        timeout = int(_env("ZMQ_TIMEOUT", "100"))
        pl1 = float(_env("UE1_PATHLOSS_DB", "0"))
        pl2 = float(_env("UE2_PATHLOSS_DB", "0"))
        g1 = 10 ** (-pl1 / 20.0)
        g2 = 10 ** (-pl2 / 20.0)

        gnb = _env("GNB_HOST", "10.28.0.11")
        ue1 = _env("UE1_HOST", "10.28.0.21")
        ue2 = _env("UE2_HOST", "10.28.0.22")
        # Bind all REP sinks on all interfaces so UEs/gNB in other containers connect.
        bind = _env("BIND_HOST", "0.0.0.0")

        # --- Downlink ---
        self.dl_src = zeromq.req_source(
            gr.sizeof_gr_complex, 1, f"tcp://{gnb}:2000", timeout, False, hwm
        )
        self.throttle = blocks.throttle(
            gr.sizeof_gr_complex, samp_rate / max(slow, 1e-6), True
        )
        self.dl_pl_ue1 = blocks.multiply_const_cc(g1)
        self.dl_pl_ue2 = blocks.multiply_const_cc(g2)
        self.dl_ue1 = zeromq.rep_sink(
            gr.sizeof_gr_complex, 1, f"tcp://{bind}:2100", timeout, False, hwm
        )
        self.dl_ue2 = zeromq.rep_sink(
            gr.sizeof_gr_complex, 1, f"tcp://{bind}:2200", timeout, False, hwm
        )

        self.connect(self.dl_src, self.throttle)
        self.connect(self.throttle, self.dl_pl_ue1, self.dl_ue1)
        self.connect(self.throttle, self.dl_pl_ue2, self.dl_ue2)

        # --- Uplink ---
        self.ul_ue1 = zeromq.req_source(
            gr.sizeof_gr_complex, 1, f"tcp://{ue1}:2101", timeout, False, hwm
        )
        self.ul_ue2 = zeromq.req_source(
            gr.sizeof_gr_complex, 1, f"tcp://{ue2}:2201", timeout, False, hwm
        )
        self.ul_pl_ue1 = blocks.multiply_const_cc(g1)
        self.ul_pl_ue2 = blocks.multiply_const_cc(g2)
        self.ul_add = blocks.add_cc(1)
        self.ul_gnb = zeromq.rep_sink(
            gr.sizeof_gr_complex, 1, f"tcp://{bind}:2001", timeout, False, hwm
        )

        self.connect(self.ul_ue1, self.ul_pl_ue1, (self.ul_add, 0))
        self.connect(self.ul_ue2, self.ul_pl_ue2, (self.ul_add, 1))
        self.connect(self.ul_add, self.ul_gnb)

        print(
            f"[gr-broker] samp_rate={samp_rate} slow={slow} "
            f"pathloss_db=({pl1},{pl2}) gNB={gnb} UE1={ue1} UE2={ue2}",
            flush=True,
        )


def main() -> None:
    # Wait briefly so gNB/UE TX REP sockets exist (docs: start GR last).
    delay = float(_env("START_DELAY_S", "3"))
    if delay > 0:
        print(f"[gr-broker] waiting {delay}s for gNB/UE TX binds…", flush=True)
        time.sleep(delay)

    tb = MultiUeBroker()

    def _stop(*_a):
        print("[gr-broker] stopping", flush=True)
        tb.stop()
        tb.wait()
        raise SystemExit(0)

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)

    tb.start()
    print("[gr-broker] running", flush=True)
    try:
        while True:
            time.sleep(3600)
    finally:
        tb.stop()
        tb.wait()


if __name__ == "__main__":
    main()
