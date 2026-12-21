"""Deterministic offline LLM stub for the Track B eval harness.

Mirrors the LLM contract (masked context in -> structured decision out) without any
network call, so the 300-conversation suite can replay fast in CI. Uses only masked
context text + non-PII flags. The real pipeline (orchestrator) still performs its own
local extraction/intent detection on the raw message before masking, so this stub
mostly returns conservative 'clarify' + detected language + local date/slot hints.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

_BACKEND_DIR = Path(__file__).resolve().parents[1] / "backend"
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app.date_utils import extract_local_day_and_slot  # noqa: E402
from app.extractors import detect_language, detect_local_intent  # noqa: E402
from app.llm_client import LLMDecision  # noqa: E402


class StubLLMClient:
    """Offline stub implementing ``LLMClientProtocol.classify``."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def classify(self, masked_context: dict[str, Any]) -> LLMDecision | None:
        self.calls.append(dict(masked_context))
        text = str(masked_context.get("masked_message") or "")
        language = detect_language(
            text, fallback=str(masked_context.get("language_hint") or "en")
        )
        local_intent = detect_local_intent(text)
        intent = local_intent if local_intent in ("address_update", "reattempt") else None
        day_offset, _explicit_date, slot, _mentions_sunday = extract_local_day_and_slot(text)

        state = str(masked_context.get("state") or "")
        if intent is None and state == "collecting_address":
            intent = "address_update"
        if intent is None and day_offset is not None:
            intent = "reattempt"

        return LLMDecision(
            intent=intent or "clarify",
            language=language,
            day_offset=day_offset,
            slot=slot,
            reply_text=None,
            provider="stub",
            model="offline-stub",
        )
