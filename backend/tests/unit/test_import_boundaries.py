"""rules, fraud and domain hold the money logic, so they stay free of I/O and of the LLM."""

import ast
from pathlib import Path

import pytest

APP = Path(__file__).parents[2] / "app"
THIRD_PARTY_AND_IO = {
    "alembic", "boto3", "fastapi", "httpx", "psycopg", "requests",
    "socket", "sqlalchemy", "subprocess", "urllib",
}  # fmt: skip


def violations(source: str, allowed_app_packages: set[str]) -> list[str]:
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level > 1:
                found.append("relative import above the package")
                continue
            if node.level == 1:
                continue
            names = [f"{node.module}.{alias.name}" for alias in node.names]
        else:
            continue
        for name in names:
            parts = name.split(".")
            if parts[0] in THIRD_PARTY_AND_IO:
                found.append(name)
            elif parts[0] == "app" and (len(parts) < 2 or parts[1] not in allowed_app_packages):
                found.append(name)
    return found


@pytest.mark.parametrize(
    ("package", "allowed"),
    [("domain", {"domain"}), ("rules", {"rules", "domain"}), ("fraud", {"fraud", "domain"})],
)
def test_pure_packages(package: str, allowed: set[str]) -> None:
    files = list((APP / package).rglob("*.py"))
    assert files
    bad = {str(f): v for f in files if (v := violations(f.read_text("utf-8"), allowed))}
    assert not bad


@pytest.mark.parametrize(
    "source",
    ["import boto3", "from app.llm import x", "from app import llm", "import app.db.session"],
)
def test_checker_catches_violations(source: str) -> None:
    assert violations(source, {"rules", "domain"})


def test_checker_allows_domain() -> None:
    assert not violations(
        "from app.domain.models import Claim\nimport decimal", {"rules", "domain"}
    )
