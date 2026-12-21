.PHONY: test lint up down

test:
	cd backend && python -m pytest

lint:
	cd backend && python -m compileall -q app tests
	cd frontend && npm run typecheck

up:
	docker compose up -d --build

down:
	docker compose down
