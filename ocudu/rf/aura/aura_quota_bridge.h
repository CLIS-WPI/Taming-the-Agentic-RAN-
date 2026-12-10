// AURA v2 — OCUDU scheduler bridge for /dev/shm/aura_quota.json
#pragma once

#include <cstdint>

namespace aura {

struct QuotaView {
  int q1 = 20;
  int q2 = 20;
  int C = 40;
  int P = 51;
  int q1_eff = 20;
  int q2_eff = 20;
  int state_version = 0;
};

/// Reload quota file at most every ~20 ms (atomic rename safe).
void reload_quota_if_needed(const char* path = "/dev/shm/aura_quota.json");

QuotaView current_quota();

/// Cap a proposed grant for slice_idx (1→q1, ≥2→q2) given already-used RBs.
unsigned cap_slice_grant(unsigned slice_idx, unsigned already_used_slice, unsigned already_used_total, unsigned want);

/// Accumulate granted RBs this slot and periodically flush to telemetry JSON.
void note_grant(unsigned slice_idx, unsigned nof_rbs);
void note_candidate(unsigned slice_idx, unsigned max_rbs);
void flush_grants_if_due(const char* out_path = "/telemetry/mac_grants.json");

} // namespace aura
