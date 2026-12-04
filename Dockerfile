# Catalog service. The same image runs the activator (see deploy/).
FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

COPY requirements-service.txt .
RUN pip install --no-cache-dir -r requirements-service.txt \
    && useradd --system --uid 10001 --no-create-home crate-brain \
    && mkdir /state /catalog \
    && chown crate-brain /state /catalog

COPY src ./src

USER crate-brain
EXPOSE 8077
# The catalog volume is mounted read-only here, so misses go to /state.
CMD ["python", "-m", "src.service.app", "--host", "0.0.0.0", "--catalog", "/catalog/catalog.sqlite", "--miss-log", "/state/misses.jsonl"]
