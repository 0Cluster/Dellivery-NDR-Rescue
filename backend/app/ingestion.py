from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import CustomerOptOut, Shipment, TimelineEvent
from app.security import CryptoBox, compute_phone_hmac, key_fingerprint
from app.tms_client import TMSClient

logger = logging.getLogger(__name__)


@dataclass
class IngestResult:
    awb: str
    ndr_id: str
    inserted: bool
    duplicate: bool = False
    suppressed_opt_out: bool = False


@dataclass
class PollSummary:
    fetched: int = 0
    inserted: int = 0
    duplicate: int = 0
    suppressed_opt_out: int = 0


def _parse_dt(value: Any) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    normalized = value.replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(normalized)
    except ValueError:
        return None


def unwrap_webhook_event(payload: dict[str, Any]) -> dict[str, Any]:
    """Handle both flat NDR payloads and wrapped {event: 'ndr.created', data: {...}}."""
    if isinstance(payload.get("data"), dict) and payload["data"].get("ndr_id"):
        return payload["data"]
    if isinstance(payload.get("ndr"), dict) and payload["ndr"].get("ndr_id"):
        return payload["ndr"]
    return payload


async def is_customer_opted_out(session: AsyncSession, phone_hmac: str | None) -> bool:
    if not phone_hmac:
        return False
    existing = await session.get(CustomerOptOut, phone_hmac)
    return existing is not None


async def ingest_ndr_event(
    session: AsyncSession,
    raw_event: dict[str, Any],
    *,
    source: str,
    pepper: str,
    crypto: CryptoBox,
    tenant_ref: str | None = None,
) -> IngestResult:
    """Shared idempotent ingestion path for both poller and webhook events."""
    event = unwrap_webhook_event(raw_event)
    awb = str(event.get("awb") or "").strip()
    ndr_id = str(event.get("ndr_id") or "").strip()
    if not awb or not ndr_id:
        raise ValueError("NDR event must contain non-empty 'awb' and 'ndr_id'.")

    # Dedupe check before insert
    existing = await session.execute(select(Shipment.awb).where(Shipment.ndr_id == ndr_id))
    if existing.scalar_one_or_none() is not None:
        return IngestResult(awb=awb, ndr_id=ndr_id, inserted=False, duplicate=True)

    customer = event.get("customer") if isinstance(event.get("customer"), dict) else {}
    raw_phone = str(customer.get("phone") or "").strip()
    phone_hmac = compute_phone_hmac(raw_phone, pepper) if raw_phone else None
    phone_enc = crypto.encrypt(raw_phone) if raw_phone else None

    opted_out = await is_customer_opted_out(session, phone_hmac)

    shipment = Shipment(
        awb=awb,
        ndr_id=ndr_id,
        brand=str(event.get("brand") or "Unknown"),
        reason_code=str(event.get("reason_code") or "UNKNOWN"),
        courier_remark=event.get("courier_remark"),
        attempt_no=int(event.get("attempt_no") or 1),
        attempted_at=_parse_dt(event.get("attempted_at")),
        payment_mode=str(event.get("payment_mode") or "COD"),
        cod_amount=int(event.get("cod_amount") or 0),
        customer_name=customer.get("name"),
        customer_phone_enc=phone_enc,
        phone_hmac=phone_hmac,
        preferred_language=customer.get("preferred_language"),
        address_json=event.get("address") if isinstance(event.get("address"), dict) else {},
        items_json=event.get("items") if isinstance(event.get("items"), list) else [],
        status="opted_out" if opted_out else "open",
        opted_out=opted_out,
        tms_tenant_ref=tenant_ref,
    )
    session.add(shipment)
    session.add(
        TimelineEvent(
            awb=awb,
            event_type="outreach_suppressed_opt_out" if opted_out else "ndr_ingested",
            actor=f"ingest:{source}",
            metadata_json={
                "ndr_id": ndr_id,
                "reason_code": shipment.reason_code,
                "brand": shipment.brand,
                "source": source,
                "opted_out_at_ingest": opted_out,
            },
        )
    )

    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        return IngestResult(awb=awb, ndr_id=ndr_id, inserted=False, duplicate=True)

    return IngestResult(
        awb=awb,
        ndr_id=ndr_id,
        inserted=True,
        duplicate=False,
        suppressed_opt_out=opted_out,
    )


async def poll_open_ndrs(
    session: AsyncSession,
    tms_client: TMSClient,
    *,
    api_key: str,
    pepper: str,
    crypto: CryptoBox,
) -> PollSummary:
    """Poll the paginated TMS NDR feed and ingest new events idempotently."""
    events = await tms_client.list_all_ndrs(api_key=api_key, status="open", per_page=50)
    tenant_ref = key_fingerprint(api_key)
    summary = PollSummary(fetched=len(events))

    for ev in events:
        if not ev.get("awb") or not ev.get("ndr_id"):
            logger.warning("Skipping malformed NDR event during poll (tenant=%s)", tenant_ref)
            continue
        res = await ingest_ndr_event(
            session,
            ev,
            source="poll",
            pepper=pepper,
            crypto=crypto,
            tenant_ref=tenant_ref,
        )
        if res.duplicate:
            summary.duplicate += 1
        elif res.inserted:
            summary.inserted += 1
            if res.suppressed_opt_out:
                summary.suppressed_opt_out += 1

    return summary
