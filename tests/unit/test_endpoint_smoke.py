"""Endpoint smoke tests using FastAPI TestClient."""
from __future__ import annotations

from fastapi.testclient import TestClient

from operator_agent.endpoint.server import app


def test_health():
    client = TestClient(app)
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


def test_contract_endpoint(monkeypatch):
    from operator_agent.integrations.delivery_harness_client import DeliveryHarnessClient

    monkeypatch.setattr(DeliveryHarnessClient, "__init__", lambda self: None)
    monkeypatch.setattr(
        DeliveryHarnessClient,
        "describe",
        lambda self: {
            "contract": "factory",
            "contract_version": "1",
            "name": "verified-delivery-harness",
            "version": "1.0.0",
        },
    )
    client = TestClient(app)
    r = client.get("/contract")
    assert r.status_code == 200
    body = r.json()
    assert "factory_contract" in body
    assert body["factory_contract"]["contract_version"] == "1"


def test_webhook_requires_event_id():
    client = TestClient(app)
    r = client.post("/webhooks/test", content=b"{}")
    assert r.status_code == 400
