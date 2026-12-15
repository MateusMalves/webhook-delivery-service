import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import Base, make_engine
from app.main import create_app


@pytest.fixture()
def settings(tmp_path):
    return Settings(
        database_url=f"sqlite:///{tmp_path}/test.db",
        api_key="test-key",
        backoff_base_seconds=10.0,
        backoff_cap_seconds=100.0,
        auto_disable_threshold=2,
    )


@pytest.fixture()
def client(settings):
    engine = make_engine(settings.database_url)
    Base.metadata.create_all(engine)
    app = create_app(settings)
    with TestClient(app) as test_client:
        test_client.headers["X-API-Key"] = "test-key"
        yield test_client


@pytest.fixture()
def session_factory(client):
    return client.app.state.session_factory


def make_endpoint(client, url="https://example.com/hook",
                  event_types=None, **extra):
    response = client.post(
        "/endpoints",
        json={"url": url, "event_types": event_types or ["deploy.finished"],
              **extra},
    )
    assert response.status_code == 201, response.text
    return response.json()
