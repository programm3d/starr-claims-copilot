"""HTTP application."""

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from app.api import health
from app.settings import get_settings


async def _http_error(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, HTTPException)  # noqa: S101
    return JSONResponse(
        {"error": {"code": f"http_{exc.status_code}", "message": str(exc.detail)}},
        status_code=exc.status_code,
        headers=exc.headers,
    )


def create_app() -> FastAPI:
    get_settings()  # fail at startup, not on the first request
    app = FastAPI(
        title="Starr Health Claims Copilot",
        docs_url="/api/docs",
        redoc_url=None,
        openapi_url="/api/openapi.json",
    )
    app.add_exception_handler(HTTPException, _http_error)
    app.include_router(health.router)
    return app
