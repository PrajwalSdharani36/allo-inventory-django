# AGENTS.md

Guidance for AI coding agents (Claude Code, Cursor, Copilot, Codex…) and humans working in this repo.

## What this is
A Django + DRF inventory reservation API whose whole point is **correctness under concurrency**.
Read the "Concurrency" and "Expiry" sections of `README.md` before changing `inventory/services.py`.

## Setup and checks (run all of them before proposing a change)
```bash
docker compose up -d                       # postgres:16 + redis:7
pip install -r requirements-dev.txt
python manage.py migrate
ruff check . && ruff format --check .
pytest --cov --cov-fail-under=90           # needs the compose services running
python manage.py makemigrations --check --dry-run
```

## Rules
- **Business logic lives in `inventory/services.py`.** Views validate, call one service function and serialize. No ORM writes in views.
- **Never use SQLite**, not even in tests: the design depends on `SELECT ... FOR UPDATE`.
- **Availability is always computed live** (`total_units - active PENDING reservations`). Never trust or write `Stock.reserved_units`.
- **Locking order is global.** Redis locks are taken sorted by name, Stock rows in `id` order. A new code path that locks more than one row must keep that order, or overlapping requests will deadlock.
- **Raise domain errors** (`inventory/exceptions.py`), never return error `Response`s from services. All errors are `{"error": "...", ...}`.
- **Keep the API contract.** Paths, camelCase JSON field names and status codes are a drop-in replacement for the original Next.js API. Change them only on purpose, and update the README table.
- **Every behaviour change needs a test.** Anything touching locking needs a threaded test in `tests/test_concurrency.py` that fails without the change (check this by temporarily reverting it).
- **Never commit secrets.** `.env` is git-ignored; CI runs gitleaks.

## Map
| Path | Purpose |
|---|---|
| `inventory/services.py` | reserve, batch reserve, confirm, release, expire, availability |
| `inventory/redis_client.py` | Redis client, token lock with Lua compare-and-delete, multi-lock |
| `inventory/idempotency.py` | `Idempotency-Key` cache + request fingerprint |
| `inventory/views.py`, `serializers.py`, `urls.py` | HTTP layer, OpenAPI docs via drf-spectacular |
| `inventory/middleware.py` | `X-Request-ID` + access log |
| `tests/` | pytest suite; `test_concurrency.py` uses real threads against Postgres + Redis |
| `scripts/load_test.py` | load test against a running server (stdlib only) |
