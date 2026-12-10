# Open5GS 5GC for AURA_MODE=rf (srsRAN docker/open5gs lineage)
ARG OS_VERSION=22.04
ARG OPEN5GS_VERSION=v2.7.5
FROM ubuntu:${OS_VERSION} AS base

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    software-properties-common python3-pip python3-setuptools python3-wheel \
    ninja-build build-essential flex bison git libsctp-dev libgnutls28-dev \
    libgcrypt-dev libssl-dev libidn11-dev libmongoc-dev libbson-dev libyaml-dev \
    libnghttp2-dev libmicrohttpd-dev libcurl4-gnutls-dev libtins-dev meson \
    curl gettext gdb iproute2 iptables iputils-ping netcat-openbsd iperf3 \
    libtalloc-dev cmake ca-certificates wget gnupg \
    && rm -rf /var/lib/apt/lists/*

ARG MONGO_MAJOR_VERSION=6
RUN wget -qO - https://www.mongodb.org/static/pgp/server-${MONGO_MAJOR_VERSION}.0.asc | apt-key add - \
    && . /etc/os-release \
    && echo "deb [ arch=amd64,arm64 ] https://repo.mongodb.org/apt/ubuntu $UBUNTU_CODENAME/mongodb-org/${MONGO_MAJOR_VERSION}.0 multiverse" \
       > /etc/apt/sources.list.d/mongodb-org-${MONGO_MAJOR_VERSION}.0.list \
    && apt-get update && apt-get install -y --no-install-recommends mongodb-org \
    && apt-get clean && rm -rf /var/lib/apt/lists/*

ARG OPEN5GS_VERSION
RUN git clone --depth 1 --branch ${OPEN5GS_VERSION} https://github.com/open5gs/open5gs open5gs \
    && cd open5gs \
    && meson build --prefix=`pwd`/install \
    && ninja -j $(nproc) -C build \
    && ninja -C build install

ARG NODE_MAJOR=20
RUN curl -fsSL https://deb.nodesource.com/setup_${NODE_MAJOR}.x | bash - \
    && apt-get install -y nodejs \
    && cd open5gs/webui && npm ci --omit=optional \
    && rm -rf /var/lib/apt/lists/*

RUN python3 -m pip install --no-cache-dir pymongo click pyroute2 ipaddress python-iptables

FROM base AS open5gs
WORKDIR /open5gs
COPY open5gs/open5gs-5gc.yml.in ./open5gs-5gc.yml.in
COPY open5gs/open5gs_entrypoint.sh open5gs/add_users.py open5gs/setup_tun.py ./
COPY subscriber_db.csv ./subscriber_db.csv
COPY entrypoint_rf.sh /scripts/entrypoint_rf.sh
COPY healthcheck_rf.sh /scripts/healthcheck_rf.sh
COPY provision_slices.py ./provision_slices.py
# Keep sim health helpers available when AURA_MODE!=rf (mounted compose may override)
RUN chmod +x /scripts/*.sh ./open5gs_entrypoint.sh \
    && sed -i 's/\r$//' /scripts/*.sh ./open5gs_entrypoint.sh \
    && mkdir -p /scripts && ln -sf /open5gs/open5gs_entrypoint.sh /scripts/open5gs_entrypoint.sh

ENV PATH="${PATH}:/open5gs/build/tests/app/:/open5gs/install/bin"
ENV UE_IP_BASE=10.45.0
ENV OPEN5GS_IP=10.28.0.10
ENV UPF_ADVERTISE_IP=10.28.0.10
ENV MONGODB_IP=127.0.0.1
ENV SUBSCRIBER_DB=subscriber_db.csv
ENV DEBUG=false
ENV NETWORK_NAME_FULL=AURA
ENV NETWORK_NAME_SHORT=AURA

EXPOSE 38412/sctp 2152/udp 7777 9999 8081
ENTRYPOINT ["/scripts/entrypoint_rf.sh"]
