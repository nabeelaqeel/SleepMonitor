"""Garmin key storage tests: encryption at rest, response shapes and gates.

DB-free tests pin bearer/role gating, body validation and the 503 config
gate; the `pg`-fixture tests exercise the real local Postgres and self-skip
when it is unreachable (tests/conftest.py convention).
"""

from __future__ import annotations

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

import api.config
import api.db
from api.main import app
from api.security import create_token

client = TestClient(app)

PATIENT_ID = "11111111-1111-4111-8111-111111111111"
DOCTOR_ID = "22222222-2222-4222-8222-222222222222"
ADMIN_ID = "33333333-3333-4333-8333-333333333333"

ENDPOINTS = (
    ("PUT", "/garmin/key", {"api_key": "test-key-1234"}),
    ("GET", "/garmin/status", None),
    ("DELETE", "/garmin/key", None),
)


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def garmin_key(monkeypatch) -> str:
    key = Fernet.generate_key().decode()
    monkeypatch.setattr(api.config, "GARMIN_KEY_ENC_KEY", key)
    return key


def _make_user(pg, role: str) -> tuple[str, str]:
    email = pg.unique_email(f"garmin-{role}")
    user = api.db.create_user(email, f"Garmin {role}", role, "")
    assert user is not None
    user_id = str(user["user_id"])
    return user_id, create_token(user_id, role)


@pytest.mark.parametrize("method,path,body", ENDPOINTS)
def test_requires_valid_bearer(method, path, body):
    for headers in (
        {},
        {"Authorization": "Token abc123"},
        {"Authorization": "Bearer not-a-jwt"},
    ):
        r = client.request(method, path, json=body, headers=headers)
        assert r.status_code == 401


@pytest.mark.parametrize("role,user_id", [("doctor", DOCTOR_ID), ("admin", ADMIN_ID)])
@pytest.mark.parametrize("method,path,body", ENDPOINTS)
def test_doctor_and_admin_are_403(role, user_id, method, path, body, garmin_key):
    token = create_token(user_id, role)
    r = client.request(method, path, json=body, headers=_auth(token))
    assert r.status_code == 403


@pytest.mark.parametrize("method,path,body", ENDPOINTS)
def test_unconfigured_storage_is_503(method, path, body, monkeypatch):
    monkeypatch.setattr(api.config, "GARMIN_KEY_ENC_KEY", "")
    token = create_token(PATIENT_ID, "patient")
    r = client.request(method, path, json=body, headers=_auth(token))
    assert r.status_code == 503
    assert r.json()["detail"] == "Garmin key storage not configured"


@pytest.mark.parametrize("method,path,body", ENDPOINTS)
def test_malformed_enc_key_is_503(method, path, body, monkeypatch):
    monkeypatch.setattr(api.config, "GARMIN_KEY_ENC_KEY", "not-a-valid-fernet-key")
    token = create_token(PATIENT_ID, "patient")
    r = client.request(method, path, json=body, headers=_auth(token))
    assert r.status_code == 503
    assert r.json()["detail"] == "Garmin key storage not configured"


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"api_key": ""},
        {"api_key": "x" * 513},
        {"api_key": "valid-key", "expires_on": "not-a-date"},
        {"api_key": "valid-key", "expires_on": "2026-13-40"},
    ],
)
def test_put_validation_422(payload, garmin_key):
    token = create_token(PATIENT_ID, "patient")
    r = client.put("/garmin/key", json=payload, headers=_auth(token))
    assert r.status_code == 422


def test_status_without_row_is_configured_false(pg, garmin_key):
    _patient_id, token = _make_user(pg, "patient")
    r = client.get("/garmin/status", headers=_auth(token))
    assert r.status_code == 200
    assert r.json() == {
        "configured": False,
        "key_last4": None,
        "expires_on": None,
        "updated_at": None,
        "last_fetch_at": None,
        "last_fetch_night": None,
        "last_fetch_status": None,
    }


def test_put_encrypts_at_rest_and_status_never_returns_key(pg, garmin_key):
    patient_id, token = _make_user(pg, "patient")
    plaintext = "garmin-personal-key-ABCD1234"
    r = client.put(
        "/garmin/key",
        json={"api_key": plaintext, "expires_on": "2027-01-31"},
        headers=_auth(token),
    )
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"configured", "key_last4", "expires_on", "updated_at"}
    assert body["configured"] is True
    assert body["key_last4"] == "1234"
    assert body["expires_on"] == "2027-01-31"
    assert body["updated_at"]
    assert plaintext not in r.text

    rows = pg.query(
        "SELECT api_key_enc, key_last4, expires_on::text, status, last_fetch_status "
        "FROM garmin_keys WHERE patient_id = %s::uuid",
        (patient_id,),
    )
    assert len(rows) == 1
    encrypted, key_last4, expires_on, status, fetch_status = rows[0]
    encrypted = bytes(encrypted)
    assert encrypted != plaintext.encode()
    assert plaintext.encode() not in encrypted
    assert Fernet(garmin_key).decrypt(encrypted) == plaintext.encode()
    assert key_last4 == "1234"
    assert expires_on == "2027-01-31"
    assert status == "active"
    assert fetch_status == "queued"

    stored = api.db.get_garmin_key_encrypted(patient_id)
    assert stored is not None
    assert Fernet(garmin_key).decrypt(stored) == plaintext.encode()

    s = client.get("/garmin/status", headers=_auth(token))
    assert s.status_code == 200
    status_body = s.json()
    assert set(status_body) == {
        "configured",
        "key_last4",
        "expires_on",
        "updated_at",
        "last_fetch_at",
        "last_fetch_night",
        "last_fetch_status",
    }
    assert status_body["configured"] is True
    assert status_body["key_last4"] == "1234"
    assert status_body["expires_on"] == "2027-01-31"
    assert status_body["last_fetch_at"] is None
    assert status_body["last_fetch_night"] is None
    assert status_body["last_fetch_status"] == "queued"
    assert plaintext not in s.text
    assert "api_key" not in status_body


def test_put_without_expiry_and_short_key_last4(pg, garmin_key):
    _patient_id, token = _make_user(pg, "patient")
    r = client.put("/garmin/key", json={"api_key": "abc"}, headers=_auth(token))
    assert r.status_code == 200
    body = r.json()
    assert body["configured"] is True
    assert body["key_last4"] == "abc"
    assert body["expires_on"] is None
    s = client.get("/garmin/status", headers=_auth(token))
    assert s.status_code == 200
    assert s.json()["expires_on"] is None


def test_put_auto_registers_garmin_device(pg, garmin_key):
    patient_id, token = _make_user(pg, "patient")
    device_id = f"garmin-{patient_id}"
    r = client.put(
        "/garmin/key",
        json={"api_key": "garmin-device-key-1234"},
        headers=_auth(token),
    )
    assert r.status_code == 200
    assert r.json()["configured"] is True

    listed = client.get("/devices", headers=_auth(token))
    assert listed.status_code == 200
    devices = listed.json()["devices"]
    assert [d["device_id"] for d in devices] == [device_id]
    assert devices[0]["patient_id"] == patient_id
    assert devices[0]["display_name"] == "Garmin Connect"

    again = client.put(
        "/garmin/key",
        json={"api_key": "garmin-device-key-5678"},
        headers=_auth(token),
    )
    assert again.status_code == 200
    assert pg.query(
        "SELECT patient_id::text, display_name FROM devices WHERE device_id = %s",
        (device_id,),
    ) == [(patient_id, "Garmin Connect")]
    assert len(client.get("/devices", headers=_auth(token)).json()["devices"]) == 1


def test_put_attaches_garmin_source_creating_watch(pg, garmin_key):
    patient_id, token = _make_user(pg, "patient")
    first = client.put(
        "/garmin/key", json={"api_key": "garmin-watch-key-1111"}, headers=_auth(token)
    )
    assert first.status_code == 200
    assert set(first.json()) == {"configured", "key_last4", "expires_on", "updated_at"}

    body = client.get("/devices", headers=_auth(token)).json()
    assert len(body["watches"]) == 1
    watch = body["watches"][0]
    assert watch["display_name"] is None
    assert watch["sources"] == [{
        "kind": "garmin_connect",
        "device_id": f"garmin-{patient_id}",
        "display_name": "Garmin Connect",
        "created_at": watch["sources"][0]["created_at"],
    }]

    again = client.put(
        "/garmin/key", json={"api_key": "garmin-watch-key-2222"}, headers=_auth(token)
    )
    assert again.status_code == 200
    after = client.get("/devices", headers=_auth(token)).json()
    assert len(after["watches"]) == 1
    assert after["watches"][0]["watch_id"] == watch["watch_id"]
    assert len(after["watches"][0]["sources"]) == 1


def test_put_attaches_garmin_source_to_existing_ciq_watch(pg, garmin_key):
    patient_id, token = _make_user(pg, "patient")
    ciq_id = f"ciq-test-{patient_id[:8]}"
    assert client.post(
        "/devices/bind", json={"device_id": ciq_id, "display_name": "CIQ"},
        headers=_auth(token),
    ).status_code == 200
    watch_id = api.db.ensure_watch_source(patient_id, "connect_iq", ciq_id)
    assert watch_id is not None

    r = client.put(
        "/garmin/key", json={"api_key": "sole-watch-key-3333"}, headers=_auth(token)
    )
    assert r.status_code == 200
    watches = client.get("/devices", headers=_auth(token)).json()["watches"]
    assert len(watches) == 1
    assert watches[0]["watch_id"] == watch_id
    assert [s["kind"] for s in watches[0]["sources"]] == [
        "connect_iq", "garmin_connect",
    ]
    assert {s["device_id"] for s in watches[0]["sources"]} == {
        ciq_id, f"garmin-{patient_id}",
    }


def test_put_attaches_garmin_source_to_oldest_watch_without_it(pg, garmin_key):
    patient_id, token = _make_user(pg, "patient")
    headers = _auth(token)
    ciq_a = f"ciq-a-{patient_id[:8]}"
    ciq_b = f"ciq-b-{patient_id[:8]}"
    for ciq_id in (ciq_a, ciq_b):
        assert client.post(
            "/devices/bind", json={"device_id": ciq_id}, headers=headers
        ).status_code == 200
    first_watch = api.db.create_watch(patient_id, "First watch")
    second_watch = api.db.create_watch(patient_id, "Second watch")
    pg.execute(
        "INSERT INTO watch_sources (watch_id, kind, device_id) "
        "VALUES (%s::uuid, 'connect_iq', %s)",
        (first_watch["watch_id"], ciq_a),
    )
    pg.execute(
        "INSERT INTO watch_sources (watch_id, kind, device_id) "
        "VALUES (%s::uuid, 'connect_iq', %s)",
        (second_watch["watch_id"], ciq_b),
    )

    r = client.put(
        "/garmin/key", json={"api_key": "multi-watch-key-4444"}, headers=headers
    )
    assert r.status_code == 200
    garmin_id = f"garmin-{patient_id}"
    assert pg.query(
        "SELECT watch_id::text FROM watch_sources WHERE device_id = %s",
        (garmin_id,),
    ) == [(first_watch["watch_id"],)]
    watches = client.get("/devices", headers=headers).json()["watches"]
    assert len(watches) == 2


def test_put_does_not_steal_conflicting_garmin_device(pg, garmin_key):
    patient_id, token = _make_user(pg, "patient")
    other_id, _ = _make_user(pg, "patient")
    device_id = f"garmin-{patient_id}"
    pg.execute(
        "INSERT INTO devices (device_id, patient_id, display_name) "
        "VALUES (%s, %s::uuid, %s)",
        (device_id, other_id, "Other Garmin"),
    )

    r = client.put(
        "/garmin/key",
        json={"api_key": "conflict-key-1234"},
        headers=_auth(token),
    )
    assert r.status_code == 200
    assert r.json()["configured"] is True
    assert client.get("/garmin/status", headers=_auth(token)).json()["configured"] is True
    assert pg.query(
        "SELECT patient_id::text, display_name FROM devices WHERE device_id = %s",
        (device_id,),
    ) == [(other_id, "Other Garmin")]
    listed = client.get("/devices", headers=_auth(token)).json()
    assert listed["devices"] == []
    assert listed["watches"] == []


@pytest.mark.parametrize("previous_status", ["ok", "auth_failed"])
def test_put_replaces_key_and_queues_fetch(pg, garmin_key, previous_status):
    patient_id, token = _make_user(pg, "patient")
    first = client.put(
        "/garmin/key", json={"api_key": "first-key-1111"}, headers=_auth(token)
    )
    assert first.status_code == 200
    pg.execute(
        """
        UPDATE garmin_keys
        SET status = 'invalid', last_fetch_at = NOW(),
            last_fetch_night = DATE '2026-12-22',
            last_fetch_status = %s
        WHERE patient_id = %s::uuid
        """,
        (previous_status, patient_id),
    )
    r = client.put(
        "/garmin/key",
        json={"api_key": "second-key-2222", "expires_on": "2027-02-28"},
        headers=_auth(token),
    )
    assert r.status_code == 200
    body = r.json()
    assert body["key_last4"] == "2222"
    assert body["expires_on"] == "2027-02-28"

    rows = pg.query(
        "SELECT api_key_enc, status, last_fetch_status, last_fetch_night::text "
        "FROM garmin_keys WHERE patient_id = %s::uuid",
        (patient_id,),
    )
    assert len(rows) == 1
    encrypted, status, fetch_status, fetch_night = rows[0]
    assert Fernet(garmin_key).decrypt(bytes(encrypted)) == b"second-key-2222"
    assert status == "active"
    assert fetch_status == "queued"
    assert fetch_night == "2026-12-22"
    assert client.get(
        "/garmin/status", headers=_auth(token)
    ).json()["last_fetch_status"] == "queued"


def test_delete_is_idempotent_and_scoped_to_caller(pg, garmin_key):
    patient_a, token_a = _make_user(pg, "patient")
    _patient_b, token_b = _make_user(pg, "patient")
    saved = client.put(
        "/garmin/key",
        json={"api_key": "patient-a-key-9999"},
        headers=_auth(token_a),
    )
    assert saved.status_code == 200

    b_status = client.get("/garmin/status", headers=_auth(token_b))
    assert b_status.status_code == 200
    assert b_status.json()["configured"] is False

    b_delete = client.delete("/garmin/key", headers=_auth(token_b))
    assert b_delete.status_code == 200
    assert b_delete.json() == {"configured": False}
    a_status = client.get("/garmin/status", headers=_auth(token_a))
    assert a_status.json()["configured"] is True
    assert a_status.json()["key_last4"] == "9999"

    a_delete = client.delete("/garmin/key", headers=_auth(token_a))
    assert a_delete.status_code == 200
    assert a_delete.json() == {"configured": False}
    again = client.delete("/garmin/key", headers=_auth(token_a))
    assert again.status_code == 200
    assert again.json() == {"configured": False}
    assert pg.query(
        "SELECT 1 FROM garmin_keys WHERE patient_id = %s::uuid", (patient_a,)
    ) == []
    after = client.get("/garmin/status", headers=_auth(token_a))
    assert after.json() == {
        "configured": False,
        "key_last4": None,
        "expires_on": None,
        "updated_at": None,
        "last_fetch_at": None,
        "last_fetch_night": None,
        "last_fetch_status": None,
    }
