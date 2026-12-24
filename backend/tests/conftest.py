import os
import socket
from typing import Any

import pytest

from app.settings import Settings


@pytest.fixture(autouse=True)
def _ignore_developer_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests must not depend on whatever is in the developer's .env."""
    names = {name.upper() for name in Settings.model_fields}
    for key in list(os.environ):
        if key.upper() in names:
            monkeypatch.delenv(key)


@pytest.fixture(autouse=True)
def _never_reach_the_real_core(monkeypatch: pytest.MonkeyPatch) -> None:
    """Submitting there has no undo. Only this machine and the test database can be reached."""
    real, allowed = socket.getaddrinfo, {"127.0.0.1", "localhost", "db"}

    def lookup(host: Any, *args: Any, **kwargs: Any) -> Any:
        if host is not None and host not in allowed:
            raise AssertionError(f"a test tried to reach {host}")
        return real(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", lookup)
