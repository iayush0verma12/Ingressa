"""
Distributed token-bucket rate limiter.

Why this needs a Lua script (and why that's the actual interview question):
------------------------------------------------------------------------
With N gateway replicas all talking to the same Redis, a naive
"GET counter -> check -> INCR" sequence is three separate round trips.
Two replicas can both read tokens=1, both decide "allow", and both
decrement -- so a bucket with 1 token left just let 2 requests through.
That's the classic distributed race condition interviewers probe for.

The fix: do the read-check-write as ONE atomic operation on the Redis
server itself via EVAL. Redis executes a Lua script single-threaded and
atomically, so no other client's command can interleave with it -- the
race window disappears entirely, no matter how many gateway replicas
are calling it concurrently.
"""
import time

import redis.asyncio as aioredis

from .config import settings

# KEYS[1] = bucket key, e.g. "ratelimit:{api_key}"
# ARGV[1] = capacity (max burst)
# ARGV[2] = refill_rate (tokens/sec)
# ARGV[3] = now (unix time, float, passed in from Python so all replicas
#           agree on "now" via NTP rather than trusting Redis's clock)
# ARGV[4] = requested tokens (normally 1)
TOKEN_BUCKET_LUA = """
local key = KEYS[1]
local capacity = tonumber(ARGV[1])
local refill_rate = tonumber(ARGV[2])
local now = tonumber(ARGV[3])
local requested = tonumber(ARGV[4])

local bucket = redis.call('HMGET', key, 'tokens', 'ts')
local tokens = tonumber(bucket[1])
local ts = tonumber(bucket[2])

if tokens == nil then
  tokens = capacity
  ts = now
end

-- Refill based on elapsed time since the bucket was last touched.
local elapsed = math.max(0, now - ts)
tokens = math.min(capacity, tokens + (elapsed * refill_rate))

local allowed = 0
if tokens >= requested then
  tokens = tokens - requested
  allowed = 1
end

redis.call('HMSET', key, 'tokens', tokens, 'ts', now)
-- Let the bucket expire if the client goes quiet, so we don't leak
-- memory holding rate-limit state for clients that never come back.
redis.call('EXPIRE', key, math.ceil(capacity / refill_rate) + 5)

return {allowed, tokens}
"""


class RateLimiter:
    def __init__(self, redis_client: aioredis.Redis):
        self._redis = redis_client
        self._script = self._redis.register_script(TOKEN_BUCKET_LUA)

    async def allow(
        self,
        client_id: str,
        capacity: int | None = None,
        refill_rate: float | None = None,
        cost: int = 1,
    ) -> tuple[bool, float]:
        """Returns (allowed, tokens_remaining)."""
        capacity = capacity or settings.rate_limit_capacity
        refill_rate = refill_rate or settings.rate_limit_refill_per_sec
        key = f"ratelimit:{{{client_id}}}"  # hash-tag braces: keeps this
        # key on one slot if you ever move to Redis Cluster.

        allowed, remaining = await self._script(
            keys=[key],
            args=[capacity, refill_rate, time.time(), cost],
        )
        return bool(allowed), float(remaining)
