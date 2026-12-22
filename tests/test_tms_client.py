from __future__ import annotations

import httpx
import pytest

from app.tms_client import PerKeyRateLimiter, TMSAmbiguousWriteError, TMSClient, TMSClientError


async def test_429_respects_retry_after_and_succeeds():
    calls = 0
    now = 100.0
    sleeps: list[float] = []

    def fake_clock() -> float:
        return now

    async def fake_sleep(seconds: float) -> None:
        nonlocal now
        sleeps.append(seconds)
        now += seconds

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(429, headers={"Retry-After": "2.5"}, json={"error": "rate_limit"})
        return httpx.Response(200, json={"items": [], "next_page": None})

    limiter = PerKeyRateLimiter(
        max_requests_per_minute=25, clock_fn=fake_clock, sleep_fn=fake_sleep
    )
    client = TMSClient(
        base_url="https://tms.test",
        rate_limiter=limiter,
        transport=httpx.MockTransport(handler),
        sleep_fn=fake_sleep,
        max_retries=2,
        max_retry_after_seconds=10.0,
    )
    async with client:
        data = await client.get_ndr_page(api_key="key-alpha")

    assert data["next_page"] is None
    assert calls == 2
    assert sleeps == [pytest.approx(2.5)]


async def test_500_burst_retries_and_succeeds():
    calls = 0
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls <= 2:
            return httpx.Response(500, json={"error": "internal"})
        return httpx.Response(200, json={"awb": "AWB1", "status": "open", "timeline": []})

    client = TMSClient(
        base_url="https://tms.test",
        transport=httpx.MockTransport(handler),
        sleep_fn=fake_sleep,
        jitter_fn=lambda: 0.0,
        retry_base_seconds=0.3,
        max_retries=3,
    )
    async with client:
        shipment = await client.get_shipment("AWB1", api_key="key-alpha")

    assert shipment["awb"] == "AWB1"
    assert calls == 3
    assert sleeps == [pytest.approx(0.3), pytest.approx(0.6)]


async def test_per_key_rate_limiter_isolates_tenants_and_enforces_cap():
    now = 100.0
    sleeps: list[float] = []

    def fake_clock() -> float:
        return now

    async def fake_sleep(seconds: float) -> None:
        nonlocal now
        sleeps.append(seconds)
        now += seconds

    limiter = PerKeyRateLimiter(
        max_requests_per_minute=2,
        window_seconds=60.0,
        clock_fn=fake_clock,
        sleep_fn=fake_sleep,
    )

    assert await limiter.acquire("tenant-a") == 0.0
    assert await limiter.acquire("tenant-a") == 0.0
    # Different key must NOT be blocked by tenant-a's bucket
    assert await limiter.acquire("tenant-b") == 0.0
    # Third request for tenant-a must wait ~60s
    waited = await limiter.acquire("tenant-a")
    assert waited == pytest.approx(60.0)
    assert sleeps == [pytest.approx(60.0)]


async def test_list_all_ndrs_paginates_2000_events():
    total = 2000
    per_page = 50
    pages_requested: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page"])
        pages_requested.append(page)
        start = (page - 1) * per_page
        end = min(start + per_page, total)
        items = [{"awb": f"AWB{i}", "ndr_id": f"NDR{i}"} for i in range(start, end)]
        next_page = page + 1 if end < total else None
        return httpx.Response(200, json={"items": items, "next_page": next_page})

    client = TMSClient(
        base_url="https://tms.test",
        transport=httpx.MockTransport(handler),
        rate_limiter=PerKeyRateLimiter(max_requests_per_minute=1000),
    )
    async with client:
        all_items = await client.list_all_ndrs(api_key="key-alpha", per_page=per_page)

    assert len(all_items) == total
    assert len(pages_requested) == 40
    assert all_items[0]["ndr_id"] == "NDR0"
    assert all_items[-1]["ndr_id"] == "NDR1999"


async def test_deterministic_4xx_does_not_retry():
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(422, json={"error": "invalid_pincode"})

    client = TMSClient(
        base_url="https://tms.test",
        transport=httpx.MockTransport(handler),
        max_retries=3,
    )
    async with client:
        with pytest.raises(TMSClientError) as exc_info:
            await client.update_address(
                "AWB1",
                line1="12 MG Road",
                landmark="Metro",
                city="Bengaluru",
                pincode="999999",
                api_key="key-alpha",
                idempotency_key="ndr-test-1",
            )

    assert exc_info.value.status_code == 422
    assert calls == 1


async def test_write_timeout_raises_ambiguous_write_error():
    calls = 0

    async def fake_sleep(_: float) -> None:
        return None

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ReadTimeout("dropped response", request=request)

    client = TMSClient(
        base_url="https://tms.test",
        transport=httpx.MockTransport(handler),
        sleep_fn=fake_sleep,
        max_retries=2,
    )
    async with client:
        with pytest.raises(TMSAmbiguousWriteError) as exc_info:
            await client.schedule_reattempt(
                "AWB1",
                date="2026-12-22",
                slot="afternoon",
                note="customer confirmed",
                api_key="key-alpha",
                idempotency_key="ndr-timeout-key",
            )

    assert exc_info.value.ambiguous is True
    assert calls == 3


async def test_r17_retry_after_45_honored_and_shared_across_requests():
    now = 100.0
    sleeps: list[float] = []

    def fake_clock() -> float:
        return now

    async def fake_sleep(seconds: float) -> None:
        nonlocal now
        sleeps.append(seconds)
        now += seconds

    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(429, headers={"Retry-After": "45"}, json={"error": "rate_limit"})
        return httpx.Response(200, json={"items": [], "next_page": None})

    limiter = PerKeyRateLimiter(max_requests_per_minute=25, clock_fn=fake_clock, sleep_fn=fake_sleep)
    client = TMSClient(
        base_url="https://tms.test",
        rate_limiter=limiter,
        transport=httpx.MockTransport(handler),
        sleep_fn=fake_sleep,
        max_retries=2,
        max_retry_after_seconds=60.0,
    )
    async with client:
        data = await client.get_ndr_page(api_key="tenant-a")
        assert data["next_page"] is None
        # Tenant-b must remain unaffected by tenant-a's cooldown
        waited_b = await limiter.acquire("tenant-b")
        assert waited_b == 0.0

    assert calls == 2
    assert sleeps[0] == pytest.approx(45.0)


async def test_r13_timeout_followed_by_409_preserves_ambiguity():
    calls = 0

    async def fake_sleep(_: float) -> None:
        return None

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ReadTimeout("dropped response", request=request)
        return httpx.Response(409, json={"error": "duplicate_conflict"})

    client = TMSClient(
        base_url="https://tms.test",
        transport=httpx.MockTransport(handler),
        sleep_fn=fake_sleep,
        max_retries=2,
    )
    async with client:
        with pytest.raises(TMSAmbiguousWriteError) as exc_info:
            await client.schedule_reattempt(
                "AWB_CONFLICT",
                date="2026-12-24",
                slot="evening",
                note="confirmed",
                api_key="tenant-a",
                idempotency_key="ndr-conflict-1",
            )
    assert exc_info.value.ambiguous is True


async def test_r26_get_ndr_by_awb_never_returns_mismatched_awb():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"items": [{"awb": "OTHER_AWB", "ndr_id": "NDR_OTHER"}], "next_page": None},
        )

    client = TMSClient(
        base_url="https://tms.test",
        transport=httpx.MockTransport(handler),
        rate_limiter=PerKeyRateLimiter(max_requests_per_minute=100),
    )
    async with client:
        assert await client.get_ndr_by_awb("REQUESTED_AWB", api_key="tenant-a") is None
