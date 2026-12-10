#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
for svc in aura-arbiter ue1 ue2 ocudu-gnb core-5g; do
  echo -n "waiting $svc … "
  for i in $(seq 1 60); do
    st=$(docker inspect -f '{{.State.Health.Status}}' "aura-${svc}" 2>/dev/null || docker inspect -f '{{.State.Health.Status}}' "$svc" 2>/dev/null || echo starting)
    # container names: aura-arbiter, aura-ue1, …
    case $svc in
      aura-arbiter) c=aura-arbiter ;;
      ue1) c=aura-ue1 ;;
      ue2) c=aura-ue2 ;;
      ocudu-gnb) c=aura-ocudu-gnb ;;
      core-5g) c=aura-core-5g ;;
    esac
    st=$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$c" 2>/dev/null || echo missing)
    if [[ "$st" == "healthy" || "$st" == "running" ]]; then
      echo "$st"
      break
    fi
    sleep 2
    if [[ $i -eq 60 ]]; then echo "TIMEOUT ($st)"; exit 1; fi
  done
done
