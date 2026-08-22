"""
Unit-tests the token-bucket MATH independently of Redis, by re-implementing
the exact same arithmetic as rate_limiter.py's Lua script in plain Python.
This is what CI runs on every push -- no Redis container required.

(The Lua script itself is exercised by the integration test in
test_rate_limiter_integration.py, which does spin up real Redis via
docker compose in CI.)
"""
import math


def token_bucket(tokens, ts, now, capacity, refill_rate, requested=1):
    if tokens is None:
        tokens, ts = capacity, now
    elapsed = max(0, now - ts)
    tokens = min(capacity, tokens + elapsed * refill_rate)
    allowed = tokens >= requested
    if allowed:
        tokens -= requested
    return allowed, tokens, now


def test_fresh_bucket_allows_up_to_capacity():
    tokens, ts = None, 0
    now = 0
    for _ in range(5):
        allowed, tokens, ts = token_bucket(tokens, ts, now, capacity=5, refill_rate=1)
        assert allowed
    # bucket is now empty -- 6th request in the same instant must be denied
    allowed, tokens, ts = token_bucket(tokens, ts, now, capacity=5, refill_rate=1)
    assert not allowed


def test_refill_over_time_allows_more_requests():
    tokens, ts = 0, 0
    allowed, tokens, ts = token_bucket(tokens, ts, now=0, capacity=5, refill_rate=1)
    assert not allowed  # empty bucket, no time passed

    # 3 seconds pass, refill_rate=1/sec -> 3 tokens available
    allowed, tokens, ts = token_bucket(tokens, ts, now=3, capacity=5, refill_rate=1)
    assert allowed
    assert math.isclose(tokens, 2.0)


def test_never_exceeds_capacity_even_after_long_idle():
    tokens, ts = 0, 0
    # bucket sits idle for a very long time
    allowed, tokens, ts = token_bucket(tokens, ts, now=10_000, capacity=5, refill_rate=1)
    assert allowed
    assert tokens == 4  # capped at capacity(5), minus the 1 just spent


def test_burst_then_throttle_pattern():
    """Simulates a client that bursts, gets throttled, then recovers --
    the exact behavior a load test should observe against the real gateway."""
    tokens, ts = None, 0
    capacity, refill_rate = 3, 1
    results = []
    for now in [0, 0, 0, 0, 1, 2, 3]:
        allowed, tokens, ts = token_bucket(tokens, ts, now, capacity, refill_rate)
        results.append(allowed)
    # first 3 instant requests allowed (burst), 4th denied (bucket empty),
    # then one new token every second lets the next 3 through
    assert results == [True, True, True, False, True, True, True]
