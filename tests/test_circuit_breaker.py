import sys
import time

sys.path.insert(0, "gateway")
from app.reliability import CircuitBreaker, CircuitState  # noqa: E402


def test_starts_closed_and_allows_requests():
    cb = CircuitBreaker(failure_threshold=3, cooldown_seconds=1)
    assert cb.state == CircuitState.CLOSED
    assert cb.allow_request()


def test_opens_after_threshold_failures():
    cb = CircuitBreaker(failure_threshold=3, cooldown_seconds=1)
    for _ in range(3):
        cb.record_failure()
    assert cb.state == CircuitState.OPEN
    assert not cb.allow_request()


def test_single_success_does_not_open_it():
    cb = CircuitBreaker(failure_threshold=3, cooldown_seconds=1)
    cb.record_failure()
    cb.record_failure()
    cb.record_success()  # resets the streak
    cb.record_failure()
    assert cb.state == CircuitState.CLOSED


def test_half_opens_after_cooldown_then_recovers_on_success():
    cb = CircuitBreaker(failure_threshold=2, cooldown_seconds=0.2)
    cb.record_failure()
    cb.record_failure()
    assert cb.state == CircuitState.OPEN

    time.sleep(0.25)
    assert cb.state == CircuitState.HALF_OPEN
    assert cb.allow_request()  # the one probe request is allowed through

    cb.record_success()
    assert cb.state == CircuitState.CLOSED


def test_half_open_failure_reopens_immediately():
    cb = CircuitBreaker(failure_threshold=2, cooldown_seconds=0.2)
    cb.record_failure()
    cb.record_failure()
    time.sleep(0.25)
    assert cb.state == CircuitState.HALF_OPEN

    cb.record_failure()  # the probe failed
    assert cb.state == CircuitState.OPEN
