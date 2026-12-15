from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import Attempt, Delivery, Endpoint, Event, aware
from app.schemas import (
    AttemptOut,
    DeliveryOut,
    EndpointCreate,
    EndpointCreated,
    EndpointOut,
    EndpointUpdate,
    EventCreate,
    EventOut,
)
from app.security import UnsafeTargetError, generate_secret, validate_target_url
from app.service import fan_out

router = APIRouter()


def get_session(request: Request):
    with request.app.state.session_factory() as session:
        yield session


def require_api_key(request: Request, x_api_key: str | None = Header(default=None)):
    expected = request.app.state.settings.api_key
    if expected and x_api_key != expected:
        raise HTTPException(status_code=401, detail="invalid or missing API key")


def endpoint_out(e: Endpoint) -> EndpointOut:
    return EndpointOut(
        id=e.id, url=e.url, description=e.description,
        event_types=e.event_types, active=e.active, max_attempts=e.max_attempts,
        consecutive_failures=e.consecutive_failures,
        auto_disabled_at=aware(e.auto_disabled_at),
        created_at=aware(e.created_at), updated_at=aware(e.updated_at),
    )


def delivery_out(d: Delivery, with_attempts: bool = False) -> DeliveryOut:
    return DeliveryOut(
        id=d.id, event_id=d.event_id, endpoint_id=d.endpoint_id, status=d.status,
        attempt_count=d.attempt_count, next_attempt_at=aware(d.next_attempt_at),
        last_error=d.last_error, created_at=aware(d.created_at),
        updated_at=aware(d.updated_at),
        attempts=[
            AttemptOut(
                id=a.id, attempt_number=a.attempt_number,
                status_code=a.status_code, error=a.error,
                response_snippet=a.response_snippet, duration_ms=a.duration_ms,
                attempted_at=aware(a.attempted_at),
            )
            for a in d.attempts
        ] if with_attempts else [],
    )


@router.get("/health")
def health():
    return {"status": "ok"}


@router.post("/endpoints", status_code=201, response_model=EndpointCreated,
             dependencies=[Depends(require_api_key)])
def create_endpoint(body: EndpointCreate, request: Request,
                    session: Session = Depends(get_session)):
    try:
        validate_target_url(body.url, request.app.state.settings.allow_private_targets)
    except UnsafeTargetError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    endpoint = Endpoint(
        url=body.url, description=body.description,
        event_types=body.event_types, max_attempts=body.max_attempts,
        secret=generate_secret(),
    )
    session.add(endpoint)
    session.commit()
    out = endpoint_out(endpoint)
    return EndpointCreated(**out.model_dump(), secret=endpoint.secret)


@router.get("/endpoints", response_model=list[EndpointOut],
            dependencies=[Depends(require_api_key)])
def list_endpoints(session: Session = Depends(get_session),
                   limit: int = Query(default=50, ge=1, le=200),
                   offset: int = Query(default=0, ge=0)):
    rows = session.scalars(
        select(Endpoint).order_by(Endpoint.created_at).limit(limit).offset(offset)
    ).all()
    return [endpoint_out(e) for e in rows]


def _get_endpoint(session: Session, endpoint_id: str) -> Endpoint:
    endpoint = session.get(Endpoint, endpoint_id)
    if endpoint is None:
        raise HTTPException(status_code=404, detail="endpoint not found")
    return endpoint


@router.patch("/endpoints/{endpoint_id}", response_model=EndpointOut,
              dependencies=[Depends(require_api_key)])
def update_endpoint(endpoint_id: str, body: EndpointUpdate,
                    session: Session = Depends(get_session)):
    endpoint = _get_endpoint(session, endpoint_id)
    for field, value in body.model_dump(exclude_unset=True).items():
        setattr(endpoint, field, value)
    if body.active:
        endpoint.consecutive_failures = 0
        endpoint.auto_disabled_at = None
    session.commit()
    return endpoint_out(endpoint)


@router.post("/endpoints/{endpoint_id}/rotate-secret",
             response_model=EndpointCreated,
             dependencies=[Depends(require_api_key)])
def rotate_secret(endpoint_id: str, session: Session = Depends(get_session)):
    endpoint = _get_endpoint(session, endpoint_id)
    endpoint.secret = generate_secret()
    session.commit()
    out = endpoint_out(endpoint)
    return EndpointCreated(**out.model_dump(), secret=endpoint.secret)


@router.delete("/endpoints/{endpoint_id}", status_code=204,
               dependencies=[Depends(require_api_key)])
def delete_endpoint(endpoint_id: str, session: Session = Depends(get_session)):
    session.delete(_get_endpoint(session, endpoint_id))
    session.commit()


@router.post("/events", status_code=202, response_model=EventOut,
             dependencies=[Depends(require_api_key)])
def publish_event(body: EventCreate, session: Session = Depends(get_session)):
    if body.idempotency_key:
        existing = session.scalar(
            select(Event).where(Event.idempotency_key == body.idempotency_key)
        )
        if existing is not None:
            if existing.type != body.type or existing.payload != body.payload:
                raise HTTPException(
                    status_code=409,
                    detail="idempotency_key already used with a different event",
                )
            return _event_out(session, existing)
    event = Event(type=body.type, payload=body.payload,
                  idempotency_key=body.idempotency_key)
    session.add(event)
    try:
        session.flush()
    except IntegrityError as exc:  # concurrent publish with same key
        session.rollback()
        raise HTTPException(
            status_code=409, detail="duplicate idempotency_key"
        ) from exc
    fan_out(session, event, datetime.now(UTC))
    session.commit()
    return _event_out(session, event)


def _event_out(session: Session, event: Event) -> EventOut:
    delivery_ids = session.scalars(
        select(Delivery.id).where(Delivery.event_id == event.id)
    ).all()
    return EventOut(
        id=event.id, type=event.type, payload=event.payload,
        idempotency_key=event.idempotency_key, delivery_ids=list(delivery_ids),
        created_at=aware(event.created_at),
    )


@router.get("/deliveries", response_model=list[DeliveryOut],
            dependencies=[Depends(require_api_key)])
def list_deliveries(session: Session = Depends(get_session),
                    status: str | None = None, endpoint_id: str | None = None,
                    limit: int = Query(default=50, ge=1, le=200),
                    offset: int = Query(default=0, ge=0)):
    query = select(Delivery).order_by(Delivery.created_at.desc())
    if status:
        query = query.where(Delivery.status == status)
    if endpoint_id:
        query = query.where(Delivery.endpoint_id == endpoint_id)
    rows = session.scalars(query.limit(limit).offset(offset)).all()
    return [delivery_out(d) for d in rows]


@router.get("/deliveries/{delivery_id}", response_model=DeliveryOut,
            dependencies=[Depends(require_api_key)])
def get_delivery(delivery_id: str, session: Session = Depends(get_session)):
    delivery = session.get(Delivery, delivery_id)
    if delivery is None:
        raise HTTPException(status_code=404, detail="delivery not found")
    return delivery_out(delivery, with_attempts=True)


@router.post("/deliveries/{delivery_id}/retry", response_model=DeliveryOut,
             dependencies=[Depends(require_api_key)])
def retry_delivery(delivery_id: str, session: Session = Depends(get_session)):
    delivery = session.get(Delivery, delivery_id)
    if delivery is None:
        raise HTTPException(status_code=404, detail="delivery not found")
    if delivery.status not in {"dead", "pending"}:
        raise HTTPException(
            status_code=409,
            detail=f"cannot retry a delivery in status {delivery.status}",
        )
    delivery.status = "pending"
    delivery.attempt_count = 0
    delivery.next_attempt_at = datetime.now(UTC)
    delivery.last_error = None
    session.commit()
    return delivery_out(delivery)


@router.get("/stats", dependencies=[Depends(require_api_key)])
def stats(session: Session = Depends(get_session)):
    by_status = dict(
        session.execute(
            select(Delivery.status, func.count()).group_by(Delivery.status)
        ).all()
    )
    return {
        "endpoints": session.scalar(select(func.count()).select_from(Endpoint)),
        "active_endpoints": session.scalar(
            select(func.count()).select_from(Endpoint).where(Endpoint.active.is_(True))
        ),
        "events": session.scalar(select(func.count()).select_from(Event)),
        "deliveries_by_status": by_status,
        "attempts": session.scalar(select(func.count()).select_from(Attempt)),
    }
