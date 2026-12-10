FROM python:3.11-slim

WORKDIR /core
RUN apt-get update && apt-get install -y --no-install-recommends \
    iproute2 iputils-ping curl netcat-openbsd \
    && rm -rf /var/lib/apt/lists/*

COPY entrypoint.sh /scripts/entrypoint.sh
COPY healthcheck.sh /scripts/healthcheck.sh
COPY upf_sim.py /core/upf_sim.py
RUN chmod +x /scripts/*.sh

EXPOSE 2152 8805 8081
ENTRYPOINT ["/scripts/entrypoint.sh"]
