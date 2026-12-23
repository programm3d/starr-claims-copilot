from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import Session

from app.db.session import get_engine
from app.jobs.queue import enqueue
from app.jobs.worker import beat
from app.main import create_app


def client(engine: Engine) -> TestClient:
    app = create_app()
    app.dependency_overrides[get_engine] = lambda: engine
    return TestClient(app)


def test_ready_needs_a_live_worker(engine: Engine, tmp_path: Path) -> None:
    http = client(engine)
    response = http.get("/readyz")
    assert (response.status_code, response.json()["worker"]) == (503, False)

    assert beat(engine, "w1", tmp_path / "beat")
    assert beat(engine, "w1", tmp_path / "beat")
    response = http.get("/readyz")
    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "database": True,
        "worker": True,
        "queue_age_seconds": 0.0,
    }

    with engine.begin() as connection:
        connection.execute(
            text("UPDATE worker_heartbeats SET last_seen = now() - interval '1 minute'")
        )
    assert http.get("/readyz").status_code == 503


def test_queue_age_counts_only_due_jobs(engine: Engine, tmp_path: Path) -> None:
    beat(engine, "w1", tmp_path / "beat")
    with Session(engine) as session, session.begin():
        enqueue(session, "s", delay_seconds=60)
    assert client(engine).get("/readyz").json()["queue_age_seconds"] == 0
    with engine.begin() as connection:
        connection.execute(text("UPDATE jobs SET run_after = now() - interval '90 seconds'"))
    assert client(engine).get("/readyz").json()["queue_age_seconds"] >= 90


def test_database_down(tmp_path: Path) -> None:
    down = create_engine("postgresql+psycopg://x:x@127.0.0.1:1/x")
    response = client(down).get("/readyz")
    assert response.status_code == 503
    assert response.json()["database"] is False
    assert beat(down, "w1", tmp_path / "beat") is False
    assert not (tmp_path / "beat").exists()
