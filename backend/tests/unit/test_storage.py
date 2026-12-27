from pathlib import Path

import pytest

from app import storage
from app.storage import Storage


def test_same_content_is_kept_once(tmp_path: Path) -> None:
    storage = Storage(tmp_path / "new")
    key = storage.put(b"a page")
    assert storage.put(b"a page") == key
    assert storage.get(key) == b"a page"
    assert len([p for p in tmp_path.rglob("*") if p.is_file()]) == 1


def test_a_key_cannot_leave_the_folder(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="storage key"):
        Storage(tmp_path).get("../../etc/passwd")


def test_a_full_disk_is_left_some_room(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(storage, "MIN_FREE_BYTES", 2**70)
    with pytest.raises(storage.StorageFull):
        Storage(tmp_path).put(b"x")
