"""Dual-stream backend tests: synthetic patient + Garmin replay patient.

DB-backed against the local Postgres through tests/conftest.py's `pg`
fixture (self-skips when unreachable), tracking devices/sessions for
teardown since that fixture only cleans users. Covers the Stage 3
contract:

  * two bound devices → two independent sessions/readings/alerts/
    session_stats keyed by session_id, with (session_id, seq) dedupe
    scoped per session;
  * provisioning the second patient (register or admin create) + bind
    each patient's device + link-doctor with the pairing code, so
    GET /patients lists both patients with their own devices;
  * the topic patient UUID is authoritative: unbound devices keep the
    topic patient with a single warning (no seeded fallback), while bound
    second-patient devices both match and attribute correctly.
"""

from __future__ import annotations

import json
import logging
import sys
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api.main import app

INGEST_DIR = Path(__file__).resolve().parents[1] / "ingest"
if str(INGEST_DIR) not in sys.path:
    sys.path.insert(0, str(INGEST_DIR))

import db as ingest_db
import worker as w

client = TestClient(app)

SEEDED_PATIENT_ID = "00000000-0000-0000-0000-000000000002"


class DualPg:
    """Wraps conftest's Pg with device/session bookkeeping for teardown."""

    def __init__(self, pg):
        self._pg = pg
        self._devices: list[str] = []
        self._sessions: list[str] = []

    @property
    def dsn(self) -> str:
        return self._pg.dsn

    def query(self, sql: str, params: tuple = ()) -> list[tuple]:
        return self._pg.query(sql, params)

    def execute(self, sql: str, params: tuple = ()) -> None:
        self._pg.execute(sql, params)

    def unique_email(self, prefix: str) -> str:
        return self._pg.unique_email(prefix)

    def unique_device(self, prefix: str) -> str:
        device_id = f"{prefix}-{uuid.uuid4().hex[:8]}"
        self._devices.append(device_id)
        return device_id

    def unique_session(self) -> str:
        session_id = str(uuid.uuid4())
        self._sessions.append(session_id)
        return session_id

    def cleanup(self) -> None:
        for session_id in self._sessions:
            self.execute(
                "DELETE FROM sessions WHERE session_id = %s::uuid", (session_id,)
            )
        for device_id in self._devices:
            self.execute("DELETE FROM devices WHERE device_id = %s", (device_id,))


@pytest.fixture
def ds_pg(pg):
    handle = DualPg(pg)
    yield handle
    handle.cleanup()


@pytest.fixture(autouse=True)
def _worker_state():
    """Queue and stop flag are module-global; isolate each test."""
    w._stop.clear()
    while not w.q.empty():
        w.q.get_nowait()
    yield
    w._stop.clear()
    while not w.q.empty():
        w.q.get_nowait()


class Msg:
    """Paho-shaped message: only .topic and .payload(bytes) are touched."""

    def __init__(self, topic: str, payload: bytes):
        self.topic = topic
        self.payload = payload


def bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def register(pg: DualPg, role: str) -> tuple[dict, str, str]:
    email = pg.unique_email(f"dual-{role}")
    r = client.post(
        "/auth/register",
        json={"email": email, "password": "correct-horse-42", "role": role},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    return bearer(body["token"]), body["user"]["id"], email


def login(email: str, password: str) -> tuple[dict, str]:
    r = client.post("/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    body = r.json()
    return bearer(body["token"]), body["user"]["id"]


def bind(headers: dict, device_id: str, display_name: str) -> dict:
    r = client.post(
        "/devices/bind",
        json={"device_id": device_id, "display_name": display_name},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    return r.json()["device"]


def emit_session_start(session_id: str, device_id: str, patient_id: str,
                       started_at_ms: int) -> None:
    topic = f"patient/{patient_id}/session/start"
    w.on_message(None, None, Msg(
        topic,
        json.dumps({
            "sessionId": session_id, "event": "start", "patientId": patient_id,
            "deviceId": device_id, "startedAt": started_at_ms,
        }).encode(),
    ))


def emit_session_end(session_id: str, device_id: str, patient_id: str,
                     ended_at_ms: int, total: int) -> None:
    topic = f"patient/{patient_id}/session/end"
    w.on_message(None, None, Msg(
        topic,
        json.dumps({
            "sessionId": session_id, "event": "end", "patientId": patient_id,
            "deviceId": device_id, "endedAt": ended_at_ms, "totalReadings": total,
        }).encode(),
    ))


def emit_reading(session_id: str, device_id: str, patient_id: str, seq: int, *,
                 tier: str = "Normal", qos: int = 0, spo2: float = 97.0,
                 heart_rate: float = 62.0, hrv: float = 42.0,
                 motion: float = 1.0, published_at_ms: int = 1_000_000_000_000,
                 reason: str = "") -> None:
    topic = f"patient/{patient_id}/sleep/{tier.lower()}"
    w.on_message(None, None, Msg(
        topic,
        json.dumps({
            "sessionId": session_id, "patientId": patient_id,
            "deviceId": device_id, "seq": seq,
            "publishedAt": published_at_ms, "tier": tier, "qos": qos,
            "spo2": spo2, "heartRate": heart_rate, "hrv": hrv, "motion": motion,
            "reason": reason, "topic": topic,
        }).encode(),
    ))


def drain(dsn: str) -> None:
    w._stop.set()
    try:
        with ingest_db.connect(dsn) as conn:
            w.writer_loop(conn)
    finally:
        w._stop.clear()


def test_dual_bound_sessions_are_independent_end_to_end(ds_pg):
    seeded_headers, seeded_id = login("patient@sleep.com", "1234")
    assert seeded_id == SEEDED_PATIENT_ID

    syn_device = ds_pg.unique_device("sleepband")
    garmin_device = ds_pg.unique_device("venu3")

    seeded_bind = bind(seeded_headers, syn_device, "Synthetic watch")
    assert seeded_bind["patient_id"] == SEEDED_PATIENT_ID

    garmin_headers, garmin_id, _ = register(ds_pg, "patient")
    assert garmin_id != SEEDED_PATIENT_ID
    garmin_bind = bind(garmin_headers, garmin_device, "Garmin Venu 3")
    assert garmin_bind["patient_id"] == garmin_id

    with ingest_db.connect(ds_pg.dsn) as conn:
        assert ingest_db.resolve_patient(conn, syn_device, None) == SEEDED_PATIENT_ID
        assert ingest_db.resolve_patient(conn, garmin_device, None) == garmin_id
        assert ingest_db.patient_for_device(conn, syn_device) == SEEDED_PATIENT_ID
        assert ingest_db.patient_for_device(conn, garmin_device) == garmin_id

    syn_session = ds_pg.unique_session()
    garmin_session = ds_pg.unique_session()
    base = 1_000_000_000_000

    emit_session_start(syn_session, syn_device, SEEDED_PATIENT_ID, base)
    emit_session_start(garmin_session, garmin_device, garmin_id, base + 1_000)

    emit_reading(
        syn_session, syn_device, SEEDED_PATIENT_ID, 0, tier="Normal", qos=1,
        spo2=97.0, heart_rate=62.0, hrv=42.0, motion=0.5,
        published_at_ms=base + 2_000,
    )
    emit_reading(
        garmin_session, garmin_device, garmin_id, 0, tier="Normal", qos=1,
        spo2=95.0, heart_rate=68.0, hrv=39.0, motion=1.0,
        published_at_ms=base + 2_100,
    )
    emit_reading(
        syn_session, syn_device, SEEDED_PATIENT_ID, 1, tier="Critical", qos=2,
        spo2=88.0, heart_rate=60.0, hrv=40.0, motion=3.0,
        published_at_ms=base + 3_000, reason="SpO2 critically low",
    )
    # MQTT redelivery of the same (session_id, seq) must be dropped.
    emit_reading(
        syn_session, syn_device, SEEDED_PATIENT_ID, 1, tier="Critical", qos=2,
        spo2=88.0, heart_rate=60.0, hrv=40.0, motion=3.0,
        published_at_ms=base + 3_000, reason="SpO2 critically low",
    )
    emit_reading(
        garmin_session, garmin_device, garmin_id, 1, tier="Important", qos=1,
        spo2=94.0, heart_rate=70.0, hrv=18.0, motion=2.0,
        published_at_ms=base + 3_100, reason="HRV below threshold",
    )
    # seq 2 lost (QoS 0): only the Garmin session's accounting shows a gap.
    emit_reading(
        garmin_session, garmin_device, garmin_id, 3, tier="Normal", qos=1,
        spo2=96.0, heart_rate=64.0, hrv=41.0, motion=0.2,
        published_at_ms=base + 3_300,
    )

    emit_session_end(syn_session, syn_device, SEEDED_PATIENT_ID, base + 5_000, total=2)
    emit_session_end(garmin_session, garmin_device, garmin_id, base + 6_000, total=4)
    drain(ds_pg.dsn)

    session_rows = ds_pg.query(
        """
        SELECT session_id::text, patient_id::text, device_id
        FROM sessions
        WHERE session_id IN (%s::uuid, %s::uuid)
        """,
        (syn_session, garmin_session),
    )
    assert {sid: (pid, dev) for sid, pid, dev in session_rows} == {
        syn_session: (SEEDED_PATIENT_ID, syn_device),
        garmin_session: (garmin_id, garmin_device),
    }

    # Same seq value (1) exists in BOTH sessions — dedupe is per session.
    assert ds_pg.query(
        "SELECT patient_id::text, seq, tier FROM readings "
        "WHERE session_id = %s::uuid ORDER BY seq",
        (syn_session,),
    ) == [
        (SEEDED_PATIENT_ID, 0, "Normal"),
        (SEEDED_PATIENT_ID, 1, "Critical"),
    ]
    assert ds_pg.query(
        "SELECT patient_id::text, seq, tier FROM readings "
        "WHERE session_id = %s::uuid ORDER BY seq",
        (garmin_session,),
    ) == [
        (garmin_id, 0, "Normal"),
        (garmin_id, 1, "Important"),
        (garmin_id, 3, "Normal"),
    ]

    assert ds_pg.query(
        "SELECT patient_id::text, seq, severity, reason FROM alerts "
        "WHERE session_id = %s::uuid",
        (syn_session,),
    ) == [(SEEDED_PATIENT_ID, 1, "Critical", "SpO2 critically low")]
    assert ds_pg.query(
        "SELECT patient_id::text, seq, severity, reason FROM alerts "
        "WHERE session_id = %s::uuid",
        (garmin_session,),
    ) == [(garmin_id, 1, "Important", "HRV below threshold")]

    syn_stats = ds_pg.query(
        """
        SELECT total_readings, expected_readings, received_readings, missing_readings,
               critical_count, important_count, avg_spo2, min_spo2, avg_heart_rate
        FROM session_stats WHERE session_id = %s::uuid
        """,
        (syn_session,),
    )
    assert syn_stats == [(2, 2, 2, 0, 1, 0, 92.5, 88.0, 61.0)]

    garmin_stats = ds_pg.query(
        """
        SELECT total_readings, expected_readings, received_readings, missing_readings,
               critical_count, important_count, avg_spo2, min_spo2, avg_heart_rate
        FROM session_stats WHERE session_id = %s::uuid
        """,
        (garmin_session,),
    )
    assert len(garmin_stats) == 1
    total, expected, received, missing, crit, imp, avg_spo2, min_spo2, avg_hr = garmin_stats[0]
    assert (total, expected, received, missing, crit, imp) == (3, 4, 3, 1, 0, 1)
    assert avg_spo2 == pytest.approx(95.0)
    assert min_spo2 == 94.0
    assert avg_hr == pytest.approx(202 / 3)


def test_second_patient_provisioning_register_bind_link_roster(ds_pg):
    doc_headers, doc_id, _ = register(ds_pg, "doctor")
    code = client.get("/auth/pairing-code", headers=doc_headers).json()["pairing_code"]

    seeded_headers, seeded_id = login("patient@sleep.com", "1234")
    assert seeded_id == SEEDED_PATIENT_ID
    syn_device = ds_pg.unique_device("sleepband")
    bind(seeded_headers, syn_device, "Synthetic watch")

    garmin_headers, garmin_id, _ = register(ds_pg, "patient")
    garmin_device = ds_pg.unique_device("venu3")
    bind(garmin_headers, garmin_device, "Garmin Venu 3")

    assert client.post(
        "/auth/link-doctor", json={"code": code}, headers=seeded_headers
    ).status_code == 200
    before = client.get("/patients", headers=doc_headers)
    assert before.status_code == 200
    # Unlinked second patient never appears in the doctor's roster.
    assert [p["id"] for p in before.json()["patients"]] == [seeded_id]

    linked = client.post(
        "/auth/link-doctor", json={"code": code}, headers=garmin_headers
    )
    assert linked.status_code == 200
    assert linked.json()["doctor"]["id"] == doc_id

    r = client.get("/patients", headers=doc_headers)
    assert r.status_code == 200
    by_id = {p["id"]: p for p in r.json()["patients"]}
    assert set(by_id) == {seeded_id, garmin_id}

    seeded_devices = {d["device_id"] for d in by_id[seeded_id]["devices"]}
    assert syn_device in seeded_devices
    assert garmin_device not in seeded_devices
    assert by_id[garmin_id]["devices"] == [
        {"device_id": garmin_device, "display_name": "Garmin Venu 3"}
    ]

    # Patient-side device lists stay isolated per account.
    seeded_own = {
        d["device_id"]
        for d in client.get("/devices", headers=seeded_headers).json()["devices"]
    }
    assert syn_device in seeded_own and garmin_device not in seeded_own
    assert [
        d["device_id"]
        for d in client.get("/devices", headers=garmin_headers).json()["devices"]
    ] == [garmin_device]


def test_second_patient_can_be_provisioned_by_admin(ds_pg):
    """Admin POST /admin/users is the other provisioning path for patient 2."""
    admin_headers, _ = login("admin@sleep.com", "1234")
    email = ds_pg.unique_email("dual-admin-patient")
    r = client.post(
        "/admin/users",
        json={
            "email": email, "name": "Second Patient",
            "password": "correct-horse-42", "role": "patient",
        },
        headers=admin_headers,
    )
    assert r.status_code == 200, r.text
    second_id = r.json()["user"]["id"]
    assert r.json()["user"]["role"] == "patient"

    pat_headers, login_id = login(email, "correct-horse-42")
    assert login_id == second_id

    device_id = ds_pg.unique_device("venu3")
    bound = bind(pat_headers, device_id, "Garmin Venu 3")
    assert bound["patient_id"] == second_id

    doc_headers, _, _ = register(ds_pg, "doctor")
    code = client.get("/auth/pairing-code", headers=doc_headers).json()["pairing_code"]
    assert client.post(
        "/auth/link-doctor", json={"code": code}, headers=pat_headers
    ).status_code == 200

    roster = client.get("/patients", headers=doc_headers).json()["patients"]
    assert [p["id"] for p in roster] == [second_id]
    assert [d["device_id"] for d in roster[0]["devices"]] == [device_id]


def test_unbound_device_keeps_topic_patient_with_warning(ds_pg, caplog):
    """Bound Garmin device attributes correctly; an unbound device keeps the
    topic patient with one warning naming the device (no seeded fallback)."""
    garmin_headers, garmin_id, _ = register(ds_pg, "patient")
    bound_device = ds_pg.unique_device("venu3")
    bind(garmin_headers, bound_device, "Garmin Venu 3")
    unbound_device = ds_pg.unique_device("venu3-ghost")

    bound_session = ds_pg.unique_session()
    unbound_session = ds_pg.unique_session()
    base = 1_100_000_000_000

    emit_session_start(bound_session, bound_device, garmin_id, base)
    emit_session_start(unbound_session, unbound_device, garmin_id, base + 500)
    emit_reading(
        bound_session, bound_device, garmin_id, 0,
        published_at_ms=base + 1_000,
    )
    emit_reading(
        unbound_session, unbound_device, garmin_id, 0,
        published_at_ms=base + 1_100,
    )
    emit_session_end(bound_session, bound_device, garmin_id, base + 2_000, total=1)
    emit_session_end(unbound_session, unbound_device, garmin_id, base + 2_100, total=1)

    with caplog.at_level(logging.WARNING, logger="ingest.worker"):
        drain(ds_pg.dsn)

    session_rows = ds_pg.query(
        """
        SELECT session_id::text, patient_id::text, device_id
        FROM sessions
        WHERE session_id IN (%s::uuid, %s::uuid)
        """,
        (bound_session, unbound_session),
    )
    assert {sid: (pid, dev) for sid, pid, dev in session_rows} == {
        bound_session: (garmin_id, bound_device),
        unbound_session: (garmin_id, unbound_device),
    }
    assert ds_pg.query(
        "SELECT patient_id::text FROM readings WHERE session_id = %s::uuid",
        (unbound_session,),
    ) == [(garmin_id,)]

    warnings = [
        record.getMessage()
        for record in caplog.records
        if record.levelno == logging.WARNING and record.name == "ingest.worker"
    ]
    matching = [msg for msg in warnings if unbound_device in msg]
    assert len(matching) == 1
    assert garmin_id in matching[0]
    assert SEEDED_PATIENT_ID not in matching[0]
    assert all(bound_device not in msg for msg in warnings)
