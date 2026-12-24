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
    EMBEDDING_CACHE_DIR=/opt/fastembed KB_INDEX_DIR=/opt/faiss \
    API_HOST=0.0.0.0 API_PORT=8000
WORKDIR /srv/backend

# Dependencies first (cached until pyproject.toml changes).
COPY backend/pyproject.toml ./
RUN python -c "import tomllib; d = tomllib.load(open('pyproject.toml', 'rb'))['project']['dependencies']; \
open('/tmp/requirements.txt', 'w').write('\n'.join(d))" \
 && pip install -r /tmp/requirements.txt

COPY backend/ ./
# Bake the embedding model (~130 MB) and the FAISS index into the image: fast, offline start-up.
RUN python -c "from app.config import get_settings; from app.main import load_knowledge; \
assert load_knowledge(get_settings()), 'knowledge index build failed'"

COPY --from=ui /srv/frontend/dist /srv/frontend/dist
COPY docker/entrypoint.sh /usr/local/bin/entrypoint.sh
RUN useradd --system --uid 10001 app && chown -R app /srv /opt/fastembed /opt/faiss \
 && chmod +x /usr/local/bin/entrypoint.sh
USER app

EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --start-period=30s --retries=5 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=2)"
ENTRYPOINT ["entrypoint.sh"]
CMD ["python", "-m", "app.main"]
