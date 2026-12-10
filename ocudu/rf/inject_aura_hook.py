#!/usr/bin/env python3
"""Inject AURA quota hook into OCUDU inter_slice_scheduler during Docker build."""
from __future__ import annotations

import pathlib
import re
import sys

ROOT = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else ".")
SCHED_CPP = ROOT / "lib/scheduler/slicing/inter_slice_scheduler.cpp"
CMAKE = ROOT / "lib/scheduler/CMakeLists.txt"
AURA_DIR = ROOT / "lib/scheduler/aura"


def main() -> None:
    text = SCHED_CPP.read_text()
    if "aura_quota_bridge.h" not in text:
        text = text.replace(
            '#include "inter_slice_scheduler.h"\n',
            '#include "inter_slice_scheduler.h"\n#include "../aura/aura_quota_bridge.h"\n',
            1,
        )

    # Cap max_rbs_candidate for downlink using AURA quotas.
    needle = "const unsigned max_rbs_candidate = std::min(rb_lims.stop() - rb_count, rem_rbs);"
    if "aura::reload_quota_if_needed" not in text:
        if needle not in text:
            # Newer spelling without const
            needle2 = "unsigned max_rbs_candidate = std::min(rb_lims.stop() - rb_count, rem_rbs);"
            if needle2 in text:
                needle = needle2
            else:
                raise SystemExit("could not find max_rbs_candidate assignment to patch")
        replacement = """unsigned max_rbs_candidate = std::min(rb_lims.stop() - rb_count, rem_rbs);
    // AURA v2 hard PRB quotas + cell cap C
    if constexpr (IsDownlink) {
      aura::reload_quota_if_needed();
      const auto aq = aura::current_quota();
      const unsigned slice_idx = chosen_slice.inst.id.value();
      const unsigned qi = (slice_idx <= 1) ? static_cast<unsigned>(aq.q1_eff)
                                           : static_cast<unsigned>(aq.q2_eff);
      const unsigned rem_qi = (qi > rb_count) ? (qi - rb_count) : 0U;
      const unsigned rem_cap =
          (static_cast<unsigned>(aq.C) > nof_used_rbs) ? (static_cast<unsigned>(aq.C) - nof_used_rbs) : 0U;
      max_rbs_candidate = std::min(max_rbs_candidate, rem_qi);
      max_rbs_candidate = std::min(max_rbs_candidate, rem_cap);
      aura::note_candidate(slice_idx, max_rbs_candidate);
      aura::flush_grants_if_due();
    }"""
        text = text.replace(needle, replacement, 1)

    # Instrument store_grant path via post-process if present
    SCHED_CPP.write_text(text)
    print(f"[inject] patched {SCHED_CPP}")

    cmake = CMAKE.read_text()
    if "aura/aura_quota_bridge.cpp" not in cmake:
        cmake = cmake.replace(
            "slicing/inter_slice_scheduler.cpp\n",
            "slicing/inter_slice_scheduler.cpp\n        aura/aura_quota_bridge.cpp\n",
            1,
        )
        CMAKE.write_text(cmake)
        print(f"[inject] patched {CMAKE}")

    AURA_DIR.mkdir(parents=True, exist_ok=True)
    print("[inject] ok")


if __name__ == "__main__":
    main()
