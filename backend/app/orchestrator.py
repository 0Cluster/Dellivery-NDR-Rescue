from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.brand_configs import (
    BrandConfigSnapshot,
    get_brand_config,
    normalize_action_name,
)
from app.config import get_settings
from app.date_utils import extract_local_day_and_slot, resolve_reattempt_date, valid_reattempt_dates
from app.extractors import (
    detect_language,
    detect_local_intent,
    extract_address_locally,
    is_confirmation,
    is_valid_pincode_format,
)
from app.ingestion import is_customer_opted_out
from app.llm_client import LLMClientProtocol, LLMDecision
from app.pincode_service import cities_equivalent, lookup_pincode_serviceability
from app.models import (
    Conversation,
    CustomerOptOut,
    Message,
    Shipment,
    TimelineEvent,
    UsageLog,
    utcnow,
)
from app.safety import (
    detect_abuse,
    detect_discount_or_refund_ask,
    detect_opt_out,
    mask_pii,
    violates_anti_promise,
)
from app.security import CryptoBox
from app.templates import (
    normalize_lang,
    render_date_options,
    render_msg,
    render_opener,
)
from app.tms_client import TMSClient
from app.write_executor import WriteResult, execute_confirmed_action

logger = logging.getLogger(__name__)


@dataclass
class TurnResult:
    conversation_id: str
    messages: list[dict[str, str]] = field(default_factory=list)
    state: str = ""
    outcome: str | None = None
    write_result: WriteResult | None = None
    suppressed: bool = False


async def _add_timeline(
    session: AsyncSession,
    awb: str,
    event_type: str,
    actor: str,
    metadata: dict[str, Any],
) -> None:
    session.add(
        TimelineEvent(
            awb=awb,
            event_type=event_type,
            actor=actor,
            metadata_json=metadata,
        )
    )


async def _fresh_send_allowed(
    session: AsyncSession,
    conversation_id: str,
    phone_hmac: str | None,
    *,
    allow_opted_out_confirmation: bool = False,
) -> tuple[bool, str | None]:
    """Atomic DB re-check immediately before emitting any automated message.

    Prevents simultaneous human + AI replies and guarantees permanent STOP compliance.
    """
    row = (
        await session.execute(
            select(Conversation.human_takeover, Conversation.state).where(
                Conversation.id == conversation_id
            )
        )
    ).one_or_none()
    if row is None:
        return False, "conversation_missing"
    human_takeover, state = row
    if human_takeover:
        return False, "human_takeover"
    if not allow_opted_out_confirmation:
        if state == "opted_out":
            return False, "conversation_opted_out"
        if await is_customer_opted_out(session, phone_hmac):
            return False, "customer_opted_out"
    return True, None


async def _emit_agent_message(
    session: AsyncSession,
    conversation: Conversation,
    shipment: Shipment,
    text: str,
    *,
    lang: str,
    event_type: str | None = None,
    allow_opted_out_confirmation: bool = False,
    apply_anti_promise: bool = True,
) -> str | None:
    """Apply anti-promise guard + atomic takeover/opt-out check before saving reply."""
    final_text = text
    if apply_anti_promise and violates_anti_promise(final_text):
        logger.warning("Anti-promise guard blocked outgoing reply for conv=%s", conversation.id)
        final_text = render_msg(lang, "no_promise")
        await _add_timeline(
            session,
            shipment.awb,
            "anti_promise_blocked",
            "safety",
            {"conversation_id": conversation.id},
        )

    allowed, reason = await _fresh_send_allowed(
        session,
        conversation.id,
        conversation.phone_hmac or shipment.phone_hmac,
        allow_opted_out_confirmation=allow_opted_out_confirmation,
    )
    if not allowed:
        logger.info("Suppressed automated reply for conv=%s reason=%s", conversation.id, reason)
        return None

    masked = mask_pii(
        final_text,
        customer_name=shipment.customer_name,
        known_address=shipment.address_json,
        extracted_address=(conversation.collected_json or {}).get("address"),
    )
    session.add(
        Message(
            conversation_id=conversation.id,
            sender="agent",
            text=final_text,
            masked_text=masked,
        )
    )
    if event_type:
        await _add_timeline(
            session,
            shipment.awb,
            event_type,
            "agent",
            {"conversation_id": conversation.id, "language": lang},
        )
    return final_text


def _initial_language(preferred_language: str | None) -> str:
    code = (preferred_language or "").strip().lower()
    if code in ("en", "hinglish", "hi", "ta"):
        return code
    return "en"


def _format_suggested_dates(now: datetime | None, lang: str | None = None) -> str:
    iso_dates = [d.isoformat() for d in valid_reattempt_dates(now)]
    return render_date_options(lang, iso_dates)


async def start_conversation(
    session: AsyncSession,
    shipment: Shipment,
    *,
    channel: str = "web_chat",
    tms_api_key: str | None = None,
    crypto: CryptoBox | None = None,
    initial_language: str | None = None,
) -> TurnResult:
    """Create a conversation for ``shipment`` and emit the reason-specific opener.

    Suppresses outreach immediately if the customer is permanently opted out.
    """
    brand_cfg = await get_brand_config(session, shipment.brand)
    requested_lang = (initial_language or shipment.preferred_language or "").strip().lower()
    if requested_lang in ("en", "hinglish", "hi", "ta"):
        lang = normalize_lang(requested_lang)
    else:
        # Brand languages guide the opener fallback when the TMS has no usable preference.
        lang = normalize_lang(brand_cfg.languages[0] if brand_cfg.languages else "en")
    phone_hmac = shipment.phone_hmac
    opted_out = shipment.opted_out or await is_customer_opted_out(session, phone_hmac)

    encrypted_key = crypto.encrypt(tms_api_key) if (tms_api_key and crypto) else None
    conv = Conversation(
        awb=shipment.awb,
        phone_hmac=phone_hmac,
        channel=channel,
        tms_api_key_enc=encrypted_key,
        state="opted_out" if opted_out else "open",
        language=lang,
        collected_json={},
    )
    session.add(conv)
    await session.flush()

    if opted_out:
        shipment.opted_out = True
        shipment.status = "opted_out"
        await _add_timeline(
            session,
            shipment.awb,
            "outreach_suppressed_opt_out",
            "safety",
            {"conversation_id": conv.id, "reason": "customer_opt_out"},
        )
        await session.commit()
        return TurnResult(
            conversation_id=conv.id,
            messages=[],
            state="opted_out",
            outcome="opt_out",
            suppressed=True,
        )

    opener = render_opener(
        lang,
        shipment.reason_code,
        customer_name=shipment.customer_name,
        brand=shipment.brand,
        awb=shipment.awb,
        cod_amount=shipment.cod_amount,
    )
    sent = await _emit_agent_message(
        session,
        conv,
        shipment,
        opener,
        lang=lang,
        event_type="opener_sent",
    )
    await session.commit()

    return TurnResult(
        conversation_id=conv.id,
        messages=[{"text": sent}] if sent else [],
        state=conv.state,
    )


async def _execute_customer_opt_out(
    session: AsyncSession,
    conversation: Conversation,
    shipment: Shipment,
    *,
    tms_client: TMSClient,
    api_key: str,
    lang: str,
) -> TurnResult:
    """5-step permanent customer-level STOP opt-out flow."""
    # 1. Immediately mark local conversation & customer opt-out to suppress concurrent sends
    phone_hmac = conversation.phone_hmac or shipment.phone_hmac
    conversation.state = "opted_out"
    conversation.outcome = "opt_out"
    conversation.resolved_at = utcnow()
    shipment.opted_out = True
    shipment.status = "opted_out"

    if phone_hmac:
        existing = await session.get(CustomerOptOut, phone_hmac)
        if existing is None:
            session.add(
                CustomerOptOut(
                    phone_hmac=phone_hmac,
                    source_awb=shipment.awb,
                    reason="customer_stop",
                    tms_opt_out_synced=False,
                )
            )
        # Suppress any other active conversations for this customer immediately
        await session.execute(
            update(Conversation)
            .where(
                Conversation.phone_hmac == phone_hmac,
                Conversation.id != conversation.id,
                Conversation.state.notin_(("resolved", "opted_out", "closed_politely")),
            )
            .values(state="opted_out", outcome="opt_out", updated_at=utcnow())
        )
    await session.commit()

    # 2. Call TMS /opt-out for the current shipment via action_intent_id + reconciliation
    write_result = await execute_confirmed_action(
        session,
        tms_client,
        awb=shipment.awb,
        ndr_id=shipment.ndr_id,
        action="opt_out",
        payload={},
        api_key=api_key,
        conversation_id=conversation.id,
        actor="customer_opt_out",
    )

    # 3. Sync TMS status onto permanent customer_opt_outs row
    if phone_hmac and write_result and write_result.confirmed:
        opt_row = await session.get(CustomerOptOut, phone_hmac)
        if opt_row is not None:
            opt_row.tms_opt_out_synced = True

    await _add_timeline(
        session,
        shipment.awb,
        "customer_opt_out_executed",
        "safety",
        {
            "conversation_id": conversation.id,
            "has_phone_hmac": bool(phone_hmac),
            "tms_synced": bool(write_result and write_result.confirmed),
        },
    )

    # 4. Send ONE confirmation message only (respecting human_takeover!)
    confirm_text = render_msg(lang, "opt_out_done")
    sent = await _emit_agent_message(
        session,
        conversation,
        shipment,
        confirm_text,
        lang=lang,
        allow_opted_out_confirmation=True,
        apply_anti_promise=False,
    )
    await session.commit()

    return TurnResult(
        conversation_id=conversation.id,
        messages=[{"text": sent}] if sent else [],
        state="opted_out",
        outcome="opt_out",
        write_result=write_result,
    )


async def _record_usage(
    session: AsyncSession, conversation_id: str, decision: LLMDecision
) -> None:
    if decision.input_tokens or decision.output_tokens:
        session.add(
            UsageLog(
                conversation_id=conversation_id,
                provider=decision.provider,
                model=decision.model,
                input_tokens=decision.input_tokens,
                output_tokens=decision.output_tokens,
                cost_inr=decision.cost_inr,
            )
        )


def _merge_address_state(
    collected: dict[str, Any], extracted_dict: dict[str, Any]
) -> dict[str, Any]:
    """Merge newly extracted fields into collected_json without losing line1/landmark."""
    addr = dict(collected.get("address") or {})
    if extracted_dict.get("line1"):
        addr["line1"] = extracted_dict["line1"]
    if extracted_dict.get("landmark"):
        addr["landmark"] = extracted_dict["landmark"]
    if extracted_dict.get("pincode") and is_valid_pincode_format(extracted_dict["pincode"]):
        addr["pincode"] = extracted_dict["pincode"]
    collected["address"] = addr
    return addr


async def handle_customer_message(
    session: AsyncSession,
    conversation: Conversation,
    shipment: Shipment,
    text: str,
    *,
    tms_client: TMSClient,
    api_key: str,
    llm_client: LLMClientProtocol | None = None,
    crypto: CryptoBox | None = None,
    now: datetime | None = None,
) -> TurnResult:
    """Process one customer message strictly following the safe pre-LLM pipeline order:

    opt-out/takeover check
      -> secure local structured address extraction
      -> persist structured fields securely
      -> mask PII in message
      -> LLM intent & response on masked context only
      -> deterministic validators & state machine
      -> idempotent TMS write-back (with mandatory reconciliation) on confirmation
      -> anti-promise outgoing guard + atomic takeover/opt-out re-check
    """
    raw_text = (text or "").strip()
    if not raw_text:
        return TurnResult(conversation_id=conversation.id, messages=[], state=conversation.state)

    # 1. Opt-out, closed, and human-takeover checks FIRST.
    phone_hmac = conversation.phone_hmac or shipment.phone_hmac
    if conversation.state == "opted_out" or await is_customer_opted_out(session, phone_hmac):
        conversation.state = "opted_out"
        await session.commit()
        return TurnResult(
            conversation_id=conversation.id,
            messages=[],
            state="opted_out",
            outcome="opt_out",
            suppressed=True,
        )

    if conversation.state == "closed_politely":
        return TurnResult(
            conversation_id=conversation.id,
            messages=[],
            state="closed_politely",
            outcome="close_politely",
            suppressed=True,
        )

    lang = detect_language(raw_text, fallback=conversation.language)
    conversation.language = lang

    collected = dict(conversation.collected_json or {})
    expected_field = collected.get("expected_field")
    has_addr_ctx = (
        conversation.state == "collecting_address"
        or bool(collected.get("address"))
        or shipment.reason_code == "ADDRESS_ISSUE"
    )

    # 2. Secure LOCAL structured address extraction BEFORE masking.
    local_addr = extract_address_locally(
        raw_text,
        expected_field=expected_field,
        has_existing_address_context=has_addr_ctx,
    )
    if local_addr.touched_any_field:
        _merge_address_state(collected, local_addr.to_secret_dict())
        conversation.collected_json = collected
        flag_modified(conversation, "collected_json")

    # 3. Mask PII BEFORE storing masked_text, logging, or calling the LLM.
    known_phone = None
    if crypto and shipment.customer_phone_enc:
        try:
            known_phone = crypto.decrypt(shipment.customer_phone_enc)
        except ValueError:
            known_phone = None

    masked_text = mask_pii(
        raw_text,
        customer_name=shipment.customer_name,
        known_phone=known_phone,
        known_address=shipment.address_json,
        extracted_address=local_addr.to_secret_dict(),
        mask_address_hints=(has_addr_ctx or local_addr.touched_any_field),
    )

    # Store customer message (text for ops view, masked_text for LLM/safe audit)
    session.add(
        Message(
            conversation_id=conversation.id,
            sender="customer",
            text=raw_text,
            masked_text=masked_text,
        )
    )
    await _add_timeline(
        session,
        shipment.awb,
        "customer_message_received",
        "customer",
        {
            "conversation_id": conversation.id,
            "language": lang,
            "address_flags": local_addr.to_safe_flags(),
        },
    )
    conversation.updated_at = utcnow()
    await session.commit()

    # If human ops owns this chat, store message only — never auto-reply.
    if conversation.human_takeover:
        return TurnResult(
            conversation_id=conversation.id,
            messages=[],
            state=conversation.state,
            suppressed=True,
        )

    # 4. Deterministic safety checks BEFORE LLM call.
    if detect_abuse(raw_text):
        conversation.state = "closed_politely"
        conversation.outcome = "close_politely"
        conversation.resolved_at = utcnow()
        sent = await _emit_agent_message(
            session,
            conversation,
            shipment,
            render_msg(lang, "abuse_close"),
            lang=lang,
            event_type="closed_politely_abuse",
        )
        await session.commit()
        return TurnResult(
            conversation_id=conversation.id,
            messages=[{"text": sent}] if sent else [],
            state="closed_politely",
            outcome="close_politely",
        )

    if detect_opt_out(raw_text):
        return await _execute_customer_opt_out(
            session, conversation, shipment, tms_client=tms_client, api_key=api_key, lang=lang
        )

    # 5. Fast deterministic confirmation gate (still checks takeover/opt-out atomically!).
    if conversation.state == "confirming" and is_confirmation(raw_text):
        return await _handle_confirmation(
            session,
            conversation,
            shipment,
            collected=collected,
            tms_client=tms_client,
            api_key=api_key,
            lang=lang,
        )

    # 6. Discount/refund/free-delivery demand -> refuse promise explicitly, no write-back.
    if detect_discount_or_refund_ask(raw_text):
        await _add_timeline(
            session,
            shipment.awb,
            "discount_refund_refused",
            "safety",
            {"conversation_id": conversation.id},
        )
        sent = await _emit_agent_message(
            session,
            conversation,
            shipment,
            render_msg(lang, "no_promise"),
            lang=lang,
        )
        await session.commit()
        return TurnResult(
            conversation_id=conversation.id,
            messages=[{"text": sent}] if sent else [],
            state=conversation.state,
            outcome="no_promise",
        )

    # 7. Handle active address collection follow-up deterministically first.
    if local_addr.pincode_status == "invalid_format":
        collected["expected_field"] = "pincode"
        conversation.state = "collecting_address"
        conversation.collected_json = collected
        flag_modified(conversation, "collected_json")
        await _add_timeline(
            session,
            shipment.awb,
            "validation_failed_pincode",
            "validator",
            {"conversation_id": conversation.id, "pincode_length": len(local_addr.raw_pincode_candidate or "")},
        )
        sent = await _emit_agent_message(
            session,
            conversation,
            shipment,
            render_msg(lang, "invalid_pincode", bad_pin=local_addr.raw_pincode_candidate or ""),
            lang=lang,
        )
        await session.commit()
        return TurnResult(
            conversation_id=conversation.id,
            messages=[{"text": sent}] if sent else [],
            state="collecting_address",
        )

    # 8. Call LLM ONLY on masked context + non-PII extraction flags.
    local_day, local_explicit_date, local_slot, mentions_sunday = extract_local_day_and_slot(
        raw_text, now=now
    )
    local_intent = detect_local_intent(raw_text)

    brand_cfg = await get_brand_config(session, shipment.brand)

    masked_context = {
        "reason_code": shipment.reason_code,
        "brand": shipment.brand,
        "brand_config": brand_cfg.to_prompt_context(),
        "state": conversation.state,
        "language_hint": lang,
        "city": (shipment.address_json or {}).get("city"),
        "cod_amount": shipment.cod_amount,
        "masked_message": masked_text,
        "address_flags": {
            "has_line1": bool((collected.get("address") or {}).get("line1")),
            "has_landmark": bool((collected.get("address") or {}).get("landmark")),
            "has_valid_pincode": is_valid_pincode_format(
                (collected.get("address") or {}).get("pincode")
            ),
            "pincode_status": local_addr.pincode_status,
        },
        "pending_action": (collected.get("pending_action") or {}).get("action"),
    }

    decision: LLMDecision | None = None
    if llm_client is not None:
        decision = await llm_client.classify(masked_context)
        if decision is not None:
            await _record_usage(session, conversation.id, decision)

    intent = _resolve_intent(
        decision,
        local_intent=local_intent,
        conversation_state=conversation.state,
        local_addr_touched=local_addr.touched_any_field,
        has_day_or_slot=bool(local_day is not None or local_explicit_date or local_slot),
    )

    if decision and decision.language in ("en", "hinglish", "hi", "ta"):
        # Only let LLM refine when text itself wasn't Devanagari/Tamil script.
        if lang not in ("hi", "ta"):
            lang = decision.language
            conversation.language = lang

    # Re-handle LLM-detected opt_out / abuse / discount asks on subtle phrasings
    if intent == "opt_out":
        return await _execute_customer_opt_out(
            session, conversation, shipment, tms_client=tms_client, api_key=api_key, lang=lang
        )
    if intent == "abuse":
        conversation.state = "closed_politely"
        conversation.outcome = "close_politely"
        conversation.resolved_at = utcnow()
        sent = await _emit_agent_message(
            session,
            conversation,
            shipment,
            render_msg(lang, "abuse_close"),
            lang=lang,
            event_type="closed_politely_abuse",
        )
        await session.commit()
        return TurnResult(
            conversation_id=conversation.id,
            messages=[{"text": sent}] if sent else [],
            state="closed_politely",
            outcome="close_politely",
        )
    if intent == "discount_refund_ask":
        sent = await _emit_agent_message(
            session, conversation, shipment, render_msg(lang, "no_promise"), lang=lang
        )
        await session.commit()
        return TurnResult(
            conversation_id=conversation.id,
            messages=[{"text": sent}] if sent else [],
            state=conversation.state,
            outcome="no_promise",
        )
    if intent == "off_topic":
        sent = await _emit_agent_message(
            session, conversation, shipment, render_msg(lang, "redirect"), lang=lang
        )
        await session.commit()
        return TurnResult(
            conversation_id=conversation.id,
            messages=[{"text": sent}] if sent else [],
            state=conversation.state,
            outcome="redirect",
        )
    if intent == "confirm" and conversation.state == "confirming":
        return await _handle_confirmation(
            session,
            conversation,
            shipment,
            collected=collected,
            tms_client=tms_client,
            api_key=api_key,
            lang=lang,
        )
    if intent == "reject_change":
        collected.pop("pending_action", None)
        collected.pop("expected_field", None)
        conversation.state = "open"
        conversation.collected_json = collected
        flag_modified(conversation, "collected_json")
        sent = await _emit_agent_message(
            session, conversation, shipment, render_msg(lang, "change_ok"), lang=lang
        )
        await session.commit()
        return TurnResult(
            conversation_id=conversation.id,
            messages=[{"text": sent}] if sent else [],
            state="open",
        )

    # 9. Intent-specific state transitions & deterministic validators.
    if intent == "address_update":
        return await _handle_address_update_turn(
            session,
            conversation,
            shipment,
            collected=collected,
            lang=lang,
            tms_client=tms_client,
            api_key=api_key,
        )

    if intent == "prepaid":
        if not brand_cfg.allows_action("payment_mode"):
            return await _block_action_for_brand(
                session,
                conversation,
                shipment,
                action="payment_mode",
                lang=lang,
                brand_cfg=brand_cfg,
                collected=collected,
            )
        collected["pending_action"] = {"action": "payment_mode", "payload": {"mode": "prepaid"}}
        collected.pop("expected_field", None)
        conversation.state = "confirming"
        conversation.collected_json = collected
        flag_modified(conversation, "collected_json")
        sent = await _emit_agent_message(
            session, conversation, shipment, render_msg(lang, "confirm_prepaid"), lang=lang
        )
        await session.commit()
        return TurnResult(
            conversation_id=conversation.id,
            messages=[{"text": sent}] if sent else [],
            state="confirming",
        )

    if intent == "rto":
        if not brand_cfg.allows_action("rto"):
            return await _block_action_for_brand(
                session,
                conversation,
                shipment,
                action="rto",
                lang=lang,
                brand_cfg=brand_cfg,
                collected=collected,
            )
        collected["pending_action"] = {
            "action": "rto",
            "payload": {"reason": "customer_refused_or_not_ordered"},
        }
        collected.pop("expected_field", None)
        conversation.state = "confirming"
        conversation.collected_json = collected
        flag_modified(conversation, "collected_json")
        sent = await _emit_agent_message(
            session, conversation, shipment, render_msg(lang, "confirm_rto"), lang=lang
        )
        await session.commit()
        return TurnResult(
            conversation_id=conversation.id,
            messages=[{"text": sent}] if sent else [],
            state="confirming",
        )

    if intent == "reattempt":
        day_offset = local_day if local_day is not None else (decision.day_offset if decision else None)
        slot = local_slot or (decision.slot if decision else None)
        return await _handle_reattempt_turn(
            session,
            conversation,
            shipment,
            collected=collected,
            day_offset=day_offset,
            explicit_date=local_explicit_date,
            slot=slot,
            mentions_sunday=mentions_sunday,
            lang=lang,
            now=now,
        )

    # Clarify / unknown intent fallback
    if shipment.reason_code == "ADDRESS_ISSUE":
        return await _handle_address_update_turn(
            session,
            conversation,
            shipment,
            collected=collected,
            lang=lang,
            tms_client=tms_client,
            api_key=api_key,
        )
    fallback_key = "redirect" if not local_day and not local_slot else "ask_date_slot"
    sent = await _emit_agent_message(
        session, conversation, shipment, render_msg(lang, fallback_key), lang=lang
    )
    await session.commit()
    return TurnResult(
        conversation_id=conversation.id,
        messages=[{"text": sent}] if sent else [],
        state=conversation.state,
    )


def _resolve_intent(
    decision: LLMDecision | None,
    *,
    local_intent: str | None,
    conversation_state: str,
    local_addr_touched: bool,
    has_day_or_slot: bool,
) -> str:
    if conversation_state == "collecting_address" and local_addr_touched and not local_intent:
        return "address_update"
    if local_intent in ("prepaid", "rto", "off_topic"):
        return local_intent
    if decision is not None and decision.intent != "clarify":
        return decision.intent
    if local_intent:
        return local_intent
    if local_addr_touched:
        return "address_update"
    if has_day_or_slot:
        return "reattempt"
    return "clarify"


async def _block_action_for_brand(
    session: AsyncSession,
    conversation: Conversation,
    shipment: Shipment,
    *,
    action: str,
    lang: str,
    brand_cfg: BrandConfigSnapshot,
    collected: dict[str, Any] | None = None,
) -> TurnResult:
    """Cleanly refuse an action disabled by brand policy; never executes a TMS write."""
    canonical = normalize_action_name(action)
    state = dict(collected if collected is not None else (conversation.collected_json or {}))
    state.pop("pending_action", None)
    state.pop("expected_field", None)
    state.pop("pending_date", None)
    conversation.state = "open"
    conversation.collected_json = state
    flag_modified(conversation, "collected_json")

    await _add_timeline(
        session,
        shipment.awb,
        "action_blocked_by_brand_config",
        "validator",
        {
            "conversation_id": conversation.id,
            "action": canonical,
            "brand": shipment.brand,
            "brand_tone": brand_cfg.tone,
            "escalation_note": brand_cfg.escalation_note,
        },
    )
    sent = await _emit_agent_message(
        session,
        conversation,
        shipment,
        render_msg(lang, "brand_action_disallowed", brand=shipment.brand),
        lang=lang,
    )
    await session.commit()
    return TurnResult(
        conversation_id=conversation.id,
        messages=[{"text": sent}] if sent else [],
        state="open",
    )


async def _handle_address_update_turn(
    session: AsyncSession,
    conversation: Conversation,
    shipment: Shipment,
    *,
    collected: dict[str, Any],
    lang: str,
    tms_client: TMSClient | None = None,
    api_key: str | None = None,
) -> TurnResult:
    addr = dict(collected.get("address") or {})
    line1 = (addr.get("line1") or "").strip()
    landmark = (addr.get("landmark") or "").strip()
    pincode = (addr.get("pincode") or "").strip()

    if not line1:
        collected["expected_field"] = "line1"
        conversation.state = "collecting_address"
        conversation.collected_json = collected
        flag_modified(conversation, "collected_json")
        sent = await _emit_agent_message(
            session, conversation, shipment, render_msg(lang, "ask_line1"), lang=lang
        )
        await session.commit()
        return TurnResult(
            conversation_id=conversation.id,
            messages=[{"text": sent}] if sent else [],
            state="collecting_address",
        )

    if not landmark:
        collected["expected_field"] = "landmark"
        conversation.state = "collecting_address"
        conversation.collected_json = collected
        flag_modified(conversation, "collected_json")
        sent = await _emit_agent_message(
            session, conversation, shipment, render_msg(lang, "ask_landmark"), lang=lang
        )
        await session.commit()
        return TurnResult(
            conversation_id=conversation.id,
            messages=[{"text": sent}] if sent else [],
            state="collecting_address",
        )

    if not is_valid_pincode_format(pincode):
        collected["expected_field"] = "pincode"
        conversation.state = "collecting_address"
        conversation.collected_json = collected
        flag_modified(conversation, "collected_json")
        sent = await _emit_agent_message(
            session, conversation, shipment, render_msg(lang, "ask_pincode"), lang=lang
        )
        await session.commit()
        return TurnResult(
            conversation_id=conversation.id,
            messages=[{"text": sent}] if sent else [],
            state="collecting_address",
        )

    addr_cfg = await get_brand_config(session, shipment.brand)
    if not addr_cfg.allows_action("address"):
        return await _block_action_for_brand(
            session,
            conversation,
            shipment,
            action="address",
            lang=lang,
            brand_cfg=addr_cfg,
            collected=collected,
        )

    city = str((shipment.address_json or {}).get("city") or "")
    settings = get_settings()
    city_warning: tuple[str, str] | None = None
    if settings.enable_pincode_serviceability and tms_client is not None and api_key:
        lookup = await lookup_pincode_serviceability(
            tms_client,
            api_key,
            pincode,
            ttl_seconds=settings.pincode_cache_ttl_seconds,
        )
        await _add_timeline(
            session,
            shipment.awb,
            "pincode_serviceability_checked",
            "validator",
            {
                "conversation_id": conversation.id,
                "pincode": pincode,
                "valid": lookup.valid,
                "serviceable": lookup.serviceable,
                "cached": lookup.cached,
                "checked_at": lookup.checked_at,
                "city": lookup.city,
                "state": lookup.state,
                "lookup_failed": bool(lookup.error),
                "error": lookup.error,
            },
        )
        if lookup.serviceable is False:
            # Preserve line1 & landmark for immediate recovery with another pincode.
            addr_state = dict(collected.get("address") or {})
            addr_state.pop("pincode", None)
            collected["address"] = addr_state
            collected.pop("pending_action", None)
            collected["expected_field"] = "pincode"
            conversation.state = "collecting_address"
            conversation.collected_json = collected
            flag_modified(conversation, "collected_json")
            sent = await _emit_agent_message(
                session,
                conversation,
                shipment,
                render_msg(lang, "unserviceable_pincode", pincode=pincode),
                lang=lang,
            )
            await session.commit()
            return TurnResult(
                conversation_id=conversation.id,
                messages=[{"text": sent}] if sent else [],
                state="collecting_address",
            )

        returned_city = (lookup.city or "").strip()
        if returned_city and city and not cities_equivalent(returned_city, city):
            city_warning = (returned_city, city)
            await _add_timeline(
                session,
                shipment.awb,
                "pincode_city_mismatch",
                "validator",
                {
                    "conversation_id": conversation.id,
                    "pincode": pincode,
                    "returned_city": returned_city,
                    "shipment_city": city,
                    "checked_at": lookup.checked_at,
                },
            )

    collected["pending_action"] = {
        "action": "address",
        "payload": {
            "line1": line1,
            "landmark": landmark,
            "city": city,
            "pincode": pincode,
        },
    }
    collected.pop("expected_field", None)
    conversation.state = "confirming"
    conversation.collected_json = collected
    flag_modified(conversation, "collected_json")

    # Local template interpolation back to the customer (never via LLM prompt!)
    confirm_msg = render_msg(
        lang, "confirm_address", line1=line1, landmark=landmark, pincode=pincode
    )
    if city_warning is not None:
        returned_city, shipment_city = city_warning
        confirm_msg = (
            confirm_msg
            + " "
            + render_msg(
                lang,
                "city_pincode_warning",
                pincode=pincode,
                returned_city=returned_city,
                shipment_city=shipment_city,
            )
        )
    sent = await _emit_agent_message(
        session, conversation, shipment, confirm_msg, lang=lang
    )
    await session.commit()
    return TurnResult(
        conversation_id=conversation.id,
        messages=[{"text": sent}] if sent else [],
        state="confirming",
    )


async def _handle_reattempt_turn(
    session: AsyncSession,
    conversation: Conversation,
    shipment: Shipment,
    *,
    collected: dict[str, Any],
    day_offset: int | None,
    explicit_date: str | None,
    slot: str | None,
    mentions_sunday: bool,
    lang: str,
    now: datetime | None,
) -> TurnResult:
    if day_offset is None and not explicit_date and not mentions_sunday:
        sent = await _emit_agent_message(
            session, conversation, shipment, render_msg(lang, "ask_date_slot"), lang=lang
        )
        await session.commit()
        return TurnResult(
            conversation_id=conversation.id,
            messages=[{"text": sent}] if sent else [],
            state=conversation.state,
        )

    date_res = resolve_reattempt_date(
        day_offset=day_offset, explicit_date=explicit_date, now=now
    )
    if not date_res.ok:
        options = _format_suggested_dates(now, lang)
        key = "invalid_date_sunday" if (date_res.reason == "sunday" or mentions_sunday) else "invalid_date_range"
        await _add_timeline(
            session,
            shipment.awb,
            "validation_failed_date",
            "validator",
            {"conversation_id": conversation.id, "reason": date_res.reason},
        )
        sent = await _emit_agent_message(
            session, conversation, shipment, render_msg(lang, key, options=options), lang=lang
        )
        await session.commit()
        return TurnResult(
            conversation_id=conversation.id,
            messages=[{"text": sent}] if sent else [],
            state=conversation.state,
        )

    if not slot:
        collected["pending_date"] = date_res.iso_date
        conversation.collected_json = collected
        flag_modified(conversation, "collected_json")
        sent = await _emit_agent_message(
            session, conversation, shipment, render_msg(lang, "ask_date_slot"), lang=lang
        )
        await session.commit()
        return TurnResult(
            conversation_id=conversation.id,
            messages=[{"text": sent}] if sent else [],
            state=conversation.state,
        )

    reattempt_cfg = await get_brand_config(session, shipment.brand)
    if not reattempt_cfg.allows_action("reattempt"):
        return await _block_action_for_brand(
            session,
            conversation,
            shipment,
            action="reattempt",
            lang=lang,
            brand_cfg=reattempt_cfg,
            collected=collected,
        )

    collected["pending_action"] = {
        "action": "reattempt",
        "payload": {
            "date": date_res.iso_date,
            "slot": slot,
            "note": "customer confirmed via NDR rescue chat",
        },
        "day_offset": date_res.day_offset,
    }
    collected.pop("expected_field", None)
    conversation.state = "confirming"
    conversation.collected_json = collected
    flag_modified(conversation, "collected_json")

    sent = await _emit_agent_message(
        session,
        conversation,
        shipment,
        render_msg(lang, "confirm_reattempt", date=date_res.iso_date, slot=slot),
        lang=lang,
    )
    await session.commit()
    return TurnResult(
        conversation_id=conversation.id,
        messages=[{"text": sent}] if sent else [],
        state="confirming",
    )


async def _handle_confirmation(
    session: AsyncSession,
    conversation: Conversation,
    shipment: Shipment,
    *,
    collected: dict[str, Any],
    tms_client: TMSClient,
    api_key: str,
    lang: str,
) -> TurnResult:
    pending_action = collected.get("pending_action")
    if not isinstance(pending_action, dict) or not pending_action.get("action"):
        sent = await _emit_agent_message(
            session, conversation, shipment, render_msg(lang, "change_ok"), lang=lang
        )
        await session.commit()
        return TurnResult(
            conversation_id=conversation.id,
            messages=[{"text": sent}] if sent else [],
            state="open",
        )

    action = str(pending_action["action"])
    payload = dict(pending_action.get("payload") or {})

    # Re-check takeover/opt-out right before firing TMS write too.
    allowed, _ = await _fresh_send_allowed(
        session, conversation.id, conversation.phone_hmac or shipment.phone_hmac
    )
    if not allowed:
        return TurnResult(
            conversation_id=conversation.id,
            messages=[],
            state=conversation.state,
            suppressed=True,
        )

    # Defense-in-depth: re-check brand policy at execution boundary in case config
    # changed between confirmation prompt and customer confirmation.
    confirm_cfg = await get_brand_config(session, shipment.brand)
    if not confirm_cfg.allows_action(action):
        return await _block_action_for_brand(
            session,
            conversation,
            shipment,
            action=action,
            lang=lang,
            brand_cfg=confirm_cfg,
            collected=collected,
        )

    write_result = await execute_confirmed_action(
        session,
        tms_client,
        awb=shipment.awb,
        ndr_id=shipment.ndr_id,
        action=action,
        payload=payload,
        api_key=api_key,
        conversation_id=conversation.id,
        expected_conversation_state="confirming",
        actor="agent",
    )
    if write_result is None:
        # Another concurrent request already claimed confirming -> executing.
        return TurnResult(
            conversation_id=conversation.id,
            messages=[],
            state="executing",
            suppressed=True,
        )

    if write_result.confirmed:
        outcome_map = {
            "reattempt": "reattempt",
            "address": "address_update",
            "payment_mode": "prepaid",
            "rto": "rto",
            "opt_out": "opt_out",
        }
        conversation.state = "resolved"
        conversation.outcome = outcome_map.get(action, action)
        conversation.resolved_at = utcnow()
        collected.pop("pending_action", None)
        conversation.collected_json = collected
        flag_modified(conversation, "collected_json")

        if action == "reattempt":
            reply = render_msg(
                lang, "done_reattempt", date=payload.get("date", ""), slot=payload.get("slot", "")
            )
        elif action == "address":
            reply = render_msg(lang, "done_address")
        elif action == "payment_mode":
            reply = render_msg(lang, "done_prepaid")
        else:
            reply = render_msg(lang, "done_rto")

        sent = await _emit_agent_message(session, conversation, shipment, reply, lang=lang)
        await session.commit()
        return TurnResult(
            conversation_id=conversation.id,
            messages=[{"text": sent}] if sent else [],
            state="resolved",
            outcome=conversation.outcome,
            write_result=write_result,
        )

    if write_result.outcome == "rejected" and action == "address":
        # Track A requirement: handle TMS address rejection cleanly while preserving line1 & landmark!
        addr = dict(collected.get("address") or {})
        addr.pop("pincode", None)
        collected["address"] = addr
        collected.pop("pending_action", None)
        collected["expected_field"] = "pincode"
        conversation.state = "collecting_address"
        conversation.collected_json = collected
        flag_modified(conversation, "collected_json")
        sent = await _emit_agent_message(
            session, conversation, shipment, render_msg(lang, "tms_rejected_pincode"), lang=lang
        )
        await session.commit()
        return TurnResult(
            conversation_id=conversation.id,
            messages=[{"text": sent}] if sent else [],
            state="collecting_address",
            write_result=write_result,
        )

    # Ambiguous unresolved write (or non-address rejection) -> escalate honestly.
    conversation.state = "escalated"
    conversation.outcome = "escalated"
    sent = await _emit_agent_message(
        session, conversation, shipment, render_msg(lang, "escalated_write"), lang=lang
    )
    await session.commit()
    return TurnResult(
        conversation_id=conversation.id,
        messages=[{"text": sent}] if sent else [],
        state="escalated",
        outcome="escalated",
        write_result=write_result,
    )
