#!/usr/bin/env bash
# Local Core/UPF liveness. Bidirectional UE echo is validated in Stage 0 / bring_up.
set -euo pipefail
curl -sf "http://127.0.0.1:8081/health" >/dev/null
exit 0
