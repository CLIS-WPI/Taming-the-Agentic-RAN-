FROM debian:bookworm-slim AS build
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc libc6-dev libzmq3-dev \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /src
COPY broker.c .
RUN gcc -O2 -o broker broker.c -lzmq -lpthread

FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends libzmq5 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=build /src/broker /usr/local/bin/broker
ENV GNB_HOST=10.28.0.11 UE1_HOST=10.28.0.21 UE2_HOST=10.28.0.22
CMD ["broker"]
