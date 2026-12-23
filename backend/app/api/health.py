"""Liveness and readiness."""

import logging
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError

from app.db.session import get_engine, ping

log = logging.getLogger(__name__)
router = APIRouter()


class Health(BaseModel):
    status: Literal["ok"] = "ok"


class Readiness(BaseModel):
    status: Literal["ok", "unavailable"]
    database: bool


@router.get("/healthz")
def healthz() -> Health:
    return Health()


@router.get("/readyz")
def readyz(response: Response, engine: Annotated[Engine, Depends(get_engine)]) -> Readiness:
    # T02 adds the worker heartbeat and queue age.
    try:
        ping(engine)
    except SQLAlchemyError:
        log.warning("readiness: database unavailable", exc_info=True)
        response.status_code = 503
        return Readiness(status="unavailable", database=False)
    return Readiness(status="ok", database=True)
