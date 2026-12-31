.PHONY: sync fmt lint typecheck test cov build gate

sync:
	uv sync

fmt:
	uv run ruff format .

lint:
	uv run ruff check .

typecheck:
	uv run mypy

test:
	uv run pytest -q

cov:
	uv run pytest -q --cov --cov-report=term-missing

build:
	uv build

gate:
	uv run ruff format .
	uv run ruff check .
	uv run ruff format --check .
	uv run mypy
	uv run pytest -q --cov --cov-report=term-missing
