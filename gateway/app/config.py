"""
Central configuration for the gateway.
Everything here is overridable via environment variables (12-factor style),
which is what lets the same image run identically across N replicas.
"""
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="APIVOLT_")

    redis_url: str = "redis://redis:6379/0"

    # Token-bucket defaults — overridden per API key if needed later.
    rate_limit_capacity: int = 20        # max burst size (tokens)
    rate_limit_refill_per_sec: float = 5  # steady-state allowed rate

    # Where the gateway proxies requests to. In a real system this would
    # be a service registry lookup; here it's a static map for clarity.
    backend_map: dict[str, str] = {
        "inventory": "http://backend-mock:9000",
    }

    cache_ttl_seconds: int = 15

    # Circuit breaker
    cb_failure_threshold: int = 5     # consecutive failures before opening
    cb_cooldown_seconds: int = 10     # how long the circuit stays open

    backend_timeout_seconds: float = 2.0


settings = Settings()
