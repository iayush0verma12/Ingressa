# APIVolt — a distributed, rate-limited API Gateway

A stateless API gateway that sits in front of backend services and adds
**distributed rate limiting**, **response caching**, and **per-backend
circuit breaking** — the three things that stand between "handles a few
requests" and "handles a few million."

Built to explore, in code, the question that keeps showing up in senior
backend interviews: *"design a rate limiter"* is easy for one server and
genuinely hard once you have N gateway replicas sharing state. This repo
is the working answer, not just the diagram.

## Why this design

**The core problem.** With N gateway replicas all checking the same
Redis, a naive `GET counter → check → INCR` is three round trips. Two
replicas can both read `tokens=1`, both decide "allow," both decrement —
and a bucket with one token left just let two requests through. That race
condition is invisible in a single-instance demo and very real in
production.

**The fix.** [`rate_limiter.py`](gateway/app/rate_limiter.py) implements
a token-bucket limiter as a single Redis Lua script (`EVAL`), so the
read-check-write happens as one atomic operation on the Redis server
itself — no client-side race window, no matter how many replicas call it
concurrently. This is verified directly in
[`tests`](#tests): 20 concurrent requests against a bucket with capacity
5 allow **exactly 5**, every time.

**Why token bucket over sliding window.** Token bucket allows short
bursts (good for real client behavior — a page load fires several calls
at once) while still enforcing a steady-state rate, and it's O(1) memory
per client (one hash, two fields) versus a sliding-window-log's O(n)
timestamps per client. The trade-off: it's slightly more permissive at
the burst boundary than a strict sliding window. For this use case
(protecting backend capacity, not billing precision), that trade-off is
the right one.

**Why stateless gateway replicas.** All rate-limit and cache state lives
in Redis, not in the gateway process. That's what makes `docker compose
up --scale gateway=3` safe — every replica is interchangeable, and nginx
can round-robin across them with zero sticky-session logic.

**Where this breaks at extreme scale (and the honest next step).** A
single Redis instance tops out around 100–200K ops/sec. Since each rate
check is one `EVALSHA`, that's roughly the ceiling for this design as
written — well short of "millions of requests/sec." The standard next
step is either (a) Redis Cluster with the bucket key hash-tagged per
client (already done here — see the `{client_id}` hash tag in
`rate_limiter.py` — so resharding is a config change, not a rewrite), or
(b) a local-counter-plus-periodic-sync approach that trades strict
accuracy for removing Redis from the hot path entirely. Documenting this
limitation honestly is deliberate — it's the difference between a
demo and a design.

## Architecture

```mermaid
flowchart LR
    Client -->|HTTP| Nginx[nginx :8080]
    Nginx --> GW1[gateway replica 1]
    Nginx --> GW2[gateway replica 2]
    Nginx --> GW3[gateway replica N]
    GW1 & GW2 & GW3 --> Redis[(Redis\nrate-limit state + cache)]
    GW1 & GW2 & GW3 -->|circuit breaker + retry| Backend[backend-mock service]
```

Per-request flow inside the gateway:

```
request → rate limiter (Redis, atomic) → 429 if denied
        → cache lookup (GET only)       → return cached on HIT
        → circuit breaker check         → 503 fast-fail if backend is down
        → forward to backend (with retry + backoff)
        → cache the response, return it
```

## Project layout

```
gateway/          # the gateway service (FastAPI, async)
  app/
    main.py        # routes: /proxy/{service}/{path}, /health, /metrics
    rate_limiter.py # atomic Redis token bucket
    reliability.py  # response cache + circuit breaker
    config.py       # env-driven settings
backend_mock/      # stand-in backend with injected latency + failures,
                   # so retry/circuit-breaker logic has something to react to
load_test/
  locustfile.py    # simulates hundreds of distinct API-key clients
tests/             # unit + logic tests, no live Redis required (fakeredis)
nginx/nginx.conf   # load balancer with dynamic replica re-resolution
docker-compose.yml
```

## Running it locally

```bash
docker compose up --build --scale gateway=3
```

This starts Redis, the mock backend, 3 gateway replicas, and nginx in
front of them on `http://localhost:8080`.

```bash
curl http://localhost:8080/proxy/inventory/items/42 \
  -H "X-API-Key: demo-client"
```

## Tests

```bash
pip install -r gateway/requirements.txt pytest fakeredis lupa
pytest tests/ -v
```

Runs in well under a second, no Docker required — the rate-limiter logic
is tested against the real Lua script via `fakeredis`, and the
concurrency test (`asyncio.gather` of 20 simultaneous requests against a
bucket of capacity 5) is what actually proves the atomicity claim above,
not just asserts it.

## Load testing (and getting real numbers, not claimed ones)

```bash
pip install locust
docker compose up --build --scale gateway=3
locust -f load_test/locustfile.py --host http://localhost:8080
```

Open `http://localhost:8089`, set concurrent users and spawn rate, run
for a sustained window (5–10 min minimum), then pull real numbers into
the table below from the Locust UI — don't estimate them.

| Metric | Result |
|---|---|
| Sustained RPS | *(fill in after running)* |
| p50 latency | *(fill in)* |
| p95 latency | *(fill in)* |
| p99 latency | *(fill in)* |
| Error rate | *(fill in)* |
| Total requests in run | *(fill in)* |
| Gateway replicas | 3 |

Numbers here should be labeled as **load-tested / simulated traffic**,
not production traffic — that's an honest and still very strong claim on
a resume; don't round it up to something it isn't.

## Tech stack

Python, FastAPI, Redis (Lua scripting via `EVAL`), Docker Compose, nginx,
Prometheus client, Locust, pytest.
