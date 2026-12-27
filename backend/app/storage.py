"""Keeps files by the hash of their content, on a local volume."""

import hashlib
import os
import re
import shutil
import tempfile
from pathlib import Path

MIN_FREE_BYTES = 2**30
"""The database is on the same disk, and it stops when the disk is full."""


class StorageFull(OSError):
    """No room for more files."""


class Storage:
    def __init__(self, root: str | Path) -> None:
        self._root = Path(root)

    def put(self, data: bytes) -> str:
        """Returns the key. The same content is stored once."""
        key = hashlib.sha256(data).hexdigest()
        path = self._path(key)
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            if shutil.disk_usage(path.parent).free < MIN_FREE_BYTES:
                raise StorageFull("the server has no room for more files")
            # Written beside its place and then moved, so nobody reads half a file.
            handle, temporary = tempfile.mkstemp(dir=path.parent)
            with os.fdopen(handle, "wb") as file:
                file.write(data)
            Path(temporary).replace(path)
        return key

    def get(self, key: str) -> bytes:
        return self._path(key).read_bytes()

    def _path(self, key: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{64}", key):
            raise ValueError("not a storage key")
        return self._root / key[:2] / key
