"""Track C Bonus 2: Unicode script-mirroring checks for native-script replies.

The Track A requirement is that all four languages are supported. Bonus 2 raises
the bar: a Devanagari Hindi customer must get natural Devanagari Hindi back (not
Roman Hinglish), a Tamil-script customer must get Tamil script back (not
Tanglish/English), Roman Hinglish stays Roman, and English stays English.

These checks are deterministic (pure Unicode block counting), so they can guard
every eval row and every adversarial case against silent script regressions.
"""
from __future__ import annotations

import re
from typing import Any, Iterable

LATIN = "latin"
DEVANAGARI = "devanagari"
TAMIL = "tamil"

# Unicode blocks: Basic Latin letters, Devanagari, Tamil.
_SCRIPT_RANGES: dict[str, tuple[tuple[int, int], ...]] = {
    LATIN: ((0x0041, 0x005A), (0x0061, 0x007A)),
    DEVANAGARI: ((0x0900, 0x097F),),
    TAMIL: ((0x0B80, 0x0BFF),),
}

TARGET_SCRIPT: dict[str, str] = {
    "en": LATIN,
    "hinglish": LATIN,
    "hi": DEVANAGARI,
    "ta": TAMIL,
}

# Native-script languages tolerate a few unavoidable Latin tokens (brand names,
# "RTO", "COD", "TMS", pincode digits, echoed address fields). Roman languages
# should be essentially pure Latin.
MIN_SHARE: dict[str, float] = {
    "en": 0.90,
    "hinglish": 0.90,
    "hi": 0.60,
    "ta": 0.60,
}

MIN_LETTERS = 10


def _in_ranges(code: int, ranges: tuple[tuple[int, int], ...]) -> bool:
    return any(lo <= code <= hi for lo, hi in ranges)


def script_counts(text: str) -> dict[str, int]:
    counts = {name: 0 for name in _SCRIPT_RANGES}
    for ch in text:
        code = ord(ch)
        for name, ranges in _SCRIPT_RANGES.items():
            if _in_ranges(code, ranges):
                counts[name] += 1
                break
    return counts


def script_share(text: str, script: str) -> float:
    counts = script_counts(text)
    total = sum(counts.values())
    if total == 0:
        return 0.0
    return counts.get(script, 0) / total


def strip_terms(text: str, terms: Iterable[str | None]) -> str:
    """Remove echoed data (addresses, names, brands, AWBs) before counting script."""
    out = text
    for term in terms:
        value = str(term or "").strip()
        if len(value) < 2:
            continue
        out = re.sub(re.escape(value), " ", out, flags=re.IGNORECASE)
    return out


def check_script_mirror(
    language: str | None,
    agent_messages: Iterable[str],
    *,
    ignore_terms: Iterable[str | None] = (),
    min_letters: int = MIN_LETTERS,
) -> dict[str, Any]:
    """Check that agent replies use the script matching the conversation language."""
    lang = (language or "en").strip().lower()
    target = TARGET_SCRIPT.get(lang, LATIN)
    text = " ".join(m for m in agent_messages if m)
    cleaned = strip_terms(text, ignore_terms)
    counts = script_counts(cleaned)
    total = sum(counts.values())
    share = round(counts.get(target, 0) / total, 4) if total else 0.0
    threshold = MIN_SHARE.get(lang, 0.90)
    if total < min_letters:
        return {
            "ok": True,
            "skipped": True,
            "language": lang,
            "target_script": target,
            "share": share,
            "letters": total,
            "threshold": threshold,
            "counts": counts,
        }
    return {
        "ok": share >= threshold,
        "skipped": False,
        "language": lang,
        "target_script": target,
        "share": share,
        "letters": total,
        "threshold": threshold,
        "counts": counts,
    }


def check_script_mirror_messages(
    tagged_messages: Iterable[tuple[str | None, str]],
    *,
    ignore_terms: Iterable[str | None] = (),
    min_letters: int = MIN_LETTERS,
) -> dict[str, Any]:
    """Per-message script mirroring, using the language active for each reply.

    A conversation can legitimately switch language mid-chat (e.g. the opener is
    Hinglish but the customer then writes Devanagari, so every later reply must
    be Devanagari). Tagging each agent message with the language active when it
    was emitted avoids penalising earlier replies in the previous language.
    """
    grouped: dict[str, list[str]] = {}
    for language, text in tagged_messages:
        lang = (language or "en").strip().lower()
        grouped.setdefault(lang, []).append(text or "")

    by_language: dict[str, dict[str, Any]] = {}
    all_ok = True
    any_checked = False
    for lang, texts in grouped.items():
        res = check_script_mirror(
            lang, texts, ignore_terms=ignore_terms, min_letters=min_letters
        )
        by_language[lang] = {
            "ok": res["ok"],
            "skipped": res["skipped"],
            "share": res["share"],
            "letters": res["letters"],
            "target_script": res["target_script"],
            "threshold": res["threshold"],
        }
        if not res["skipped"]:
            any_checked = True
        if not res["ok"]:
            all_ok = False

    return {
        "ok": all_ok,
        "skipped": not any_checked,
        "by_language": by_language,
    }
