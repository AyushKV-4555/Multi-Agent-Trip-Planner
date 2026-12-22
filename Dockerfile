# syntax=docker/dockerfile:1
# One image: the React UI is built here and served by the FastAPI app (same origin, no CORS).

# ---- 1. UI build -------------------------------------------------------------------------
FROM node:24-alpine AS ui
WORKDIR /srv/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# ---- 2. API runtime ----------------------------------------------------------------------
FROM python:3.12-slim AS app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    EMBEDDING_CACHE_DIR=/opt/fastembed \
    API_HOST=0.0.0.0 API_PORT=8000
WORKDIR /srv/backend

# Dependencies first (cached until pyproject.toml changes); tracing SDK included, off without keys.
COPY backend/pyproject.toml ./
RUN python -c "import tomllib; p = tomllib.load(open('pyproject.toml', 'rb'))['project']; \
d = p['dependencies'] + p['optional-dependencies']['observability']; \
open('/tmp/requirements.txt', 'w').write('\n'.join(d))" \
 && pip install -r /tmp/requirements.txt

# Bake the embedding model in (~130 MB): no download at start-up, works offline.
RUN python -c "from fastembed import TextEmbedding; TextEmbedding('BAAI/bge-small-en-v1.5', cache_dir='/opt/fastembed')"

COPY backend/ ./
COPY --from=ui /srv/frontend/dist /srv/frontend/dist
COPY docker/entrypoint.sh /usr/local/bin/entrypoint.sh

RUN useradd --system --uid 10001 app && chown -R app /srv /opt/fastembed && chmod +x /usr/local/bin/entrypoint.sh
USER app

EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --start-period=60s --retries=5 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=2)"
ENTRYPOINT ["entrypoint.sh"]
CMD ["python", "-m", "app.api"]
