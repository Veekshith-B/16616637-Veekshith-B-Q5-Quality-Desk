from __future__ import annotations

from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app.application import create_app


@pytest.fixture
def clock() -> dict[str, datetime]:
    return {"now": datetime(2026, 11, 10, 7, 10, tzinfo=timezone.utc)}


@pytest.fixture
def app(tmp_path, clock):
    return create_app(
        db_path=tmp_path / "desk.db",
        api_key="test-scanner-key",
        now_fn=lambda: clock["now"],
    )


@pytest.fixture
def make_client(app):
    clients: list[TestClient] = []

    def _make(user: str | None = None, pin: str | None = None) -> TestClient:
        client = TestClient(app)
        clients.append(client)
        if user is not None:
            response = client.post("/auth/login", json={"user": user, "pin": pin})
            assert response.status_code == 200, response.text
        return client

    yield _make
    for client in clients:
        client.close()


@pytest.fixture
def deepa(make_client):
    return make_client("Deepa", "1111")


@pytest.fixture
def sanjay(make_client):
    return make_client("Sanjay", "2222")


@pytest.fixture
def vikram(make_client):
    return make_client("Vikram", "3333")


def create_lot(client, lot_id="LOT-901", part_no="PN-20417", machine="M05", qty=100):
    response = client.post(
        "/lots",
        json={"lot_id": lot_id, "part_no": part_no, "machine": machine, "qty": qty},
    )
    assert response.status_code == 201, response.text
    return response.json()


def dispatch(client, lot_id, key="test-scanner-key"):
    headers = {"X-API-Key": key} if key is not None else {}
    return client.get(f"/dispatch/check/{lot_id}", headers=headers)
