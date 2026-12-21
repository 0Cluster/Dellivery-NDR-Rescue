from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db import get_db_session
from app.llm_client import GeminiClient, LLMClientProtocol
from app.models import Conversation, Message, Shipment
from app.orchestrator import handle_customer_message, start_conversation
from app.security import CryptoBox
from app.tms_client import TMSClient

router = APIRouter(prefix="/api/chat", tags=["chat"])


class ChatMessageRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=2000)


def get_chat_tms_client() -> TMSClient:
    return TMSClient()


def get_chat_llm_client() -> LLMClientProtocol:
    return GeminiClient()


def get_chat_crypto() -> CryptoBox:
    settings = get_settings()
    return CryptoBox(
        settings.data_encryption_key or None,
        fallback_secret=settings.phone_hmac_pepper if settings.app_env == "development" else None,
    )


async def _load_or_start_conversation(
    session: AsyncSession, awb: str, crypto: CryptoBox
) -> tuple[Shipment, Conversation]:
    shipment = await session.get(Shipment, awb)
    if shipment is None:
        raise HTTPException(status_code=404, detail="Shipment not found.")

    conv = (
        await session.execute(
            select(Conversation)
            .where(Conversation.awb == awb)
            .order_by(desc(Conversation.updated_at))
        )
    ).scalars().first()
    if conv is None:
        settings = get_settings()
        turn = await start_conversation(
            session,
            shipment,
            channel="web_chat",
            tms_api_key=settings.tms_api_key or None,
            crypto=crypto,
        )
        conv = await session.get(Conversation, turn.conversation_id)
        assert conv is not None
    return shipment, conv


def _serialize_chat(shipment: Shipment, conv: Conversation, messages: list[Message]) -> dict[str, Any]:
    awb_last4 = f"...{shipment.awb[-4:]}" if len(shipment.awb) >= 4 else shipment.awb
    return {
        "awb": shipment.awb,
        "awb_last4": awb_last4,
        "brand": shipment.brand,
        "reason_code": shipment.reason_code,
        "cod_amount": shipment.cod_amount,
        "status": shipment.status,
        "opted_out": shipment.opted_out or conv.state == "opted_out",
        "conversation_id": conv.id,
        "state": conv.state,
        "language": conv.language,
        "human_takeover": conv.human_takeover,
        "outcome": conv.outcome,
        "messages": [
            {
                "id": m.id,
                "sender": m.sender,
                "text": m.text,
                "created_at": m.created_at.isoformat() if m.created_at else None,
            }
            for m in messages
            if m.sender in ("agent", "customer", "ops")
        ],
    }


@router.get("/{awb}")
async def get_chat_state(
    awb: str,
    session: AsyncSession = Depends(get_db_session),
    crypto: CryptoBox = Depends(get_chat_crypto),
) -> dict[str, Any]:
    shipment, conv = await _load_or_start_conversation(session, awb, crypto)
    rows = (
        await session.execute(
            select(Message)
            .where(Message.conversation_id == conv.id)
            .order_by(Message.created_at)
        )
    ).scalars().all()
    return _serialize_chat(shipment, conv, rows)


@router.post("/{awb}/messages")
async def post_chat_message(
    awb: str,
    body: ChatMessageRequest,
    session: AsyncSession = Depends(get_db_session),
    tms_client: TMSClient = Depends(get_chat_tms_client),
    llm_client: LLMClientProtocol = Depends(get_chat_llm_client),
    crypto: CryptoBox = Depends(get_chat_crypto),
) -> dict[str, Any]:
    """Routes live web-chat messages through the exact same orchestrator as eval hooks."""
    shipment, conv = await _load_or_start_conversation(session, awb, crypto)
    settings = get_settings()

    api_key = ""
    if conv.tms_api_key_enc:
        try:
            api_key = crypto.decrypt(conv.tms_api_key_enc) or ""
        except ValueError:
            api_key = ""
    if not api_key:
        api_key = settings.tms_api_key
    if not api_key:
        raise HTTPException(
            status_code=503,
            detail="TMS_API_KEY is not configured for this chat session.",
        )

    await handle_customer_message(
        session,
        conv,
        shipment,
        body.text,
        tms_client=tms_client,
        api_key=api_key,
        llm_client=llm_client,
        crypto=crypto,
    )

    rows = (
        await session.execute(
            select(Message)
            .where(Message.conversation_id == conv.id)
            .order_by(Message.created_at)
        )
    ).scalars().all()
    return _serialize_chat(shipment, conv, rows)
