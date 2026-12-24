"""Worker process: a heartbeat plus threads that take jobs from the queue."""

import logging
import signal
import socket
import threading
from pathlib import Path
from types import FrameType

from sqlalchemy import Engine, func
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.db.models import WorkerHeartbeat
from app.db.session import get_engine
from app.jobs.runner import Runner
from app.jobs.steps import build_steps
from app.settings import get_settings

log = logging.getLogger(__name__)
HEARTBEAT = Path("/tmp/worker-heartbeat")  # noqa: S108  read by the container health check
HEARTBEAT_SECONDS = 5.0
IDLE_SECONDS = 0.5


def beat(engine: Engine, name: str, heartbeat: Path) -> bool:
    """Refreshed only when the database answers."""
    statement = insert(WorkerHeartbeat).values(name=name, last_seen=func.now())
    statement = statement.on_conflict_do_update(
        index_elements=[WorkerHeartbeat.name], set_={"last_seen": func.now()}
    )
    try:
        with Session(engine) as session, session.begin():
            session.execute(statement)
    except SQLAlchemyError:
        log.warning("worker: database unavailable")
        return False
    heartbeat.touch()
    return True


def work(runner: Runner, stop: threading.Event) -> None:
    while not stop.is_set():
        try:
            busy = runner.run_one()
        except SQLAlchemyError:
            log.warning("worker: database unavailable")
            busy = False
        except Exception:
            log.exception("worker: unexpected error")
            busy = False
        if not busy:
            stop.wait(IDLE_SECONDS)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = get_settings()
    stop = threading.Event()

    def _stop(_signum: int, _frame: FrameType | None) -> None:
        stop.set()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    engine = get_engine()
    runner = Runner(engine, build_steps(engine))
    # Daemon threads: a job cut short by shutdown is picked up again when its lease ends.
    threads = [
        threading.Thread(target=work, args=(runner, stop), name=f"work-{i}", daemon=True)
        for i in range(settings.worker_threads)
    ]
    for thread in threads:
        thread.start()
    log.info("worker started with %s threads", len(threads))
    while not stop.is_set():
        beat(engine, socket.gethostname(), HEARTBEAT)
        stop.wait(HEARTBEAT_SECONDS)
    for thread in threads:
        thread.join(timeout=8 / len(threads))
    log.info("worker stopped")


if __name__ == "__main__":
    main()
