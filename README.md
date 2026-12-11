# AURA

Arbitration of heterogeneous agents on a 5G Standalone stack (Open5GS, OCUDU, two srsUE instances over a ZMQ IQ link). The arbiter is the only writer of the PRB quota file. Agents propose changes; four gates accept or reject them.

The workshop paper is in [`paper/aura_aware2027.tex`](paper/aura_aware2027.tex). Figures for that file are in `paper/figures/`.

## Citation

Details below are a placeholder. Replace the author list, venue, and pages when the workshop entry is final.

```bibtex
@inproceedings{aura2027taming,
  title     = {Taming the Agentic RAN: Invariant-Preserving Arbitration of Heterogeneous AI Agents in O-RAN},
  author    = {},
  booktitle = {IEEE INFOCOM Workshop (AWARE)},
  year      = {2027},
  note      = {Citation to be completed.}
}
```

## Layout

| Path | Contents |
|------|----------|
| `paper/` | Paper source and figures |
| `arbiter/` | Admission service |
| `agents/` | Rule, LLM, and bandit agents |
| `harness/` | Experiment runner |
| `core/`, `ocudu/`, `ue/`, `zmq_broker/` | 5G stack |
| `docker-compose.yml` | Simulator |
| `docker-compose.rf.yml` | Paper stack |
| `results/` | Local run output (not part of the paper source) |

## Run

The paper stack expects an existing Ollama container named `ollama` on the Docker network `ollama_default`. This repository does not start Ollama.

```bash
./scripts/bring_up_rf.sh
docker compose -f docker-compose.yml -f docker-compose.rf.yml exec harness \
  python3 /harness/run_experiments.py --stage 1
```

Stages are `0` through `3`. Add `--quick` for a short simulator smoke test (`./scripts/bring_up.sh` instead of the RF script). Reports are written under `results/`.

gNB and srsUE logs in the RF configs go to `/dev/null`. Do not point them at disk; they are tens of gigabytes per hour.

```bash
docker compose -f docker-compose.yml -f docker-compose.rf.yml down
```

That does not stop the host Ollama container.
