"""Fan-out and the delivery engine.

The sender is injected so tests (and alternative transports) never touch the
network: ``sender(url, body, headers) -> (status_code, response_text)``,
raising :class:`TransportError` on connection/timeout failures.
"""

import hashlib
import json
import time
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import Attempt, Delivery, Endpoint, Event, aware
from app.security import sign


class TransportError(Exception):
    pass


def http_sender(timeout_seconds: float):
    def send(url: str, body: bytes, headers: dict) -> tuple[int, str]:
        try:
            response = httpx.post(
                url, content=body, headers=headers, timeout=timeout_seconds,
                follow_redirects=False,
            )
        except httpx.HTTPError as exc:
            raise TransportError(f"{type(exc).__name__}: {exc}") from exc
        return response.status_code, response.text

    return send


def fan_out(session: Session, event: Event, now: datetime) -> list[Delivery]:
    endpoints = session.scalars(
        select(Endpoint).where(Endpoint.active.is_(True))
    ).all()
    deliveries = []
    for endpoint in endpoints:
        if event.type in endpoint.event_types or "*" in endpoint.event_types:
            delivery = Delivery(
                event_id=event.id, endpoint_id=endpoint.id, next_attempt_at=now
            )
            session.add(delivery)
            deliveries.append(delivery)
    session.flush()
    return deliveries


def backoff_delay(settings: Settings, delivery_id: str, attempt: int) -> timedelta:
    """Exponential backoff with deterministic jitter (stable per delivery)."""
    base = min(
        settings.backoff_cap_seconds,
        settings.backoff_base_seconds * (2 ** (attempt - 1)),
    )
    digest = hashlib.sha256(f"{delivery_id}:{attempt}".encode()).digest()
    jitter = (int.from_bytes(digest[:4], "big") % 1000) / 1000.0  # 0..1
    return timedelta(seconds=base * (0.5 + jitter))


RETRYABLE_STATUSES = {408, 425, 429}


def _is_retryable(status_code: int | None) -> bool:
    if status_code is None:  # transport error
        return True
    return status_code >= 500 or status_code in RETRYABLE_STATUSES


def deliver_due(
    session: Session,
    settings: Settings,
    sender,
    now: datetime | None = None,
    limit: int = 50,
) -> dict:
    """Claim and attempt every due delivery once. Returns outcome counts."""
    now = now or datetime.now(UTC)
    due = session.scalars(
        select(Delivery)
        .where(
            or_(
                (Delivery.status == "pending") & (Delivery.next_attempt_at <= now),
                (Delivery.status == "in_progress")
                & (Delivery.lease_expires_at < now),
            )
        )
        .order_by(Delivery.next_attempt_at)
        .limit(limit)
    ).all()

    counts = {"attempted": 0, "succeeded": 0, "retry_scheduled": 0, "dead": 0}
    for delivery in due:
        delivery.status = "in_progress"
        delivery.lease_expires_at = now + timedelta(seconds=settings.lease_seconds)
        session.flush()
        _attempt(session, settings, sender, delivery, now, counts)
    session.commit()
    return counts


def _attempt(session, settings, sender, delivery, now, counts) -> None:
    endpoint = delivery.endpoint
    event = delivery.event
    body = json.dumps(
        {
            "id": event.id,
            "type": event.type,
            "created_at": aware(event.created_at).isoformat(),
            "data": event.payload,
        },
        separators=(",", ":"),
        sort_keys=True,
    ).encode()
    delivery.attempt_count += 1
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "webhook-delivery-service/0.1",
        "X-Webhook-Id": delivery.id,
        "X-Webhook-Event": event.type,
        "X-Webhook-Attempt": str(delivery.attempt_count),
        "X-Webhook-Signature": sign(endpoint.secret, int(now.timestamp()), body),
    }
    started = time.monotonic()
    status_code: int | None = None
    error: str | None = None
    snippet: str | None = None
    try:
        status_code, text = sender(endpoint.url, body, headers)
        snippet = (text or "")[:500] or None
    except TransportError as exc:
        error = str(exc)[:500]
    duration_ms = int((time.monotonic() - started) * 1000)

    session.add(
        Attempt(
            delivery_id=delivery.id,
            attempt_number=delivery.attempt_count,
            status_code=status_code,
            error=error,
            response_snippet=snippet,
            duration_ms=duration_ms,
            attempted_at=now,
        )
    )
    counts["attempted"] += 1
    delivery.lease_expires_at = None

    if status_code is not None and 200 <= status_code < 300:
        delivery.status = "succeeded"
        delivery.last_error = None
        endpoint.consecutive_failures = 0
        counts["succeeded"] += 1
        session.flush()
        return

    delivery.last_error = error or f"HTTP {status_code}"
    exhausted = delivery.attempt_count >= endpoint.max_attempts
    if _is_retryable(status_code) and not exhausted:
        delivery.status = "pending"
        delivery.next_attempt_at = now + backoff_delay(
            settings, delivery.id, delivery.attempt_count
        )
        counts["retry_scheduled"] += 1
    else:
        delivery.status = "dead"
        counts["dead"] += 1
        endpoint.consecutive_failures += 1
        if (
            endpoint.active
            and endpoint.consecutive_failures >= settings.auto_disable_threshold
        ):
            endpoint.active = False
            endpoint.auto_disabled_at = now
    session.flush()
