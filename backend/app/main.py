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
from app.ingestion import ingest_ndr_event, poll_open_ndrs
from app.ops_routes import router as ops_router
from app.scheduler import escalate_unanswered_conversations, send_due_reminders
from app.security import CryptoBox
from app.tms_client import TMSClient
from app.voice_routes import router as voice_router
from app.voice_service import get_voice_provider, trigger_due_voice_fallbacks

logger = logging.getLogger(__name__)


def get_crypto_box() -> CryptoBox:
    settings = get_settings()
    return CryptoBox(
        settings.data_encryption_key or None,
        fallback_secret=settings.phone_hmac_pepper if settings.app_env == "development" else None,
    )


async def _background_loop() -> None:
    """Periodic NDR polling + single-reminder + no-reply escalation loop."""
    settings = get_settings()
    session_factory = get_sessionmaker()
    crypto = get_crypto_box()
    tms_client = TMSClient(settings=settings)
    voice_provider = get_voice_provider(settings)
    try:
        while True:
            try:
                async with session_factory() as session:
                    if settings.tms_api_key:
                        await poll_open_ndrs(
                            session,
                            tms_client,
                            api_key=settings.tms_api_key,
                            pepper=settings.phone_hmac_pepper,
                            crypto=crypto,
                        )
                    await send_due_reminders(
                        session,
                        reminder_delay_seconds=settings.reminder_delay_seconds,
                    )
                    await escalate_unanswered_conversations(
                        session,
                        escalation_after_reminder_seconds=settings.escalation_after_reminder_seconds,
                    )
                    if settings.enable_voice_fallback:
                        await trigger_due_voice_fallbacks(
                            session,
                            provider=voice_provider,
                            crypto=crypto,
                            settings=settings,
                        )
            except Exception as exc:  # noqa: BLE001
                logger.warning("Background loop tick failed: %s", type(exc).__name__)
            await asyncio.sleep(max(10, settings.tms_poll_interval_seconds))
    finally:
        await tms_client.aclose()


@asynccontextmanager
async def lifespan(_: FastAPI):
    settings = get_settings()
    logging.basicConfig(level=getattr(logging, settings.log_level.upper(), logging.INFO))
    await init_db()
    bg_task: asyncio.Task | None = None
    if settings.enable_background_loops:
        bg_task = asyncio.create_task(_background_loop())
    try:
        yield
    finally:
        if bg_task is not None:
            bg_task.cancel()
            with suppress(asyncio.CancelledError):
                await bg_task


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="Dellivery NDR Rescue API",
        version="0.2.0",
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
            "features": {
                "eval_hooks": settings.enable_eval_hooks,
                "pincode_serviceability": settings.enable_pincode_serviceability,
                "voice_fallback": settings.enable_voice_fallback,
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
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        return {
            "status": "duplicate" if result.duplicate else "ingested",
            "awb": result.awb,
            "ndr_id": result.ndr_id,
            "suppressed_opt_out": result.suppressed_opt_out,
        }

    return app


app = create_app()
