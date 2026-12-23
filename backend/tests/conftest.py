import os

import pytest

from app.settings import Settings


@pytest.fixture(autouse=True)
def _ignore_developer_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests must not depend on whatever is in the developer's .env."""
    names = {name.upper() for name in Settings.model_fields}
    for key in list(os.environ):
        if key.upper() in names:
            monkeypatch.delenv(key)
