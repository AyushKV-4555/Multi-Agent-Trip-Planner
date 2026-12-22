#!/bin/sh
# Bring the database to a runnable state, then start the API. Every step is idempotent, so a
# restart keeps conversations, bookings and the index; only a fresh volume does the full setup.
set -e
cd /srv/backend

echo "[entrypoint] migrating database"
alembic upgrade head

echo "[entrypoint] loading the dataset (first start only)"
python -m app.cli seed --if-empty

echo "[entrypoint] indexing travel guides (skipped when unchanged)"
python -m app.cli index-guides

exec "$@"
