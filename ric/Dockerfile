FROM python:3.11-slim

WORKDIR /ric
RUN apt-get update && apt-get install -y --no-install-recommends curl && rm -rf /var/lib/apt/lists/*
COPY collector.py /ric/collector.py
CMD ["python3", "/ric/collector.py"]
