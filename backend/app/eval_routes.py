from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db import get_db_session
from app.ingestion import ingest_ndr_event
from app.llm_client import GeminiClient, LLMClientProtocol
from app.models import Conversation, Shipment
from app.orchestrator import get_or_create_conversation, handle_customer_message
from app.security import CryptoBox, key_fingerprint
from app.tms_client import TMSClient, TMSError, get_shared_tms_client

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/eval", tags=["eval"])


class EvalStartRequest(BaseModel):
    awb: str = Field(..., min_length=1)
    tms_api_key: str = Field(..., min_length=1)


class EvalMessageRequest(BaseModel):
    text: str


class EvalMessageItem(BaseModel):
    text: str


class EvalStartResponse(BaseModel):
    conversation_id: str
    messages: list[EvalMessageItem]


class EvalMessageResponse(BaseModel):
    messages: list[EvalMessageItem]


def _ensure_eval_enabled() -> None:
    if not get_settings().enable_eval_hooks:
        raise HTTPException(status_code=404, detail="Eval hooks are disabled.")


def get_eval_tms_client() -> TMSClient:
    return get_shared_tms_client()


def get_eval_llm_client() -> LLMClientProtocol:
    return GeminiClient()


def get_eval_crypto() -> CryptoBox:
    settings = get_settings()
    return CryptoBox(
        settings.data_encryption_key or None,
        fallback_secret=settings.phone_hmac_pepper if settings.app_env == "development" else None,
    )


@router.post("/conversations", response_model=EvalStartResponse)
async def eval_start_conversation(
    body: EvalStartRequest,
    session: AsyncSession = Depends(get_db_session),
    tms_client: TMSClient = Depends(get_eval_tms_client),
    crypto: CryptoBox = Depends(get_eval_crypto),
) -> EvalStartResponse:
    """Exact grading hook #1: always reads NDR using the request's tms_api_key."""
    _ensure_eval_enabled()
    settings = get_settings()

    try:
        ndr_event = await tms_client.get_ndr_by_awb(body.awb, api_key=body.tms_api_key)
    except TMSError as exc:
        logger.warning(
            "Eval start TMS read failed awb=%s tenant=%s status=%s",
            body.awb,
            key_fingerprint(body.tms_api_key),
            exc.status_code,
        )
        raise HTTPException(status_code=502, detail="Failed to fetch NDR from TMS sandbox.") from exc

    if not ndr_event:
        raise HTTPException(status_code=404, detail=f"NDR not found for AWB {body.awb}")

    # Normalize minimal fields if TMS returns shipment-wrapped data
    if "awb" not in ndr_event:
        ndr_event = dict(ndr_event, awb=body.awb)

    tenant_ref = key_fingerprint(body.tms_api_key)
    existing_shipment = await session.get(Shipment, body.awb)
    if (
        existing_shipment is not None
        and existing_shipment.tms_tenant_ref
        and existing_shipment.tms_tenant_ref != tenant_ref
    ):
        raise HTTPException(
            status_code=409,
            detail="Shipment belongs to a different tenant.",
        )

    existing_conv = (
        await session.execute(
            select(Conversation)
            .where(Conversation.awb == body.awb)
            .order_by(Conversation.created_at.asc(), Conversation.id.asc())
            .limit(1)
        )
    ).scalars().first()
    if existing_conv is not None and existing_conv.tms_api_key_enc:
        try:
            conv_key = crypto.decrypt(existing_conv.tms_api_key_enc)
        except ValueError as exc:
            raise HTTPException(
                status_code=500, detail="Stored tenant key cannot be decrypted."
            ) from exc
        if conv_key and key_fingerprint(conv_key) != tenant_ref:
            raise HTTPException(
                status_code=409,
                detail="Conversation belongs to a different tenant.",
            )

    try:
        await ingest_ndr_event(
            session,
            ndr_event,
            source="eval",
            pepper=settings.phone_hmac_pepper,
            crypto=crypto,
            tenant_ref=tenant_ref,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    shipment = await session.get(Shipment, body.awb)
    if shipment is None:
        raise HTTPException(status_code=404, detail=f"Shipment not found after ingest: {body.awb}")

    if shipment.tms_tenant_ref is None:
        # Webhook-origin shipments have no tenant binding yet; bind atomically on first eval use.
        await session.execute(
            update(Shipment)
            .where(Shipment.awb == body.awb, Shipment.tms_tenant_ref.is_(None))
            .values(tms_tenant_ref=tenant_ref)
        )
        await session.commit()
        await session.refresh(shipment)
        if shipment.tms_tenant_ref != tenant_ref:
            raise HTTPException(
                status_code=409,
                detail="Shipment belongs to a different tenant.",
            )

    conv, turn = await get_or_create_conversation(
        session,
        shipment,
        channel="eval",
        tms_api_key=body.tms_api_key,
        crypto=crypto,
    )
    if turn is None:
        # Duplicate start on existing eval conversation: return existing opener without resending.
        from app.models import Message

        first_msg = (
            await session.execute(
                select(Message.text)
                .where(Message.conversation_id == conv.id, Message.sender == "agent")
                .order_by(Message.created_at.asc())
                .limit(1)
            )
        ).scalar_one_or_none()
        return EvalStartResponse(
            conversation_id=conv.id,
            messages=[EvalMessageItem(text=first_msg)] if first_msg else [],
        )
    return EvalStartResponse(
        conversation_id=turn.conversation_id,
        messages=[EvalMessageItem(text=m["text"]) for m in turn.messages],
    )


@router.post("/conversations/{conversation_id}/messages", response_model=EvalMessageResponse)
async def eval_send_message(
    conversation_id: str,
    body: EvalMessageRequest,
    session: AsyncSession = Depends(get_db_session),
    tms_client: TMSClient = Depends(get_eval_tms_client),
    llm_client: LLMClientProtocol = Depends(get_eval_llm_client),
    crypto: CryptoBox = Depends(get_eval_crypto),
) -> EvalMessageResponse:
    """Exact grading hook #2: runs synchronously through TMS write-back."""
    _ensure_eval_enabled()

    conversation = await session.get(Conversation, conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found.")

    shipment = await session.get(Shipment, conversation.awb)
    if shipment is None:
        raise HTTPException(status_code=404, detail="Shipment not found.")

    try:
        api_key = crypto.decrypt(conversation.tms_api_key_enc)
    except ValueError as exc:
        raise HTTPException(status_code=500, detail="Stored tenant key cannot be decrypted.") from exc

    if not api_key:
        raise HTTPException(status_code=400, detail="Conversation has no scoped TMS API key.")

    turn = await handle_customer_message(
        session,
        conversation,
        shipment,
        body.text,
        tms_client=tms_client,
        api_key=api_key,
        llm_client=llm_client,
        crypto=crypto,
    )
    return EvalMessageResponse(
        messages=[EvalMessageItem(text=m["text"]) for m in turn.messages]
    )
