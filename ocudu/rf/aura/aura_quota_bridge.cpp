#include "aura_quota_bridge.h"

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cstdio>
#include <fstream>
#include <mutex>
#include <string>

namespace aura {
namespace {

QuotaView g_q;
std::mutex g_mu;
std::atomic<uint64_t> g_last_reload_ms{0};
std::atomic<uint64_t> g_u1{0};
std::atomic<uint64_t> g_u2{0};
std::atomic<uint64_t> g_last_flush_ms{0};

uint64_t now_ms()
{
  using namespace std::chrono;
  return duration_cast<milliseconds>(system_clock::now().time_since_epoch()).count();
}

int extract_int(const std::string& s, const char* key, int fallback)
{
  const std::string pat = std::string("\"") + key + "\":";
  auto pos = s.find(pat);
  if (pos == std::string::npos) {
    return fallback;
  }
  pos += pat.size();
  while (pos < s.size() && s[pos] == ' ') {
    ++pos;
  }
  try {
    return std::stoi(s.substr(pos));
  } catch (...) {
    return fallback;
  }
}

void scale(QuotaView& q)
{
  const int total = q.q1 + q.q2;
  if (total <= q.C || total == 0) {
    q.q1_eff = q.q1;
    q.q2_eff = q.q2;
    return;
  }
  q.q1_eff = (q.q1 * q.C + total / 2) / total;
  q.q2_eff = q.C - q.q1_eff;
}

} // namespace

void reload_quota_if_needed(const char* path)
{
  const uint64_t t = now_ms();
  const uint64_t last = g_last_reload_ms.load(std::memory_order_relaxed);
  if (t - last < 20) {
    return;
  }
  g_last_reload_ms.store(t, std::memory_order_relaxed);

  std::ifstream in(path ? path : "/dev/shm/aura_quota.json");
  if (!in) {
    return;
  }
  std::string raw((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
  QuotaView q;
  q.q1 = extract_int(raw, "q1", 20);
  q.q2 = extract_int(raw, "q2", 20);
  q.C = extract_int(raw, "C", 40);
  q.P = extract_int(raw, "P", 51);
  q.state_version = extract_int(raw, "state_version", 0);
  if (q.C > q.P) {
    q.C = q.P;
  }
  scale(q);
  {
    std::lock_guard<std::mutex> lock(g_mu);
    g_q = q;
  }
}

QuotaView current_quota()
{
  std::lock_guard<std::mutex> lock(g_mu);
  return g_q;
}

unsigned cap_slice_grant(unsigned slice_idx, unsigned already_used_slice, unsigned already_used_total, unsigned want)
{
  reload_quota_if_needed();
  const QuotaView q = current_quota();
  const unsigned qi = (slice_idx <= 1) ? static_cast<unsigned>(q.q1_eff) : static_cast<unsigned>(q.q2_eff);
  const unsigned rem_ue = (qi > already_used_slice) ? (qi - already_used_slice) : 0U;
  const unsigned rem_cap = (static_cast<unsigned>(q.C) > already_used_total) ? (static_cast<unsigned>(q.C) - already_used_total) : 0U;
  unsigned grant = want;
  if (grant > rem_ue) {
    grant = rem_ue;
  }
  if (grant > rem_cap) {
    grant = rem_cap;
  }
  return grant;
}

void note_grant(unsigned slice_idx, unsigned nof_rbs)
{
  if (slice_idx <= 1) {
    g_u1.fetch_add(nof_rbs, std::memory_order_relaxed);
  } else {
    g_u2.fetch_add(nof_rbs, std::memory_order_relaxed);
  }
}

void note_candidate(unsigned slice_idx, unsigned max_rbs)
{
  // Until store_grant is instrumented, treat the capped candidate as the
  // granted opportunity for this scheduling decision.
  note_grant(slice_idx, max_rbs);
}

void flush_grants_if_due(const char* out_path)
{
  const uint64_t t = now_ms();
  const uint64_t last = g_last_flush_ms.load(std::memory_order_relaxed);
  if (t - last < 1000) {
    return;
  }
  const uint64_t dt = (last == 0) ? 1000 : (t - last);
  g_last_flush_ms.store(t, std::memory_order_relaxed);

  const uint64_t u1_raw = g_u1.exchange(0, std::memory_order_relaxed);
  const uint64_t u2_raw = g_u2.exchange(0, std::memory_order_relaxed);
  const QuotaView q = current_quota();
  // 15 kHz SCS → 1 ms slot; 30 kHz → 0.5 ms. Use dt_ms as slot count @ 15 kHz
  // and double for 30 kHz via env-free heuristic: prefer dt as denominator.
  const double slots = std::max(1.0, double(dt));
  const double u1 = double(u1_raw) / slots;
  const double u2 = double(u2_raw) / slots;
  const double U = q.C > 0 ? (u1 + u2) / double(q.C) : 0.0;

  std::ofstream out(out_path ? out_path : "/telemetry/mac_grants.json", std::ios::trunc);
  if (!out) {
    return;
  }
  out << "{"
      << "\"ts_ms\":" << t << ","
      << "\"u1\":" << u1 << ","
      << "\"u2\":" << u2 << ","
      << "\"u1_raw\":" << u1_raw << ","
      << "\"u2_raw\":" << u2_raw << ","
      << "\"U\":" << U << ","
      << "\"q1\":" << q.q1 << ","
      << "\"q2\":" << q.q2 << ","
      << "\"C\":" << q.C << ","
      << "\"q1_eff\":" << q.q1_eff << ","
      << "\"q2_eff\":" << q.q2_eff << ","
      << "\"state_version\":" << q.state_version
      << "}\n";
}

} // namespace aura
