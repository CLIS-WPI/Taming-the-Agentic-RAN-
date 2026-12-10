// AURA v2 — Minimal OCUDU MAC scheduler hook
// Reloads /dev/shm/aura_quota.json each slot and enforces (q1, q2, C) with
// proportional scale-down when q1+q2 > C. Logs granted PRBs (u1, u2).
//
// Integration: call aura_reload_quota() at slot start and aura_cap_grant()
// when assigning PRBs to UE/slice. See README for patch points.
#include <atomic>
#include <chrono>
#include <cstdio>
#include <cstring>
#include <fstream>
#include <mutex>
#include <string>

namespace aura {

struct QuotaState {
  int q1 = 20;
  int q2 = 20;
  int C = 40;
  int P = 51;
  int state_version = 0;
  int q1_eff = 20;
  int q2_eff = 20;
};

static std::mutex g_mu;
static QuotaState g_q;
static const char* kDefaultPath = "/dev/shm/aura_quota.json";

static int extract_int(const std::string& s, const char* key, int fallback) {
  std::string pat = std::string("\"") + key + "\":";
  auto pos = s.find(pat);
  if (pos == std::string::npos) return fallback;
  pos += pat.size();
  while (pos < s.size() && (s[pos] == ' ')) ++pos;
  try {
    return std::stoi(s.substr(pos));
  } catch (...) {
    return fallback;
  }
}

static void scale(QuotaState& q) {
  int total = q.q1 + q.q2;
  if (total <= q.C || total == 0) {
    q.q1_eff = q.q1;
    q.q2_eff = q.q2;
    return;
  }
  q.q1_eff = (q.q1 * q.C + total / 2) / total;
  q.q2_eff = q.C - q.q1_eff;
}

bool aura_reload_quota(const char* path = nullptr) {
  const char* p = path ? path : kDefaultPath;
  std::ifstream in(p);
  if (!in) return false;
  std::string raw((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
  QuotaState q;
  q.q1 = extract_int(raw, "q1", 20);
  q.q2 = extract_int(raw, "q2", 20);
  q.C = extract_int(raw, "C", 40);
  q.P = extract_int(raw, "P", 51);
  q.state_version = extract_int(raw, "state_version", 0);
  if (q.C > q.P) q.C = q.P;
  scale(q);
  {
    std::lock_guard<std::mutex> lock(g_mu);
    g_q = q;
  }
  return true;
}

QuotaState aura_get_quota() {
  std::lock_guard<std::mutex> lock(g_mu);
  return g_q;
}

// Cap a proposed grant for UE/slice id (1 or 2) given already-used PRBs this slot.
int aura_cap_grant(int ue_id, int already_used_ue, int already_used_total, int want) {
  QuotaState q = aura_get_quota();
  int eff = (ue_id == 1) ? q.q1_eff : q.q2_eff;
  int rem_ue = eff - already_used_ue;
  int rem_cap = q.C - already_used_total;
  if (rem_ue < 0) rem_ue = 0;
  if (rem_cap < 0) rem_cap = 0;
  int grant = want;
  if (grant > rem_ue) grant = rem_ue;
  if (grant > rem_cap) grant = rem_cap;
  return grant;
}

void aura_log_grants(int u1, int u2) {
  QuotaState q = aura_get_quota();
  auto ms = std::chrono::duration_cast<std::chrono::milliseconds>(
                std::chrono::system_clock::now().time_since_epoch())
                .count();
  double U = q.C > 0 ? double(u1 + u2) / double(q.C) : 0.0;
  std::fprintf(stderr,
               "[aura_quota] ts_ms=%lld u1=%d u2=%d U=%.3f q1_eff=%d q2_eff=%d C=%d ver=%d\n",
               (long long)ms, u1, u2, U, q.q1_eff, q.q2_eff, q.C, q.state_version);
}

}  // namespace aura
