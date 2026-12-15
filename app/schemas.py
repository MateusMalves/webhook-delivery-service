from datetime import datetime

from pydantic import BaseModel, Field


class EndpointCreate(BaseModel):
    url: str = Field(min_length=1, max_length=2048)
    description: str = Field(default="", max_length=500)
    event_types: list[str] = Field(min_length=1, max_length=50)
    max_attempts: int = Field(default=8, ge=1, le=20)


class EndpointUpdate(BaseModel):
    description: str | None = Field(default=None, max_length=500)
    event_types: list[str] | None = Field(default=None, min_length=1, max_length=50)
    active: bool | None = None
    max_attempts: int | None = Field(default=None, ge=1, le=20)


class EndpointOut(BaseModel):
    id: str
    url: str
    description: str
    event_types: list[str]
    active: bool
    max_attempts: int
    consecutive_failures: int
    auto_disabled_at: datetime | None
    created_at: datetime
    updated_at: datetime


class EndpointCreated(EndpointOut):
    secret: str  # shown once, at creation/rotation only


class EventCreate(BaseModel):
    type: str = Field(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9_.\-]+$")
    payload: dict = Field(default_factory=dict)
    idempotency_key: str | None = Field(default=None, max_length=200)


class EventOut(BaseModel):
    id: str
    type: str
    payload: dict
    idempotency_key: str | None
    delivery_ids: list[str]
    created_at: datetime


class AttemptOut(BaseModel):
    id: str
    attempt_number: int
    status_code: int | None
    error: str | None
    response_snippet: str | None
    duration_ms: int
    attempted_at: datetime


class DeliveryOut(BaseModel):
    id: str
    event_id: str
    endpoint_id: str
    status: str
    attempt_count: int
    next_attempt_at: datetime
    last_error: str | None
    created_at: datetime
    updated_at: datetime
    attempts: list[AttemptOut] = []
