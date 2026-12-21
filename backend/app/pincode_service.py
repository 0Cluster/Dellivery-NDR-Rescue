from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any

from app.tms_client import TMSClient, TMSClientError, TMSError

VALID_PINCODE_RE = re.compile(r"^\d{6}$")

_CITY_ALIASES: dict[str, str] = {
    "bangalore": "bengaluru",
    "bombay": "mumbai",
    "calcutta": "kolkata",
    "madras": "chennai",
    "gurgaon": "gurugram",
    "baroda": "vadodara",
    "trichy": "tiruchirappalli",
    "cochin": "kochi",
    "ernakulam": "kochi",
    "prayagraj": "allahabad",
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_city_name(value: str | None) -> str:
    raw = str(value or "").strip().lower()
    if not raw:
        return ""
    cleaned = re.sub(r"[^a-z\u0900-\u097F\u0B80-\u0BFF\s]", " ", raw)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return _CITY_ALIASES.get(cleaned, cleaned)


def cities_equivalent(a: str | None, b: str | None) -> bool:
    na, nb = normalize_city_name(a), normalize_city_name(b)
    if not na or not nb:
        return True
    if na == nb:
        return True
    # Tolerate qualifiers like "Bengaluru Urban" vs "Bengaluru".
    ta, tb = set(na.split()), set(nb.split())
    return bool(ta and tb and (ta <= tb or tb <= ta))


@dataclass(frozen=True)
class PincodeLookupResult:
    pincode: str
    valid: bool | None
    serviceable: bool | None
    cached: bool
    checked_at: str
    city: str | None = None
    state: str | None = None
    error: str | None = None


@dataclass
class _CacheEntry:
    expires_at: float
    result: PincodeLookupResult


class PincodeServiceCache:
    """Short-TTL cache scoped by tenant key fingerprint + pincode."""

    def __init__(self, clock_fn: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock_fn
        self._entries: dict[tuple[str, str], _CacheEntry] = {}

    def get(self, cache_key: tuple[str, str]) -> PincodeLookupResult | None:
        entry = self._entries.get(cache_key)
        if entry is None:
            return None
        if entry.expires_at <= self._clock():
            self._entries.pop(cache_key, None)
            return None
        return replace(entry.result, cached=True)

    def set(
        self,
        cache_key: tuple[str, str],
        result: PincodeLookupResult,
        *,
        ttl_seconds: int | float,
    ) -> None:
        if ttl_seconds <= 0:
            return
        self._entries[cache_key] = _CacheEntry(
            expires_at=self._clock() + float(ttl_seconds),
            result=replace(result, cached=False),
        )

    def clear(self) -> None:
        self._entries.clear()


_DEFAULT_CACHE = PincodeServiceCache()


def clear_pincode_cache() -> None:
    _DEFAULT_CACHE.clear()


def _parse_lookup_payload(pincode: str, data: dict[str, Any], checked_at: str) -> PincodeLookupResult:
    raw_valid = data.get("valid")
    valid = bool(raw_valid) if raw_valid is not None else True
    raw_serviceable = data.get("serviceable", data.get("is_serviceable"))
    if raw_serviceable is None:
        raw_serviceable = data.get("available")
    serviceable = bool(raw_serviceable) and valid
    city = data.get("city") or data.get("district") or data.get("town")
    state = data.get("state") or data.get("region")
    return PincodeLookupResult(
        pincode=pincode,
        valid=valid,
        serviceable=serviceable,
        cached=False,
        checked_at=checked_at,
        city=str(city).strip() if city else None,
        state=str(state).strip() if state else None,
    )


async def lookup_pincode_serviceability(
    tms_client: TMSClient,
    api_key: str,
    pincode: str,
    *,
    ttl_seconds: int | float = 600,
    cache: PincodeServiceCache | None = None,
) -> PincodeLookupResult:
    """Check TMS pincode serviceability with a short per-key TTL cache.

    Malformed pincodes return immediately without any TMS request. Transient read
    failures return ``serviceable=None`` (unknown) so callers can fail open and
    let the authoritative TMS write validate the address.
    """
    from app.security import key_fingerprint

    pin = str(pincode or "").strip()
    checked_at = _now_iso()
    if not VALID_PINCODE_RE.match(pin):
        return PincodeLookupResult(
            pincode=pin,
            valid=False,
            serviceable=False,
            cached=False,
            checked_at=checked_at,
        )

    active_cache = cache if cache is not None else _DEFAULT_CACHE
    cache_key = (key_fingerprint(api_key), pin)
    cached = active_cache.get(cache_key)
    if cached is not None:
        return cached

    try:
        data = await tms_client.check_pincode(pin, api_key=api_key)
    except TMSClientError as exc:
        # Deterministic 4xx (e.g. 40002 malformed / 422 rejected): report unserviceable.
        result = PincodeLookupResult(
            pincode=pin,
            valid=False,
            serviceable=False,
            cached=False,
            checked_at=checked_at,
            error=f"tms_http_{exc.status_code}",
        )
        active_cache.set(cache_key, result, ttl_seconds=ttl_seconds)
        return result
    except TMSError as exc:
        return PincodeLookupResult(
            pincode=pin,
            valid=None,
            serviceable=None,
            cached=False,
            checked_at=checked_at,
            error=f"tms_unavailable_after_{exc.attempts}_attempts",
        )

    result = _parse_lookup_payload(pin, data if isinstance(data, dict) else {}, checked_at)
    active_cache.set(cache_key, result, ttl_seconds=ttl_seconds)
    return result
