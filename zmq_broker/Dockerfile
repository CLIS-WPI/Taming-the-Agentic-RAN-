# GNU Radio headless multi-UE ZMQ broker (srsRAN multi_ue_scenario topology)
FROM ubuntu:22.04
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    gnuradio \
    libgnuradio-zeromq3.10.1 \
    python3 \
    libzmq5 \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /broker
COPY multi_ue_broker.py /broker/multi_ue_broker.py
COPY multi_ue_scenario.grc /broker/multi_ue_scenario.grc
# Smoke-import at build time so API mismatches fail early
RUN python3 - <<'PY'
from gnuradio import blocks, gr, zeromq
print("gnuradio zeromq OK", zeromq)
PY
ENV SAMP_RATE=11520000
ENV SLOW_DOWN_RATIO=1
ENV UE1_PATHLOSS_DB=0
ENV UE2_PATHLOSS_DB=0
ENV START_DELAY_S=5
CMD ["python3", "-u", "/broker/multi_ue_broker.py"]
