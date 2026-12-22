from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
VALID_SLOTS = ("morning", "afternoon", "evening")


@dataclass(frozen=True)
class DateResolution:
    ok: bool
    iso_date: str | None = None
    day_offset: int | None = None
    reason: str | None = None  # sunday | out_of_range | invalid_date
    suggested_dates: tuple[str, ...] = ()


def today_ist(now: datetime | None = None) -> date:
    if now is None:
        return datetime.now(IST).date()
    if now.tzinfo is None:
        return now.replace(tzinfo=IST).date()
    return now.astimezone(IST).date()


def valid_reattempt_dates(now: datetime | None = None) -> list[date]:
    """Return all valid non-Sunday delivery dates from today to today+3 (IST)."""
    base = today_ist(now)
    return [
        base + timedelta(days=offset)
        for offset in range(0, 4)
        if (base + timedelta(days=offset)).weekday() != 6
    ]


def resolve_reattempt_date(
    *,
    day_offset: int | None = None,
    explicit_date: str | None = None,
    now: datetime | None = None,
) -> DateResolution:
    """Validate re-attempt date: today..today+3 in IST, excluding Sundays."""
    base = today_ist(now)
    suggestions = tuple(d.isoformat() for d in valid_reattempt_dates(now))

    target: date | None = None
    resolved_offset: int | None = None

    if explicit_date:
        try:
            target = date.fromisoformat(explicit_date.strip())
        except ValueError:
            return DateResolution(ok=False, reason="invalid_date", suggested_dates=suggestions)
        resolved_offset = (target - base).days
    elif day_offset is not None:
        resolved_offset = int(day_offset)
        target = base + timedelta(days=resolved_offset)
    else:
        return DateResolution(ok=False, reason="invalid_date", suggested_dates=suggestions)

    if resolved_offset < 0 or resolved_offset > 3:
        return DateResolution(
            ok=False,
            day_offset=resolved_offset,
            reason="out_of_range",
            suggested_dates=suggestions,
        )

    if target.weekday() == 6:  # Sunday
        return DateResolution(
            ok=False,
            iso_date=target.isoformat(),
            day_offset=resolved_offset,
            reason="sunday",
            suggested_dates=suggestions,
        )

    return DateResolution(
        ok=True,
        iso_date=target.isoformat(),
        day_offset=resolved_offset,
        suggested_dates=suggestions,
    )


_DAY_PATTERNS: list[tuple[re.Pattern[str], int]] = [
    # Check offset 2 BEFORE offset 1 ("நாளை மறுநாள்" contains "நாளை"!)
    (
        re.compile(
            r"\bday\s+after\s+tomorrow\b|\bparso\b|\bparson\b|परसों|நாளை\s*மறுநாள்",
            re.IGNORECASE,
        ),
        2,
    ),
    (
        re.compile(r"\btomorrow\b|\bkal\b|(?<!मरु)कल|(?<!மறு)நாளை(?!\s*மறுநாள்)", re.IGNORECASE),
        1,
    ),
    (re.compile(r"\btoday\b|\baaj\b|आज|இன்று", re.IGNORECASE), 0),
    (re.compile(r"\bin\s+3\s+days\b|\b3\s+days\s+later\b|\bteen\s+din\b", re.IGNORECASE), 3),
]

_SLOT_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bmorning\b|\bsubah\b|\bsavera\b|सुबह|காலை", re.IGNORECASE), "morning"),
    (re.compile(r"\bafternoon\b|\bdopahar\b|दोपहर|மதியம்", re.IGNORECASE), "afternoon"),
    (re.compile(r"\bevening\b|\bshaam\b|\bsham\b|शाम|மாலை", re.IGNORECASE), "evening"),
]

_ISO_DATE_RE = re.compile(r"\b(20\d{2}-\d{2}-\d{2})\b")
_SUNDAY_RE = re.compile(r"\bsunday\b|\bravivaar\b|\bravivar\b|रविवार|ஞாயிறு", re.IGNORECASE)
_IN_N_DAYS_RE = re.compile(r"\b(?:in|after)\s+(\d{1,2})\s+days?\b", re.IGNORECASE)


_NEGATED_DAY_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:not|no)\s+(?:today|tomorrow|day\s+after\s+tomorrow|kal|parso|aaj)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:today|tomorrow|day\s+after\s+tomorrow|kal|parso|aaj)\s+(?:nahi|nahin|not|mat)\b",
        re.IGNORECASE,
    ),
    re.compile(r"(?:आज|कल|परसों)\s*नहीं", re.IGNORECASE),
)


def extract_local_day_and_slot(text: str, *, now: datetime | None = None) -> tuple[int | None, str | None, str | None, bool]:
    """Locally detect (day_offset, explicit_date, slot, mentions_sunday) across EN/Hinglish/HI/TA."""
    raw = text or ""
    # Remove explicitly negated day phrases (e.g. "Kal nahi, parso shaam ko") so
    # the corrected target day wins reliably.
    cleaned = raw
    for neg_pat in _NEGATED_DAY_PATTERNS:
        cleaned = neg_pat.sub(" ", cleaned)

    day_offset: int | None = None
    explicit_date: str | None = None
    slot: str | None = None
    mentions_sunday = bool(_SUNDAY_RE.search(cleaned))

    m_iso = _ISO_DATE_RE.search(cleaned)
    if m_iso:
        explicit_date = m_iso.group(1)
    else:
        for pat, offset in _DAY_PATTERNS:
            if pat.search(cleaned):
                day_offset = offset
                break
        if day_offset is None:
            m_n = _IN_N_DAYS_RE.search(cleaned)
            if m_n:
                day_offset = int(m_n.group(1))
        if day_offset is None and mentions_sunday:
            base = today_ist(now)
            days_until_sunday = (6 - base.weekday()) % 7
            day_offset = days_until_sunday

    for pat, slot_name in _SLOT_PATTERNS:
        if pat.search(raw):
            slot = slot_name
            break

    return day_offset, explicit_date, slot, mentions_sunday
