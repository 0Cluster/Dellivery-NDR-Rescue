from __future__ import annotations

import asyncio
import logging
import random
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import httpx

from app.config import Settings, get_settings
from app.security import key_fingerprint

logger = logging.getLogger(__name__)

SleepFn = Callable[[float], Awaitable[None]]
ClockFn = Callable[[], float]

_AMBIGUOUS_STATUS_CODES = {408, 500, 502, 503, 504}


class TMSError(Exception):
    """Base error for TMS client operations."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        response_body: Any = None,
        ambiguous: bool = False,
        attempts: int = 1,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.response_body = response_body
        self.ambiguous = ambiguous
        self.attempts = attempts


class TMSClientError(TMSError):
    """Deterministic 4xx error (except 408/429) — retrying same payload will not help."""


class TMSAmbiguousWriteError(TMSError):
    """Write outcome is uncertain (timeout, dropped response, or exhausted 5xx/429)."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        response_body: Any = None,
        attempts: int = 1,
    ) -> None:
        super().__init__(
            message,
            status_code=status_code,
            response_body=response_body,
            ambiguous=True,
            attempts=attempts,
        )


@dataclass
class TMSWriteResponse:
    status_code: int
    data: dict[str, Any]
    attempts: int


class PerKeyRateLimiter:
    """Sliding-window async rate limiter scoped per hashed TMS API key."""

    def __init__(
        self,
        max_requests_per_minute: int = 25,
        *,
        window_seconds: float = 60.0,
        clock_fn: ClockFn = time.monotonic,
        sleep_fn: SleepFn = asyncio.sleep,
    ) -> None:
        if max_requests_per_minute < 1:
            raise ValueError("max_requests_per_minute must be >= 1")
        self._limit = max_requests_per_minute
        self._window = window_seconds
        self._clock = clock_fn
        self._sleep = sleep_fn
        self._buckets: dict[str, deque[float]] = {}
        self._cooldown_until: dict[str, float] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    def _get_lock(self, bucket_key: str) -> asyncio.Lock:
        lock = self._locks.get(bucket_key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[bucket_key] = lock
        return lock

    def set_cooldown(self, api_key: str, delay_seconds: float) -> None:
        """Share a Retry-After cooldown across all concurrent callers for this key."""
        if delay_seconds <= 0:
            return
        bucket_key = key_fingerprint(api_key)
        target = self._clock() + delay_seconds
        current = self._cooldown_until.get(bucket_key, 0.0)
        if target > current:
            self._cooldown_until[bucket_key] = target

    async def acquire(self, api_key: str) -> float:
        """Reserve one request slot for ``api_key``; returns total seconds waited."""
        bucket_key = key_fingerprint(api_key)
        lock = self._get_lock(bucket_key)
        waited = 0.0

        async with lock:
            timestamps = self._buckets.setdefault(bucket_key, deque())
            while True:
                now = self._clock()
                cooldown_until = self._cooldown_until.get(bucket_key, 0.0)
                if cooldown_until > now:
                    delay = max(0.01, cooldown_until - now)
                    await self._sleep(delay)
                    waited += delay
                    continue

                cutoff = now - self._window
                while timestamps and timestamps[0] <= cutoff:
                    timestamps.popleft()

                if len(timestamps) < self._limit:
                    timestamps.append(now)
                    return waited

                delay = max(0.01, (timestamps[0] + self._window) - now)
                await self._sleep(delay)
                waited += delay


def _parse_retry_after(header_value: str | None, default_delay: float, max_delay: float) -> float:
    if not header_value:
        return min(default_delay, max_delay)
    try:
        parsed = float(header_value.strip())
        if parsed < 0:
            return min(default_delay, max_delay)
        return min(parsed, max_delay)
    except ValueError:
        return min(default_delay, max_delay)


def _safe_json(response: httpx.Response) -> Any:
    if not response.content:
        return {}
    try:
        return response.json()
    except ValueError:
        return {"raw": response.text[:500]}


class TMSClient:
    """Async Dellivery TMS client with per-key rate limiting, retries, and pagination."""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        rate_limiter: PerKeyRateLimiter | None = None,
        max_retries: int | None = None,
        timeout_seconds: float | None = None,
        retry_base_seconds: float | None = None,
        retry_max_seconds: float | None = None,
        max_retry_after_seconds: float | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep_fn: SleepFn = asyncio.sleep,
        jitter_fn: Callable[[], float] | None = None,
        settings: Settings | None = None,
    ) -> None:
        cfg = settings or get_settings()
        self.base_url = (base_url or cfg.tms_base_url).rstrip("/")
        self.max_retries = cfg.tms_write_max_retries if max_retries is None else max_retries
        self.timeout_seconds = (
            cfg.tms_request_timeout_seconds if timeout_seconds is None else timeout_seconds
        )
        self.retry_base_seconds = (
            cfg.tms_retry_base_seconds if retry_base_seconds is None else retry_base_seconds
        )
        self.retry_max_seconds = (
            cfg.tms_retry_max_seconds if retry_max_seconds is None else retry_max_seconds
        )
        self.max_retry_after_seconds = (
            cfg.tms_max_retry_after_seconds
            if max_retry_after_seconds is None
            else max_retry_after_seconds
        )
        self._sleep = sleep_fn
        self._jitter = jitter_fn or (lambda: random.uniform(0.0, 0.25))
        self.rate_limiter = rate_limiter or PerKeyRateLimiter(
            max_requests_per_minute=cfg.tms_rate_limit_rpm,
            sleep_fn=sleep_fn,
        )
        self._client = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=httpx.Timeout(self.timeout_seconds),
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> TMSClient:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()

    def _backoff_delay(self, attempt_index: int) -> float:
        base = min(self.retry_base_seconds * (2**attempt_index), self.retry_max_seconds)
        return min(base + (self._jitter() * base if base > 0 else 0.0), self.retry_max_seconds)

    async def _request(
        self,
        method: str,
        path: str,
        *,
        api_key: str,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
        is_write: bool = False,
    ) -> tuple[int, Any, int]:
        if not api_key:
            raise ValueError("api_key is required for every TMS request.")

        headers = {"Authorization": f"Bearer {api_key}"}
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key

        fp = key_fingerprint(api_key)
        last_error_msg = ""
        last_status: int | None = None
        last_body: Any = None
        ambiguous_seen = False

        max_attempts = self.max_retries + 1
        for attempt in range(1, max_attempts + 1):
            await self.rate_limiter.acquire(api_key)
            try:
                response = await self._client.request(
                    method,
                    path,
                    params=params,
                    json=json_body,
                    headers=headers,
                )
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                ambiguous_seen = is_write
                last_error_msg = f"{type(exc).__name__}: {exc}"
                logger.warning(
                    "TMS %s %s network error (tenant=%s attempt=%d/%d): %s",
                    method,
                    path,
                    fp,
                    attempt,
                    max_attempts,
                    type(exc).__name__,
                )
                if attempt < max_attempts:
                    await self._sleep(self._backoff_delay(attempt - 1))
                    continue
                if is_write:
                    raise TMSAmbiguousWriteError(
                        f"Ambiguous write failure after {attempt} attempts: {last_error_msg}",
                        status_code=None,
                        attempts=attempt,
                    ) from exc
                raise TMSError(
                    f"TMS request failed after {attempt} attempts: {last_error_msg}",
                    ambiguous=False,
                    attempts=attempt,
                ) from exc

            status = response.status_code
            body = _safe_json(response)
            last_status = status
            last_body = body

            if 200 <= status < 300:
                return status, body, attempt

            if status == 429:
                default_delay = self._backoff_delay(attempt - 1)
                delay = _parse_retry_after(
                    response.headers.get("Retry-After"),
                    default_delay=default_delay,
                    max_delay=self.max_retry_after_seconds,
                )
                # Share Retry-After cooldown across all concurrent requests for this key;
                # the next loop iteration's rate_limiter.acquire() performs the single wait.
                self.rate_limiter.set_cooldown(api_key, delay)
                logger.warning(
                    "TMS 429 rate-limited on %s %s (tenant=%s attempt=%d/%d retry_after=%.2fs)",
                    method,
                    path,
                    fp,
                    attempt,
                    max_attempts,
                    delay,
                )
                if attempt < max_attempts:
                    continue
                last_error_msg = "Rate limited (429) after max retries"
                break

            if status in _AMBIGUOUS_STATUS_CODES or status >= 500:
                if is_write:
                    ambiguous_seen = True
                last_error_msg = f"HTTP {status}"
                logger.warning(
                    "TMS %s %s returned HTTP %d (tenant=%s attempt=%d/%d)",
                    method,
                    path,
                    status,
                    fp,
                    attempt,
                    max_attempts,
                )
                if attempt < max_attempts:
                    await self._sleep(self._backoff_delay(attempt - 1))
                    continue
                break

            # Deterministic 4xx (not 408 or 429) — NEVER erase prior write ambiguity!
            if is_write and ambiguous_seen:
                raise TMSAmbiguousWriteError(
                    f"Ambiguous write followed by HTTP {status} on {method} {path}",
                    status_code=status,
                    response_body=body,
                    attempts=attempt,
                )
            raise TMSClientError(
                f"TMS rejected {method} {path} with HTTP {status}",
                status_code=status,
                response_body=body,
                attempts=attempt,
            )

        if is_write and (ambiguous_seen or last_status in _AMBIGUOUS_STATUS_CODES):
            raise TMSAmbiguousWriteError(
                f"Ambiguous write failure on {method} {path}: {last_error_msg}",
                status_code=last_status,
                response_body=last_body,
                attempts=max_attempts,
            )
        raise TMSError(
            f"TMS {method} {path} failed after {max_attempts} attempts: {last_error_msg}",
            status_code=last_status,
            response_body=last_body,
            ambiguous=ambiguous_seen,
            attempts=max_attempts,
        )

    # --- Read Endpoints ---

    async def get_ndr_page(
        self,
        *,
        api_key: str,
        status: str = "open",
        page: int = 1,
        per_page: int = 50,
        awb: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"page": page, "per_page": per_page}
        if awb:
            params["awb"] = awb
        else:
            params["status"] = status
        _, data, _ = await self._request("GET", "/v1/ndr", api_key=api_key, params=params)
        return data if isinstance(data, dict) else {"items": [], "next_page": None}

    async def get_ndr_by_awb(self, awb: str, *, api_key: str) -> dict[str, Any] | None:
        data = await self.get_ndr_page(api_key=api_key, awb=awb, page=1, per_page=50)
        items = _extract_items(data)
        if not items:
            return None
        for item in items:
            if isinstance(item, dict) and str(item.get("awb") or "").strip() == awb.strip():
                return item
        # Never return an unrelated feed item for a different AWB!
        return None

    async def list_all_ndrs(
        self,
        *,
        api_key: str,
        status: str = "open",
        per_page: int = 50,
        max_pages: int = 200,
    ) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        page: int | None = 1
        seen_pages: set[int] = set()

        while page is not None and len(seen_pages) < max_pages:
            if page in seen_pages:
                logger.warning("Pagination loop detected at page=%d; stopping.", page)
                break
            seen_pages.add(page)
            data = await self.get_ndr_page(
                api_key=api_key, status=status, page=page, per_page=per_page
            )
            if not isinstance(data, dict) or not any(
                isinstance(data.get(k), list) for k in ("items", "data", "ndrs", "results")
            ):
                raise TMSError(f"Malformed NDR pagination response at page={page}")
            items = _extract_items(data)
            results.extend(items)
            next_page = data.get("next_page")
            if next_page is None or not items:
                break
            try:
                next_page_int = int(next_page)
            except (TypeError, ValueError) as exc:
                raise TMSError(f"Malformed next_page value at page={page}") from exc
            if next_page_int in seen_pages:
                logger.warning("Pagination loop detected next_page=%d; stopping.", next_page_int)
                break
            page = next_page_int

        return results

    async def get_shipment(self, awb: str, *, api_key: str) -> dict[str, Any]:
        _, data, _ = await self._request("GET", f"/v1/shipments/{awb}", api_key=api_key)
        return data if isinstance(data, dict) else {}

    async def check_pincode(self, pincode: str, *, api_key: str) -> dict[str, Any]:
        """Serviceability lookup (used by Track C Bonus 1 when feature-flagged on)."""
        _, data, _ = await self._request("GET", f"/v1/pincodes/{pincode}", api_key=api_key)
        return data if isinstance(data, dict) else {}

    # --- Write Endpoints (always pass Idempotency-Key) ---

    async def execute_write(
        self,
        action: str,
        awb: str,
        payload: dict[str, Any],
        *,
        api_key: str,
        idempotency_key: str,
    ) -> TMSWriteResponse:
        if not idempotency_key:
            raise ValueError("idempotency_key is mandatory for every TMS write.")
        path = _ACTION_PATHS.get(action)
        if not path:
            raise ValueError(f"Unsupported TMS write action: {action}")
        formatted_path = path.format(awb=awb)
        status, body, attempts = await self._request(
            "POST",
            formatted_path,
            api_key=api_key,
            json_body=payload,
            idempotency_key=idempotency_key,
            is_write=True,
        )
        return TMSWriteResponse(
            status_code=status,
            data=body if isinstance(body, dict) else {"value": body},
            attempts=attempts,
        )

    async def schedule_reattempt(
        self, awb: str, *, date: str, slot: str, note: str, api_key: str, idempotency_key: str
    ) -> TMSWriteResponse:
        return await self.execute_write(
            "reattempt",
            awb,
            {"date": date, "slot": slot, "note": note},
            api_key=api_key,
            idempotency_key=idempotency_key,
        )

    async def update_address(
        self,
        awb: str,
        *,
        line1: str,
        landmark: str,
        city: str,
        pincode: str,
        api_key: str,
        idempotency_key: str,
    ) -> TMSWriteResponse:
        return await self.execute_write(
            "address",
            awb,
            {"line1": line1, "landmark": landmark, "city": city, "pincode": pincode},
            api_key=api_key,
            idempotency_key=idempotency_key,
        )

    async def switch_to_prepaid(
        self, awb: str, *, api_key: str, idempotency_key: str
    ) -> TMSWriteResponse:
        return await self.execute_write(
            "payment_mode",
            awb,
            {"mode": "prepaid"},
            api_key=api_key,
            idempotency_key=idempotency_key,
        )

    async def confirm_rto(
        self, awb: str, *, reason: str, api_key: str, idempotency_key: str
    ) -> TMSWriteResponse:
        return await self.execute_write(
            "rto",
            awb,
            {"reason": reason},
            api_key=api_key,
            idempotency_key=idempotency_key,
        )

    async def opt_out(
        self, awb: str, *, api_key: str, idempotency_key: str
    ) -> TMSWriteResponse:
        return await self.execute_write(
            "opt_out",
            awb,
            {},
            api_key=api_key,
            idempotency_key=idempotency_key,
        )


_ACTION_PATHS: dict[str, str] = {
    "reattempt": "/v1/shipments/{awb}/reattempt",
    "address": "/v1/shipments/{awb}/address",
    "payment_mode": "/v1/shipments/{awb}/payment-mode",
    "rto": "/v1/shipments/{awb}/rto",
    "opt_out": "/v1/shipments/{awb}/opt-out",
}


def _extract_items(data: dict[str, Any]) -> list[dict[str, Any]]:
    for key in ("items", "data", "ndrs", "results"):
        val = data.get(key)
        if isinstance(val, list):
            return val
    return []


_SHARED_TMS_CLIENT: TMSClient | None = None


def set_shared_tms_client(client: TMSClient | None) -> None:
    """Register the lifespan-owned shared TMSClient for route dependencies."""
    global _SHARED_TMS_CLIENT
    _SHARED_TMS_CLIENT = client


def get_shared_tms_client() -> TMSClient:
    """Return the shared app-scoped TMSClient (lazily initialized outside lifespan)."""
    global _SHARED_TMS_CLIENT
    if _SHARED_TMS_CLIENT is None:
        _SHARED_TMS_CLIENT = TMSClient()
    return _SHARED_TMS_CLIENT


async def aclose_shared_tms_client() -> None:
    global _SHARED_TMS_CLIENT
    if _SHARED_TMS_CLIENT is not None:
        client = _SHARED_TMS_CLIENT
        _SHARED_TMS_CLIENT = None
        await client.aclose()
