from __future__ import annotations

from app.services.breaker import CircuitBreaker


def test_breaker_opens_after_threshold():
    breaker = CircuitBreaker(failure_threshold=3, reset_timeout=60.0)
    assert breaker.state == "closed"
    breaker.record_failure()
    breaker.record_failure()
    assert breaker.state == "closed"
    breaker.record_failure()
    assert breaker.state == "open"
    assert breaker.allow() is False


def test_breaker_half_open_then_close():
    import time
    breaker = CircuitBreaker(failure_threshold=1, reset_timeout=0.05)
    breaker.record_failure()
    assert breaker.state == "open"
    time.sleep(0.06)
    assert breaker.state == "half_open"
    assert breaker.allow() is True
    breaker.record_success()
    assert breaker.state == "closed"


def test_breaker_half_open_failure_reopens():
    import time
    breaker = CircuitBreaker(failure_threshold=1, reset_timeout=0.05)
    breaker.record_failure()
    time.sleep(0.06)
    assert breaker.state == "half_open"
    breaker.record_failure()
    assert breaker.state == "open"
