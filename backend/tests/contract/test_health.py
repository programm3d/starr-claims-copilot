from fastapi.testclient import TestClient

from app.main import create_app


def test_healthz() -> None:
    response = TestClient(create_app()).get("/healthz")
    assert (response.status_code, response.json()) == (200, {"status": "ok"})


def test_errors_have_the_documented_shape() -> None:
    response = TestClient(create_app()).get("/api/nope")
    assert response.status_code == 404
    assert response.json() == {"error": {"code": "http_404", "message": "Not Found"}}
