#!/bin/sh
# No command: apply migrations, then start the API. "worker": start the worker (it retries
# until the API has migrated). Anything else runs as given, e.g. python -m undo.admin list-partners.
set -e
case "${1:-api}" in
  api)
    alembic upgrade head
    exec uvicorn undo.app:app --host 0.0.0.0 --port "${PORT:-8080}" --proxy-headers
    ;;
  worker)
    exec python -m undo.worker
    ;;
  *)
    exec "$@"
    ;;
esac
