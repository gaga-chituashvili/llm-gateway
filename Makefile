.PHONY: up down logs test test-local lint format seed check-models dev-backend dev-frontend fake-upstream

up: .env
	docker compose up --build

down:
	docker compose down

logs:
	docker compose logs -f backend

# tests run in the backend image, no local python needed; they never call the real API
test:
	docker compose build backend
	docker compose run --rm --no-deps -e DATABASE_URL=sqlite+aiosqlite:////tmp/test.db backend pytest -q

# same, with a local virtualenv: python -m venv .venv && .venv/bin/pip install -r backend/requirements-dev.txt
test-local:
	cd backend && python -m pytest -q

# needs the local virtualenv (backend) and npm install (frontend)
lint:
	cd backend && ruff check . && ruff format --check .
	cd frontend && npm run lint && npm run format:check

format:
	cd backend && ruff check --fix . && ruff format .
	cd frontend && npm run format

seed:
	docker compose exec backend python -m scripts.seed

# which upstream model ids from catalog.yaml exist on KodikRouter (uses the key from .env)
check-models:
	docker compose exec backend python -m scripts.check_models

dev-backend:
	cd backend && alembic upgrade head && python -m scripts.seed && uvicorn app.asgi:app --reload --port 8000

dev-frontend:
	cd frontend && npm install && npm run dev

fake-upstream:
	cd backend && uvicorn scripts.fake_upstream:app --port 9000

.env:
	cp .env.example .env
	@echo "Created .env from .env.example - put your KODIKROUTER_API_KEY in it."
