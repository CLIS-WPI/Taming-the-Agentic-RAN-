FROM python:3.11-slim

WORKDIR /agents
RUN apt-get update && apt-get install -y --no-install-recommends curl iperf3 iproute2 iputils-ping \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY *.py ./

ENV PYTHONPATH=/agents
CMD ["sleep", "infinity"]
