from fastapi import FastAPI

from app.api import router
from app.config import Settings
from app.db import make_engine, make_session_factory


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    app = FastAPI(title="Webhook Delivery Service", version="0.1.0")
    app.state.settings = settings
    app.state.session_factory = make_session_factory(make_engine(settings.database_url))
    app.include_router(router)
    return app


app = create_app()
