FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg curl && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY . .
# Analytics models (pinned SHA-256, licences in docs/THIRD_PARTY_LICENSES.md). Build with --build-arg FETCH_MODELS=false
# to skip; analytics then stay unavailable until models are placed in SV_MODELS_DIR.
ARG FETCH_MODELS=true
ENV SV_MODELS_DIR=/opt/storevision/models
RUN if [ "$FETCH_MODELS" = "true" ]; then python -m app.cli fetch-models --dir "$SV_MODELS_DIR"; fi
RUN useradd -r -u 10001 storevision && mkdir -p /data && chown storevision /data
USER storevision
ENV SV_DATA_DIR=/data
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s CMD curl -fsS http://localhost:8000/api/health || exit 1
CMD ["sh", "-c", "alembic upgrade head && python -m app.cli init-reference && uvicorn app.main:app --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips='*'"]
