"""Seed a demo endpoint + event against a migrated database.

Usage: DATABASE_URL=sqlite:///./webhooks.db python -m scripts.seed
Then run one worker pass: python -m app.worker --once
(The demo target is example.com; delivery will record whatever it returns.)
"""

from datetime import UTC, datetime

from app.config import Settings
from app.db import make_engine, make_session_factory
from app.models import Endpoint, Event
from app.security import generate_secret
from app.service import fan_out


def main() -> None:
    settings = Settings.from_env()
    factory = make_session_factory(make_engine(settings.database_url))
    with factory() as session:
        endpoint = Endpoint(
            url="https://example.com/hook",
            description="demo receiver",
            event_types=["deploy.finished"],
            secret=generate_secret(),
        )
        event = Event(type="deploy.finished", payload={"service": "api", "v": 1})
        session.add_all([endpoint, event])
        session.flush()
        deliveries = fan_out(session, event, datetime.now(UTC))
        session.commit()
        print(f"endpoint={endpoint.id} event={event.id} "
              f"deliveries={len(deliveries)}")


if __name__ == "__main__":
    main()
