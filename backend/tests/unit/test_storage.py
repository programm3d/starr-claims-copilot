from pathlib import Path

import pytest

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
