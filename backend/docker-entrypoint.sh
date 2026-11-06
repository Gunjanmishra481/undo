#!/bin/sh
# Apply database migrations, then start the given process (API by default).
set -e
alembic upgrade head
if [ "$1" = "worker" ]; then
  exec python -m undo.worker
fi
exec uvicorn undo.app:app --host 0.0.0.0 --port "${PORT:-8080}" --proxy-headers
