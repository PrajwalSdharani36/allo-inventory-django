"""Hammer a RUNNING server with concurrent reservations for the last few units.

Standard library only, so it runs anywhere Python 3.12+ does:

    python scripts/load_test.py                          # local server
    python scripts/load_test.py --base-url https://your-app.onrender.com

What it does:
  1. Picks a product/warehouse pair with at least --units available.
  2. Places "filler" reservations until exactly --units remain.
  3. Fires --requests concurrent POST /api/reservations (quantity 1) at once.
  4. Re-reads availability and checks for oversell:
       oversells = successes beyond the units that were available, plus any
       negative availability or reserved > total afterwards.
  5. Releases every reservation it created (unless --keep).
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor


def call(base: str, method: str, path: str, body: dict | None = None, timeout: float = 30) -> tuple[int, dict]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        base + path, data=data, method=method, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:
            return res.status, json.loads(res.read() or b"{}")
    except urllib.error.HTTPError as err:
        payload = err.read()
        try:
            return err.code, json.loads(payload or b"{}")
        except json.JSONDecodeError:
            return err.code, {"raw": payload[:200].decode(errors="replace")}
    except (urllib.error.URLError, TimeoutError, ConnectionError) as err:
        return 0, {"error": str(err)}


def find_stock(base: str, units: int) -> tuple[dict, dict]:
    status, products = call(base, "GET", "/api/products")
    if status != 200:
        sys.exit(f"GET /api/products failed: {status} {products}")
    for product in products:
        for stock in product["stocks"]:
            if stock["availableUnits"] >= units:
                return product, stock
    sys.exit(f"No product/warehouse has {units} units available. Run `python manage.py seed` first.")


def availability(base: str, product_id: str, warehouse_id: str) -> dict:
    _, products = call(base, "GET", "/api/products")
    product = next(p for p in products if p["id"] == product_id)
    return next(s for s in product["stocks"] if s["warehouseId"] == warehouse_id)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--requests", type=int, default=100)
    parser.add_argument("--units", type=int, default=5, help="units left when the burst starts")
    parser.add_argument("--retries", type=int, default=0, help="retry a 429 up to N times (exponential backoff, full jitter)")
    parser.add_argument("--keep", action="store_true", help="don't release reservations afterwards")
    args = parser.parse_args()
    base = args.base_url.rstrip("/")

    product, stock = find_stock(base, args.units)
    pid, wid = product["id"], stock["warehouseId"]

    created: list[str] = []
    to_fill = stock["availableUnits"] - args.units
    while to_fill > 0:
        qty = min(10, to_fill)
        status, body = call(base, "POST", "/api/reservations", {"productId": pid, "warehouseId": wid, "quantity": qty})
        if status == 429:
            time.sleep(0.05)
            continue
        if status != 201:
            sys.exit(f"Filler reservation failed: {status} {body}")
        created.append(body["id"])
        to_fill -= qty

    before = availability(base, pid, wid)
    print(f"Target   : {product['name']} @ {stock['warehouseName']}")
    print(f"Before   : total={before['totalUnits']} reserved={before['reservedUnits']} available={before['availableUnits']}")
    print(f"Firing   : {args.requests} concurrent reserve requests (quantity 1 each, retries on 429: {args.retries})")

    barrier = threading.Barrier(args.requests)
    payload = {"productId": pid, "warehouseId": wid, "quantity": 1}

    seen_429 = Counter()

    def fire(i: int) -> tuple[int, dict]:
        rng = random.Random(i)
        barrier.wait()
        for attempt in range(args.retries + 1):
            status, body = call(base, "POST", "/api/reservations", payload)
            if status != 429:
                break
            seen_429[i] += 1
            # Exponential backoff with full jitter, capped at 0.5 s.
            time.sleep(rng.uniform(0, min(0.5, 0.01 * 2**attempt)))
        return status, body

    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=args.requests) as pool:
        results = list(pool.map(fire, range(args.requests)))
    elapsed = time.perf_counter() - started

    codes = Counter(status for status, _ in results)
    successes = codes.get(201, 0)
    created.extend(body["id"] for status, body in results if status == 201)

    after = availability(base, pid, wid)
    oversells = max(0, successes - before["availableUnits"])
    if after["availableUnits"] < 0 or after["reservedUnits"] > after["totalUnits"]:
        oversells += 1
    expected_after = before["availableUnits"] - successes

    print(f"Elapsed  : {elapsed:.2f}s")
    print(f"201 successes : {successes}")
    print(f"409 sold out  : {codes.get(409, 0)}")
    print(f"429 contention: {codes.get(429, 0)} final ({sum(seen_429.values())} 429 responses seen incl. retried)")
    other = {c: n for c, n in codes.items() if c not in (201, 409, 429)}
    print(f"other         : {other or 0}")
    print(f"After    : total={after['totalUnits']} reserved={after['reservedUnits']} available={after['availableUnits']} (expected {expected_after})")
    print(f"OVERSELLS     : {oversells}")

    if not args.keep:
        for rid in created:
            call(base, "POST", f"/api/reservations/{rid}/release")
        print(f"Cleanup  : released {len(created)} reservation(s)")

    sys.exit(1 if oversells or after["availableUnits"] != expected_after else 0)


if __name__ == "__main__":
    main()
