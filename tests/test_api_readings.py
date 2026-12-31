"""DB-backed tests for GET /readings/latest (patient session snapshot).

Uses the shared `pg` fixture from tests/conftest.py so the suite skips
cleanly without local Postgres; every created account is tracked there and
sessions/readings/alerts cascade off the users rows at teardown.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import psycopg2
from fastapi.testclient import TestClient

from api.main import app
from api.security import hash_password

client = TestClient(app)

PASSWORD = "correct-horse-42"
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
READING_KEYS = {
    "seq", "ts", "publishedAt", "tier", "spo2", "heartRate", "hrv",
    "motion", "topic", "reason",
}


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _epoch_ms(dt: datetime) -> int:
    delta = dt - EPOCH
    return (delta.days * 86400 + delta.seconds) * 1000 + delta.microseconds // 1000


def register_and_login(pg, role: str):
    """Fresh account → 200; returns (headers, user_id)."""
    email = pg.unique_email(f"readings-{role}")
    r = client.post(
        "/auth/register",
        json={"email": email, "password": PASSWORD, "role": role},
    )
    assert r.status_code == 200
    body = r.json()
    return _auth(body["token"]), body["user"]["id"]


def admin_token(pg) -> str:
    """Provision an admin row directly (register cannot mint admins)."""
    email = pg.unique_email("readings-admin")
    pg.execute(
        """
        INSERT INTO users (email, name, role, password_hash)
        VALUES (%s, %s, 'admin', %s)
        """,
        (email, "Test Admin", hash_password(PASSWORD)),
    )
    r = client.post("/auth/login", json={"email": email, "password": PASSWORD})
    assert r.status_code == 200
    return r.json()["token"]


def add_session(pg, patient_id: str, started_at: datetime, *,
                ended_at: datetime | None = None,
                device_id: str | None = "garmin-test") -> str:
    session_id = str(uuid.uuid4())
    pg.execute(
        """
        INSERT INTO sessions (session_id, patient_id, started_at, ended_at, device_id)
        VALUES (%s::uuid, %s::uuid, %s, %s, %s)
        """,
        (session_id, patient_id, started_at, ended_at, device_id),
    )
    return session_id


def add_reading(
    pg,
    session_id: str,
    patient_id: str,
    seq: int,
    ts: datetime,
    *,
    tier: str | None = "Normal",
    spo2: float = 97.0,
    heart_rate: float = 63.0,
    hrv: float = 42.0,
    motion: float = 0.0,
    published_at: datetime | None = None,
) -> None:
    pg.execute(
        """
        INSERT INTO readings
            (session_id, patient_id, seq, ts, published_at,
             spo2, heart_rate, hrv, motion, tier, qos)
        VALUES (%s::uuid, %s::uuid, %s, %s, %s, %s, %s, %s, %s, %s, 0)
        """,
        (session_id, patient_id, seq, ts, published_at,
         spo2, heart_rate, hrv, motion, tier),
    )


def add_alert(
    pg,
    session_id: str,
    patient_id: str,
    seq: int,
    ts: datetime,
    *,
    severity: str,
    mqtt_topic: str | None,
    reason: str | None,
) -> None:
    pg.execute(
        """
        INSERT INTO alerts
            (session_id, patient_id, seq, ts, severity, mqtt_topic, reason)
        VALUES (%s::uuid, %s::uuid, %s, %s, %s, %s, %s)
        """,
        (session_id, patient_id, seq, ts, severity, mqtt_topic, reason),
    )


def get_latest(headers: dict):
    return client.get("/readings/latest", headers=headers)


def test_requires_bearer_token(pg):
    for headers in ({}, {"Authorization": "Bearer not-a-jwt"}):
        r = get_latest(headers)
        assert r.status_code == 401


def test_doctor_and_admin_forbidden(pg):
    doctor_headers, _ = register_and_login(pg, "doctor")
    r = get_latest(doctor_headers)
    assert r.status_code == 403
    assert "patients" in r.json()["detail"].lower()

    r = get_latest(_auth(admin_token(pg)))
    assert r.status_code == 403
    assert "patients" in r.json()["detail"].lower()


def test_patient_with_no_data_gets_null_session(pg):
    headers, _ = register_and_login(pg, "patient")
    r = get_latest(headers)
    assert r.status_code == 200
    assert r.json() == {"session": None}


def test_snapshot_shape_stats_ordering_and_alert_topic_override(pg):
    headers, patient_id = register_and_login(pg, "patient")
    started = datetime(2026, 12, 20, 22, 0, 0, tzinfo=UTC)
    device_id = f"garmin-{patient_id}"
    session_id = add_session(pg, patient_id, started, device_id=device_id)

    ts0 = started + timedelta(seconds=1)
    ts1 = started + timedelta(seconds=2)
    ts2 = started + timedelta(seconds=3)
    ts3 = started + timedelta(seconds=4)
    ts4 = started + timedelta(seconds=5)
    pub1 = ts1 + timedelta(milliseconds=123)
    pub2 = ts2
    pub4 = ts4 + timedelta(milliseconds=456)

    add_reading(pg, session_id, patient_id, 0, ts0, tier="Normal",
                spo2=97.5, heart_rate=63.0, hrv=42.0, motion=0.0,
                published_at=None)
    add_reading(pg, session_id, patient_id, 1, ts1, tier="Important",
                spo2=90.0, heart_rate=110.0, hrv=30.0, motion=0.6,
                published_at=pub1)
    add_alert(pg, session_id, patient_id, 1, ts1, severity="Important",
              mqtt_topic=f"patient/{patient_id}/sleep/important-flagged",
              reason="Desaturation")
    add_reading(pg, session_id, patient_id, 2, ts2, tier="Normal",
                spo2=96.0, heart_rate=64.0, hrv=40.0, motion=0.1,
                published_at=pub2)
    add_reading(pg, session_id, patient_id, 3, ts3, tier="Background",
                spo2=98.0, heart_rate=60.0, hrv=45.0, motion=0.0,
                published_at=None)
    add_reading(pg, session_id, patient_id, 4, ts4, tier="Critical",
                spo2=84.0, heart_rate=128.0, hrv=22.0, motion=0.9,
                published_at=pub4)
    add_alert(pg, session_id, patient_id, 4, ts4, severity="Critical",
              mqtt_topic=f"patient/{patient_id}/sleep/critical",
              reason="Severe desaturation")

    r = get_latest(headers)
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"session"}
    s = body["session"]
    assert set(s) == {
        "sessionId", "deviceId", "startedAt", "endedAt", "totalReadings",
        "stats", "latest", "readings",
    }
    assert s["sessionId"] == session_id
    assert s["deviceId"] == device_id
    assert datetime.fromisoformat(s["startedAt"]) == started
    assert datetime.fromisoformat(s["startedAt"]).utcoffset() == timedelta(0)
    assert s["endedAt"] is None
    assert s["totalReadings"] == 5
    assert s["stats"] == {
        "critical": 1, "important": 1, "normal": 2, "background": 1,
        "total": 5,
    }
    assert [entry["seq"] for entry in s["readings"]] == [0, 1, 2, 3, 4]
    assert all(set(entry) == READING_KEYS for entry in s["readings"])
    assert s["latest"] == s["readings"][-1]
    assert s["latest"]["seq"] == 4

    by_seq = {entry["seq"]: entry for entry in s["readings"]}
    normal_no_alert = by_seq[0]
    assert normal_no_alert["publishedAt"] is None
    assert normal_no_alert["topic"] == f"patient/{patient_id}/sleep/normal"
    assert normal_no_alert["reason"] == ""
    assert normal_no_alert["tier"] == "Normal"
    assert normal_no_alert["spo2"] == 97.5
    assert isinstance(normal_no_alert["spo2"], float)
    assert isinstance(normal_no_alert["heartRate"], float)
    assert isinstance(normal_no_alert["hrv"], float)
    assert isinstance(normal_no_alert["motion"], float)
    assert datetime.fromisoformat(normal_no_alert["ts"]) == ts0

    important = by_seq[1]
    assert important["publishedAt"] == _epoch_ms(pub1)
    assert isinstance(important["publishedAt"], int)
    assert important["tier"] == "Important"
    assert important["topic"] == f"patient/{patient_id}/sleep/important-flagged"
    assert important["reason"] == "Desaturation"

    normal_2 = by_seq[2]
    assert normal_2["publishedAt"] == _epoch_ms(pub2)
    assert normal_2["topic"] == f"patient/{patient_id}/sleep/normal"
    assert normal_2["reason"] == ""

    background = by_seq[3]
    assert background["publishedAt"] is None
    assert background["topic"] == f"patient/{patient_id}/sleep/background"
    assert background["reason"] == ""

    latest = s["latest"]
    assert latest["seq"] == 4
    assert latest["tier"] == "Critical"
    assert latest["spo2"] == 84.0
    assert latest["heartRate"] == 128.0
    assert latest["hrv"] == 22.0
    assert latest["motion"] == 0.9
    assert latest["publishedAt"] == _epoch_ms(pub4)
    assert latest["topic"] == f"patient/{patient_id}/sleep/critical"
    assert latest["reason"] == "Severe desaturation"
    assert datetime.fromisoformat(latest["ts"]) == ts4


def test_latest_session_by_started_at_skips_empty_and_isolates_patients(pg):
    headers_a, patient_a = register_and_login(pg, "patient")
    headers_b, patient_b = register_and_login(pg, "patient")
    headers_c, _ = register_and_login(pg, "patient")
    base = datetime(2026, 12, 21, 22, 0, 0, tzinfo=UTC)

    a_old = add_session(pg, patient_a, base - timedelta(hours=3),
                        ended_at=base - timedelta(hours=2))
    add_reading(pg, a_old, patient_a, 7, base - timedelta(hours=3),
                spo2=91.0, heart_rate=70.0)

    a_mid = add_session(pg, patient_a, base - timedelta(hours=2),
                        ended_at=base - timedelta(hours=1))
    add_reading(pg, a_mid, patient_a, 2, base - timedelta(hours=2),
                spo2=93.0, heart_rate=68.0)

    # Newer sessions for A that must not be selected: one has no readings,
    # the other only holds a reading attributed to B.
    add_session(pg, patient_a, base - timedelta(hours=1))
    a_cross = add_session(pg, patient_a, base)
    add_reading(pg, a_cross, patient_b, 1, base,
                tier="Important", spo2=89.0, heart_rate=105.0)

    b_only = add_session(pg, patient_b, base + timedelta(hours=1))
    add_reading(pg, b_only, patient_b, 99, base + timedelta(hours=1),
                tier="Critical", spo2=85.0, heart_rate=130.0)

    r_a = get_latest(headers_a)
    assert r_a.status_code == 200
    session_a = r_a.json()["session"]
    assert session_a["sessionId"] == a_mid
    assert [entry["seq"] for entry in session_a["readings"]] == [2]
    assert session_a["readings"][0]["spo2"] == 93.0
    assert session_a["totalReadings"] == 1
    assert session_a["stats"]["total"] == 1

    r_b = get_latest(headers_b)
    assert r_b.status_code == 200
    session_b = r_b.json()["session"]
    assert session_b["sessionId"] == b_only
    assert session_b["latest"]["seq"] == 99
    assert session_b["latest"]["tier"] == "Critical"
    assert session_b["totalReadings"] == 1

    r_c = get_latest(headers_c)
    assert r_c.status_code == 200
    assert r_c.json() == {"session": None}


def test_readings_cap_keeps_newest_500_ascending_with_full_stats(pg):
    headers, patient_id = register_and_login(pg, "patient")
    session_id = str(uuid.uuid4())
    started = datetime(2026, 12, 22, 22, 0, 0, tzinfo=UTC)
    with psycopg2.connect(pg.dsn) as conn, conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO sessions (session_id, patient_id, started_at, device_id)
            VALUES (%s::uuid, %s::uuid, %s, 'cap-test')
            """,
            (session_id, patient_id, started),
        )
        cur.executemany(
            """
            INSERT INTO readings
                (session_id, patient_id, seq, ts, published_at,
                 spo2, heart_rate, hrv, motion, tier, qos)
            VALUES (%s::uuid, %s::uuid, %s, %s, NULL, 96.0, 64.0, 42.0, 0.0,
                    'Normal', 0)
            """,
            [
                (session_id, patient_id, seq, started + timedelta(seconds=seq))
                for seq in range(501)
            ],
        )

    r = get_latest(headers)
    assert r.status_code == 200
    s = r.json()["session"]
    assert len(s["readings"]) == 500
    assert [entry["seq"] for entry in s["readings"]] == list(range(1, 501))
    assert s["latest"] == s["readings"][-1]
    assert s["latest"]["seq"] == 500
    # Stats aggregate every persisted reading, not just the capped page.
    assert s["totalReadings"] == 501
    assert s["stats"] == {
        "critical": 0, "important": 0, "normal": 501, "background": 0,
        "total": 501,
    }


DAY_FROM = "2026-12-31T16:00:00Z"
DAY_TO = "2027-01-01T15:00:00Z"
DAY_READING_KEYS = {
    "seq", "sessionId", "ts", "publishedAt", "tier", "spo2", "heartRate",
    "hrv", "motion",
}


def get_day(headers: dict, from_iso: str, to_iso: str):
    return client.get(
        "/readings/day",
        params={"from": from_iso, "to": to_iso},
        headers=headers,
    )


def test_day_requires_bearer_and_forbids_other_roles(pg):
    for headers in ({}, {"Authorization": "Bearer not-a-jwt"}):
        r = get_day(headers, DAY_FROM, DAY_TO)
        assert r.status_code == 401

    doctor_headers, _ = register_and_login(pg, "doctor")
    r = get_day(doctor_headers, DAY_FROM, DAY_TO)
    assert r.status_code == 403
    assert "patients" in r.json()["detail"].lower()

    r = get_day(_auth(admin_token(pg)), DAY_FROM, DAY_TO)
    assert r.status_code == 403
    assert "patients" in r.json()["detail"].lower()


def test_day_empty_window(pg):
    headers, _ = register_and_login(pg, "patient")
    r = get_day(headers, DAY_FROM, DAY_TO)
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {
        "window", "stats", "vitals", "sessions", "readings", "truncated",
        "totalReadings",
    }
    window_from = datetime.fromisoformat(body["window"]["from"])
    window_to = datetime.fromisoformat(body["window"]["to"])
    assert window_from == datetime(2026, 12, 31, 16, 0, tzinfo=UTC)
    assert window_from.utcoffset() == timedelta(0)
    assert window_to == datetime(2027, 1, 1, 15, 0, tzinfo=UTC)
    assert window_to.utcoffset() == timedelta(0)
    assert body["stats"] == {
        "critical": 0, "important": 0, "normal": 0, "background": 0,
        "total": 0,
    }
    for metric in body["vitals"].values():
        assert metric == {"min": None, "avg": None, "max": None}
    assert body["sessions"] == []
    assert body["readings"] == []
    assert body["truncated"] is False
    assert body["totalReadings"] == 0


def test_day_window_counts_vitals_sessions_order_and_isolation(pg):
    headers_a, patient_a = register_and_login(pg, "patient")
    _, patient_b = register_and_login(pg, "patient")
    window_from = datetime(2026, 12, 31, 16, 0, tzinfo=UTC)
    window_to = datetime(2027, 1, 1, 15, 0, tzinfo=UTC)

    s1_start = datetime(2026, 12, 31, 17, 0, tzinfo=UTC)
    s2_start = datetime(2026, 12, 31, 20, 0, tzinfo=UTC)
    s1 = add_session(pg, patient_a, s1_start)
    s2 = add_session(pg, patient_a, s2_start)

    add_reading(pg, s1, patient_a, 1,
                datetime(2026, 12, 31, 17, 0, 1, tzinfo=UTC),
                tier="Normal", spo2=97.5, heart_rate=63.0, hrv=42.0)
    add_reading(pg, s1, patient_a, 2,
                datetime(2026, 12, 31, 17, 0, 2, tzinfo=UTC),
                tier="Important", spo2=90.0, heart_rate=110.0, hrv=30.0)
    add_reading(pg, s2, patient_a, 3,
                datetime(2026, 12, 31, 20, 0, 1, tzinfo=UTC),
                tier="Background", spo2=98.0, heart_rate=60.0, hrv=45.0)
    add_reading(pg, s2, patient_a, 4,
                datetime(2026, 12, 31, 20, 0, 2, tzinfo=UTC),
                tier="Critical", spo2=84.0, heart_rate=127.0, hrv=23.0)

    # Out-of-window boundary rows and another patient's in-window row must
    # never count or appear.
    early_session = add_session(pg, patient_a, window_from - timedelta(hours=2))
    add_reading(pg, early_session, patient_a, 90,
                datetime(2026, 12, 31, 15, 59, 59, tzinfo=UTC),
                tier="Critical", spo2=80.0, heart_rate=130.0, hrv=20.0)
    add_reading(pg, s2, patient_a, 91, window_to,
                tier="Critical", spo2=81.0, heart_rate=129.0, hrv=21.0)
    b_session = add_session(pg, patient_b, window_from)
    add_reading(pg, b_session, patient_b, 92, window_from + timedelta(hours=1),
                tier="Critical", spo2=82.0, heart_rate=128.0, hrv=22.0)

    r = get_day(headers_a, DAY_FROM, DAY_TO)
    assert r.status_code == 200
    body = r.json()

    assert body["stats"] == {
        "critical": 1, "important": 1, "normal": 1, "background": 1,
        "total": 4,
    }
    assert body["vitals"]["spo2"] == {"min": 84.0, "avg": 92.4, "max": 98.0}
    assert body["vitals"]["heartRate"] == {
        "min": 60.0, "avg": 90.0, "max": 127.0,
    }
    assert body["vitals"]["hrv"] == {"min": 23.0, "avg": 35.0, "max": 45.0}

    sessions = body["sessions"]
    assert [entry["sessionId"] for entry in sessions] == [s1, s2]
    assert [entry["readings"] for entry in sessions] == [2, 2]
    assert [datetime.fromisoformat(entry["startedAt"]) for entry in sessions] == [
        s1_start, s2_start,
    ]
    assert all(entry["endedAt"] is None for entry in sessions)

    readings = body["readings"]
    assert [entry["seq"] for entry in readings] == [1, 2, 3, 4]
    assert all(set(entry) == DAY_READING_KEYS for entry in readings)
    assert [entry["sessionId"] for entry in readings] == [s1, s1, s2, s2]
    assert [datetime.fromisoformat(entry["ts"]) for entry in readings] == [
        datetime(2026, 12, 31, 17, 0, 1, tzinfo=UTC),
        datetime(2026, 12, 31, 17, 0, 2, tzinfo=UTC),
        datetime(2026, 12, 31, 20, 0, 1, tzinfo=UTC),
        datetime(2026, 12, 31, 20, 0, 2, tzinfo=UTC),
    ]
    assert body["truncated"] is False
    assert body["totalReadings"] == 4


def test_day_truncation_keeps_full_stats(pg, monkeypatch):
    headers, patient_id = register_and_login(pg, "patient")
    session_id = add_session(
        pg, patient_id, datetime(2026, 12, 31, 17, 0, tzinfo=UTC)
    )
    add_reading(pg, session_id, patient_id, 1,
                datetime(2026, 12, 31, 17, 0, 1, tzinfo=UTC),
                tier="Normal", spo2=97.0)
    add_reading(pg, session_id, patient_id, 2,
                datetime(2026, 12, 31, 17, 0, 2, tzinfo=UTC),
                tier="Normal", spo2=96.0)
    add_reading(pg, session_id, patient_id, 3,
                datetime(2026, 12, 31, 17, 0, 3, tzinfo=UTC),
                tier="Critical", spo2=84.0)

    monkeypatch.setattr("api.db.DAY_READINGS_LIMIT", 2)
    r = get_day(headers, DAY_FROM, DAY_TO)
    assert r.status_code == 200
    body = r.json()
    assert len(body["readings"]) == 2
    assert [entry["seq"] for entry in body["readings"]] == [1, 2]
    assert body["truncated"] is True
    assert body["totalReadings"] == 3
    assert body["stats"] == {
        "critical": 1, "important": 0, "normal": 2, "background": 0,
        "total": 3,
    }


def test_day_window_validation_422(pg):
    headers, _ = register_and_login(pg, "patient")
    cases = [
        ("2026-12-31T16:00:00Z", "2026-12-31T16:00:00Z"),
        ("2027-01-01T15:00:00Z", "2026-12-31T16:00:00Z"),
        ("2026-12-31T16:00:00Z", "2027-01-02T16:00:01Z"),
        ("2026-12-31T16:00:00", "2027-01-01T15:00:00Z"),
    ]
    for from_iso, to_iso in cases:
        r = get_day(headers, from_iso, to_iso)
        assert r.status_code == 422, (from_iso, to_iso)


def test_day_omitted_bounds_422(pg):
    headers, _ = register_and_login(pg, "patient")
    cases = [
        ({"to": DAY_TO}, {("query", "from")}),
        ({"from": DAY_FROM}, {("query", "to")}),
        ({}, {("query", "from"), ("query", "to")}),
    ]
    for params, missing in cases:
        r = client.get("/readings/day", params=params, headers=headers)
        assert r.status_code == 422, params
        detail = r.json()["detail"]
        locs = {tuple(item["loc"]) for item in detail if item["type"] == "missing"}
        assert locs == missing, params


def test_day_same_ts_orders_by_seq(pg):
    headers, patient_id = register_and_login(pg, "patient")
    session_id = add_session(
        pg, patient_id, datetime(2026, 12, 31, 17, 0, tzinfo=UTC)
    )
    ts = datetime(2026, 12, 31, 18, 0, tzinfo=UTC)
    # Insert seq 2 before seq 1 so physical order cannot mask a missing
    # seq tie-break for equal timestamps.
    add_reading(pg, session_id, patient_id, 2, ts, tier="Normal", spo2=96.0)
    add_reading(pg, session_id, patient_id, 1, ts, tier="Normal", spo2=97.0)

    r = get_day(headers, DAY_FROM, DAY_TO)
    assert r.status_code == 200
    body = r.json()
    assert [entry["seq"] for entry in body["readings"]] == [1, 2]
    assert body["stats"]["total"] == 2
    assert body["totalReadings"] == 2
