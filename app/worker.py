"""Delivery worker: `python -m app.worker [--once] [--interval 5]`."""

import argparse
import time

from app.config import Settings
from app.db import make_engine, make_session_factory
from app.service import deliver_due, http_sender


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="one pass, then exit")
    parser.add_argument("--interval", type=float, default=5.0)
    parser.add_argument("--limit", type=int, default=50)
    args = parser.parse_args()

    settings = Settings.from_env()
    factory = make_session_factory(make_engine(settings.database_url))
    sender = http_sender(settings.delivery_timeout_seconds)
    while True:
        with factory() as session:
            counts = deliver_due(session, settings, sender, limit=args.limit)
        print(counts, flush=True)
        if args.once:
            return
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
