"""Device removal endpoint tests, including the Garmin key side-effect.

DB-backed against the local Postgres through tests/conftest.py's `pg`
fixture (self-skips when unreachable); role/bearer gates are DB-free.
"""

from __future__ import annotations

import uuid

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

import api.config
import api.db
from api.main import app
from api.security import create_token

client = TestClient(app)

DOCTOR_ID = "44444444-4444-4444-8444-444444444444"
ADMIN_ID = "55555555-5555-4555-8555-555555555555"


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def garmin_key(monkeypatch) -> str:
    key = Fernet.generate_key().decode()
    monkeypatch.setattr(api.config, "GARMIN_KEY_ENC_KEY", key)
    return key


def _make_user(pg, role: str) -> tuple[str, str]:
    email = pg.unique_email(f"device-{role}")
    user = api.db.create_user(email, f"Device {role}", role, "")
    assert user is not None
    user_id = str(user["user_id"])
    return user_id, create_token(user_id, role)


def _unique_device(prefix: str = "watch") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _save_key(headers: dict, api_key: str = "garmin-key-1234") -> None:
    r = client.put("/garmin/key", json={"api_key": api_key}, headers=headers)
    assert r.status_code == 200


def test_delete_own_device_keeps_garmin_key(pg, garmin_key):
    patient_id, token = _make_user(pg, "patient")
    headers = _auth(token)
    _save_key(headers)
    device_id = _unique_device()
    assert client.post(
        "/devices/bind", json={"device_id": device_id, "display_name": "Watch"},
        headers=headers,
    ).status_code == 200

    r = client.delete(f"/devices/{device_id}", headers=headers)
    assert r.status_code == 200
    assert r.json() == {"removed": True, "garmin_key_cleared": False}
    assert pg.query(
        "SELECT 1 FROM devices WHERE device_id = %s", (device_id,)
    ) == []
    assert pg.query(
        "SELECT 1 FROM garmin_keys WHERE patient_id = %s::uuid", (patient_id,)
    ) == [(1,)]
    assert client.get("/garmin/status", headers=headers).json()["configured"] is True
    assert [d["device_id"] for d in client.get(
        "/devices", headers=headers
    ).json()["devices"]] == [f"garmin-{patient_id}"]


def test_delete_garmin_device_clears_only_callers_key(pg, garmin_key):
    patient_id, token = _make_user(pg, "patient")
    headers = _auth(token)
    _save_key(headers)
    other_id, other_token = _make_user(pg, "patient")
    _save_key(_auth(other_token), "other-garmin-key-9999")

    device_id = f"garmin-{patient_id}"
    r = client.delete(f"/devices/{device_id}", headers=headers)
    assert r.status_code == 200
    assert r.json() == {"removed": True, "garmin_key_cleared": True}
    assert pg.query(
        "SELECT 1 FROM devices WHERE device_id = %s", (device_id,)
    ) == []
    assert pg.query(
        "SELECT 1 FROM garmin_keys WHERE patient_id = %s::uuid", (patient_id,)
    ) == []
    status = client.get("/garmin/status", headers=headers)
    assert status.status_code == 200
    assert status.json()["configured"] is False
    assert client.get("/devices", headers=headers).json()["devices"] == []

    assert client.get(
        "/garmin/status", headers=_auth(other_token)
    ).json()["configured"] is True
    assert pg.query(
        "SELECT 1 FROM garmin_keys WHERE patient_id = %s::uuid", (other_id,)
    ) == [(1,)]


def test_delete_other_patients_device_is_404_and_leaves_row(pg):
    owner_id, owner_token = _make_user(pg, "patient")
    intruder_id, intruder_token = _make_user(pg, "patient")
    device_id = _unique_device()
    assert client.post(
        "/devices/bind", json={"device_id": device_id}, headers=_auth(owner_token)
    ).status_code == 200

    r = client.delete(f"/devices/{device_id}", headers=_auth(intruder_token))
    assert r.status_code == 404
    assert pg.query(
        "SELECT patient_id::text FROM devices WHERE device_id = %s", (device_id,)
    ) == [(owner_id,)]
    assert [d["device_id"] for d in client.get(
        "/devices", headers=_auth(intruder_token)
    ).json()["devices"]] == []
    unknown = client.delete(
        f"/devices/{_unique_device('missing')}", headers=_auth(intruder_token)
    )
    assert unknown.status_code == 404
    assert intruder_id != owner_id


def test_delete_conflicting_garmin_device_404_keeps_caller_key(pg, garmin_key):
    caller_id, caller_token = _make_user(pg, "patient")
    owner_id, _ = _make_user(pg, "patient")
    device_id = f"garmin-{caller_id}"
    pg.execute(
        "INSERT INTO devices (device_id, patient_id, display_name) "
        "VALUES (%s, %s::uuid, %s)",
        (device_id, owner_id, "Other Garmin"),
    )
    _save_key(_auth(caller_token))

    r = client.delete(f"/devices/{device_id}", headers=_auth(caller_token))
    assert r.status_code == 404
    assert pg.query(
        "SELECT patient_id::text FROM devices WHERE device_id = %s", (device_id,)
    ) == [(owner_id,)]
    assert client.get(
        "/garmin/status", headers=_auth(caller_token)
    ).json()["configured"] is True


def test_delete_second_time_is_404(pg):
    _patient_id, token = _make_user(pg, "patient")
    headers = _auth(token)
    device_id = _unique_device()
    assert client.post(
        "/devices/bind", json={"device_id": device_id}, headers=headers
    ).status_code == 200

    first = client.delete(f"/devices/{device_id}", headers=headers)
    assert first.status_code == 200
    second = client.delete(f"/devices/{device_id}", headers=headers)
    assert second.status_code == 404


def test_delete_requires_valid_bearer():
    device_id = _unique_device()
    for headers in (
        {},
        {"Authorization": "Token abc123"},
        {"Authorization": "Bearer not-a-jwt"},
    ):
        assert client.delete(f"/devices/{device_id}", headers=headers).status_code == 401


@pytest.mark.parametrize("role,user_id", [("doctor", DOCTOR_ID), ("admin", ADMIN_ID)])
def test_delete_doctor_and_admin_are_403(role, user_id):
    token = create_token(user_id, role)
    r = client.delete(f"/devices/{_unique_device()}", headers=_auth(token))
    assert r.status_code == 403
