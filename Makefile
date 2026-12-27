.PHONY: install install-dev test test-cov lint format audit lock run docker-build clean

install:
	python -m pip install -r requirements.txt

install-dev:
	python -m pip install -r requirements-dev.txt
	pre-commit install

test:
	python -m pytest

test-cov:
	python -m pytest --cov=app --cov-report=term-missing --cov-report=xml --cov-fail-under=80

lint:
	ruff check app tests

format:
	ruff format app tests
	ruff check --fix app tests

# Regera requirements.txt e requirements-dev.txt (versões travadas + hashes)
# a partir dos .in. Requer uv instalado (pip install uv).
lock:
	uv pip compile --universal --generate-hashes --python-version 3.11 requirements.in -o requirements.txt
	uv pip compile --universal --generate-hashes --python-version 3.11 requirements-dev.in -o requirements-dev.txt

# Verifica vulnerabilidades conhecidas nas versões travadas.
audit:
	pip-audit -r requirements.txt

run:
	python -m app.main

docker-build:
	docker build -t tupistream .

clean:
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
	find . -type f \( -name '*.pyc' -o -name '*.pyo' \) -delete
	rm -rf .pytest_cache .ruff_cache .coverage coverage.xml htmlcov
