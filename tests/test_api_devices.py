"""Device removal endpoint tests, including the Garmin key side-effect.

DB-backed against the local Postgres through tests/conftest.py's `pg`
fixture (self-skips when unreachable); role/bearer gates are DB-free.
"""

from __future__ import annotations

import uuid

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

import api.ciq
import api.config
import api.db
from api.main import app
from api.security import create_token, hash_password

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


def test_get_devices_adds_watches_and_keeps_flat_devices(pg, garmin_key):
    patient_id, token = _make_user(pg, "patient")
    headers = _auth(token)
    _save_key(headers)
    legacy_id = _unique_device("legacy")
    assert client.post(
        "/devices/bind", json={"device_id": legacy_id, "display_name": "Band"},
        headers=headers,
    ).status_code == 200

    r = client.get("/devices", headers=headers)
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"devices", "watches"}
    garmin_id = f"garmin-{patient_id}"
    assert [d["device_id"] for d in body["devices"]] == [garmin_id, legacy_id]
    assert set(body["devices"][0]) == {
        "device_id", "patient_id", "display_name", "created_at",
    }
    assert len(body["watches"]) == 1
    watch = body["watches"][0]
    assert set(watch) == {"watch_id", "display_name", "created_at", "sources"}
    assert watch["display_name"] is None
    assert len(watch["sources"]) == 2
    demo_source, garmin_source = watch["sources"]
    assert set(demo_source) == {"kind", "device_id", "display_name", "created_at"}
    assert demo_source["kind"] == "demo_band"
    assert demo_source["device_id"] == legacy_id
    assert demo_source["display_name"] == "Band"
    assert set(garmin_source) == {"kind", "device_id", "display_name", "created_at"}
    assert garmin_source["kind"] == "garmin_connect"
    assert garmin_source["device_id"] == garmin_id
    assert garmin_source["display_name"] == "Garmin Connect"


def test_bind_attaches_demo_band_source_and_rebind_is_idempotent(pg):
    _patient_id, token = _make_user(pg, "patient")
    headers = _auth(token)
    device_id = _unique_device("demo")
    r = client.post(
        "/devices/bind",
        json={"device_id": device_id, "display_name": "Demo Band"},
        headers=headers,
    )
    assert r.status_code == 200
    assert set(r.json()) == {"device"}
    assert r.json()["device"]["display_name"] == "Demo Band"

    body = client.get("/devices", headers=headers).json()
    assert [d["device_id"] for d in body["devices"]] == [device_id]
    assert len(body["watches"]) == 1
    watch = body["watches"][0]
    watch_id = watch["watch_id"]
    assert len(watch["sources"]) == 1
    source = watch["sources"][0]
    assert source["kind"] == "demo_band"
    assert source["device_id"] == device_id
    assert source["display_name"] == "Demo Band"

    renamed = client.post(
        "/devices/bind",
        json={"device_id": device_id, "display_name": "Renamed Band"},
        headers=headers,
    )
    assert renamed.status_code == 200
    assert renamed.json()["device"]["display_name"] == "Renamed Band"
    body = client.get("/devices", headers=headers).json()
    assert len(body["watches"]) == 1
    assert body["watches"][0]["watch_id"] == watch_id
    assert len(body["watches"][0]["sources"]) == 1
    assert body["watches"][0]["sources"][0]["display_name"] == "Renamed Band"
    assert pg.query(
        "SELECT count(*) FROM watch_sources WHERE device_id = %s",
        (device_id,),
    ) == [(1,)]


def test_bind_demo_band_joins_existing_unified_watch(pg, garmin_key):
    patient_id, token = _make_user(pg, "patient")
    headers = _auth(token)
    _save_key(headers)
    ciq_id = _unique_device("ciq")
    assert api.db.bind_device(patient_id, ciq_id, "CIQ") is not None
    assert api.db.ensure_watch_source(patient_id, "connect_iq", ciq_id) is not None
    demo_id = _unique_device("demo")
    assert client.post(
        "/devices/bind", json={"device_id": demo_id, "display_name": "Demo"},
        headers=headers,
    ).status_code == 200

    watches = client.get("/devices", headers=headers).json()["watches"]
    assert len(watches) == 1
    assert [s["kind"] for s in watches[0]["sources"]] == [
        "connect_iq", "demo_band", "garmin_connect",
    ]
    assert {s["device_id"] for s in watches[0]["sources"]} == {
        ciq_id, demo_id, f"garmin-{patient_id}",
    }

    deleted = client.delete(f"/devices/{demo_id}", headers=headers)
    assert deleted.status_code == 200
    watches = client.get("/devices", headers=headers).json()["watches"]
    assert len(watches) == 1
    assert [s["kind"] for s in watches[0]["sources"]] == [
        "connect_iq", "garmin_connect",
    ]


def test_bind_cross_patient_409_adds_no_source(pg):
    owner_id, owner_token = _make_user(pg, "patient")
    intruder_id, intruder_token = _make_user(pg, "patient")
    device_id = _unique_device("demo")
    assert client.post(
        "/devices/bind",
        json={"device_id": device_id, "display_name": "Owner band"},
        headers=_auth(owner_token),
    ).status_code == 200

    r = client.post(
        "/devices/bind",
        json={"device_id": device_id, "display_name": "Hijack"},
        headers=_auth(intruder_token),
    )
    assert r.status_code == 409
    assert pg.query(
        "SELECT w.patient_id::text, ws.kind FROM watch_sources ws "
        "JOIN watches w USING (watch_id) WHERE ws.device_id = %s",
        (device_id,),
    ) == [(owner_id, "demo_band")]
    assert pg.query(
        "SELECT count(*) FROM watches WHERE patient_id = %s::uuid",
        (intruder_id,),
    ) == [(0,)]
    assert pg.query(
        "SELECT display_name FROM devices WHERE device_id = %s", (device_id,)
    ) == [("Owner band",)]


def test_delete_demo_band_device_prunes_emptied_watch(pg):
    _patient_id, token = _make_user(pg, "patient")
    headers = _auth(token)
    device_id = _unique_device("demo")
    assert client.post(
        "/devices/bind", json={"device_id": device_id, "display_name": "Demo"},
        headers=headers,
    ).status_code == 200
    watches = client.get("/devices", headers=headers).json()["watches"]
    assert len(watches) == 1
    watch_id = watches[0]["watch_id"]
    assert [s["kind"] for s in watches[0]["sources"]] == ["demo_band"]

    r = client.delete(f"/devices/{device_id}", headers=headers)
    assert r.status_code == 200
    assert r.json() == {"removed": True, "garmin_key_cleared": False}
    listed = client.get("/devices", headers=headers).json()
    assert listed["devices"] == []
    assert listed["watches"] == []
    assert pg.query(
        "SELECT 1 FROM watches WHERE watch_id = %s::uuid", (watch_id,)
    ) == []


def test_watch_sources_kind_constraint_migration_is_idempotent(pg):
    patient_id, _token = _make_user(pg, "patient")
    device_id = _unique_device("demo")
    watch = api.db.create_watch(patient_id, "Migration watch")
    watch_id = watch["watch_id"]
    try:
        pg.execute(
            "ALTER TABLE watch_sources DROP CONSTRAINT IF EXISTS watch_sources_kind_check"
        )
        pg.execute(
            "ALTER TABLE watch_sources ADD CONSTRAINT watch_sources_kind_check "
            "CHECK (kind IN ('garmin_connect', 'connect_iq')) NOT VALID"
        )
        api.db.ensure_setup(hash_password)
        constraints = pg.query(
            "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint "
            "WHERE conrelid = 'watch_sources'::regclass AND contype = 'c'"
        )
        assert len(constraints) == 1
        name, definition = constraints[0]
        assert name == "watch_sources_kind_check"
        assert "demo_band" in definition

        pg.execute(
            "INSERT INTO devices (device_id, patient_id, display_name) "
            "VALUES (%s, %s::uuid, %s)",
            (device_id, patient_id, "Demo"),
        )
        pg.execute(
            "INSERT INTO watch_sources (watch_id, kind, device_id) "
            "VALUES (%s::uuid, 'demo_band', %s)",
            (watch_id, device_id),
        )
        before = pg.query(
            "SELECT oid::text, conname FROM pg_constraint "
            "WHERE conrelid = 'watch_sources'::regclass AND contype = 'c'"
        )
        api.db.ensure_setup(hash_password)
        after = pg.query(
            "SELECT oid::text, conname FROM pg_constraint "
            "WHERE conrelid = 'watch_sources'::regclass AND contype = 'c'"
        )
        assert after == before
    finally:
        pg.execute(
            "ALTER TABLE watch_sources DROP CONSTRAINT IF EXISTS watch_sources_kind_check"
        )
        pg.execute(
            "DELETE FROM watch_sources WHERE device_id = %s", (device_id,)
        )
        pg.execute("DELETE FROM devices WHERE device_id = %s", (device_id,))
        pg.execute("DELETE FROM watches WHERE watch_id = %s::uuid", (watch_id,))
        api.db.ensure_setup(hash_password)


def test_backfill_attaches_legacy_garmin_and_ciq_once(pg, garmin_key):
    patient_id, token = _make_user(pg, "patient")
    headers = _auth(token)
    garmin_id = f"garmin-{patient_id}"
    shared_ids = ("venu3-ciq-001", "sleepband-001")
    previous: dict[str, tuple] = {}
    for shared_id in shared_ids:
        rows = pg.query(
            "SELECT patient_id::text, display_name, created_at FROM devices "
            "WHERE device_id = %s",
            (shared_id,),
        )
        sources = pg.query(
            "SELECT watch_id::text, kind, created_at FROM watch_sources "
            "WHERE device_id = %s",
            (shared_id,),
        )
        previous[shared_id] = (rows[0] if rows else None, sources)
        pg.execute("DELETE FROM devices WHERE device_id = %s", (shared_id,))
    try:
        pg.execute(
            "INSERT INTO devices (device_id, patient_id, display_name) VALUES "
            "(%s, %s::uuid, %s), ('venu3-ciq-001', %s::uuid, %s), "
            "('sleepband-001', %s::uuid, %s)",
            (
                garmin_id, patient_id, "Garmin Connect",
                patient_id, "Venu 3 CIQ",
                patient_id, "Sleep Band",
            ),
        )

        def _sources():
            return pg.query(
                """
                SELECT w.watch_id::text, ws.kind, ws.device_id
                FROM watches w JOIN watch_sources ws USING (watch_id)
                WHERE w.patient_id = %s::uuid
                ORDER BY ws.kind
                """,
                (patient_id,),
            )

        api.db.ensure_setup(hash_password)
        first = _sources()
        api.db.ensure_setup(hash_password)
        second = _sources()

        assert first == second
        assert len(first) == 3
        assert {kind for _, kind, _ in first} == {
            "garmin_connect", "connect_iq", "demo_band",
        }
        assert {device_id for _, _, device_id in first} == {
            garmin_id, "venu3-ciq-001", "sleepband-001",
        }
        assert len({watch_id for watch_id, _, _ in first}) == 1
        watch_id = first[0][0]
        assert pg.query(
            "SELECT count(*) FROM watches WHERE patient_id = %s::uuid",
            (patient_id,),
        ) == [(1,)]
        assert pg.query(
            "SELECT count(*) FROM watch_sources ws "
            "JOIN watches w USING (watch_id) WHERE w.patient_id = %s::uuid",
            (patient_id,),
        ) == [(3,)]

        # A later direct Garmin key save reuses the same watch.
        _save_key(headers)
        assert [w["watch_id"] for w in client.get(
            "/devices", headers=headers
        ).json()["watches"]] == [watch_id]
    finally:
        pg.execute(
            "DELETE FROM devices WHERE device_id = ANY(%s)",
            ([garmin_id, *shared_ids],),
        )
        for shared_id in shared_ids:
            row, sources = previous[shared_id]
            if row:
                owner, display_name, created_at = row
                pg.execute(
                    "INSERT INTO devices (device_id, patient_id, display_name, created_at) "
                    "VALUES (%s, %s::uuid, %s, %s)",
                    (shared_id, owner, display_name, created_at),
                )
            for watch_id_text, kind, created_at in sources:
                pg.execute(
                    """
                    INSERT INTO watch_sources (watch_id, kind, device_id, created_at)
                    VALUES (%s::uuid, %s, %s, %s)
                    ON CONFLICT DO NOTHING
                    """,
                    (watch_id_text, kind, shared_id, created_at),
                )
        pg.execute("DELETE FROM watches WHERE patient_id = %s::uuid", (patient_id,))


def test_delete_device_prunes_emptied_watch(pg, garmin_key):
    patient_id, token = _make_user(pg, "patient")
    headers = _auth(token)
    _save_key(headers)
    garmin_id = f"garmin-{patient_id}"
    ciq_id = _unique_device("ciq")
    assert api.db.bind_device(patient_id, ciq_id, "CIQ") is not None
    watch_id = api.db.ensure_watch_source(patient_id, "connect_iq", ciq_id)
    assert watch_id is not None
    watches = client.get("/devices", headers=headers).json()["watches"]
    assert len(watches) == 1
    assert [s["kind"] for s in watches[0]["sources"]] == [
        "connect_iq", "garmin_connect",
    ]

    first = client.delete(f"/devices/{garmin_id}", headers=headers)
    assert first.status_code == 200
    assert first.json() == {"removed": True, "garmin_key_cleared": True}
    watches = client.get("/devices", headers=headers).json()["watches"]
    assert len(watches) == 1
    assert watches[0]["watch_id"] == watch_id
    assert [s["kind"] for s in watches[0]["sources"]] == ["connect_iq"]

    second = client.delete(f"/devices/{ciq_id}", headers=headers)
    assert second.status_code == 200
    assert second.json() == {"removed": True, "garmin_key_cleared": False}
    listed = client.get("/devices", headers=headers).json()
    assert listed["devices"] == []
    assert listed["watches"] == []
    assert pg.query(
        "SELECT 1 FROM watches WHERE watch_id = %s::uuid", (watch_id,)
    ) == []


def test_delete_device_revokes_ciq_token_and_prunes_watch(pg, monkeypatch):
    patient_id, token = _make_user(pg, "patient")
    headers = _auth(token)
    device_id = f"ciq-{uuid.uuid4()}"
    assert api.db.bind_device(patient_id, device_id, "Connect IQ") is not None
    assert api.db.ensure_watch_source(
        patient_id, "connect_iq", device_id
    ) is not None
    ciq_token = api.ciq.generate_ciq_device_token()
    api.db.insert_ciq_device_token(api.db.sha256_hex(ciq_token), device_id)
    published: list[dict] = []
    monkeypatch.setattr(
        api.ciq,
        "publish_mqtt",
        lambda patient, topic, payload, qos: published.append(
            {"patient_id": patient, "topic": topic}
        ),
    )
    api.ciq._last_accepted_at.clear()
    reading = {
        "token": ciq_token,
        "sessionId": "ciq-delete-revoke",
        "deviceId": device_id,
        "seq": 1,
        "elapsedSec": 60,
        "spo2": 96.0,
        "hr": 62.0,
        "hrv": 48.0,
        "motion": 0.1,
        "event": "unlabeled",
    }
    accepted = client.post("/ciq/reading", json=reading)
    assert accepted.status_code == 200
    assert len(published) == 1

    r = client.delete(f"/devices/{device_id}", headers=headers)
    assert r.status_code == 200
    assert r.json() == {"removed": True, "garmin_key_cleared": False}
    assert pg.query(
        "SELECT 1 FROM ciq_device_tokens WHERE device_id = %s", (device_id,)
    ) == []
    assert client.get("/devices", headers=headers).json()["watches"] == []

    rejected = client.post("/ciq/reading", json=reading)
    assert rejected.status_code == 401
    assert len(published) == 1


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
