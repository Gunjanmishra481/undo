"""Standalone worker: fires timers and delivers webhooks.

Run one of these alongside the API when the API runs with UNDO_INLINE_WORKER=0
(several API instances, one worker). Postgres row locks make a second worker safe too.
With the sandbox partner, set UNDO_SANDBOX_URL: the sandbox bank lives in the API process.

  python -m undo.worker
"""
from __future__ import annotations

import logging
import signal

from .app import build_services
from .config import settings


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    svc = build_services(settings, schema=False)
    stop = {"now": False}

    def _stop(*_):
        stop["now"] = True
        svc.worker.stop()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    logging.getLogger("undo.worker").info("worker started")
    svc.worker._loop()  # noqa: SLF001 - runs until stopped


if __name__ == "__main__":
    main()
