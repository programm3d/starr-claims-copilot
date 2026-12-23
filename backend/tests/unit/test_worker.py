from pathlib import Path

from sqlalchemy import create_engine

from app.jobs.worker import tick


def test_heartbeat_written_when_database_answers(tmp_path: Path) -> None:
    beat = tmp_path / "beat"
    assert tick(create_engine("sqlite://"), beat) is True
    assert beat.exists()


def test_no_heartbeat_when_database_is_down(tmp_path: Path) -> None:
    beat = tmp_path / "beat"
    engine = create_engine(f"sqlite:///{tmp_path}/missing/db.sqlite")
    assert tick(engine, beat) is False
    assert not beat.exists()
