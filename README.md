# Allo Inventory (Django)

[![CI](https://github.com/PrajwalSdharani36/allo-inventory-django/actions/workflows/ci.yml/badge.svg)](https://github.com/PrajwalSdharani36/allo-inventory-django/actions/workflows/ci.yml)

A multi-warehouse inventory **reservation API** built with Django and Django REST Framework.
A checkout holds stock for 10 minutes and then confirms or releases it. Under heavy concurrent
traffic the API never sells more units than exist.

> **Ported from:** [PrajwalSdharani36/allo-inventory](https://github.com/PrajwalSdharani36/allo-inventory),
> the original Next.js + Prisma + Neon + Upstash version. Paths, JSON field names (camelCase) and
> status codes are unchanged, so this is a drop-in replacement for the original API.

- **Live site:** https://allo-inventory-django.onrender.com (storefront plus a live "try to oversell it" demo)
- **Swagger UI:** https://allo-inventory-django.onrender.com/api/docs (try every endpoint in the browser)

> Hosted on Render's free tier: the first request after ~15 idle minutes takes up to a minute
> while the instance wakes up.

**Highlights**
- Never oversells: a Redis lock plus a PostgreSQL `SELECT … FOR UPDATE` row lock, proven by threaded tests against real Postgres and Redis, and by a load test that CI runs on every push.
- Atomic **multi-item cart reservations** with deadlock-free global lock ordering.
- **Idempotency-Key** support with request fingerprinting (replays get `X-Idempotent-Replayed`, misuse gets 422).
- Lazy expiry: correctness never depends on the cron.
- 82 tests at 95% coverage, ruff lint and format, a Docker image, and GitHub Actions CI (tests on Python 3.12 and 3.13, a Docker load test, a gitleaks secret scan).

---

## The website

The storefront has the same pages and paths as the original Next.js app, served by Django templates
plus plain JavaScript (no build step) that call the JSON API:

- **`/`** lists products with live stock per warehouse. **Reserve** holds one unit and opens checkout.
  It also has a **live concurrency demo**: pick a product and send 50 buyers at it at once. The page
  shows how many sold, how many got "sold out" (409) or "busy, retry" (429), and that **nothing was
  oversold**. It then releases its holds.
- **`/reservation/<id>`** shows a 10-minute countdown, **Confirm purchase** (permanently deducts
  stock) and **Cancel** (releases the hold). Expired holds return 410 and show as expired.

Every element is built with `textContent`, so data from the API can never inject HTML.

## Architecture

```mermaid
flowchart LR
    C[Client / checkout] -->|HTTPS JSON| V

    subgraph Django["Django + DRF (gunicorn on Render)"]
        V[views.py<br/>validate · serialize] --> S[services.py<br/>business rules]
        V <-->|Idempotency-Key cache| I[idempotency.py]
    end

    S -->|"1 · SET lock:reserve:{p}:{w} NX PX 8000<br/>Lua compare-and-delete"| R[(Redis<br/>Render Key Value)]
    I -->|"idem:reserve:{key}<br/>idem:confirm:{key}"| R
    S -->|"2 · BEGIN; SELECT … FOR UPDATE<br/>on Stock row; INSERT; COMMIT"| P[(PostgreSQL<br/>Neon)]

    GH[GitHub Actions<br/>every 5 min] -->|"GET /api/cron/expire<br/>Bearer CRON_SECRET"| V
```

| Layer | File | Responsibility |
|---|---|---|
| HTTP | `inventory/views.py`, `serializers.py` | Strict input validation, camelCase output, idempotent replay |
| Domain | `inventory/services.py` | Availability, reserve / confirm / release / expire, all locking |
| Infra | `inventory/redis_client.py`, `idempotency.py` | Token-based Redis lock, response cache |
| Data | `inventory/models.py` | Product, Warehouse, Stock, Reservation with DB `CheckConstraint`s |

## Concurrency: two layers, and why each one exists

The core race: 100 shoppers press "Buy" on the last 5 units at the same moment. Every one of them
reads "5 available", and without coordination all 100 succeed.

**Layer 1: Redis lock per (product, warehouse).** It keeps load off the database.
`SET lock:reserve:{productId}:{warehouseId} <random-token> NX PX 8000`. Only one request per SKU
and warehouse goes on to the database at a time. The rest get a fast **429 with `Retry-After`**
instead of piling up on a Postgres row lock and holding connections. The lock is released with a
Lua script that deletes the key **only if it still holds our token**. A plain `DEL` (which the
original used) lets a slow request whose lock already expired delete the lock another request now holds.
The 8 s TTL means a crashed worker can't leave a SKU locked forever.

**Layer 2: `SELECT … FOR UPDATE` inside `transaction.atomic()`.** This one guarantees correctness.
The Stock row is locked, availability is recomputed from live reservations, and the reservation is
inserted, all in one transaction. The database stays correct even when Layer 1 doesn't help:
Redis is down (the code then logs a warning and carries on with the row lock alone), the 8 s TTL
runs out mid-request, or a second deployment points at a different Redis.

### Carts: several items, all or nothing, no deadlocks

`POST /api/reservations/batch` reserves every line of a cart, or none of them. With several rows to
lock, ordering matters. If cart X locks A then B while cart Y locks B then A, each ends up waiting
for the other: a deadlock. Both layers therefore lock in one **global order**. Redis locks are
acquired sorted by name (any already taken are released if one is busy), and Stock rows are locked
in a single `SELECT … FOR UPDATE … ORDER BY id`. `test_overlapping_carts_never_deadlock_or_oversell`
fires 30 carts, half `[A, B]` and half `[B, A]`, with and without Redis. I also checked that this
test catches the bug: locking rows in cart order instead produced **26 × HTTP 500 from Postgres
deadlocks**.

### Proof

Both layers are tested on their own: `test_fifty_parallel_reserves_never_oversell` uses both, and
`test_row_lock_alone_prevents_oversell` turns Redis off completely. I checked that the second test
can actually fail. With `select_for_update()` removed, 50 threads sold **26 of 10 units** and the
test failed.

`confirm` also takes a row lock on the Reservation, so two simultaneous confirms can't both deduct
stock (`test_confirm_waits_for_row_lock_and_sees_committed_status`). As a last line of defence,
Postgres `CheckConstraint`s reject negative `total_units` / `reserved_units` and `quantity <= 0`.

## Expiry: lazy, so it doesn't depend on the cron

```
available = Stock.total_units − SUM(quantity) of PENDING reservations with expires_at > now
```

A reservation stops counting against stock the moment `expires_at` passes, whether or not anything
has cleaned it up. `GET /api/cron/expire` (called every 5 minutes by GitHub Actions) and
`python manage.py expire_reservations` only flip stale rows from `PENDING` to `RELEASED` to keep
the data tidy. A late or skipped cron run can't cause an oversell or hide stock. Confirming an
expired reservation returns **410** and marks it `RELEASED` in the same committed transaction.

The hold window is `RESERVATION_TTL_SECONDS` (default 600).

## Idempotency

`POST /api/reservations` and `POST /api/reservations/{id}/confirm` accept an `Idempotency-Key` header.

- The first **successful** response (status + body) is cached in Redis under a per-endpoint key
  (`idem:reserve:<key>`, `idem:confirm:<key>`) for `RESERVATION_TTL_SECONDS + 60` seconds.
- A repeat with the same key returns the cached status and body with
  **`X-Idempotent-Replayed: true`** and has no side effects.
- If the cache entry is gone (eviction, Redis restart), the `UNIQUE` `idempotency_key` column on
  Reservation is the backstop. The existing reservation is replayed instead of a duplicate being
  created or a 500 being returned.
- Each key is **bound to a fingerprint of its request**. Reusing a key with a different body (another
  product, quantity, cart or reservation) returns **422** instead of silently replaying an unrelated
  response. Stripe's API uses the same rule. It is checked on both the Redis and the database path.
- Errors (409, 429, …) are not cached, so a client can retry the same key and succeed once stock
  frees up.

## API

| Method | Path | Success | Errors |
|---|---|---|---|
| GET | `/api/products` | 200: products with `totalUnits`, `reservedUnits`, `availableUnits` per warehouse | |
| GET | `/api/warehouses` | 200 | |
| POST | `/api/reservations` `{productId, warehouseId, quantity}` | 201 | 400 invalid body (quantity must be an integer from 1 to 10) · 404 product/warehouse/stock row not found · 409 `{error, available}` insufficient stock · 422 Idempotency-Key reused with a different body · 429 lock contention (`Retry-After: 1`) |
| POST | `/api/reservations/batch` `{items: [{productId, warehouseId, quantity}, …]}` | 201 `{reservations: […]}`, all or nothing | 400 (1–20 distinct lines) · 404 / 409 naming the failing `productId`/`warehouseId` · 422 · 429 |
| GET | `/api/reservations/{id}` | 200 | 404 |
| POST | `/api/reservations/{id}/confirm` | 200 (deducts `totalUnits`) | 404 · 409 not PENDING · 410 expired (now RELEASED) · 422 key reused |
| POST | `/api/reservations/{id}/release` | 200 (also if already RELEASED) | 404 · 409 already CONFIRMED |
| GET | `/api/cron/expire` | 200 `{releasedCount, ranAt}` | 401 without `Authorization: Bearer <CRON_SECRET>` |
| GET | `/api/docs` · `/api/schema` | Swagger UI · OpenAPI 3 | |
| GET | `/api/health` | 200 (Render health check) | |

Every response carries an `X-Request-ID` (an incoming one is reused), and every log line is tagged
with it, so one request can be traced through the logs.

Errors always look like `{"error": "..."}`. A 400 also carries
`details: {formErrors, fieldErrors}`, the same shape Zod's `flatten()` produced in the original.

## Run locally (Windows PowerShell)

Needs Python 3.12+, Docker Desktop and Git.

```powershell
git clone https://github.com/PrajwalSdharani36/allo-inventory-django.git
cd allo-inventory-django

docker compose up -d                      # postgres:16 on 5432, redis:7 on 6379

py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1              # if blocked: Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
pip install -r requirements-dev.txt

Copy-Item .env.example .env
python manage.py migrate
python manage.py seed                     # same 5 products / 3 warehouses / 15 stock rows as the original
python manage.py runserver
```

Open http://127.0.0.1:8000/api/docs. The admin is at `/admin` after
`python manage.py createsuperuser`.

SQLite is deliberately not supported, because it has no `SELECT … FOR UPDATE`.

To run the API itself in a container too: `docker compose --profile app up -d --build`, then
`docker compose exec app python manage.py seed`.

## Tests

```powershell
pytest --cov                          # 82 tests, 95% coverage; needs the compose services running
ruff check . ; ruff format --check .  # lint + formatting
```

The suite covers every endpoint and every status code above, lazy expiry, 410-on-expired confirm,
idempotent replay (including the DB fallback), Redis-down fallback, and three concurrency tests
that use real threads against real Postgres and Redis (`transaction=True`):

- 50 parallel reserves on stock of 10 (retrying on 429): exactly **10 × 201, 40 × 409**, available = 0
- the same with the Redis lock disabled (row lock alone)
- a double confirm while the row lock is held: one 200, one 409, stock deducted once
- 30 overlapping carts (`[A, B]` vs `[B, A]`) with and without Redis: no deadlocks, no oversell

Tests use Redis logical DB 15, so they never wipe your dev data.

## Load test

`scripts/load_test.py` (standard library only) runs against a **running** server. It reserves
filler units until exactly 5 are left, then fires 100 concurrent reserve requests at once.

```powershell
python scripts/load_test.py                       # no retries: shows the 429 shedding
python scripts/load_test.py --retries 20          # clients retry 429s with jittered backoff
python scripts/load_test.py --base-url https://<your-app>.onrender.com --retries 20
```

Real output (gunicorn, 4 workers × 8 threads, Postgres 16 + Redis 7 on one machine):

```
Target   : Apple AirPods Pro (2nd Gen) @ Bangalore South
Before   : total=5 reserved=0 available=5
Firing   : 100 concurrent reserve requests (quantity 1 each, retries on 429: 20)
Elapsed  : 3.16s
201 successes : 5
409 sold out  : 95
429 contention: 0 final (926 429 responses seen incl. retried)
other         : 0
After    : total=5 reserved=5 available=0 (expected 0)
OVERSELLS     : 0
Cleanup  : released 5 reservation(s)
```

```
Target   : Apple AirPods Pro (2nd Gen) @ Bangalore South
Before   : total=5 reserved=0 available=5
Firing   : 100 concurrent reserve requests (quantity 1 each, retries on 429: 0)
Elapsed  : 0.19s
201 successes : 2
409 sold out  : 0
429 contention: 98 final (98 429 responses seen incl. retried)
other         : 0
After    : total=5 reserved=2 available=3 (expected 3)
OVERSELLS     : 0
Cleanup  : released 2 reservation(s)
```

Without retries, Layer 1 turns away 98 of the 100 requests in 0.19 s before they reach Postgres.
With retries, exactly the 5 remaining units sell. Either way there are 0 oversells.

The same load test runs **in CI on every push** against the production Docker image (gunicorn,
4 workers) with Postgres 16 + Redis 7. Output from
[CI run #2](https://github.com/PrajwalSdharani36/allo-inventory-django/actions/runs/49575533730):

```
Firing   : 100 concurrent reserve requests (quantity 1 each, retries on 429: 20)
Elapsed  : 2.53s
201 successes : 5
409 sold out  : 95
429 contention: 0 final (762 429 responses seen incl. retried)
other         : 0
After    : total=5 reserved=5 available=0 (expected 0)
OVERSELLS     : 0
```

**Against the live deployment** (Render free instance + Neon Postgres + Render Key Value), with
the same 100 concurrent requests for the last 5 units, sent from a browser:

```
Target   : Apple AirPods Pro (2nd Gen) @ Bangalore South
Before   : total=5 reserved=0 available=5
Firing   : 100 concurrent reserve requests (quantity 1 each, retries on 429: 20)
201 successes : 5
409 sold out  : 46
429 contention: 49 final (1543 429 responses seen incl. retried)
other         : 0
After    : total=5 reserved=5 available=0 (expected 0)
OVERSELLS     : 0
```

The free instance has 0.1 CPU, so many clients run out of retries while waiting for the lock. That's
the 429s doing their job: the requests are turned away early instead of piling up on the database.

## Deployment (all free tiers)

- **Render** web service from `render.yaml` (gunicorn + WhiteNoise; migrations run in the build).
- **Neon** Postgres: use the **direct** (non-pooled) connection string as `DATABASE_URL`.
- **Render Key Value** (free, Redis-compatible) is declared in `render.yaml` and wired into
  `REDIS_URL` automatically over Render's private network. Upstash also works: set `REDIS_URL` to its
  `rediss://default:…@….upstash.io:6379` URL instead.
- **GitHub Actions**: `ci.yml` runs ruff, then migrations, Django deploy checks, OpenAPI schema
  validation and the full test suite (coverage of at least 90%) on Postgres 16 + Redis 7 for Python
  3.12 and 3.13. It also builds the Docker image, runs it, and fires `load_test.py` at it, failing on
  any oversell. Finally it runs a full-history gitleaks secret scan. `expire-cron.yml` calls
  `/api/cron/expire` every 5 minutes using the repo variable `APP_URL` and the secret `CRON_SECRET`.

Environment variables are listed in [`.env.example`](.env.example).

## Changes from the original

Behaviour matches the original except for these fixes:

1. **Confirm on an expired reservation** now really marks it `RELEASED`. The original threw inside
   its Prisma transaction, which rolled the update back.
2. **Confirm locks the reservation row**, so concurrent confirms can't deduct stock twice.
3. **The lock is released by compare-and-delete with a token**, not a plain `DEL`.
4. **Reusing an Idempotency-Key after the cache entry is gone** replays the stored reservation
   instead of returning 500 on the unique constraint.
5. **An idempotent replay keeps the original status** (201 for reserve; the original returned 200),
   and **429 responses include `Retry-After`**.
6. **The cron endpoint fails closed**: if `CRON_SECRET` is unset every call is 401. The original
   let anyone call it.
7. **Malformed JSON** returns 400 instead of 500.
8. `/api/products` runs 3 queries in total instead of one aggregate per stock row.

**Added beyond the original:** the live oversell demo on the storefront, cart (batch) reservations, request fingerprinting for idempotency
keys, request IDs, a Docker image, and [`AGENTS.md`](AGENTS.md) (conventions for AI coding agents
working in this repo).

The original's storefront pages (`/` and `/reservation/<id>`) are ported as Django templates with plain JavaScript.

## Stack

Python 3.12+ · Django 6.1 · Django REST Framework 3.18 · psycopg 3 · redis-py 8 · drf-spectacular ·
django-environ · gunicorn · WhiteNoise · pytest + pytest-django + pytest-cov · ruff · Docker ·
GitHub Actions · PostgreSQL 16 · Redis 7
