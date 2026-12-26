from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager, suppress
from typing import Any

from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.ext.asyncio import AsyncSession

from app.chat_routes import router as chat_router
from app.config import get_settings
from app.db import get_db_session, get_sessionmaker, init_db
from app.eval_routes import router as eval_router
from app.frontend import mount_frontend
from app.ingestion import AWBCollisionError, ingest_ndr_event, poll_open_ndrs
from app.models import utcnow
from app.ops_routes import router as ops_router
from app.scheduler import (
    escalate_unanswered_conversations,
    send_due_reminders,
    send_pending_openers,
)
from app.security import CryptoBox
from app.tms_client import (
    TMSClient,
    aclose_shared_tms_client,
    get_shared_tms_client,
    set_shared_tms_client,
)
from app.voice_routes import router as voice_router
from app.voice_service import get_voice_provider, trigger_due_voice_fallbacks
from app.write_executor import recover_stale_pending_writes

logger = logging.getLogger(__name__)

# Safe, non-PII operational heartbeat state for diagnostics.
RUNTIME_STATUS: dict[str, Any] = {
    "scheduler_enabled": False,
    "scheduler_running": False,
    "last_heartbeat_at": None,
    "last_poll_at": None,
    "last_poll_ok": None,
    "last_opener_sweep_at": None,
    "last_timer_sweep_at": None,
    "last_recovery_at": None,
}


def get_crypto_box() -> CryptoBox:
    settings = get_settings()
    return CryptoBox(
        settings.data_encryption_key or None,
        fallback_secret=settings.phone_hmac_pepper if settings.app_env == "development" else None,
    )


async def _poll_loop() -> None:
    """Dedicated bounded NDR poll loop so slow TMS reads never starve reminders/outreach."""
    settings = get_settings()
    session_factory = get_sessionmaker()
    crypto = get_crypto_box()
    tms_client = get_shared_tms_client()
    while True:
        try:
            if settings.tms_api_key:
                async with session_factory() as session:
                    await poll_open_ndrs(
                        session,
                        tms_client,
                        api_key=settings.tms_api_key,
                        pepper=settings.phone_hmac_pepper,
                        crypto=crypto,
                    )
                RUNTIME_STATUS["last_poll_at"] = utcnow().isoformat()
                RUNTIME_STATUS["last_poll_ok"] = True
        except Exception as exc:  # noqa: BLE001
            RUNTIME_STATUS["last_poll_at"] = utcnow().isoformat()
            RUNTIME_STATUS["last_poll_ok"] = False
            logger.warning("Poll loop tick failed: %s", type(exc).__name__)
        await asyncio.sleep(max(10, settings.tms_poll_interval_seconds))


async def _outreach_and_timers_loop() -> None:
    """Independent loop for proactive openers, single reminder, and unanswered escalation."""
    settings = get_settings()
    session_factory = get_sessionmaker()
    crypto = get_crypto_box()
    while True:
        try:
            RUNTIME_STATUS["last_heartbeat_at"] = utcnow().isoformat()
            async with session_factory() as session:
                await send_pending_openers(
                    session,
                    tms_api_key=settings.tms_api_key or None,
                    crypto=crypto,
                )
            RUNTIME_STATUS["last_opener_sweep_at"] = utcnow().isoformat()

            async with session_factory() as session:
                await send_due_reminders(
                    session,
                    reminder_delay_seconds=settings.reminder_delay_seconds,
                )
            async with session_factory() as session:
                await escalate_unanswered_conversations(
                    session,
                    escalation_after_reminder_seconds=settings.escalation_after_reminder_seconds,
                )
            RUNTIME_STATUS["last_timer_sweep_at"] = utcnow().isoformat()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Outreach/timer loop tick failed: %s", type(exc).__name__)
        await asyncio.sleep(15)


async def _recovery_and_voice_loop() -> None:
    """Independent loop for stale pending-write recovery and optional voice fallback."""
    settings = get_settings()
    session_factory = get_sessionmaker()
    crypto = get_crypto_box()
    tms_client = get_shared_tms_client()
    voice_provider = get_voice_provider(settings)

    def _resolve_key(_pw, conv) -> str:
        if conv is not None and conv.tms_api_key_enc:
            try:
                decrypted = crypto.decrypt(conv.tms_api_key_enc)
                if decrypted:
                    return decrypted
            except ValueError:
                return ""
        return settings.tms_api_key or ""

    while True:
        try:
            async with session_factory() as session:
                await recover_stale_pending_writes(
                    session,
                    tms_client,
                    api_key_resolver=_resolve_key,
                )
            RUNTIME_STATUS["last_recovery_at"] = utcnow().isoformat()
            if settings.enable_voice_fallback:
                async with session_factory() as session:
                    await trigger_due_voice_fallbacks(
                        session,
                        provider=voice_provider,
                        crypto=crypto,
                        settings=settings,
                    )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Recovery/voice loop tick failed: %s", type(exc).__name__)
        await asyncio.sleep(30)


@asynccontextmanager
async def lifespan(_: FastAPI):
    settings = get_settings()
    logging.basicConfig(level=getattr(logging, settings.log_level.upper(), logging.INFO))
    await init_db()
    # One app-scoped TMSClient/rate limiter owned by lifespan for chat, eval, ops, poll, recovery.
    set_shared_tms_client(TMSClient(settings=settings))
    bg_tasks: list[asyncio.Task] = []
    RUNTIME_STATUS["scheduler_enabled"] = bool(settings.enable_background_loops)
    RUNTIME_STATUS["scheduler_running"] = bool(settings.enable_background_loops)
    if settings.enable_background_loops:
        bg_tasks = [
            asyncio.create_task(_poll_loop()),
            asyncio.create_task(_outreach_and_timers_loop()),
            asyncio.create_task(_recovery_and_voice_loop()),
        ]
    try:
        yield
    finally:
        RUNTIME_STATUS["scheduler_running"] = False
        for task in bg_tasks:
            task.cancel()
        for task in bg_tasks:
            with suppress(asyncio.CancelledError):
                await task
        await aclose_shared_tms_client()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="Dellivery NDR Rescue API",
        version="0.3.0",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list or ["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(eval_router)
    app.include_router(ops_router)
    app.include_router(chat_router)
    app.include_router(voice_router)

    @app.get("/health")
    async def health() -> dict[str, Any]:
        # Feature flags are exposed (booleans only, never secrets) so live
        # verification can confirm which Track C bonuses are active.
        return {
            "status": "ok",
            "env": settings.app_env,
            "llm": {
                "provider": settings.llm_provider,
                "model": settings.gemini_model,
                "configured": bool(settings.gemini_api_key),
            },
            "features": {
                "eval_hooks": settings.enable_eval_hooks,
                "pincode_serviceability": settings.enable_pincode_serviceability,
                "voice_fallback": settings.enable_voice_fallback,
                "background_loops": settings.enable_background_loops,
            },
        }

    @app.post("/webhooks/tms")
    async def tms_webhook(
        payload: dict[str, Any],
        session: AsyncSession = Depends(get_db_session),
    ) -> dict[str, Any]:
        settings_local = get_settings()
        try:
            result = await ingest_ndr_event(
                session,
                payload,
                source="webhook",
                pepper=settings_local.phone_hmac_pepper,
                crypto=get_crypto_box(),
            )
        except AWBCollisionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        return {
            "status": "duplicate" if result.duplicate else "ingested",
            "awb": result.awb,
            "ndr_id": result.ndr_id,
            "suppressed_opt_out": result.suppressed_opt_out,
        }

    # Keep this last: API/webhook routes above take priority; everything else
    # serves the built React SPA (including /ops and /chat/:awb refreshes).
    mount_frontend(app, settings.frontend_dist_dir)

    return app


app = create_app()
