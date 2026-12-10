# srsUE (5G ZMQ) based on muriloavlis/srsue + AURA probes
FROM muriloavlis/srsue:latest

USER root
RUN apt-get update && apt-get install -y --no-install-recommends \
    python3 python3-pip iperf3 iproute2 iputils-ping curl netcat-openbsd \
    && pip3 install --no-cache-dir requests \
    && rm -rf /var/lib/apt/lists/*

COPY rf/ue1.conf.tmpl /etc/srsran/ue1.conf.tmpl
COPY rf/ue2.conf.tmpl /etc/srsran/ue2.conf.tmpl
COPY rf/entrypoint_rf.sh /entrypoint_rf.sh
COPY owd_probe.py /app/owd_probe.py
COPY health.py /app/health.py
RUN chmod +x /entrypoint_rf.sh

ENV AURA_MODE=rf
EXPOSE 8088 5201
ENTRYPOINT ["/entrypoint_rf.sh"]
