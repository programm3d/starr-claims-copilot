"""Liveness and readiness."""

import logging
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel
from sqlalchemy import Engine, func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.db.models import WorkerHeartbeat
from app.db.session import get_engine
from app.jobs.queue import oldest_waiting_seconds

log = logging.getLogger(__name__)
router = APIRouter()
WORKER_SILENT_SECONDS = 30


class Health(BaseModel):
    status: Literal["ok"] = "ok"


class Readiness(BaseModel):
    status: Literal["ok", "unavailable"]
    database: bool
    worker: bool
    queue_age_seconds: float | None


@router.get("/healthz")
def healthz() -> Health:
    return Health()


@router.get("/readyz")
def readyz(response: Response, engine: Annotated[Engine, Depends(get_engine)]) -> Readiness:
    try:
        with Session(engine) as session:
            silence = func.extract("epoch", func.now() - func.max(WorkerHeartbeat.last_seen))
            seconds = session.scalar(select(silence))
            worker = seconds is not None and seconds < WORKER_SILENT_SECONDS
            age = round(oldest_waiting_seconds(session), 1)
    except SQLAlchemyError:
        log.warning("readiness: database unavailable")
        response.status_code = 503
        return Readiness(status="unavailable", database=False, worker=False, queue_age_seconds=None)
    if not worker:
        response.status_code = 503
    return Readiness(
        status="ok" if worker else "unavailable",
        database=True,
        worker=worker,
        queue_age_seconds=age,
    )
