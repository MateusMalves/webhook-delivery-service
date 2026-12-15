from tests.conftest import make_endpoint


def test_health_is_open_and_api_requires_key(client):
    assert client.get("/health").status_code == 200
    assert client.get("/endpoints", headers={"X-API-Key": "wrong"}).status_code == 401


def test_endpoint_secret_shown_once(client):
    created = make_endpoint(client)
    assert created["secret"].startswith("whsec_")
    listed = client.get("/endpoints").json()
    assert "secret" not in listed[0]


def test_rotate_secret_changes_it(client):
    created = make_endpoint(client)
    rotated = client.post(f"/endpoints/{created['id']}/rotate-secret").json()
    assert rotated["secret"] != created["secret"]


def test_private_and_credentialed_urls_rejected(client):
    for url in (
        "http://localhost:8000/hook",
        "http://127.0.0.1/hook",
        "http://169.254.169.254/latest/meta-data",
        "http://10.0.0.5/hook",
        "https://user:pass@example.com/hook",
        "ftp://example.com/hook",
    ):
        response = client.post(
            "/endpoints", json={"url": url, "event_types": ["x.y"]}
        )
        assert response.status_code == 422, url


def test_fan_out_matches_type_and_wildcard_only_active(client):
    make_endpoint(client, url="https://a.example.com/h")
    make_endpoint(client, url="https://b.example.com/h", event_types=["*"])
    make_endpoint(client, url="https://c.example.com/h",
                  event_types=["other.event"])
    inactive = make_endpoint(client, url="https://d.example.com/h")
    client.patch(f"/endpoints/{inactive['id']}", json={"active": False})

    event = client.post(
        "/events", json={"type": "deploy.finished", "payload": {"v": 1}}
    )
    assert event.status_code == 202
    assert len(event.json()["delivery_ids"]) == 2


def test_idempotent_publish_and_conflict(client):
    make_endpoint(client)
    body = {"type": "deploy.finished", "payload": {"v": 1},
            "idempotency_key": "k-1"}
    first = client.post("/events", json=body).json()
    second = client.post("/events", json=body).json()
    assert first["id"] == second["id"]
    assert first["delivery_ids"] == second["delivery_ids"]

    conflict = client.post(
        "/events",
        json={"type": "deploy.finished", "payload": {"v": 2},
              "idempotency_key": "k-1"},
    )
    assert conflict.status_code == 409


def test_validation_and_not_found(client):
    assert client.post("/events", json={"type": "bad type!"}).status_code == 422
    assert client.get("/deliveries/nope").status_code == 404
    assert client.patch("/endpoints/nope", json={"active": True}).status_code == 404


def test_stats(client):
    make_endpoint(client)
    client.post("/events", json={"type": "deploy.finished", "payload": {}})
    stats = client.get("/stats").json()
    assert stats["endpoints"] == 1
    assert stats["events"] == 1
    assert stats["deliveries_by_status"] == {"pending": 1}
