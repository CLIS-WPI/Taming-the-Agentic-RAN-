# AURA v2 — Arbitrated aUtonomous Resource Agents

Dockerized multi-agent **O-RAN arbitration testbed** for evaluating conflict mitigation in a 5G SA stack (IEEE INFOCOM **AWARE 2027**).

Single-command bring-up on a dedicated bridge subnet (`10.28.0.0/16`) with CPU pinning (`cpuset`) and a shared tmpfs quota file (`/dev/shm/aura_quota.json`).

> **Ollama:** this host already runs Ollama in Docker on network **`ollama_default`** (container name **`ollama`**). Compose attaches agents/harness/arbiter to that **external** network. No Ollama service is started here.

---

## Architecture

| Service | Role | IP | cpuset |
|---------|------|-----|--------|
| `core-5g` | 5G SA Core/UPF stand-in, 2 DNNs, bidirectional echo health | 10.28.0.10 | 16-17 |
| `ocudu-gnb` | gNB + MAC quota actuator (sim / OCUDU hook) | 10.28.0.11 | 0-7 |
| `ue1` | Latency slice — OWD probe \(\ell_1(t)\) | 10.28.0.21 | 8-11 |
| `ue2` | Throughput slice — UDP rate \(r_2(t)\) | 10.28.0.22 | 12-15 |
| `near-rt-ric` | MAC/UE telemetry → SQLite | 10.28.0.30 | 18 |
| `aura-arbiter` | **Sole writer** of `aura_quota.json` (4 gates) | 10.28.0.40 | 19 |
| `agents` / `harness` | Rule / LLM (Ollama) / Bandit + Stages 0–3 | .50 / .51 | 20-23 |

**Quota enforcement:** arbiter writes `{q1,q2,C,P,state_version}`. The MAC simulator (and optional C++ hook `ocudu/quota_hook/aura_quota_hook.cpp`) enforces per-UE quotas and hard cap \(C\le P\); if \(q_1+q_2>C\), quotas scale down proportionally.

---

## Quick start

```bash
cd /home/tanglab/Desktop/tamming

# 0) Confirm existing Ollama network + model
docker network inspect ollama_default >/dev/null
curl -s http://127.0.0.1:11436/api/tags | head

# 1) Bring up the stack (builds images)
chmod +x scripts/*.sh
./scripts/bring_up.sh

# 2) Verify Ollama from the agents container (DNS name: ollama)
./scripts/verify_ollama.sh

# 3) Arbiter unit tests (all 4 gates)
docker compose exec -T aura-arbiter pytest -q /app/tests

# 4) Stage 0 — actuator validation + L_max auto-calibration (mandatory gate)
docker compose exec -T harness python /harness/run_experiments.py --stage 0

# 5) Stages 1–3 (use --quick for smoke; full paper timings omit --quick)
docker compose exec -T harness python /harness/run_experiments.py --stage 1 --quick
docker compose exec -T harness python /harness/run_experiments.py --stage 2 --quick
docker compose exec -T harness python /harness/run_experiments.py --stage 3 --quick

# Or everything:
docker compose exec -T harness python /harness/run_experiments.py --all --quick
```

**Full AWARE matrix** (long-running):

```bash
docker compose exec -T harness python /harness/run_experiments.py --stage 0
docker compose exec -T harness python /harness/run_experiments.py --stage 1          # 5×360s × 6 regimes
docker compose exec -T harness python /harness/run_experiments.py --stage 2          # 3×360s × 3 regimes
docker compose exec -T harness python /harness/run_experiments.py --stage 3          # N∈{10..1000}
```

Artifacts land in `./results/` (`aura_v2.sqlite`, `stage*_report.json`, `calibrated.env`).

---

## Environment

Defaults are in `.env`:

| Variable | Default | Meaning |
|----------|---------|---------|
| `OLLAMA_BASE_URL` | `http://ollama:11434` | Existing Ollama on `ollama_default` |
| `OLLAMA_MODEL` | `nemotron-3-nano:4b` | Change to `qwen3.5:27b` / `gemma4:26b` if desired |
| `P_MAX` | `51` | PRB pool (n78 20 MHz @ 30 kHz) |
| `TAU_DWELL_S` | `2.0` | Dwell time \(\tau_d\) |
| `EPSILON_PRB` | `1` | Deadband \(\epsilon\) |
| `COMPOSITE_MODE` | `true` | Allow atomic `{q1,+C}` proposals |
| `AURA_MODE` | `sim` | `sim` (MAC actuator) or `rf` (OCUDU binary + hook) |

Override model at runtime:

```bash
OLLAMA_MODEL=qwen3.5:27b docker compose up -d agents harness
```

---

## AURA v2 admission gates (strict order)

1. **STALE_STATE** — TTL expiry or `obs_version < last_write_version[var]`
2. **DEADBAND** — \(\max|\Delta| < \epsilon\)
3. **DWELL** — any changed var written within \(\tau_d\)
4. **INVARIANT** — \(q_1+q_2 \le C\), \(C\le P\), \(q_i \ge q_{i,\text{floor}}\)

Composite proposals (e.g. `{"q1":2,"C":2}`) escape the zero-slack deadlock \(\sum q_i = C\).

Priority: `SLA_RESTORE > THROUGHPUT > EFFICIENCY`.

Ablation / Direct modes are toggled by the harness via `POST /admin/config` (`bypass`, per-gate flags).

---

## Agents

| ID | Module | Behavior |
|----|--------|----------|
| `A_sl_rule` | `agents/rule_agent.py` | Latency/throughput SLA restore + nominal decay |
| `A_en_rule` | `agents/rule_agent.py` | Cap efficiency vs \(U_{\mathrm{tgt}}/U_{\mathrm{hi}}\) |
| `A_sl_llm` | `agents/llm_agent.py` | Ollama `/api/chat` + structured JSON schema, `keep_alive: -1`, `temperature: 0.1` |
| `A_en_bandit` | `agents/bandit_agent.py` | LinUCB / ε-greedy over \(\Delta C\in\{-3..+2\}\) |

Manual agent loop:

```bash
docker compose exec -T agents python /agents/runner.py \
  --agents A_sl_llm A_en_bandit --regime adhoc --duration 60
```

---

## OCUDU PRB quota hook

Native OCUDU RRM may not enforce a hard total cap \(C\). This repo provides:

- **Sim actuator:** `ocudu/mac_sim/mac_simulator.py` (default `AURA_MODE=sim`)
- **C++ hook:** `ocudu/quota_hook/aura_quota_hook.cpp` — `aura_reload_quota()`, `aura_cap_grant()`, `aura_log_grants()`

Wire the hook into the MAC scheduler slot boundary; mount the same `/dev/shm/aura_quota.json` (arbiter `rw`, gNB `ro` except via hook reads). For RF mode, point `ocudu-gnb` at `registry.gitlab.com/ocudu/ocudu/ocudu_nightly_avx2:latest` and set `AURA_MODE=rf`.

---

## Evaluation stages

| Stage | What |
|-------|------|
| **0** | Quota sweep 13→38, bidirectional echo, auto-calibrate \(L_{\max}\) (75–80th pct steady OWD) |
| **1** | Static / Single-SL / Single-EN / Direct / Invariant-Only / AURA-Full |
| **2** | Direct-LLM / AURA-LLM / AURA-MultiAI |
| **3** | Concurrent admission latency p50/p95/p99 for \(N\in\{10,50,100,500,1000\}\) |

---

## Tear down

```bash
docker compose down -v
```

Does **not** stop the host Ollama stack on `ollama_default`.
