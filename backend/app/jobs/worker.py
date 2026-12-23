"""Worker process. T02 adds the job queue; for now it proves the process and database are up."""

import logging
import signal
import threading
from pathlib import Path
from types import FrameType

from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError

from app.db.session import get_engine, ping
from app.settings import get_settings

log = logging.getLogger(__name__)
HEARTBEAT = Path("/tmp/worker-heartbeat")  # noqa: S108  read by the container health check
INTERVAL_SECONDS = 5.0


def tick(engine: Engine, heartbeat: Path) -> bool:
    """One loop. The heartbeat is refreshed only when the database answers."""
    try:
        ping(engine)
    except SQLAlchemyError:
        log.warning("worker: database unavailable", exc_info=True)
        return False
    heartbeat.touch()
    return True


def run(stop: threading.Event) -> None:
    engine = get_engine()
    log.info("worker started")
    while not stop.is_set():
        tick(engine, HEARTBEAT)
        stop.wait(INTERVAL_SECONDS)
    log.info("worker stopped")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    get_settings()
    stop = threading.Event()

    def _stop(_signum: int, _frame: FrameType | None) -> None:
        stop.set()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    run(stop)


if __name__ == "__main__":
    main()
