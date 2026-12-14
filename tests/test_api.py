import hashlib
import hmac
import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

SECRET = "test-secret"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setenv("WHATSAPP_APP_SECRET", SECRET)
    from app.main import app

    with TestClient(app) as c:
        yield c


def signed(payload: dict) -> tuple[bytes, dict]:
    raw = json.dumps(payload).encode()
    sig = "sha256=" + hmac.new(SECRET.encode(), raw, hashlib.sha256).hexdigest()
    return raw, {"X-Hub-Signature-256": sig, "Content-Type": "application/json"}


def wa_message(message_id: str, phone: str = "34600111222", text: str = "Hola, ¿sigue disponible?"):
    return {"entry": [{"changes": [{"value": {"messages": [
        {"from": phone, "id": message_id, "text": {"body": text}}
    ]}}]}]}


def test_health(client):
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_listings_filter_by_city(client):
    r = client.get("/listings", params={"city": "Laredo"})
    assert r.status_code == 200
    assert [x["city"] for x in r.json()] == ["Laredo"]


def test_webhook_rejects_bad_signature(client):
    raw, headers = signed(wa_message("wamid.1"))
    headers["X-Hub-Signature-256"] = "sha256=forged"
    r = client.post("/webhook/whatsapp", content=raw, headers=headers)
    assert r.status_code == 401


def test_webhook_duplicate_is_stored_once(client):
    raw, headers = signed(wa_message("wamid.42"))
    first = client.post("/webhook/whatsapp", content=raw, headers=headers)
    second = client.post("/webhook/whatsapp", content=raw, headers=headers)
    assert first.json() == {"status": "stored"}
    assert second.json() == {"status": "duplicate"}
    assert second.status_code == 200  # Meta must get 200, or it retries forever


def test_webhook_ignores_status_events(client):
    raw, headers = signed({"entry": [{"changes": [{"value": {"statuses": []}}]}]})
    r = client.post("/webhook/whatsapp", content=raw, headers=headers)
    assert r.json() == {"status": "ignored"}


def test_book_viewing_then_same_slot_is_409(client):
    body = {"listing_id": 1, "phone": "34600111222", "slot": "2026-12-18T17:00"}
    assert client.post("/viewings", json=body).status_code == 201
    body["phone"] = "34600333444"
    assert client.post("/viewings", json=body).status_code == 409


def test_unknown_listing_is_404(client):
    body = {"listing_id": 999, "phone": "34600111222", "slot": "2026-12-18T17:00"}
    assert client.post("/viewings", json=body).status_code == 404


def test_race_for_last_slot_books_exactly_once(client):
    """20 parallel requests for one slot: exactly one 201, the rest 409."""
    def book(i: int) -> int:
        body = {"listing_id": 2, "phone": f"3460000{i:04d}", "slot": "2026-12-19T10:00"}
        return client.post("/viewings", json=body).status_code

    with ThreadPoolExecutor(max_workers=20) as pool:
        codes = list(pool.map(book, range(20)))

    assert codes.count(201) == 1
    assert codes.count(409) == 19
