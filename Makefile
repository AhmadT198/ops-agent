.PHONY: up down migrate api web test kill-test evals evals-replay lint video e2e

up:          ## start local Postgres, Redis (+REST), QStash dev
	docker compose -f infra/docker-compose.yml up -d
down:
	docker compose -f infra/docker-compose.yml down
migrate:
	cd backend && uv run python -c "from opsagent.db import migrate; print(migrate())"
api:
	cd backend && uv run uvicorn app:app --host 0.0.0.0 --port 8000 --reload
web:
	cd web && pnpm dev
test:
	cd backend && uv run pytest -q
lint:
	cd backend && uv run ruff check src tests
kill-test:   ## kill the worker mid-send, restart it, prove exactly one email
	backend/.venv/bin/python scripts/kill_test.py
e2e:         ## browser tests; needs `make api` and `make web` running
	cd web && pnpm test:e2e
evals:       ## 25 scenarios against the live model
	cd backend && uv run python -m evals.runner --mode live
evals-replay:
	cd backend && uv run python -m evals.runner --mode replay

video:       ## narrate -> record one take -> mix + captions -> video/out/ops-agent-demo.mp4
	uv run --with piper-tts python video/narrate.py
	node video/capture.mjs
	python3 video/build.py
