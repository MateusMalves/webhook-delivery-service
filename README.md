# Webhook Delivery Service

Internal webhook platform in Python: register receiver endpoints, publish
events, and get reliable, signed, observable delivery — the piece every
platform team ends up building behind "just POST to their URL".

Built with FastAPI, SQLAlchemy 2.0 and Alembic; SQLite for local dev,
PostgreSQL in Docker/CI.

## What it does

- **Endpoints** — URL, subscribed event types (exact or `*`), per-endpoint
  `max_attempts`. A signing secret (`whsec_…`) is generated at creation,
  shown exactly once, and can be rotated. SSRF guard: private/loopback/
  link-local IP literals, `localhost`, `.local` names and credentialed URLs
  are rejected (opt out for local receivers with `ALLOW_PRIVATE_TARGETS=1`).
- **Publishing** — `POST /events` fans out one delivery per matching active
  endpoint in the same transaction. Optional `idempotency_key`: replaying
  the same event returns the original; reusing the key with a different
  payload is a `409`.
- **Delivery worker** — claims due deliveries under a lease (expired leases
  are reclaimed, so a crashed worker doesn't strand deliveries), POSTs JSON
  with `X-Webhook-Id`, `X-Webhook-Event`, `X-Webhook-Attempt` and an
  HMAC-SHA256 `X-Webhook-Signature: t=<unix>,v1=<hex>` over
  `"<timestamp>.<body>"` — the Stripe-style scheme, with a reference
  `verify()` in `app/security.py` receivers can copy.
- **Retries** — 5xx, 408, 425, 429 and transport errors retry with
  exponential backoff + deterministic jitter; other 4xx are permanent.
  Exhausted deliveries land in the dead-letter state (`dead`) with full
  attempt history (status, error, response snippet, duration) and can be
  manually retried via the API.
- **Circuit breaker** — after N consecutive dead-lettered deliveries
  (default 5) an endpoint auto-disables and stops receiving fan-out until
  re-activated, which resets the counter.
- **Observability** — delivery/attempt listing with filters, `/stats`,
  API-key auth (`X-API-Key`, enabled when `API_KEY` is set), `/health` open.

## Run it

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
alembic upgrade head                      # SQLite ./webhooks.db by default
API_KEY=dev-key uvicorn app.main:app --reload
python -m app.worker --once               # or omit --once to loop
```

Or the full stack (API + worker + PostgreSQL):

```bash
docker compose up --build   # API on :8009, X-API-Key: dev-key-change-me
```

Example flow:

```bash
curl -X POST localhost:8000/endpoints -H 'X-API-Key: dev-key' \
  -H 'Content-Type: application/json' \
  -d '{"url": "https://example.com/hook", "event_types": ["deploy.finished"]}'
curl -X POST localhost:8000/events -H 'X-API-Key: dev-key' \
  -H 'Content-Type: application/json' \
  -d '{"type": "deploy.finished", "payload": {"service": "api"},
       "idempotency_key": "deploy-123"}'
curl localhost:8000/deliveries -H 'X-API-Key: dev-key'
```

Configuration is environment-driven: `DATABASE_URL`, `API_KEY`,
`ALLOW_PRIVATE_TARGETS`, `DELIVERY_TIMEOUT_SECONDS`, `BACKOFF_BASE_SECONDS`,
`BACKOFF_CAP_SECONDS`, `LEASE_SECONDS`, `AUTO_DISABLE_THRESHOLD`.

## Tests

```bash
ruff check app tests scripts migrations
pytest -q
```

The delivery engine takes an injected sender, so tests exercise signing,
backoff timing, permanent vs retryable failures, dead-letter + manual
retry, lease reclaim and the circuit breaker without any network. CI also
runs the Alembic migration against a real PostgreSQL service.

## Limitations (honest)

- The SSRF guard checks IP literals and obvious local names; it does not
  resolve DNS, so a public hostname resolving to a private address
  (DNS rebinding) is not blocked. A production deployment should resolve
  and pin/check addresses at delivery time.
- Signing secrets are stored in plaintext because HMAC needs the original
  secret; production should encrypt them at rest (KMS/envelope) — the API
  never returns them after creation/rotation.
- One worker process claims with leases, but claiming is not
  `SELECT … FOR UPDATE SKIP LOCKED`; run a single worker (or accept rare
  duplicate attempts, which receivers should dedupe via `X-Webhook-Id` —
  delivery is at-least-once by design).
- No payload size limits beyond framework defaults, no per-endpoint rate
  limiting, and no ordering guarantee between deliveries.
