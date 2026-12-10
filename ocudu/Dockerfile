FROM python:3.11-slim

WORKDIR /ocudu
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl iproute2 iputils-ping build-essential cmake \
    && rm -rf /var/lib/apt/lists/*

# Optional: pull OCUDU nightly when AURA_MODE=rf (image may be large / gated)
# ARG OCUDU_IMAGE=registry.gitlab.com/ocudu/ocudu/ocudu_nightly_avx2:latest

COPY mac_sim ./mac_sim
COPY quota_hook ./quota_hook
COPY entrypoint.sh /entrypoint.sh
COPY gnb_n78_20mhz.yml /configs/gnb_n78_20mhz.yml
RUN chmod +x /entrypoint.sh \
    && mkdir -p /build && cd /build \
    && cmake /ocudu/quota_hook && make -j$(nproc) || true

ENV AURA_MODE=sim
ENV QUOTA_PATH=/dev/shm/aura_quota.json
ENV MAC_HTTP_PORT=9000

EXPOSE 9000
ENTRYPOINT ["/entrypoint.sh"]
