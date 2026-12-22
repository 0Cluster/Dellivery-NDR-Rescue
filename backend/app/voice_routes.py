from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db import get_db_session
from app.security import CryptoBox
from app.tms_client import TMSClient
from app.voice_service import VoiceWebhookError, build_voice_twiml, handle_voice_webhook

router = APIRouter(tags=["voice"])

_TWIML_ACK = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<Response><Say language="en-IN">Thank you. Goodbye.</Say></Response>'
)


def get_voice_tms_client() -> TMSClient:
    return TMSClient()


def get_voice_crypto() -> CryptoBox:
    settings = get_settings()
    return CryptoBox(
        settings.data_encryption_key or None,
        fallback_secret=settings.phone_hmac_pepper if settings.app_env == "development" else None,
    )


@router.post("/webhooks/voice")
async def voice_webhook(
    request: Request,
    session: AsyncSession = Depends(get_db_session),
    tms_client: TMSClient = Depends(get_voice_tms_client),
    crypto: CryptoBox = Depends(get_voice_crypto),
) -> Any:
    """Provider callback/status webhook for outbound voice fallback calls.

    Accepts JSON from any provider (or our mock/demo provider) and Twilio's
    form-encoded status/gather callbacks. Writes status, summary, outcome, and
    cost_inr to ``voice_calls`` + ``timeline_events``. Confirmed slots route
    through the shared ``pending_writes`` + mandatory reconciliation pipeline.
    """
    content_type = (request.headers.get("content-type") or "").lower()
    is_form = (
        "application/x-www-form-urlencoded" in content_type
        or "multipart/form-data" in content_type
    )
    if is_form:
        form = await request.form()
        payload: dict[str, Any] = {k: str(v) for k, v in form.items()}
    else:
        try:
            raw = await request.json()
        except Exception:  # noqa: BLE001
            raw = {}
        payload = raw if isinstance(raw, dict) else {}
        if not payload:
            payload = dict(request.query_params)

    query_params = dict(request.query_params)
    try:
        result = await handle_voice_webhook(
            session,
            payload,
            query_params=query_params,
            tms_client=tms_client,
            crypto=crypto,
            settings=get_settings(),
        )
    except VoiceWebhookError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"code": exc.code, "message": exc.message},
        ) from exc

    if is_form:
        return Response(content=_TWIML_ACK, media_type="application/xml")
    return JSONResponse(result)


@router.get("/webhooks/voice/twiml/{voice_call_id}")
@router.post("/webhooks/voice/twiml/{voice_call_id}")
async def voice_twiml(
    voice_call_id: str,
    session: AsyncSession = Depends(get_db_session),
) -> Response:
    xml = await build_voice_twiml(session, voice_call_id, settings=get_settings())
    return Response(content=xml, media_type="application/xml")
