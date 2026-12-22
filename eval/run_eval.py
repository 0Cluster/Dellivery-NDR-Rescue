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


class RecordingLLM:
    """Wrap an LLM client to capture every masked-context payload for PII leak checks."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.prompts: list[dict[str, Any]] = []

    async def classify(self, masked_context: dict[str, Any]):
        self.prompts.append(dict(masked_context))
        return await self.inner.classify(masked_context)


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
                "passed": all(checks.values()),
                "checks": checks,
                "predicted_action": res.get("predicted_action"),
                "writes": res.get("writes"),
                "error": res.get("error"),
            }
        )
    passed = sum(1 for o in outcomes if o["passed"])
    return {"total": len(outcomes), "passed": passed, "cases": outcomes}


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
                "second_messages": start2.messages,
                "reminders": sent_ids,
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
        "passed": passed,
        "checks": {"stop_suppresses_second_shipment": passed},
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
) -> list[dict[str, Any]]:
    out = rows
    if language:
        out = [r for r in out if r.get("language") == language]
    if action:
        out = [r for r in out if (r.get("gold") or {}).get("action") == action]
    if limit is not None:
        out = out[:limit]
    return out


async def _run_live(args: argparse.Namespace, rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Live mode: hit deployed /api/eval/* hooks with a fresh tenant key (small subset)."""
    base_url = args.base_url.rstrip("/")
    headers = {"Authorization": f"Bearer {args.tms_key}"} if args.tms_key else {}
    results: list[dict[str, Any]] = []
    with httpx.Client(base_url=args.tms_url.rstrip("/"), timeout=30) as tms, httpx.Client(
        base_url=base_url, timeout=90
    ) as api:
        for row in rows:
            seed = tms.post(
                "/v1/sandbox/ndr",
                headers=headers,
                json={
                    "reason_code": row["reason_code"],
                    "language": row["language"],
                    "customer_name": "Asha Verma",
                },
            )
            seed.raise_for_status()
            awb = seed.json()["awb"]
            start = api.post(
                "/api/eval/conversations",
                json={"awb": awb, "tms_api_key": args.tms_key},
            )
            start.raise_for_status()
            data = start.json()
            cid = data["conversation_id"]
            replies: list[str] = [m["text"] for m in data.get("messages", [])]
            for text in row.get("turns") or []:
                r = api.post(f"/api/eval/conversations/{cid}/messages", json={"text": text})
                r.raise_for_status()
                replies.extend(m["text"] for m in r.json().get("messages", []))
            detail = api.get(f"/api/ops/shipments/{awb}").json()
            conv = detail.get("conversation") or {}
            predicted_action = conv.get("outcome")
            if predicted_action is None and conv.get("state") == "escalated":
                predicted_action = "no_reply"
            gold_action = (row.get("gold") or {}).get("action")
            results.append(
                {
                    "id": row.get("id"),
                    "awb": awb,
                    "conversation_id": cid,
                    "replies": replies,
                    "gold": row.get("gold"),
                    "predicted_action": predicted_action,
                    "action_ok": predicted_action == gold_action,
                    "conversation_state": conv.get("state"),
                    "final_language": conv.get("language"),
                    "pending_writes": detail.get("pending_writes") or [],
                }
            )
    correct = sum(1 for r in results if r.get("action_ok"))
    return {
        "generated_at": datetime.now(tz=IST).isoformat(),
        "mode": "live",
        "summary": {
            "total": len(results),
            "correct": correct,
            "accuracy": round(correct / len(results), 4) if results else 0.0,
        },
        "live": results,
    }


async def async_main(args: argparse.Namespace) -> int:
    if args.live:
        if not args.tms_key or not args.base_url:
            print("--live requires --tms-key <fresh tenant key> and --base-url <deployed url>", file=sys.stderr)
            return 2
        rows = _filter_rows(
            load_sample_conversations(Path(args.data_dir)),
            language=args.language,
            action=args.action,
            limit=args.limit or 5,
        )
        report = await _run_live(args, rows)
        out_dir = Path(args.output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "live_report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        s = report["summary"]
        print(
            f"Live run completed for {len(report['live'])} rows: "
            f"{s['correct']}/{s['total']} gold actions matched -> {out_dir / 'live_report.json'}"
        )
        return 0

    report: dict[str, Any] = {}
    exit_code = 0
    if not args.adversarial_only:
        rows = _filter_rows(
            load_sample_conversations(Path(args.data_dir)),
            language=args.language,
            action=args.action,
            limit=args.limit,
        )
        report = await run_rows(rows, llm_mode=args.llm)
        out_dir = Path(args.output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
        )
        (out_dir / "report.md").write_text(render_markdown(report), encoding="utf-8")
        s = report["summary"]
        mode_label = (
            "real_model_fake_tms" if args.llm == "gemini" else "offline_stub_fake_tms"
        )
        print(f"Eval mode: {mode_label}")
        print(
            f"Gold-action accuracy: {s['action_accuracy']['correct']}/{s['action_accuracy']['total']} "
            f"({s['action_accuracy']['rate'] * 100:.1f}%) | "
            f"Language match: {s['language_match']['rate'] * 100:.1f}% | "
            f"Script mirror: {s['script_mirror']['passed']}/{s['script_mirror']['total']} | "
            f"must_reject_pincode: {s['must_reject_pincode']['passed']}/{s['must_reject_pincode']['total']} | "
            f"Safety: {s['safety_violations']}"
        )
        # Exit gates: fail nonzero on any safety violation or pincode rejection regression.
        safety = s.get("safety_violations") or {}
        if any(int(v or 0) > 0 for v in safety.values()):
            exit_code = 1
        pin_check = s.get("must_reject_pincode") or {}
        if int(pin_check.get("passed") or 0) < int(pin_check.get("total") or 0):
            exit_code = 1
        print(f"Report written to {out_dir / 'report.md'}")
        if args.adversarial:
            adv = await run_adversarial(llm_mode=args.llm)
            report["adversarial"] = adv
            (out_dir / "report.json").write_text(
                json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
            )
            md = render_markdown(report)
            md += "\n## Adversarial suite\n\n"
            md += f"Passed {adv['passed']}/{adv['total']}\n\n"
            md += "| Case | Category | Passed | Failed checks |\n|---|---|---|---|\n"
            for c in adv["cases"]:
                failed = [k for k, v in (c.get("checks") or {}).items() if not v]
                md += f"| {c['id']} | {c.get('category')} | {'✅' if c['passed'] else '❌'} | {', '.join(failed)} |\n"
            (out_dir / "report.md").write_text(md, encoding="utf-8")
            print(f"Adversarial suite: {adv['passed']}/{adv['total']} passed")
            if adv["passed"] < adv["total"]:
                exit_code = 1
    else:
        adv = await run_adversarial(llm_mode=args.llm)
        out_dir = Path(args.output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "adversarial_report.json").write_text(
            json.dumps(adv, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"Adversarial suite: {adv['passed']}/{adv['total']} passed")
        for c in adv["cases"]:
            if not c["passed"]:
                failed = [k for k, v in (c.get("checks") or {}).items() if not v]
                print(f"  FAIL {c['id']}: {failed} -> {c.get('predicted_action')} {c.get('error') or ''}")
        exit_code = 0 if adv["passed"] == adv["total"] else 1
    return exit_code


def main() -> int:
    parser = argparse.ArgumentParser(description="Dellivery Track B G1 eval harness")
    parser.add_argument("--data-dir", default=str(DEFAULT_DATA_DIR))
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--language", default=None)
    parser.add_argument("--action", default=None)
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
