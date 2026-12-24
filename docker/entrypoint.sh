#!/bin/sh
# Bring the schema up to date (idempotent), then start the API. LangGraph creates its own
# checkpoint tables on start-up.
set -e
cd /srv/backend
echo "[entrypoint] migrating database"
alembic upgrade head
exec "$@"
