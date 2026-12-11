#!/usr/bin/env python3
"""Inject AURA quota hook into OCUDU inter_slice_scheduler during Docker build."""
from __future__ import annotations

import pathlib
import sys

ROOT = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else ".")
SCHED_CPP = ROOT / "lib/scheduler/slicing/inter_slice_scheduler.cpp"
CMAKE = ROOT / "lib/scheduler/CMakeLists.txt"
AURA_DIR = ROOT / "lib/scheduler/aura"


def main() -> None:
    text = SCHED_CPP.read_text()
    if "aura_quota_bridge.h" not in text:
        # Prefer relative include that matches in-tree layout after COPY.
        if '#include "inter_slice_scheduler.h"\n' in text:
            text = text.replace(
                '#include "inter_slice_scheduler.h"\n',
                '#include "inter_slice_scheduler.h"\n#include "../aura/aura_quota_bridge.h"\n',
                1,
            )
        else:
            raise SystemExit("could not find inter_slice_scheduler.h include")

    # Cap max_rbs_candidate for downlink using AURA quotas (hard PRB actuator).
    # OCUDU slice IDs: 0=SRB, 1=DEFAULT_DRB, 2+=configured NSSAI (YAML order).
    needle = "const unsigned max_rbs_candidate = std::min(rb_lims.stop() - rb_count, rem_rbs);"
    if "aura::reload_quota_if_needed" not in text:
        if needle not in text:
            needle2 = "unsigned max_rbs_candidate = std::min(rb_lims.stop() - rb_count, rem_rbs);"
            if needle2 in text:
                needle = needle2
            else:
                raise SystemExit("could not find max_rbs_candidate assignment to patch")
        replacement = """unsigned max_rbs_candidate = std::min(rb_lims.stop() - rb_count, rem_rbs);
    // AURA v2 hard PRB quotas + cell cap C.
    // OCUDU: 0=SRB, 1=DEFAULT_DRB, 2=first NSSAI→q1, 3+=second NSSAI→q2.
    if constexpr (IsDownlink) {
      const unsigned slice_idx = chosen_slice.inst.id.value();
      if (slice_idx >= 2U) {
        aura::reload_quota_if_needed();
        const auto aq = aura::current_quota();
        const unsigned qi = (slice_idx == 2U) ? static_cast<unsigned>(aq.q1_eff)
                                             : static_cast<unsigned>(aq.q2_eff);
        const unsigned rem_qi = (qi > rb_count) ? (qi - rb_count) : 0U;
        const unsigned rem_cap =
            (static_cast<unsigned>(aq.C) > nof_used_rbs) ? (static_cast<unsigned>(aq.C) - nof_used_rbs) : 0U;
        max_rbs_candidate = std::min(max_rbs_candidate, rem_qi);
        max_rbs_candidate = std::min(max_rbs_candidate, rem_cap);
        // Shrink rb_lims so downstream allocators see the hard cap.
        if (rb_lims.stop() > rb_count + max_rbs_candidate) {
          rb_lims = {rb_lims.start(), rb_count + max_rbs_candidate};
        }
        aura::note_candidate(slice_idx, max_rbs_candidate);
      }
      aura::flush_grants_if_due();
    }"""
        text = text.replace(needle, replacement, 1)

    # Also clamp DL rb_lims when a slice candidate is first built (new + old OCUDU APIs).
    marker = "AURA_CLAMP_RB_LIMS_MAX"
    if marker not in text:
        clamp_block = """
    // AURA_CLAMP_RB_LIMS_MAX
    {
      const unsigned slice_idx = slice->inst.id.value();
      if (slice_idx >= 2U) {
        aura::reload_quota_if_needed();
        const auto aq = aura::current_quota();
        const unsigned qi = (slice_idx == 2U) ? static_cast<unsigned>(aq.q1_eff)
                                             : static_cast<unsigned>(aq.q2_eff);
        if (rb_lims.stop() > qi) {
          rb_lims = {rb_lims.start(), qi};
        }
      }
    }"""
        patched = False
        for old in (
            "rb_lims = {pdsch_rb_count, slice->inst.cfg.rbs.max()};",
            "rb_lims = {slice.inst.pdsch_rb_count, slice.inst.cfg.rbs.max()};",
            "rb_lims = {slice->inst.pdsch_rb_count, slice->inst.cfg.rbs.max()};",
        ):
            if old in text:
                # Only first (DL) occurrence.
                text = text.replace(old, old + clamp_block, 1)
                patched = True
                break
        if not patched:
            print("[inject] warn: rb_lims max clamp site not found (candidate clamp still applied)")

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
