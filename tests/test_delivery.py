import json
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.models import Delivery, Endpoint
from app.security import verify
from app.service import TransportError, backoff_delay, deliver_due
from tests.conftest import make_endpoint

NOW = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)


def publish(client):
    return client.post(
        "/events", json={"type": "deploy.finished", "payload": {"v": 42}}
    ).json()


def run(session_factory, settings, sender, now=NOW):
    with session_factory() as session:
        return deliver_due(session, settings, sender, now=now)


def get_delivery(session_factory):
    with session_factory() as session:
        delivery = session.scalar(select(Delivery))
        session.expunge_all()
        return delivery


def test_successful_delivery_is_signed(client, session_factory, settings):
    endpoint = make_endpoint(client)
    publish(client)
    captured = {}

    def sender(url, body, headers):
        captured.update(url=url, body=body, headers=headers)
        return 200, "ok"

    counts = run(session_factory, settings, sender)
    assert counts == {"attempted": 1, "succeeded": 1,
                      "retry_scheduled": 0, "dead": 0}
    assert captured["url"] == "https://example.com/hook"
    assert json.loads(captured["body"])["data"] == {"v": 42}
    assert verify(endpoint["secret"], captured["headers"]["X-Webhook-Signature"],
                  captured["body"], now=int(NOW.timestamp()))
    assert not verify("whsec_wrong", captured["headers"]["X-Webhook-Signature"],
                      captured["body"], now=int(NOW.timestamp()))
    delivery = get_delivery(session_factory)
    assert delivery.status == "succeeded"
    assert delivery.attempt_count == 1


def test_5xx_retries_with_backoff_then_succeeds(client, session_factory, settings):
    make_endpoint(client)
    publish(client)
    responses = iter([(500, "boom"), (200, "ok")])

    counts = run(session_factory, settings, lambda *a: next(responses))
    assert counts["retry_scheduled"] == 1
    delivery = get_delivery(session_factory)
    assert delivery.status == "pending"
    assert delivery.last_error == "HTTP 500"
    delay = delivery.next_attempt_at.replace(tzinfo=UTC) - NOW
    assert timedelta(seconds=5) <= delay <= timedelta(seconds=15)

    # Not due yet: a pass at NOW attempts nothing.
    assert run(session_factory, settings, lambda *a: (200, ""))["attempted"] == 0

    later = NOW + timedelta(minutes=5)
    counts = run(session_factory, settings, lambda *a: next(responses), now=later)
    assert counts["succeeded"] == 1
    detail = client.get(f"/deliveries/{delivery.id}").json()
    assert [a["status_code"] for a in detail["attempts"]] == [500, 200]


def test_4xx_is_permanent_and_transport_error_retries(
    client, session_factory, settings
):
    make_endpoint(client, url="https://a.example.com/h")
    make_endpoint(client, url="https://b.example.com/h")
    publish(client)

    def sender(url, body, headers):
        if url.startswith("https://a."):
            return 404, "gone"
        raise TransportError("ConnectTimeout: timed out")

    counts = run(session_factory, settings, sender)
    assert counts["dead"] == 1
    assert counts["retry_scheduled"] == 1
    with session_factory() as session:
        by_status = {d.status: d for d in session.scalars(select(Delivery))}
    assert by_status["dead"].last_error == "HTTP 404"
    assert "ConnectTimeout" in by_status["pending"].last_error


def test_exhaustion_dead_letters_and_manual_retry(
    client, session_factory, settings
):
    make_endpoint(client, max_attempts=2)
    event = publish(client)
    run(session_factory, settings, lambda *a: (503, "down"))
    run(session_factory, settings, lambda *a: (503, "down"),
        now=NOW + timedelta(hours=1))
    delivery = get_delivery(session_factory)
    assert delivery.status == "dead"
    assert delivery.attempt_count == 2

    retried = client.post(f"/deliveries/{event['delivery_ids'][0]}/retry")
    assert retried.status_code == 200
    assert retried.json()["status"] == "pending"
    assert retried.json()["attempt_count"] == 0


def test_auto_disable_after_consecutive_dead_letters(
    client, session_factory, settings
):
    endpoint = make_endpoint(client, max_attempts=1)
    for _ in range(2):  # threshold = 2 in test settings
        publish(client)
        run(session_factory, settings, lambda *a: (500, "down"))
    with session_factory() as session:
        stored = session.get(Endpoint, endpoint["id"])
        assert stored.active is False
        assert stored.consecutive_failures == 2
        assert stored.auto_disabled_at is not None
    # Disabled endpoints receive no new deliveries.
    assert publish(client)["delivery_ids"] == []
    # Re-activating resets the circuit breaker.
    client.patch(f"/endpoints/{endpoint['id']}", json={"active": True})
    assert len(publish(client)["delivery_ids"]) == 1


def test_expired_lease_is_reclaimed(client, session_factory, settings):
    make_endpoint(client)
    publish(client)
    with session_factory() as session:
        delivery = session.scalar(select(Delivery))
        delivery.status = "in_progress"
        delivery.lease_expires_at = NOW - timedelta(seconds=1)
        session.commit()
    counts = run(session_factory, settings, lambda *a: (200, "ok"))
    assert counts["succeeded"] == 1


def test_backoff_is_capped_and_deterministic(settings):
    first = backoff_delay(settings, "abc", 10)
    assert first == backoff_delay(settings, "abc", 10)
    assert first <= timedelta(seconds=settings.backoff_cap_seconds * 1.5)
