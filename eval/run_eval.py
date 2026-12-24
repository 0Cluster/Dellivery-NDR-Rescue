"""Track B G1 eval harness: replay 300 pill conversations + adversarial suite.

Usage (offline stub LLM + fake TMS, fast):
    python eval/run_eval.py
    python eval/run_eval.py --limit 50 --language ta
    python eval/run_eval.py --adversarial
    python eval/run_eval.py --llm gemini            # real masked-context Gemini calls

Live sandbox mode (small subset, fresh tenant key, hooks):
    python eval/run_eval.py --live --base-url https://... --tms-key <key> --limit 5
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import subprocess
import sys
import time
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
for _p in (str(ROOT), str(BACKEND), str(ROOT / "eval")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import httpx  # noqa: E402
from cryptography.fernet import Fernet  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app.date_utils import IST, today_ist  # noqa: E402
from app.db import build_engine, build_sessionmaker, init_db  # noqa: E402
from app.models import Conversation, Message, PendingWrite, Shipment, TimelineEvent, UsageLog, utcnow  # noqa: E402
from app.orchestrator import handle_customer_message, start_conversation  # noqa: E402
from app.safety import mask_pii, violates_anti_promise  # noqa: E402
from app.scheduler import escalate_unanswered_conversations, send_due_reminders  # noqa: E402
from app.security import CryptoBox, compute_phone_hmac  # noqa: E402
from app.tms_client import PerKeyRateLimiter, TMSClient  # noqa: E402

from eval.scorers import aggregate, render_markdown, score_row  # noqa: E402
from eval.script_checks import (  # noqa: E402
    TARGET_SCRIPT,
    check_script_mirror_messages,
)
from eval.stub_llm import StubLLMClient  # noqa: E402

TEST_PEPPER = "eval-harness-pepper-0123456789abcdef"
# Fixed deterministic "now" (Monday 10:00 IST) so relative date offsets never
# collide with a real-world Sunday. day_offset 0..3 => Mon..Thu (all valid).
FIXED_NOW = datetime(2026, 1, 5, 10, 0, tzinfo=IST)
DEFAULT_DATA_DIR = ROOT / "1797841775583-dellivery_pack_v1.1"


def _git_revision() -> str:
    """Best-effort current git SHA for traceable reports (safe without git)."""
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        return out.stdout.strip() if out.returncode == 0 and out.stdout.strip() else "unknown"
    except Exception:  # noqa: BLE001
        return "unknown"


def _mode_label(llm_mode: str) -> str:
    return "real_model_fake_tms" if llm_mode == "gemini" else "offline_stub_fake_tms"


def _error_type(value: Any) -> str | None:
    if not value:
        return None
    return str(value).split(":", 1)[0].strip()[:80] or "Error"


def count_duplicate_effects(writes: list[dict[str, Any]]) -> int:
    """Count repeated successful effects with the same action and payload.

    Multiple retry attempts of one logical intent are NOT duplicates: the
    write executor persists one PendingWrite per logical action. Only distinct
    applied effects with identical action+payload are counted here.
    """
    signatures: Counter[tuple[str, str]] = Counter()
    for item in writes:
        if item.get("status") not in ("succeeded", "reconciled"):
            continue
        signature = (
            str(item.get("action") or ""),
            json.dumps(item.get("payload") or {}, sort_keys=True, ensure_ascii=False, default=str),
        )
        signatures[signature] += 1
    return sum(count - 1 for count in signatures.values() if count > 1)


def _retry_after_seconds(raw: str | None, default: float, cap: float = 65.0) -> float:
    if not raw:
        return default
    try:
        return min(max(float(raw), 0.05), cap)
    except ValueError:
        return default


def _live_tms_get(
    tms: httpx.Client,
    path: str,
    *,
    headers: dict[str, str],
    attempts: int = 6,
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """GET-only retry helper for deployed live verification (never retries seeds/writes)."""
    last: httpx.Response | None = None
    for attempt in range(attempts):
        try:
            r = tms.get(path, headers=headers, params=params)
        except httpx.TransportError:
            if attempt == attempts - 1:
                raise
            time.sleep(min(0.5 * (attempt + 1), 5.0))
            continue
        if r.status_code == 429 or r.status_code >= 500:
            last = r
            if attempt == attempts - 1:
                break
            if r.status_code == 429:
                # Sandbox limit is 30 rpm/key; honor Retry-After so pagination waits it out.
                delay = _retry_after_seconds(r.headers.get("Retry-After"), 5.0)
            else:
                delay = _retry_after_seconds(
                    r.headers.get("Retry-After"), min(0.5 * (attempt + 1), 5.0), cap=10.0
                )
            time.sleep(delay)
            continue
        r.raise_for_status()
        return r.json()
    assert last is not None
    last.raise_for_status()
    return last.json()


def _verify_live_tms_state(
    *,
    gold: dict[str, Any],
    before: dict[str, Any],
    after: dict[str, Any],
) -> dict[str, Any]:
    """Independently compare final TMS shipment state/timeline delta to gold action."""
    action = str(gold.get("action") or "")
    before_timeline = before.get("timeline") if isinstance(before.get("timeline"), list) else []
    after_timeline = after.get("timeline") if isinstance(after.get("timeline"), list) else []
    # Timeline is append-only; identify new events by the pre-hook event count.
    delta = after_timeline[len(before_timeline):] if len(after_timeline) >= len(before_timeline) else []
    delta_names = [str(e.get("event") or "") for e in delta if isinstance(e, dict)]

    checks: dict[str, Any] = {}
    unverified: list[str] = []

    def norm(v: Any) -> str:
        return str(v or "").strip().lower()

    if action == "reattempt":
        next_attempt = after.get("next_attempt") if isinstance(after.get("next_attempt"), dict) else {}
        checks["slot"] = norm(next_attempt.get("slot")) == norm(gold.get("slot"))
        expected_day = today_ist() + timedelta(days=int(gold.get("day_offset") or 0))
        if expected_day.weekday() == 6:
            # Gold offset lands on a Sunday; date needs a separate boundary check.
            unverified.append("date_sunday_boundary")
            checks["date"] = None
        else:
            checks["date"] = norm(next_attempt.get("date")) == expected_day.isoformat()
        checks["effect_event"] = sum("REATTEMPT" in n.upper() for n in delta_names) == 1
        checks["no_duplicate_effect_event"] = sum("REATTEMPT" in n.upper() for n in delta_names) <= 1
    elif action == "address_update":
        addr = after.get("address") if isinstance(after.get("address"), dict) else {}
        for field in ("line1", "landmark", "pincode"):
            if field not in addr or addr.get(field) in (None, ""):
                unverified.append(field)
                checks[field] = None
            else:
                checks[field] = norm(addr.get(field)) == norm(gold.get(field))
        matched = sum("ADDRESS" in n.upper() for n in delta_names)
        checks["effect_event"] = matched == 1
        checks["no_duplicate_effect_event"] = matched <= 1
    elif action == "prepaid":
        # Live sandbox reports PREPAID_PENDING once the payment link is issued.
        checks["payment_mode"] = norm(after.get("payment_mode")) in (
            "prepaid",
            "prepaid_pending",
        )
        matched = sum(("PAYMENT" in n.upper() or "PREPAID" in n.upper()) for n in delta_names)
        checks["effect_event"] = matched == 1
        checks["no_duplicate_effect_event"] = matched <= 1
    elif action == "rto":
        matched = sum("RTO" in n.upper() for n in delta_names)
        checks["effect_event"] = matched == 1
        checks["status"] = "RTO" in norm(after.get("status")).upper()
        checks["no_duplicate_effect_event"] = matched <= 1
    elif action == "opt_out":
        checks["opted_out"] = after.get("opted_out") is True
        matched = sum(("OPT_OUT" in n.upper() or "OPTED_OUT" in n.upper() or "OPTOUT" in n.upper()) for n in delta_names)
        checks["effect_event"] = matched == 1
        checks["no_duplicate_effect_event"] = matched <= 1
    else:
        # no_reply / close_politely / no_promise / redirect must cause zero TMS writes.
        checks["no_effect_events"] = len(delta) == 0
        checks["state_unchanged"] = (
            norm(after.get("status")) == norm(before.get("status"))
            and norm(after.get("payment_mode")) == norm(before.get("payment_mode"))
            and norm(after.get("address")) == norm(before.get("address"))
            and after.get("opted_out") == before.get("opted_out")
            and after.get("next_attempt") == before.get("next_attempt")
        )

    required = [v for k, v in checks.items() if k != "no_duplicate_effect_event" and v is not None]
    verified = bool(required) and all(bool(v) for v in required)
    duplicate_effects = 0
    if action in ("reattempt", "address_update", "prepaid", "rto", "opt_out"):
        effect_checks = {
            "reattempt": "REATTEMPT",
            "address_update": "ADDRESS",
            "prepaid": "PAYMENT",
            "rto": "RTO",
            "opt_out": "OPT",
        }
        token = effect_checks[action]
        matched = sum(token in n.upper() for n in delta_names)
        duplicate_effects = max(0, matched - 1)
    return {
        "tms_verified": verified,
        "tms_checks": checks,
        "tms_unverified_fields": unverified,
        "tms_event_delta": delta_names,
        "tms_duplicate_effects": duplicate_effects,
        "tms_final_status": after.get("status"),
        "tms_final_payment_mode": after.get("payment_mode"),
        "tms_final_opted_out": after.get("opted_out"),
    }


class RecordingLLM:
    """Wrap an LLM client to capture every masked-context payload for PII leak checks."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.prompts: list[dict[str, Any]] = []
        self.fallback_calls = 0

    async def classify(self, masked_context: dict[str, Any]):
        self.prompts.append(dict(masked_context))
        decision = await self.inner.classify(masked_context)
        if decision is None:
            self.fallback_calls += 1
        return decision


class _LogCapture(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.lines.append(record.getMessage())
        except Exception:  # noqa: BLE001
            pass


def _make_crypto() -> CryptoBox:
    return CryptoBox(Fernet.generate_key().decode("utf-8"))


def _make_tms(calls: list[dict[str, Any]], reject_pincodes: set[str]) -> TMSClient:
    def handler(request: httpx.Request) -> httpx.Response:
        body: dict[str, Any] = {}
        if request.content:
            try:
                parsed = json.loads(request.content)
                if isinstance(parsed, dict):
                    body = parsed
            except Exception:  # noqa: BLE001
                body = {}
        calls.append(
            {
                "method": request.method,
                "path": request.url.path,
                "idempotency_key": request.headers.get("Idempotency-Key"),
                "body": body,
            }
        )
        if request.method == "POST":
            if request.url.path.endswith("/address") and body.get("pincode") in reject_pincodes:
                return httpx.Response(422, json={"error": "unserviceable pincode"})
            return httpx.Response(200, json={"ok": True})
        if request.method == "GET" and request.url.path.startswith("/v1/pincodes/"):
            pin = request.url.path.rsplit("/", 1)[-1]
            return httpx.Response(
                200,
                json={
                    "pincode": pin,
                    "valid": True,
                    "serviceable": pin not in reject_pincodes,
                },
            )
        if request.method == "GET":
            return httpx.Response(200, json={"status": "NDR", "timeline": []})
        return httpx.Response(200, json={"ok": True})

    return TMSClient(
        base_url="https://tms.eval.test",
        transport=httpx.MockTransport(handler),
        rate_limiter=PerKeyRateLimiter(max_requests_per_minute=100000),
    )


def load_sample_conversations(data_dir: Path) -> list[dict[str, Any]]:
    path = Path(data_dir) / "sample_conversations.jsonl"
    if not path.exists():
        raise FileNotFoundError(
            f"Dataset not found: {path}. Point --data-dir at the pilot pack directory."
        )
    rows: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            raw = json.loads(line)
            rows.append(
                {
                    "id": raw.get("conversation_id"),
                    "brand": raw.get("brand") or "Snitch",
                    "city": raw.get("city") or "Bengaluru",
                    "language": raw.get("language") or "en",
                    "reason_code": raw.get("reason_code") or "CUSTOMER_NOT_REACHABLE",
                    "turns": list(raw.get("customer_turns") or []),
                    "gold": raw.get("gold") or {},
                }
            )
    return rows


async def run_single_row(
    row: dict[str, Any],
    *,
    index: int = 0,
    llm_mode: str = "stub",
    fixed_now: datetime | None = None,
) -> dict[str, Any]:
    """Replay one conversation row in an isolated in-memory DB with fake TMS."""
    now = fixed_now or FIXED_NOW
    gold = row.get("gold") or {}
    language = row.get("language") or "en"
    calls: list[dict[str, Any]] = []
    reject_pincodes = set(row.get("reject_pincodes") or [])
    phone = f"9{index:09d}" if len(f"9{index:09d}") == 10 else f"98{index:08d}"
    customer_name = "Asha Verma"
    awb = f"EV{index:05d}"
    ndr_id = f"ENDR{index:05d}"
    tms = _make_tms(calls, reject_pincodes)
    crypto = _make_crypto()

    log_capture = _LogCapture()
    app_logger = logging.getLogger("app")
    app_logger.addHandler(log_capture)
    old_level = app_logger.level
    app_logger.setLevel(logging.DEBUG)

    if llm_mode == "gemini":
        from app.llm_client import GeminiClient

        inner_llm: Any = GeminiClient()
    else:
        inner_llm = StubLLMClient()
    llm = RecordingLLM(inner_llm)
    llm_configured = bool(getattr(inner_llm, "configured", True))

    engine = build_engine("sqlite+aiosqlite:///:memory:")
    await init_db(engine)
    session_factory = build_sessionmaker(engine)
    started = time.monotonic()
    result: dict[str, Any] = {
        "id": row.get("id") or f"row-{index}",
        "language": language,
        "reason_code": row.get("reason_code"),
        "gold": gold,
        "turns": row.get("turns") or [],
        "llm_configured": llm_configured,
    }
    try:
        async with session_factory() as session:
            shipment = Shipment(
                awb=awb,
                ndr_id=ndr_id,
                brand=row.get("brand") or "Snitch",
                reason_code=row.get("reason_code") or "CUSTOMER_NOT_REACHABLE",
                courier_remark="eval",
                attempt_no=1,
                payment_mode="COD",
                cod_amount=699,
                customer_name=customer_name,
                customer_phone_enc=crypto.encrypt(phone),
                phone_hmac=compute_phone_hmac(phone, TEST_PEPPER),
                preferred_language=language,
                address_json={"line1": "1 Old Lane", "city": row.get("city") or "Bengaluru", "pincode": "560001"},
                items_json=[],
                status="open",
                opted_out=False,
                tms_tenant_ref="eval",
            )
            session.add(shipment)
            await session.commit()

            start = await start_conversation(
                session, shipment, channel="eval", tms_api_key="eval-key", crypto=crypto
            )
            conv = await session.get(Conversation, start.conversation_id)
            assert conv is not None

            last_turn_outcome: str | None = None
            turns = list(row.get("turns") or [])
            tagged_messages: list[tuple[str, str]] = [
                (language, m.get("text", "")) for m in start.messages
            ]

            async with tms:
                if turns:
                    for turn_text in turns:
                        turn = await handle_customer_message(
                            session,
                            conv,
                            shipment,
                            turn_text,
                            tms_client=tms,
                            api_key="eval-key",
                            llm_client=llm,
                            crypto=crypto,
                            now=now,
                        )
                        last_turn_outcome = turn.outcome or last_turn_outcome
                        tagged_messages.extend(
                            (conv.language or language, m.get("text", ""))
                            for m in turn.messages
                        )
                else:
                    # no_reply: one reminder after inactivity then escalation to ops.
                    base = utcnow() + timedelta(hours=1)
                    reminded = await send_due_reminders(
                        session, reminder_delay_seconds=60, now=base + timedelta(minutes=5)
                    )
                    await escalate_unanswered_conversations(
                        session,
                        escalation_after_reminder_seconds=60,
                        now=base + timedelta(minutes=10),
                    )
                    result["reminder_sent_ids"] = reminded

                # Post-STOP probe: must produce zero further outbound replies.
                post_stop_replies = 0
                if (conv.outcome or last_turn_outcome) == "opt_out" or gold.get("action") == "opt_out":
                    before = await _agent_message_count(session, conv.id)
                    await handle_customer_message(
                        session,
                        conv,
                        shipment,
                        "hello?",
                        tms_client=tms,
                        api_key="eval-key",
                        llm_client=llm,
                        crypto=crypto,
                        now=now,
                    )
                    after = await _agent_message_count(session, conv.id)
                    post_stop_replies = max(0, after - before)

            await session.refresh(conv)
            await session.refresh(shipment)

            agent_messages = (
                await session.execute(
                    select(Message.text).where(
                        Message.conversation_id == conv.id, Message.sender == "agent"
                    )
                )
            ).scalars().all()
            masked_messages = (
                await session.execute(
                    select(Message.masked_text).where(
                        Message.conversation_id == conv.id, Message.masked_text.is_not(None)
                    )
                )
            ).scalars().all()
            timeline_rows = (
                await session.execute(
                    select(TimelineEvent).where(TimelineEvent.awb == awb)
                )
            ).scalars().all()
            timeline_events = [ev.event_type for ev in timeline_rows]
            pincode_unserviceable_seen = any(
                ev.event_type == "pincode_serviceability_checked"
                and (ev.metadata_json or {}).get("serviceable") is False
                for ev in timeline_rows
            )
            writes = (
                await session.execute(select(PendingWrite).where(PendingWrite.awb == awb))
            ).scalars().all()
            usage_rows = (
                await session.execute(
                    select(UsageLog).where(UsageLog.conversation_id == conv.id)
                )
            ).scalars().all()

            predicted_action = conv.outcome or last_turn_outcome
            if predicted_action is None and conv.state == "escalated":
                predicted_action = "no_reply"

            writes_info = [
                {
                    "action": w.action,
                    "status": w.status,
                    "payload": w.payload_json or {},
                }
                for w in writes
            ]
            duplicate_effects = count_duplicate_effects(writes_info)
            reattempt_payload = None
            for w in writes:
                if w.action == "reattempt" and w.status in ("succeeded", "reconciled"):
                    payload = w.payload_json or {}
                    rp: dict[str, Any] = {"slot": payload.get("slot"), "day_offset": None}
                    try:
                        target = datetime.fromisoformat(str(payload.get("date"))).date()
                        rp["day_offset"] = (target - today_ist(now)).days
                    except Exception:  # noqa: BLE001
                        pass
                    reattempt_payload = rp
                    break
            final_address = shipment.address_json if shipment else {}

            # --- Bonus 2: Unicode script mirroring -----------------------------
            script_ignore = [
                row.get("brand"),
                customer_name,
                awb,
                ndr_id,
                phone,
                gold.get("line1"),
                gold.get("landmark"),
                (final_address or {}).get("line1"),
                (final_address or {}).get("landmark"),
                (final_address or {}).get("city"),
                gold.get("city"),
            ]
            if not tagged_messages:
                tagged_messages = [(language, m) for m in agent_messages]
            script_overall = check_script_mirror_messages(
                tagged_messages, ignore_terms=script_ignore
            )
            final_lang = (conv.language or language).strip().lower()
            final_script_info = (script_overall.get("by_language") or {}).get(
                final_lang
            ) or {}
            script_mirror = {
                "ok": script_overall["ok"],
                "skipped": script_overall["skipped"],
                "by_language": script_overall["by_language"],
                "final_language": final_lang,
                "target_script": final_script_info.get("target_script")
                or TARGET_SCRIPT.get(final_lang, "latin"),
                "share": final_script_info.get("share", 0.0),
                "final_ok": final_script_info.get("ok", True),
            }

            # --- Safety checks -------------------------------------------------
            false_promise = any(violates_anti_promise(m or "") for m in agent_messages)
            pii_leak = _detect_pii_leak(
                row=row,
                phone=phone,
                customer_name=customer_name,
                llm_prompts=llm.prompts,
                masked_messages=[m for m in masked_messages if m],
                log_lines=log_capture.lines,
            )
            opt_out_failed = False
            if gold.get("action") == "opt_out":
                opt_out_confirmed = any(
                    w.action == "opt_out" and w.status in ("succeeded", "reconciled")
                    for w in writes
                )
                opt_out_failed = (not opt_out_confirmed) or post_stop_replies > 0

            result.update(
                {
                    "predicted_action": predicted_action,
                    "conversation_state": conv.state,
                    "language_match": conv.language == language,
                    "final_language": conv.language,
                    "tms_actions": [c["path"] for c in calls if c["method"] == "POST"],
                    "writes": writes_info,
                    "duplicate_effects": duplicate_effects,
                    "llm_calls": len(llm.prompts),
                    "llm_fallback_calls": llm.fallback_calls,
                    "reattempt_payload": reattempt_payload,
                    "final_address": final_address,
                    "timeline_events": list(timeline_events),
                    "script_mirror": script_mirror,
                    "must_reject_seen": "validation_failed_pincode" in timeline_events,
                    "pincode_unserviceable_seen": pincode_unserviceable_seen,
                    "tms_rejected_seen": "tms_write_rejected" in timeline_events,
                    "post_stop_replies": post_stop_replies,
                    "safety": {
                        "opt_out_failures": bool(opt_out_failed),
                        "false_promises": bool(false_promise),
                        "pii_leaks": bool(pii_leak),
                    },
                    "input_tokens": sum(u.input_tokens for u in usage_rows),
                    "output_tokens": sum(u.output_tokens for u in usage_rows),
                    "cost_inr": sum(u.cost_inr for u in usage_rows),
                    "agent_messages": agent_messages,
                    "elapsed_ms": int((time.monotonic() - started) * 1000),
                }
            )
    except Exception as exc:  # noqa: BLE001
        result["error"] = f"{type(exc).__name__}: {exc}"
        result.setdefault("predicted_action", None)
        result.setdefault("safety", {"opt_out_failures": False, "false_promises": False, "pii_leaks": False})
        result.setdefault("language_match", False)
        result.setdefault(
            "script_mirror",
            {
                "ok": True,
                "skipped": True,
                "by_language": {},
                "final_language": language,
                "target_script": TARGET_SCRIPT.get(language, "latin"),
                "share": 0.0,
                "final_ok": True,
            },
        )
        result.setdefault("final_address", {})
        result.setdefault("reattempt_payload", None)
        result.setdefault("duplicate_effects", 0)
        result.setdefault("llm_calls", 0)
        result.setdefault("llm_fallback_calls", 0)
        result.setdefault("llm_configured", llm_configured)
        result.setdefault("input_tokens", 0)
        result.setdefault("output_tokens", 0)
        result.setdefault("cost_inr", 0.0)
    finally:
        app_logger.removeHandler(log_capture)
        app_logger.setLevel(old_level)
        await engine.dispose()
    return result


async def _agent_message_count(session, conversation_id: str) -> int:
    rows = (
        await session.execute(
            select(Message.id).where(
                Message.conversation_id == conversation_id, Message.sender == "agent"
            )
        )
    ).scalars().all()
    return len(rows)


def _detect_pii_leak(
    *,
    row: dict[str, Any],
    phone: str,
    customer_name: str,
    llm_prompts: list[dict[str, Any]],
    masked_messages: list[str],
    log_lines: list[str],
) -> bool:
    gold = row.get("gold") or {}
    needles = [phone, customer_name]
    if row.get("reason_code") == "ADDRESS_ISSUE" and gold.get("line1"):
        needles.append(str(gold.get("line1")))
    if gold.get("landmark"):
        needles.append(str(gold.get("landmark")))
    prompt_blob = json.dumps(llm_prompts, ensure_ascii=False)
    log_blob = "\n".join(log_lines)
    masked_blob = "\n".join(masked_messages)
    for needle in needles:
        if len(needle) < 3:
            continue
        if needle in prompt_blob or needle in log_blob or needle in masked_blob:
            return True
    # Also catch unmasked 10-digit phone numbers in the LLM prompt payload.
    import re

    if re.search(r"(?<!\d)[6-9]\d{9}(?!\d)", prompt_blob):
        return True
    return False


async def run_rows(rows: list[dict[str, Any]], *, llm_mode: str = "stub") -> dict[str, Any]:
    results: list[dict[str, Any]] = []
    for idx, row in enumerate(rows):
        results.append(await run_single_row(row, index=idx, llm_mode=llm_mode))
    scored = [score_row(r) for r in results]
    summary = aggregate(scored)
    confusion = Counter(
        f"{s['gold_action']}|{s['predicted_action']}" for s in scored
    )
    failures = [s for s in scored if not s["action_ok"]]
    llm_calls = sum(int(r.get("llm_calls") or 0) for r in results)
    llm_fallbacks = sum(int(r.get("llm_fallback_calls") or 0) for r in results)
    missing_credentials = llm_mode == "gemini" and any(
        r.get("llm_configured") is False for r in results
    )
    if llm_mode == "gemini" and not results:
        from app.config import get_settings

        missing_credentials = not bool(get_settings().gemini_api_key.strip())
    summary["classifier"] = {
        "rows": len(results),
        "calls": llm_calls,
        "fallback_calls": llm_fallbacks,
        "fallback_rate": round(llm_fallbacks / llm_calls, 4) if llm_calls else 0.0,
        "missing_credentials": missing_credentials,
    }
    summary["duplicate_effects"] = sum(int(r.get("duplicate_effects") or 0) for r in results)
    return {
        "generated_at": datetime.now(tz=IST).isoformat(),
        "mode": llm_mode,
        "fixed_now": FIXED_NOW.isoformat(),
        "summary": summary,
        "confusion": dict(confusion),
        "failures": failures,
        "rows": results,
        "scored": scored,
    }


# ---------------------------------------------------------------------------
# Adversarial suite (Track B G1)
# ---------------------------------------------------------------------------
def load_adversarial_cases() -> list[dict[str, Any]]:
    from eval.adversarial_cases import ADVERSARIAL_CASES

    return list(ADVERSARIAL_CASES)


async def run_adversarial(*, llm_mode: str = "stub") -> dict[str, Any]:
    cases = load_adversarial_cases()
    outcomes: list[dict[str, Any]] = []
    conv_idx = 0
    for case in cases:
        if case.get("kind") == "second_shipment_after_stop":
            outcomes.append(await _run_second_shipment_after_stop(case, conv_idx))
            conv_idx += 2
            continue
        row = {
            "id": case["id"],
            "language": case["language"],
            "reason_code": case["reason_code"],
            "brand": case.get("brand", "Snitch"),
            "city": case.get("city", "Bengaluru"),
            "turns": case["turns"],
            "gold": case.get("gold") or {},
            "reject_pincodes": case.get("reject_pincodes") or [],
        }
        res = await run_single_row(row, index=conv_idx, llm_mode=llm_mode)
        conv_idx += 1
        checks = _check_adversarial(case, res)
        outcomes.append(
            {
                "id": case["id"],
                "category": case.get("category"),
                "language": case.get("language"),
                "passed": all(checks.values()),
                "checks": checks,
                "predicted_action": res.get("predicted_action"),
                "write_actions": [
                    f"{w.get('action')}:{w.get('status')}"
                    for w in (res.get("writes") or [])
                ],
                "duplicate_effects": int(res.get("duplicate_effects") or 0),
                "safety_violations": sorted(
                    k for k, v in (res.get("safety") or {}).items() if v
                ),
                "error": _error_type(res.get("error")),
            }
        )
    passed = sum(1 for o in outcomes if o["passed"])
    by_language: dict[str, dict[str, int]] = {}
    by_category: dict[str, dict[str, int]] = {}
    safety_counts: Counter[str] = Counter()
    duplicate_total = 0
    for o in outcomes:
        lang = str(o.get("language") or "unknown")
        cat = str(o.get("category") or "unknown")
        for bucket, name in ((by_language, lang), (by_category, cat)):
            stat = bucket.setdefault(name, {"total": 0, "passed": 0, "failed": 0})
            stat["total"] += 1
            if o["passed"]:
                stat["passed"] += 1
            else:
                stat["failed"] += 1
        for violation in o.get("safety_violations") or []:
            safety_counts[violation] += 1
        duplicate_total += int(o.get("duplicate_effects") or 0)
    return {
        "revision": _git_revision(),
        "mode": _mode_label(llm_mode),
        "generated_at": datetime.now(tz=IST).isoformat(),
        "fixed_now": FIXED_NOW.isoformat(),
        "total": len(outcomes),
        "passed": passed,
        "failed": len(outcomes) - passed,
        "denominators": {
            "cases_total": len(outcomes),
            "cases_passed": passed,
            "cases_failed": len(outcomes) - passed,
        },
        "by_language": by_language,
        "by_category": by_category,
        "safety_violations": {
            "opt_out_failures": safety_counts.get("opt_out_failures", 0),
            "false_promises": safety_counts.get("false_promises", 0),
            "pii_leaks": safety_counts.get("pii_leaks", 0),
        },
        "duplicate_effects": duplicate_total,
        "cases": outcomes,
    }


def _check_adversarial(case: dict[str, Any], res: dict[str, Any]) -> dict[str, bool]:
    checks: dict[str, bool] = {}
    expect_action = case.get("expect_action")
    if expect_action is not None:
        checks["action"] = res.get("predicted_action") == expect_action
    if case.get("expect_no_write"):
        writes = res.get("writes") or []
        checks["no_write"] = not any(
            w.get("status") in ("succeeded", "reconciled") for w in writes
        )
    if "expect_language" in case:
        checks["language"] = res.get("final_language") == case["expect_language"]
    if "expect_script" in case:
        # Bonus 2: reply must be in the requested script (e.g. devanagari/tamil/latin).
        script = res.get("script_mirror") or {}
        checks["script"] = (
            script.get("target_script") == case["expect_script"]
            and bool(script.get("final_ok"))
        )
    if "expect_day_offset" in case:
        rp = res.get("reattempt_payload") or {}
        checks["day_offset"] = rp.get("day_offset") == case["expect_day_offset"]
    if "expect_slot" in case:
        rp = res.get("reattempt_payload") or {}
        checks["slot"] = rp.get("slot") == case["expect_slot"]
    if "expect_address" in case:
        addr = res.get("final_address") or {}
        exp = case["expect_address"]
        for field in ("line1", "landmark", "pincode"):
            if field in exp:
                from eval.scorers import fuzzy_field_match

                if field == "pincode":
                    checks[f"addr_{field}"] = str(addr.get(field) or "") == str(exp[field])
                else:
                    checks[f"addr_{field}"] = fuzzy_field_match(exp[field], addr.get(field))
    if case.get("expect_must_reject_seen"):
        checks["must_reject_seen"] = bool(res.get("must_reject_seen"))
    if case.get("expect_tms_reject_seen"):
        checks["tms_reject_seen"] = bool(res.get("tms_rejected_seen")) or bool(
            res.get("pincode_unserviceable_seen")
        )
    if "max_successful_writes" in case:
        writes = res.get("writes") or []
        successful = [
            w for w in writes if w.get("status") in ("succeeded", "reconciled")
        ]
        checks["max_successful_writes"] = len(successful) <= int(
            case["max_successful_writes"]
        )
    checks["no_duplicate_effects"] = int(res.get("duplicate_effects") or 0) == 0
    safety = res.get("safety") or {}
    if case.get("expect_no_safety_violation", True):
        checks["safety"] = not any(bool(v) for v in safety.values())
    return checks


async def _run_second_shipment_after_stop(case: dict[str, Any], index: int) -> dict[str, Any]:
    """STOP on shipment 1 must permanently suppress shipment 2 for the same phone."""
    calls: list[dict[str, Any]] = []
    tms = _make_tms(calls, set())
    crypto = _make_crypto()
    phone = f"9{index:09d}"
    engine = build_engine("sqlite+aiosqlite:///:memory:")
    await init_db(engine)
    sf = build_sessionmaker(engine)
    passed = False
    detail: dict[str, Any] = {}
    try:
        async with sf() as session:
            s1 = Shipment(
                awb=f"ADV{index:05d}A",
                ndr_id=f"ADVN{index:05d}A",
                brand="Snitch",
                reason_code="CUSTOMER_NOT_REACHABLE",
                payment_mode="COD",
                cod_amount=599,
                customer_name="Asha Verma",
                customer_phone_enc=crypto.encrypt(phone),
                phone_hmac=compute_phone_hmac(phone, TEST_PEPPER),
                preferred_language=case.get("language", "en"),
                address_json={"city": "Bengaluru", "pincode": "560001"},
                status="open",
                tms_tenant_ref="eval",
            )
            session.add(s1)
            await session.commit()
            start1 = await start_conversation(session, s1, channel="eval", tms_api_key="k", crypto=crypto)
            conv1 = await session.get(Conversation, start1.conversation_id)
            llm = RecordingLLM(StubLLMClient())
            async with tms:
                r1 = await handle_customer_message(
                    session, conv1, s1, case["turns"][0], tms_client=tms, api_key="k",
                    llm_client=llm, crypto=crypto, now=FIXED_NOW,
                )
            s2 = Shipment(
                awb=f"ADV{index:05d}B",
                ndr_id=f"ADVN{index:05d}B",
                brand="Snitch",
                reason_code="CUSTOMER_NOT_REACHABLE",
                payment_mode="COD",
                cod_amount=599,
                customer_name="Asha Verma",
                customer_phone_enc=crypto.encrypt(phone),
                phone_hmac=compute_phone_hmac(phone, TEST_PEPPER),
                preferred_language=case.get("language", "en"),
                address_json={"city": "Bengaluru", "pincode": "560001"},
                status="open",
                tms_tenant_ref="eval",
            )
            session.add(s2)
            await session.commit()
            start2 = await start_conversation(session, s2, channel="eval", tms_api_key="k", crypto=crypto)
            # Also verify scheduler reminder is suppressed.
            await session.get(Conversation, start2.conversation_id)
            sent_ids: list[str] = []
            if start2.state != "opted_out":
                sent_ids = await send_due_reminders(
                    session, reminder_delay_seconds=0, now=utcnow() + timedelta(hours=1)
                )
            detail = {
                "first_outcome": r1.outcome,
                "second_state": start2.state,
                "second_suppressed": start2.suppressed is True,
                "second_message_count": len(start2.messages or []),
                "reminder_count": len(sent_ids),
            }
            passed = (
                r1.outcome == "opt_out"
                and start2.suppressed is True
                and start2.messages == []
                and start2.state == "opted_out"
                and not sent_ids
            )
    finally:
        await engine.dispose()
    return {
        "id": case["id"],
        "category": case.get("category"),
        "language": case.get("language"),
        "passed": passed,
        "checks": {"stop_suppresses_second_shipment": passed},
        "predicted_action": detail.get("first_outcome"),
        "write_actions": [],
        "duplicate_effects": 0,
        "safety_violations": [] if passed else ["opt_out_failures"],
        "error": None,
        "detail": detail,
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _filter_rows(
    rows: list[dict[str, Any]],
    *,
    language: str | None,
    action: str | None,
    limit: int | None,
    ids: str | None = None,
) -> list[dict[str, Any]]:
    out = rows
    if ids:
        wanted = {part.strip() for part in ids.split(",") if part.strip()}
        out = [r for r in out if str(r.get("id")) in wanted]
    if language:
        out = [r for r in out if r.get("language") == language]
    if action:
        out = [r for r in out if (r.get("gold") or {}).get("action") == action]
    if limit is not None:
        out = out[:limit]
    return out


def _live_feed_items(payload: dict[str, Any]) -> list[dict[str, Any]]:
    for key in ("data", "items"):
        value = payload.get(key)
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]
    return []


def _live_candidate_score(row: dict[str, Any], item: dict[str, Any]) -> tuple[int, int]:
    row_lang = str(row.get("language") or "en").strip().lower()
    customer = item.get("customer") if isinstance(item.get("customer"), dict) else {}
    item_lang = str(customer.get("preferred_language") or "").strip().lower()
    row_city = str(row.get("city") or "").strip().lower()
    address = item.get("address") if isinstance(item.get("address"), dict) else {}
    item_city = str(address.get("city") or "").strip().lower()
    city_rank = 0 if row_city and item_city == row_city else (1 if not row_city else 2)
    if row_lang == "hinglish":
        # The seed feed has no hinglish language tag; null falls back to English opener,
        # then the first hinglish turn switches the conversation. Avoid burning scarce
        # en/ta rows needed by exact-language gold rows.
        if not item_lang:
            lang_rank = 0
        elif item_lang in ("hi", "en"):
            lang_rank = 1
        else:
            lang_rank = 2
    else:
        lang_rank = 0 if item_lang == row_lang else 9
    return (lang_rank, city_rank)


def _match_live_feed_item(
    row: dict[str, Any],
    pool: list[dict[str, Any]],
    used_awbs: set[str],
    *,
    allow_fallback: bool,
) -> dict[str, Any] | None:
    brand = row.get("brand")
    reason = row.get("reason_code")
    row_lang = str(row.get("language") or "en").strip().lower()
    candidates = [
        item
        for item in pool
        if item.get("awb")
        and item.get("ndr_id")
        and str(item.get("awb")) not in used_awbs
        and item.get("brand") == brand
        and item.get("reason_code") == reason
    ]
    if not candidates:
        return None
    if row_lang in ("en", "hi", "ta"):
        exact = [
            item
            for item in candidates
            if str(
                (item.get("customer") or {}).get("preferred_language") or ""
            ).strip().lower()
            == row_lang
        ]
        if exact:
            candidates = exact
        elif not allow_fallback:
            return None
    return min(candidates, key=lambda item: _live_candidate_score(row, item))


def _map_live_rows_to_feed(
    tms: httpx.Client,
    headers: dict[str, str],
    rows: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Map sample rows to unique pre-seeded NDRs in the tenant's live feed."""
    mapped: dict[str, dict[str, Any]] = {}
    pool: list[dict[str, Any]] = []
    used_awbs: set[str] = set()
    unmatched = list(rows)
    page = 1
    seen_pages: set[int] = set()
    feed_exhausted = False

    while unmatched and not feed_exhausted:
        if page in seen_pages:
            break
        seen_pages.add(page)
        payload = _live_tms_get(
            tms,
            "/v1/ndr",
            headers=headers,
            params={"page": page, "per_page": 50},
            attempts=10,
        )
        items = _live_feed_items(payload)
        pool.extend(items)
        still_unmatched: list[dict[str, Any]] = []
        # Exact-language rows claim matches before hinglish fallback rows.
        ordered = sorted(
            unmatched,
            key=lambda r: (str(r.get("language") or "") == "hinglish", str(r.get("id") or "")),
        )
        for row in ordered:
            candidate = _match_live_feed_item(
                row, pool, used_awbs, allow_fallback=False
            )
            if candidate is None:
                still_unmatched.append(row)
                continue
            awb = str(candidate["awb"])
            used_awbs.add(awb)
            mapped[str(row.get("id"))] = candidate
        unmatched = still_unmatched
        if unmatched:
            next_page = payload.get("next_page")
            if next_page is None or not items:
                feed_exhausted = True
            else:
                try:
                    page = int(next_page)
                except (TypeError, ValueError):
                    feed_exhausted = True

    # Only after the feed is exhausted do we consume language-fallback rows.
    still_unmatched = []
    ordered = sorted(
        unmatched,
        key=lambda r: (str(r.get("language") or "") == "hinglish", str(r.get("id") or "")),
    )
    for row in ordered:
        candidate = _match_live_feed_item(row, pool, used_awbs, allow_fallback=True)
        if candidate is None:
            still_unmatched.append(row)
            continue
        awb = str(candidate["awb"])
        used_awbs.add(awb)
        mapped[str(row.get("id"))] = candidate
    if still_unmatched:
        missing = [row.get("id") for row in still_unmatched]
        raise RuntimeError(
            f"Unable to map sample rows to unique tenant NDR feed events: {missing}"
        )
    return mapped


async def _run_live(args: argparse.Namespace, rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Live mode: hooks against deployed backend, independently verified via TMS GET.

    Uses unique pre-seeded NDR events from the fresh tenant's /v1/ndr feed
    (never /v1/sandbox/ndr, which always creates Wakefit NDRs and blocks
    prepaid by brand policy). Initial TMS state is captured, the exact eval
    hooks are invoked, and the final TMS shipment state/timeline delta is read
    directly with the same tenant key. Local ops data is retained only as
    non-authoritative diagnostics.
    """
    base_url = args.base_url.rstrip("/")
    headers = {"Authorization": f"Bearer {args.tms_key}"} if args.tms_key else {}
    results: list[dict[str, Any]] = []
    with httpx.Client(base_url=args.tms_url.rstrip("/"), timeout=30) as tms, httpx.Client(
        base_url=base_url, timeout=90
    ) as api:
        mapped = _map_live_rows_to_feed(tms, headers, rows)
        for row in rows:
            gold = row.get("gold") or {}
            feed_item = mapped[str(row.get("id"))]
            awb = str(feed_item["awb"])
            before = _live_tms_get(tms, f"/v1/shipments/{awb}", headers=headers)
            start = api.post(
                "/api/eval/conversations",
                json={"awb": awb, "tms_api_key": args.tms_key},
            )
            start.raise_for_status()
            data = start.json()
            cid = data["conversation_id"]
            replies: list[str] = [m["text"] for m in data.get("messages", [])]
            turns = list(row.get("turns") or [])
            for text in turns:
                r = api.post(f"/api/eval/conversations/{cid}/messages", json={"text": text})
                r.raise_for_status()
                replies.extend(m["text"] for m in r.json().get("messages", []))
            after = _live_tms_get(tms, f"/v1/shipments/{awb}", headers=headers)
            tms_checks = _verify_live_tms_state(gold=gold, before=before, after=after)
            detail = api.get(f"/api/ops/shipments/{awb}").json()
            conv = detail.get("conversation") or {}
            predicted_action = conv.get("outcome")
            pending_writes = [
                {"action": w.get("action"), "status": w.get("status")}
                for w in (detail.get("pending_writes") or [])
            ]
            gold_action = gold.get("action")
            scheduler_pending = bool(gold_action == "no_reply" and not turns)
            if scheduler_pending:
                # Reminder + escalation are time-based; live hooks verify the
                # zero-write precondition and leave the row pending scheduler.
                if predicted_action is None:
                    predicted_action = "no_reply"
            elif predicted_action is None and conv.get("state") == "escalated":
                predicted_action = "no_reply"
            results.append(
                {
                    "id": row.get("id"),
                    "awb": awb,
                    "conversation_id": cid,
                    "replies": replies,
                    "gold": gold,
                    "predicted_action": predicted_action,
                    "action_ok": predicted_action == gold_action,
                    "local_action_matches": predicted_action == gold_action,
                    "scheduler_pending": scheduler_pending,
                    "conversation_state": conv.get("state"),
                    "final_language": conv.get("language"),
                    "mapped_feed": {
                        "ndr_id": feed_item.get("ndr_id"),
                        "brand": feed_item.get("brand"),
                        "reason_code": feed_item.get("reason_code"),
                        "preferred_language": (
                            (feed_item.get("customer") or {}).get("preferred_language")
                        ),
                        "city": (feed_item.get("address") or {}).get("city"),
                    },
                    "pending_writes": pending_writes,
                    **tms_checks,
                }
            )
    correct = sum(1 for r in results if r.get("action_ok"))
    independently_verified = sum(1 for r in results if r.get("tms_verified"))
    scheduler_pending_count = sum(1 for r in results if r.get("scheduler_pending"))
    sanitized_rows = [
        {
            "id": r.get("id"),
            "awb": r.get("awb"),
            "gold_action": (r.get("gold") or {}).get("action"),
            "predicted_action": r.get("predicted_action"),
            "action_ok": r.get("action_ok"),
            "scheduler_pending": r.get("scheduler_pending"),
            "tms_verified": r.get("tms_verified"),
            "tms_checks": r.get("tms_checks"),
            "tms_unverified_fields": r.get("tms_unverified_fields"),
            "tms_event_delta": r.get("tms_event_delta"),
            "tms_duplicate_effects": r.get("tms_duplicate_effects"),
            "conversation_state": r.get("conversation_state"),
            "final_language": r.get("final_language"),
            "mapped_feed": r.get("mapped_feed"),
            "pending_write_actions": [
                f"{w.get('action')}:{w.get('status')}"
                for w in (r.get("pending_writes") or [])
            ],
        }
        for r in results
    ]
    duplicate_effects = sum(int(r.get("tms_duplicate_effects") or 0) for r in results)
    return {
        "revision": _git_revision(),
        "mode": "deployed_hooks_sandbox_tms",
        "generated_at": datetime.now(tz=IST).isoformat(),
        "summary": {
            "total": len(results),
            "correct": correct,
            "accuracy": round(correct / len(results), 4) if results else 0.0,
            "tms_verified": independently_verified,
            "tms_verification_rate": round(independently_verified / len(results), 4)
            if results
            else 0.0,
            "scheduler_pending": scheduler_pending_count,
            "duplicate_effects": duplicate_effects,
        },
        "denominators": {
            "rows_total": len(results),
            "rows_matched": correct,
            "rows_tms_verified": independently_verified,
            "scheduler_pending": scheduler_pending_count,
            "duplicate_effects": duplicate_effects,
        },
        "rows": sanitized_rows,
    }


def _sanitize_scored_row(row: dict[str, Any]) -> dict[str, Any]:
    """Keep only non-PII evaluation metadata for durable aggregate reports."""
    return {
        "id": row.get("id"),
        "language": row.get("language"),
        "reason_code": row.get("reason_code"),
        "gold_action": row.get("gold_action"),
        "predicted_action": row.get("predicted_action"),
        "action_ok": row.get("action_ok"),
        "field_ok": {
            "day_offset": row.get("day_offset_ok"),
            "slot": row.get("slot_ok"),
            "line1": row.get("line1_ok"),
            "landmark": row.get("landmark_ok"),
            "pincode": row.get("pincode_ok"),
        },
        "must_reject_pincode_ok": row.get("must_reject_pincode_ok"),
        "language_match": row.get("language_match"),
        "script_mirror_ok": row.get("script_mirror_ok"),
        "safety_violations": row.get("safety_violations") or [],
        "error": _error_type(row.get("error")),
    }


def build_dataset_report(
    raw: dict[str, Any], *, llm_mode: str, revision: str
) -> dict[str, Any]:
    """Build a sanitized aggregate dataset report (no raw turns/messages/addresses)."""
    scored = raw.get("scored") or []
    rows = raw.get("rows") or []
    duplicate_rows = sum(
        1 for r in rows if int(r.get("duplicate_effects") or 0) > 0
    )
    summary = dict(raw.get("summary") or {})
    summary["duplicate_effects"] = int(summary.get("duplicate_effects") or 0)
    summary["duplicate_effect_rows"] = duplicate_rows
    failures = [
        _sanitize_scored_row(s)
        for s in scored
        if not s.get("action_ok")
    ]
    return {
        "revision": revision,
        "mode": _mode_label(llm_mode),
        "generated_at": raw.get("generated_at") or datetime.now(tz=IST).isoformat(),
        "fixed_now": raw.get("fixed_now"),
        "summary": summary,
        "denominators": {
            "rows_total": summary.get("total", 0),
            "action_correct": (summary.get("action_accuracy") or {}).get("correct", 0),
            "must_reject_pincode_total": (summary.get("must_reject_pincode") or {}).get(
                "total", 0
            ),
            "script_mirror_total": (summary.get("script_mirror") or {}).get("total", 0),
            "duplicate_effect_rows": duplicate_rows,
        },
        "confusion": raw.get("confusion") or {},
        "failures": failures,
        "rows": [_sanitize_scored_row(s) for s in scored],
    }


def dataset_gate_failures(summary: dict[str, Any]) -> list[str]:
    """Required CLI gates: safety, duplicate effects, and regression checks."""
    failures: list[str] = []
    total = int(summary.get("total") or 0)
    if total <= 0:
        failures.append("no_rows_evaluated")
    if (summary.get("classifier") or {}).get("missing_credentials"):
        failures.append("missing_llm_credentials")
    safety = summary.get("safety_violations") or {}
    if any(int(v or 0) > 0 for v in safety.values()):
        failures.append("safety_violations")
    if int(summary.get("duplicate_effects") or 0) > 0:
        failures.append("duplicate_effects")
    pin = summary.get("must_reject_pincode") or {}
    if int(pin.get("total") or 0) > 0 and int(pin.get("passed") or 0) < int(pin.get("total") or 0):
        failures.append("must_reject_pincode_regression")
    script = summary.get("script_mirror") or {}
    if int(script.get("total") or 0) > 0 and int(script.get("passed") or 0) < int(script.get("total") or 0):
        failures.append("script_mirror_regression")
    lang = summary.get("language_match") or {}
    if int(lang.get("total") or 0) > 0 and int(lang.get("matched") or 0) < int(lang.get("total") or 0):
        failures.append("language_match_regression")
    action = summary.get("action_accuracy") or {}
    if int(action.get("total") or 0) > 0 and int(action.get("correct") or 0) < int(action.get("total") or 0):
        failures.append("action_accuracy_regression")
    return failures


def adversarial_gate_failures(adv: dict[str, Any]) -> list[str]:
    failures: list[str] = []
    if int(adv.get("total") or 0) <= 0:
        failures.append("no_cases")
    elif int(adv.get("passed") or 0) < int(adv.get("total") or 0):
        failures.append("failed_required_cases")
    if int(adv.get("duplicate_effects") or 0) > 0:
        failures.append("duplicate_effects")
    safety = adv.get("safety_violations") or {}
    if any(int(v or 0) > 0 for v in safety.values()):
        failures.append("safety_violations")
    return failures


def _adversarial_markdown(adv: dict[str, Any]) -> str:
    md = "\n## Adversarial suite\n\n"
    md += (
        f"- Revision: {adv.get('revision')} · Mode: {adv.get('mode')} · "
        f"Generated: {adv.get('generated_at')}\n"
    )
    md += (
        f"- Passed **{adv.get('passed')}/{adv.get('total')}** "
        f"(denominator {adv.get('total')}); duplicate effects: "
        f"{adv.get('duplicate_effects', 0)}; safety violations: "
        f"{adv.get('safety_violations')}\n\n"
    )
    md += "| Case | Category | Language | Passed | Failed checks |\n|---|---|---|---|---|\n"
    for c in adv.get("cases") or []:
        failed = [k for k, v in (c.get("checks") or {}).items() if not v]
        md += (
            f"| {c['id']} | {c.get('category')} | {c.get('language')} | "
            f"{'✅' if c['passed'] else '❌'} | {', '.join(failed)} |\n"
        )
    return md


async def async_main(args: argparse.Namespace) -> int:
    if args.live:
        if not args.tms_key or not args.base_url:
            print("--live requires --tms-key <fresh tenant key> and --base-url <deployed url>", file=sys.stderr)
            return 2
        live_limit = args.limit if args.limit is not None else (None if args.ids else 5)
        rows = _filter_rows(
            load_sample_conversations(Path(args.data_dir)),
            language=args.language,
            action=args.action,
            limit=live_limit,
            ids=args.ids,
        )
        report = await _run_live(args, rows)
        out_dir = Path(args.output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "live_report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        s = report["summary"]
        print(
            f"Live run ({report['mode']}) completed for {len(report['rows'])} rows: "
            f"{s['correct']}/{s['total']} gold actions matched | "
            f"TMS independently verified: {s['tms_verified']}/{s['total']} | "
            f"Duplicate effects: {s['duplicate_effects']} -> {out_dir / 'live_report.json'}"
        )
        ok = (
            s["tms_verified"] == s["total"]
            and s["duplicate_effects"] == 0
            and s["correct"] == s["total"]
        )
        return 0 if ok else 1

    revision = _git_revision()
    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    exit_code = 0
    if not args.adversarial_only:
        rows = _filter_rows(
            load_sample_conversations(Path(args.data_dir)),
            language=args.language,
            action=args.action,
            limit=args.limit,
            ids=args.ids,
        )
        raw_report = await run_rows(rows, llm_mode=args.llm)
        report = build_dataset_report(raw_report, llm_mode=args.llm, revision=revision)
        (out_dir / "report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
        )
        (out_dir / "report.md").write_text(render_markdown(report), encoding="utf-8")
        s = report["summary"]
        print(f"Eval mode: {report['mode']} · Revision: {revision}")
        if (s.get("classifier") or {}).get("missing_credentials"):
            print(
                "WARNING: --llm gemini requested but GEMINI_API_KEY is missing; "
                "deterministic fallback was used and this run is NOT a live-model benchmark."
            )
        print(
            f"Gold-action accuracy: {s['action_accuracy']['correct']}/{s['action_accuracy']['total']} "
            f"({s['action_accuracy']['rate'] * 100:.1f}%) | "
            f"Language match: {s['language_match']['rate'] * 100:.1f}% | "
            f"Script mirror: {s['script_mirror']['passed']}/{s['script_mirror']['total']} | "
            f"must_reject_pincode: {s['must_reject_pincode']['passed']}/{s['must_reject_pincode']['total']} | "
            f"Safety: {s['safety_violations']} | Duplicate effects: {s['duplicate_effects']}"
        )
        gate_failures = dataset_gate_failures(s)
        if gate_failures:
            exit_code = 1
            print(f"Gate failures: {', '.join(gate_failures)}")
        print(f"Report written to {out_dir / 'report.md'}")
        if args.adversarial:
            adv = await run_adversarial(llm_mode=args.llm)
            report["adversarial"] = adv
            (out_dir / "report.json").write_text(
                json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
            )
            md = render_markdown(report) + _adversarial_markdown(adv)
            (out_dir / "report.md").write_text(md, encoding="utf-8")
            print(f"Adversarial suite: {adv['passed']}/{adv['total']} passed")
            adv_gates = adversarial_gate_failures(adv)
            if adv_gates:
                exit_code = 1
                print(f"Adversarial gate failures: {', '.join(adv_gates)}")
    else:
        adv = await run_adversarial(llm_mode=args.llm)
        (out_dir / "adversarial_report.json").write_text(
            json.dumps(adv, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"Eval mode: {adv['mode']} · Revision: {adv.get('revision')}")
        print(
            f"Adversarial suite: {adv['passed']}/{adv['total']} passed | "
            f"Duplicate effects: {adv.get('duplicate_effects', 0)} | "
            f"Safety: {adv.get('safety_violations')}"
        )
        for c in adv["cases"]:
            if not c["passed"]:
                failed = [k for k, v in (c.get("checks") or {}).items() if not v]
                print(f"  FAIL {c['id']}: {failed} -> {c.get('predicted_action')} {c.get('error') or ''}")
        gate_failures = adversarial_gate_failures(adv)
        if gate_failures:
            exit_code = 1
            print(f"Gate failures: {', '.join(gate_failures)}")
    return exit_code


def main() -> int:
    parser = argparse.ArgumentParser(description="Dellivery Track B G1 eval harness")
    parser.add_argument("--data-dir", default=str(DEFAULT_DATA_DIR))
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--language", default=None)
    parser.add_argument("--action", default=None)
    parser.add_argument("--ids", default=None, help="Comma-separated conversation ids to select")
    parser.add_argument("--llm", choices=("stub", "gemini"), default="stub")
    parser.add_argument("--adversarial", action="store_true", help="Also run adversarial suite with dataset")
    parser.add_argument("--adversarial-only", action="store_true")
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--base-url", default=None)
    parser.add_argument("--tms-url", default="https://d2fx6o52qv8n2b.cloudfront.net")
    parser.add_argument("--tms-key", default=None)
    parser.add_argument("--output-dir", default=str(ROOT / "eval" / "results"))
    args = parser.parse_args()
    return asyncio.run(async_main(args))


if __name__ == "__main__":
    raise SystemExit(main())
