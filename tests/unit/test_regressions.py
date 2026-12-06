"""
Regression tests for bugs found in review: key cool-down on unlimited
limiters, malformed forwarded headers, weighted LB wiring, real-queue
clear_all_queues, and non-blocking retries.
"""

import time

import pytest
from httpx import Headers

from nya.services.limit import RateLimiter
from nya.utils.header import HeaderUtils

# --------------------------------------------------------------------------
# RateLimiter.block_for on unlimited limiters (key cool-down after 429)
# --------------------------------------------------------------------------


def test_block_for_limits_even_without_rate_limit():
    """Cool-down must work when no key rate limit is configured."""
    limiter = RateLimiter("0")
    assert limiter.is_limited() is False

    limiter.block_for(30)

    assert limiter.is_limited() is True
    assert 0 < limiter.time_until_reset() <= 30


def test_block_for_expires_after_duration():
    limiter = RateLimiter(None)
    limiter.block_for(0.05)
    assert limiter.is_limited() is True
    time.sleep(0.06)
    assert limiter.is_limited() is False


def test_block_for_does_not_wipe_recorded_usage():
    limiter = RateLimiter("5/m")
    limiter.record()
    limiter.record()
    limiter.block_for(0.01)
    assert len(limiter.request_timestamps) == 2


def test_clear_resets_block():
    limiter = RateLimiter("0")
    limiter.block_for(30)
    limiter.clear()
    assert limiter.is_limited() is False


# --------------------------------------------------------------------------
# Malformed forwarded headers must be ignored, never raise
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "headers",
    [
        {"x-forwarded-for": "not-an-ip"},
        {"x-forwarded-for": "garbage, 10.0.0.1"},
        {"x-real-ip": ""},
        {"forwarded": "for=nonsense;proto=https"},
    ],
)
def test_parse_source_ip_ignores_malformed_values(headers):
    assert HeaderUtils.parse_source_ip_address(Headers(headers)) is None


def test_parse_source_ip_still_accepts_valid_values():
    headers = Headers({"x-forwarded-for": "203.0.113.7, 10.0.0.1"})
    assert HeaderUtils.parse_source_ip_address(headers) == "203.0.113.7"
