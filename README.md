# Allo Inventory (Django)

[![CI](https://github.com/PrajwalSdharani36/allo-inventory-django/actions/workflows/ci.yml/badge.svg)](https://github.com/PrajwalSdharani36/allo-inventory-django/actions/workflows/ci.yml)

A multi-warehouse inventory **reservation API** built with Django and Django REST Framework.
A checkout holds stock for 10 minutes and then confirms or releases it. Under heavy concurrent
traffic the API never sells more units than exist.

> **Ported from:** [PrajwalSdharani36/allo-inventory](https://github.com/PrajwalSdharani36/allo-inventory),
> the original Next.js + Prisma + Neon + Upstash version. Paths, JSON field names (camelCase) and
> status codes are unchanged, so this is a drop-in replacement for the original API.

- **Live API:** _LIVE_URL_
- **Swagger UI:** _LIVE_URL_/api/docs

---

## Architecture

```mermaid
flowchart LR
    C[Client / checkout] -->|HTTPS JSON| V

    subgraph Django["Django + DRF (gunicorn on Render)"]
        V[views.py<br/>validate · serialize] --> S[services.py<br/>business rules]
        V <-->|Idempotency-Key cache| I[idempotency.py]
    end

    S -->|"1 · SET lock:reserve:{p}:{w} NX PX 8000<br/>Lua compare-and-delete"| R[(Redis<br/>Upstash)]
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
- Errors (409, 429, …) are not cached, so a client can retry the same key and succeed once stock
  frees up.

## API

| Method | Path | Success | Errors |
|---|---|---|---|
| GET | `/api/products` | 200: products with `totalUnits`, `reservedUnits`, `availableUnits` per warehouse | |
| GET | `/api/warehouses` | 200 | |
| POST | `/api/reservations` `{productId, warehouseId, quantity}` | 201 | 400 invalid body (quantity must be an integer from 1 to 10) · 404 product/warehouse/stock row not found · 409 `{error, available}` insufficient stock · 429 lock contention (`Retry-After: 1`) |
| GET | `/api/reservations/{id}` | 200 | 404 |
| POST | `/api/reservations/{id}/confirm` | 200 (deducts `totalUnits`) | 404 · 409 not PENDING · 410 expired (now RELEASED) |
| POST | `/api/reservations/{id}/release` | 200 (also if already RELEASED) | 404 · 409 already CONFIRMED |
| GET | `/api/cron/expire` | 200 `{releasedCount, ranAt}` | 401 without `Authorization: Bearer <CRON_SECRET>` |
| GET | `/api/docs` · `/api/schema` | Swagger UI · OpenAPI 3 | |
| GET | `/api/health` | 200 (Render health check) | |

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

## Tests

```powershell
pytest            # 53 tests; Postgres + Redis from docker compose must be running
```

The suite covers every endpoint and every status code above, lazy expiry, 410-on-expired confirm,
idempotent replay (including the DB fallback), Redis-down fallback, and three concurrency tests
that use real threads against real Postgres and Redis (`transaction=True`):

- 50 parallel reserves on stock of 10 (retrying on 429): exactly **10 × 201, 40 × 409**, available = 0
- the same with the Redis lock disabled (row lock alone)
- a double confirm while the row lock is held: one 200, one 409, stock deducted once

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

_LIVE_LOAD_TEST_

## Deployment (all free tiers)

- **Render** web service from `render.yaml` (gunicorn + WhiteNoise; migrations run in the build).
- **Neon** Postgres: use the **direct** (non-pooled) connection string as `DATABASE_URL`.
- **Upstash** Redis: the `rediss://default:…@….upstash.io:6379` URL as `REDIS_URL`.
- **GitHub Actions**: `ci.yml` runs migrations, deploy checks, schema validation, the full test
  suite on Postgres 16 + Redis 7, and a gitleaks secret scan. `expire-cron.yml` calls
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

The original's Next.js storefront pages are not ported. This repository is the backend API only.

## Stack

Python 3.12+ · Django 6.1 · Django REST Framework 3.18 · psycopg 3 · redis-py 8 · drf-spectacular ·
django-environ · gunicorn · WhiteNoise · pytest + pytest-django · PostgreSQL 16 · Redis 7
