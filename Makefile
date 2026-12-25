# Each target is one docker compose line, so on Windows without make you can run that line directly.
.PHONY: up down logs test lint eval

up:
	docker compose up --build --wait

down:
	docker compose down

logs:
	docker compose logs -f api worker

test:
	docker compose run --rm --build tools pytest

lint:
	docker compose run --rm --build --no-deps tools sh -c "ruff check . && ruff format --check . && mypy ."
	docker compose build web

eval:
	docker compose run --rm --build --no-deps tools sh -c "python ../reference/rules_reference.py && python -m tools.evals"
