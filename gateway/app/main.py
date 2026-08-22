"""
APIVolt gateway: a stateless, horizontally-scalable API gateway that adds
distributed rate limiting, response caching, and per-backend circuit
breaking in front of arbitrary backend services.

"Stateless" is the load-bearing word: this process holds no state of its
own (all rate-limit/cache state lives in Redis), which is exactly what
lets you run 1 replica or 50 identically behind a load balancer and scale
horizontally to handle high request volume.
"""
import time

import httpx
import redis.asyncio as aioredis
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from prometheus_client import Counter, Histogram, generate_latest, CONTENT_TYPE_LATEST
from tenacity import (
    retry, stop_after_attempt, wait_exponential, retry_if_exception_type,
)

from .config import settings
from .rate_limiter import RateLimiter
from .reliability import Cache, BreakerRegistry

app = FastAPI(title="APIVolt Gateway")

REQUESTS_TOTAL = Counter(
    "apivolt_requests_total", "Total proxied requests", ["service", "outcome"]
)
LATENCY = Histogram(
    "apivolt_request_latency_seconds", "End-to-end gateway latency", ["service"]
)
RATE_LIMITED_TOTAL = Counter(
    "apivolt_rate_limited_total", "Requests rejected by the rate limiter"
)
CIRCUIT_OPEN_TOTAL = Counter(
    "apivolt_circuit_open_rejections_total", "Requests rejected by an open circuit"
)


@app.on_event("startup")
async def startup():
    app.state.redis = aioredis.from_url(settings.redis_url, decode_responses=True)
    app.state.limiter = RateLimiter(app.state.redis)
    app.state.cache = Cache(app.state.redis)
    app.state.breakers = BreakerRegistry()
    app.state.http = httpx.AsyncClient(timeout=settings.backend_timeout_seconds)


@app.on_event("shutdown")
async def shutdown():
    await app.state.http.aclose()
    await app.state.redis.aclose()


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/metrics")
async def metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@retry(
    reraise=True,
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=0.05, max=0.5),
    retry=retry_if_exception_type((httpx.ConnectError, httpx.ReadTimeout)),
)
async def _call_backend(client: httpx.AsyncClient, url: str, method: str, **kwargs):
    resp = await client.request(method, url, **kwargs)
    resp.raise_for_status()
    return resp


@app.api_route("/proxy/{service}/{path:path}", methods=["GET", "POST", "PUT", "DELETE"])
async def proxy(service: str, path: str, request: Request):
    start = time.perf_counter()

    if service not in settings.backend_map:
        return JSONResponse({"error": f"unknown service '{service}'"}, status_code=404)

    client_id = request.headers.get("X-API-Key", request.client.host)

    # ---- 1. Rate limit (distributed, atomic, Redis-backed) ----
    allowed, remaining = await app.state.limiter.allow(client_id)
    headers = {"X-RateLimit-Remaining": str(int(remaining))}
    if not allowed:
        RATE_LIMITED_TOTAL.inc()
        REQUESTS_TOTAL.labels(service=service, outcome="rate_limited").inc()
        return JSONResponse(
            {"error": "rate limit exceeded"}, status_code=429, headers=headers
        )

    # ---- 2. Cache (GET only) ----
    if request.method == "GET":
        cached = await app.state.cache.get(service, path)
        if cached is not None:
            REQUESTS_TOTAL.labels(service=service, outcome="cache_hit").inc()
            LATENCY.labels(service=service).observe(time.perf_counter() - start)
            return JSONResponse(cached, headers={**headers, "X-Cache": "HIT"})

    # ---- 3. Circuit breaker ----
    breaker = app.state.breakers.get(service)
    if not breaker.allow_request():
        CIRCUIT_OPEN_TOTAL.inc()
        REQUESTS_TOTAL.labels(service=service, outcome="circuit_open").inc()
        return JSONResponse(
            {"error": f"'{service}' is currently unavailable"},
            status_code=503,
            headers=headers,
        )

    # ---- 4. Forward to backend, with retry ----
    target = f"{settings.backend_map[service]}/{path}"
    try:
        body = await request.body()
        resp = await _call_backend(
            app.state.http, target, request.method,
            content=body if body else None,
            params=dict(request.query_params),
        )
        breaker.record_success()
    except Exception:
        breaker.record_failure()
        REQUESTS_TOTAL.labels(service=service, outcome="backend_error").inc()
        return JSONResponse(
            {"error": "backend request failed"}, status_code=502, headers=headers
        )

    payload = resp.json()
    if request.method == "GET":
        await app.state.cache.set(service, path, payload)

    REQUESTS_TOTAL.labels(service=service, outcome="success").inc()
    LATENCY.labels(service=service).observe(time.perf_counter() - start)
    return JSONResponse(payload, headers={**headers, "X-Cache": "MISS"})
