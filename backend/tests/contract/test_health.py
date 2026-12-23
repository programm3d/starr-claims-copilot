from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from app.db.session import get_engine
from app.main import create_app


def client_with_database(url: str) -> TestClient:
    app: FastAPI = create_app()
    app.dependency_overrides[get_engine] = lambda: create_engine(url)
    return TestClient(app)


def test_healthz() -> None:
    response = TestClient(create_app()).get("/healthz")
    assert (response.status_code, response.json()) == (200, {"status": "ok"})


def test_readyz_when_database_answers() -> None:
    response = client_with_database("sqlite://").get("/readyz")
    assert (response.status_code, response.json()) == (200, {"status": "ok", "database": True})


def test_readyz_when_database_is_down(tmp_path: Path) -> None:
    response = client_with_database(f"sqlite:///{tmp_path}/missing/db.sqlite").get("/readyz")
    assert response.status_code == 503
    assert response.json() == {"status": "unavailable", "database": False}


def test_errors_have_the_documented_shape() -> None:
    response = TestClient(create_app()).get("/api/nope")
    assert response.status_code == 404
    assert response.json() == {"error": {"code": "http_404", "message": "Not Found"}}
