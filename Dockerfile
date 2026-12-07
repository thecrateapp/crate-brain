# Catalog service. The same image runs the activator (see deploy/).
FROM python:3.14-slim@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

COPY requirements-service.txt .
RUN pip install --no-cache-dir -r requirements-service.txt \
    && useradd --system --uid 10001 --no-create-home crate-brain \
    && mkdir /state /catalog \
    && chown crate-brain /state /catalog

COPY src ./src

USER crate-brain
EXPOSE 8077 9200
# The catalog volume is mounted read-only here, so misses go to /state. The metrics
# listener has no authentication: publish neither port, keep both on a private network.
# status.json is the activator's outcome, written beside the catalog it manages.
CMD ["python", "-m", "src.service.app", "--host", "0.0.0.0", "--catalog", "/catalog/catalog.sqlite", "--miss-log", "/state/misses.jsonl", "--metrics-host", "0.0.0.0", "--metrics-port", "9200", "--status-file", "/catalog/status/status.json"]
