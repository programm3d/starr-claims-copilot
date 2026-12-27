"""HTTP application."""

import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DataError, OperationalError
from sqlalchemy.exc import TimeoutError as NoFreeConnection
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException

from app.api import claims, decisions, evaluation, health, sessions
from app.api.guard import BodyLimit, SignInLimit
from app.db.session import get_engine
from app.settings import get_settings
from app.storage import StorageFull
from app.users import read_token

log = logging.getLogger(__name__)


async def _http_error(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, HTTPException)  # noqa: S101
    return JSONResponse(
        {"error": {"code": f"http_{exc.status_code}", "message": str(exc.detail)}},
        status_code=exc.status_code,
        headers=exc.headers,
    )


async def _invalid(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)  # noqa: S101
    # Names what is wrong, without sending the value back.
    wrong = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
    return JSONResponse({"error": {"code": "invalid_request", "message": wrong}}, status_code=422)


def _error(status: int, message: str, exc: Exception) -> JSONResponse:
    log.error("answered %s: %s", status, type(exc).__name__)  # the text could quote a claim
    return JSONResponse(
        {"error": {"code": f"http_{status}", "message": message}}, status_code=status
    )


async def _cannot_be_stored(_: Request, exc: Exception) -> JSONResponse:
    """Such as the character NUL, which Postgres takes nowhere."""
    return _error(422, "The request has a character that cannot be stored.", exc)


async def _unavailable(_: Request, exc: Exception) -> JSONResponse:
    return _error(503, "The system is not available right now. Try again in a minute.", exc)


async def _full(_: Request, exc: Exception) -> JSONResponse:
    return _error(507, "The server has no room for more files.", exc)


async def _unexpected(_: Request, exc: Exception) -> JSONResponse:
    return _error(500, "Something went wrong. Try again in a minute.", exc)


def create_app() -> FastAPI:
    get_settings()  # fail at startup, not on the first request
    app = FastAPI(
        title="Starr Health Claims Copilot",
        docs_url="/api/docs",
        redoc_url=None,
        openapi_url="/api/openapi.json",
    )
    app.add_exception_handler(HTTPException, _http_error)
    app.add_exception_handler(RequestValidationError, _invalid)
    app.add_exception_handler(DataError, _cannot_be_stored)
    app.add_exception_handler(OperationalError, _unavailable)
    app.add_exception_handler(NoFreeConnection, _unavailable)
    app.add_exception_handler(StorageFull, _full)
    app.add_exception_handler(Exception, _unexpected)

    def signed_in(token: str) -> bool:
        # The same engine and settings as the routes, which tests replace.
        engine = app.dependency_overrides.get(get_engine, get_engine)()
        settings = app.dependency_overrides.get(get_settings, get_settings)()
        try:
            with Session(engine) as session:
                return read_token(session, token, settings.session_secret) is not None
        except (OperationalError, NoFreeConnection):
            return True  # the route finds the same and says so

    app.state.sign_in_limit = SignInLimit()
    app.add_middleware(BodyLimit, signed_in=signed_in)
    app.include_router(health.router)
    app.include_router(evaluation.router)
    app.include_router(sessions.router)
    app.include_router(claims.router)
    app.include_router(decisions.router)
    return app
