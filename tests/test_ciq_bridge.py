"""Offline tests for the Connect IQ HTTPS→MQTT bridge (api/ciq.py).

No Postgres and no broker: the registry lookup and publish helper are
monkeypatched, while JWT decoding and publisher.tier_rules.classify run for
real. TestClient is used WITHOUT a context manager (repo convention) so the
FastAPI lifespan never touches Postgres.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from jose import jwt as jose_jwt

import api.ciq
import api.db
from api.config import JWT_SECRET
from api.main import app
from api.mqtt_auth import derive_password
from api.security import create_token

client = TestClient(app)

PATIENT_ID = "11111111-1111-4111-8111-111111111111"
OTHER_PATIENT_ID = "22222222-2222-4222-8222-222222222222"
DOCTOR_ID = "33333333-3333-4333-8333-333333333333"
ADMIN_ID = "44444444-4444-4444-8444-444444444444"
DEVICE_ID = "venu3-ciq-001"
SESSION_ID = "ciq-1798765432-12345-6789"


def mapped_session_id(raw_id: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "sleepmonitor-ciq:" + raw_id))


@pytest.fixture(autouse=True)
def _reset_rate_limit():
    api.ciq._last_accepted_at.clear()
    yield
    api.ciq._last_accepted_at.clear()


@pytest.fixture
def devices(monkeypatch):
    registry = {
        DEVICE_ID: {
            "device_id": DEVICE_ID,
            "patient_id": PATIENT_ID,
            "display_name": "Venu 3",
            "created_at": None,
        },
    }
    monkeypatch.setattr(
        api.ciq, "get_device", lambda device_id: registry.get(device_id)
    )
    return registry


@pytest.fixture
def published(monkeypatch):
    sent: list[dict] = []

    def fake_publish(patient_id, topic, payload, qos):
        sent.append({
            "patient_id": patient_id,
            "topic": topic,
            "payload": payload,
            "qos": qos,
        })

    monkeypatch.setattr(api.ciq, "publish_mqtt", fake_publish)
    return sent


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(api.ciq, "_now", lambda: now[0])
    return now


def patient_token(role: str = "patient", user_id: str = PATIENT_ID) -> str:
    return create_token(user_id, role)


def reading_body(**overrides) -> dict:
    body = {
        "sessionId": SESSION_ID,
        "deviceId": DEVICE_ID,
        "seq": 1,
        "elapsedSec": 60,
        "spo2": 96.0,
        "hr": 62.4,
        "hrv": 48.3,
        "motion": 0.12,
        "event": "unlabeled",
    }
    body.update(overrides)
    return body


def session_body(**overrides) -> dict:
    body = {
        "sessionId": SESSION_ID,
        "deviceId": DEVICE_ID,
        "event": "start",
    }
    body.update(overrides)
    return body


def post_reading(body=None, headers=None):
    return client.post(
        "/ciq/reading",
        json=reading_body() if body is None else body,
        headers=headers or {},
    )


def post_session(body=None, headers=None):
    return client.post(
        "/ciq/session",
        json=session_body() if body is None else body,
        headers=headers or {},
    )


# ── Validation (422) ────────────────────────────────────────────

@pytest.mark.parametrize(
    "field,value",
    [
        ("sessionId", ""),
        ("sessionId", None),
        ("sessionId", "   "),
        ("sessionId", "s" * 81),
        ("deviceId", ""),
        ("seq", 0),
        ("seq", -3),
        ("elapsedSec", -1),
        ("spo2", -0.1),
        ("spo2", 100.1),
        ("hr", 0),
        ("hr", -5),
        ("hrv", -1),
        ("motion", -0.01),
        ("event", "apnea"),
        ("event", "start"),
    ],
)
def test_reading_invalid_field_422(devices, published, field, value):
    body = reading_body(token=patient_token())
    body[field] = value
    r = post_reading(body)
    assert r.status_code == 422
    assert published == []


@pytest.mark.parametrize(
    "missing",
    ["sessionId", "deviceId", "seq", "elapsedSec", "spo2", "hr", "hrv",
     "motion", "event"],
)
def test_reading_missing_field_422(devices, published, missing):
    body = reading_body(token=patient_token())
    body.pop(missing)
    r = post_reading(body)
    assert r.status_code == 422
    assert published == []


@pytest.mark.parametrize(
    "overrides",
    [
        {"event": "pause"},
        {"event": None},
        {"totalReadings": -1},
        {"sessionId": ""},
        {"sessionId": "s" * 81},
        {"sessionId": "   "},
    ],
)
def test_session_invalid_field_422(devices, published, overrides):
    body = session_body(token=patient_token())
    body.update(overrides)
    r = post_session(body)
    assert r.status_code == 422
    assert published == []


@pytest.mark.parametrize("missing", ["sessionId", "deviceId", "event"])
def test_session_missing_field_422(devices, published, missing):
    body = session_body(token=patient_token())
    body.pop(missing)
    r = post_session(body)
    assert r.status_code == 422
    assert published == []


# ── Content-Type tolerance ──────────────────────────────────────
# The watch cannot set custom headers, so makeWebRequest labels its JSON body
# application/x-www-form-urlencoded; the bridge must parse the body regardless.

WATCH_CONTENT_TYPES = [
    pytest.param({}, id="no-content-type"),
    pytest.param(
        {"Content-Type": "application/x-www-form-urlencoded"}, id="urlencoded"
    ),
]


@pytest.mark.parametrize("headers", WATCH_CONTENT_TYPES)
def test_reading_accepts_json_body_regardless_of_content_type(
    devices, published, headers
):
    body = reading_body(token=patient_token())
    r = client.post("/ciq/reading", content=json.dumps(body), headers=headers)
    assert r.status_code == 200
    assert r.json() == {"ok": True, "tier": "Normal", "qos": 0}
    assert len(published) == 1
    assert published[0]["payload"]["sessionId"] == mapped_session_id(SESSION_ID)


@pytest.mark.parametrize("headers", WATCH_CONTENT_TYPES)
def test_session_accepts_json_body_regardless_of_content_type(
    devices, published, headers
):
    body = session_body(token=patient_token())
    r = client.post("/ciq/session", content=json.dumps(body), headers=headers)
    assert r.status_code == 200
    assert r.json() == {"ok": True, "event": "start", "qos": 1}
    assert len(published) == 1
    assert published[0]["topic"] == f"patient/{PATIENT_ID}/session/start"


@pytest.mark.parametrize("path", ["/ciq/reading", "/ciq/session"])
@pytest.mark.parametrize("headers", WATCH_CONTENT_TYPES)
@pytest.mark.parametrize(
    "content", [b'{"sessionId":', b"", b"[]"], ids=["truncated", "empty", "array"]
)
def test_unparseable_or_non_object_json_422(
    devices, published, path, headers, content
):
    r = client.post(path, content=content, headers=headers)
    assert r.status_code == 422
    assert published == []


@pytest.mark.parametrize("headers", WATCH_CONTENT_TYPES)
def test_reading_missing_field_422_with_watch_content_types(
    devices, published, headers
):
    body = reading_body(token=patient_token())
    body.pop("seq")
    r = client.post("/ciq/reading", content=json.dumps(body), headers=headers)
    assert r.status_code == 422
    assert published == []


@pytest.mark.parametrize("headers", WATCH_CONTENT_TYPES)
def test_session_missing_field_422_with_watch_content_types(
    devices, published, headers
):
    body = session_body(token=patient_token())
    body.pop("deviceId")
    r = client.post("/ciq/session", content=json.dumps(body), headers=headers)
    assert r.status_code == 422
    assert published == []


# ── Auth (401 / 403 role) ───────────────────────────────────────

def test_missing_token_401(devices, published):
    r = post_reading()
    assert r.status_code == 401
    assert "Bearer" in r.json()["detail"]
    assert published == []


def test_empty_body_token_without_header_401(devices, published):
    r = post_reading(reading_body(token=""))
    assert r.status_code == 401
    assert published == []


@pytest.mark.parametrize("via", ["body", "header"])
def test_invalid_token_401(devices, published, via):
    if via == "body":
        r = post_reading(reading_body(token="not-a-jwt"))
    else:
        r = post_reading(headers={"Authorization": "Bearer not-a-jwt"})
    assert r.status_code == 401
    assert r.json()["detail"] == "Invalid or expired token"
    assert published == []


def test_malformed_authorization_header_401(devices, published):
    r = post_reading(headers={"Authorization": "Token abc123"})
    assert r.status_code == 401
    assert r.json()["detail"] == "Authorization: Bearer <token> header required"
    assert published == []


def test_expired_and_forged_tokens_401(devices, published):
    now = int(datetime.now(UTC).timestamp())
    expired = jose_jwt.encode(
        {"sub": PATIENT_ID, "role": "patient", "iat": now - 7200, "exp": now - 60},
        JWT_SECRET,
        algorithm="HS256",
    )
    forged = jose_jwt.encode(
        {"sub": PATIENT_ID, "role": "patient", "iat": now, "exp": now + 3600},
        "an-entirely-different-secret",
        algorithm="HS256",
    )
    for token in (expired, forged):
        r = post_reading(reading_body(token=token))
        assert r.status_code == 401
        assert r.json()["detail"] == "Invalid or expired token"
    assert published == []


@pytest.mark.parametrize(
    "role,user_id,via",
    [
        ("doctor", DOCTOR_ID, "body"),
        ("admin", ADMIN_ID, "header"),
    ],
)
def test_wrong_role_403(devices, published, role, user_id, via):
    token = patient_token(role, user_id)
    if via == "body":
        r = post_reading(reading_body(token=token))
    else:
        r = post_reading(headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 403
    assert published == []


def test_header_bearer_accepted_for_non_watch_clients(devices, published):
    token = patient_token()
    r = post_reading(reading_body(), headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200
    assert len(published) == 1


# ── Device tokens (new pairing flow) ────────────────────────────

DEVICE_TOKEN = "smon_ciq_v1_" + "A" * 43


@pytest.fixture
def device_tokens(monkeypatch):
    tokens = {
        hashlib.sha256(DEVICE_TOKEN.encode()).hexdigest(): {
            "device_id": DEVICE_ID,
            "patient_id": PATIENT_ID,
        },
    }
    monkeypatch.setattr(
        api.ciq,
        "lookup_ciq_device_token",
        lambda token_hash: tokens.get(token_hash),
    )
    return tokens


def test_device_token_accepted_for_reading_and_session(
    devices, published, device_tokens
):
    reading = post_reading(reading_body(token=DEVICE_TOKEN, seq=1))
    assert reading.status_code == 200
    assert reading.json() == {"ok": True, "tier": "Normal", "qos": 0}
    assert published[0]["patient_id"] == PATIENT_ID
    assert published[0]["payload"]["deviceId"] == DEVICE_ID

    session = post_session(session_body(token=DEVICE_TOKEN))
    assert session.status_code == 200
    assert session.json() == {"ok": True, "event": "start", "qos": 1}
    assert published[1]["patient_id"] == PATIENT_ID
    assert published[1]["topic"] == f"patient/{PATIENT_ID}/session/start"


def test_device_token_bearer_header_accepted(
    devices, published, device_tokens
):
    r = post_reading(
        reading_body(), headers={"Authorization": f"Bearer {DEVICE_TOKEN}"}
    )
    assert r.status_code == 200
    assert len(published) == 1


def test_device_token_device_id_mismatch_403(
    devices, published, device_tokens
):
    r = post_reading(
        reading_body(token=DEVICE_TOKEN, deviceId="other-watch")
    )
    assert r.status_code == 403
    assert published == []
    s = post_session(
        session_body(token=DEVICE_TOKEN, deviceId="other-watch")
    )
    assert s.status_code == 403
    assert published == []


def test_device_token_invalid_or_revoked_401(
    devices, published, device_tokens
):
    bad = post_reading(reading_body(token="smon_ciq_v1_" + "B" * 43))
    assert bad.status_code == 401
    assert bad.json()["detail"] == "Invalid or expired token"
    device_tokens.clear()
    revoked = post_reading(reading_body(token=DEVICE_TOKEN))
    assert revoked.status_code == 401
    session = post_session(session_body(token=DEVICE_TOKEN))
    assert session.status_code == 401
    assert published == []


def test_device_token_rejected_by_non_ciq_endpoints(device_tokens):
    headers = {"Authorization": f"Bearer {DEVICE_TOKEN}"}
    for path in ("/devices", "/garmin/status", "/patients", "/auth/verify"):
        r = client.get(path, headers=headers)
        assert r.status_code == 401


def test_device_token_revoked_in_db_401(pg, monkeypatch):
    email = pg.unique_email("ciq-revoke")
    user = api.db.create_user(email, "Revoke Patient", "patient", "")
    assert user is not None
    patient_id = str(user["user_id"])
    device_id = f"ciq-{uuid.uuid4()}"
    token = "smon_ciq_v1_" + "C" * 43
    api.db.bind_device(patient_id, device_id, "Connect IQ")
    sent: list[dict] = []
    monkeypatch.setattr(
        api.ciq,
        "publish_mqtt",
        lambda patient, topic, payload, qos: sent.append({"topic": topic}),
    )
    try:
        api.db.insert_ciq_device_token(api.db.sha256_hex(token), device_id)
        body = reading_body(token=token, deviceId=device_id)
        assert post_reading(body).status_code == 200
        assert len(sent) == 1
        pg.execute(
            "UPDATE ciq_device_tokens SET revoked_at = NOW() "
            "WHERE device_id = %s",
            (device_id,),
        )
        assert post_reading(body).status_code == 401
        session = post_session(
            session_body(token=token, deviceId=device_id)
        )
        assert session.status_code == 401
        assert len(sent) == 1
    finally:
        pg.execute("DELETE FROM devices WHERE device_id = %s", (device_id,))


# ── Device binding (403) ────────────────────────────────────────

def test_unknown_device_403_and_not_created(devices, published):
    r = post_reading(reading_body(token=patient_token(), deviceId="unregistered-watch"))
    assert r.status_code == 403
    assert r.json()["detail"] == "Device is not bound to this patient"
    assert published == []
    assert "unregistered-watch" not in devices


def test_device_bound_to_another_patient_403(devices, published):
    devices[DEVICE_ID]["patient_id"] = OTHER_PATIENT_ID
    r = post_reading(reading_body(token=patient_token()))
    assert r.status_code == 403
    assert r.json()["detail"] == "Device is not bound to this patient"
    assert published == []
    assert devices[DEVICE_ID]["patient_id"] == OTHER_PATIENT_ID


# ── Rate limit (429) ────────────────────────────────────────────

def test_rate_limit_429_inside_window_recovers_at_boundary(devices, published, clock):
    assert post_reading(reading_body(token=patient_token(), seq=1)).status_code == 200
    clock[0] = 1000.0 + 54.9
    second = post_reading(reading_body(token=patient_token(), seq=2))
    assert second.status_code == 429
    assert "Rate limit" in second.json()["detail"]
    assert len(published) == 1
    clock[0] = 1000.0 + 55.0
    third = post_reading(reading_body(token=patient_token(), seq=3))
    assert third.status_code == 200
    assert len(published) == 2


def test_rate_limit_is_per_device(devices, published, clock):
    devices["venu3-ciq-002"] = {
        "device_id": "venu3-ciq-002",
        "patient_id": PATIENT_ID,
        "display_name": "Venu 3 #2",
        "created_at": None,
    }
    assert post_reading(reading_body(token=patient_token())).status_code == 200
    second = post_reading(
        reading_body(token=patient_token(), deviceId="venu3-ciq-002")
    )
    assert second.status_code == 200
    assert len(published) == 2


def test_broker_failure_503_does_not_consume_rate_limit(devices, monkeypatch, clock):
    sent: list[str] = []
    attempts = {"n": 0}

    def flaky(patient_id, topic, payload, qos):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise OSError("broker down")
        sent.append(topic)

    monkeypatch.setattr(api.ciq, "publish_mqtt", flaky)

    first = post_reading(reading_body(token=patient_token(), seq=1))
    assert first.status_code == 503
    assert "broker" in first.json()["detail"].lower()
    assert sent == []

    retry = post_reading(reading_body(token=patient_token(), seq=1))
    assert retry.status_code == 200
    assert len(sent) == 1
    assert client.get("/auth/health").status_code == 200


def test_session_broker_failure_503(devices, monkeypatch):
    def fail(*args, **kwargs):
        raise OSError("broker down")

    monkeypatch.setattr(api.ciq, "publish_mqtt", fail)
    r = post_session(session_body(token=patient_token()))
    assert r.status_code == 503


# ── Tier mapping + publish contract ─────────────────────────────

@pytest.mark.parametrize(
    "spo2,hr,hrv,motion,expected_tier,expected_qos",
    [
        (88.0, 62.4, 48.3, 0.12, "Critical", 2),
        (92.0, 62.4, 48.3, 0.12, "Important", 1),
        (96.0, 62.4, 15.0, 0.12, "Important", 1),
        (96.0, 62.4, 48.3, 0.12, "Normal", 0),
    ],
    ids=["spo2-critical", "spo2-borderline", "hrv-low", "normal"],
)
def test_tier_mapping_topic_qos_and_payload(
    devices, published, spo2, hr, hrv, motion, expected_tier, expected_qos
):
    tier, reason, qos = api.ciq.classify(spo2, hr, hrv, motion)
    assert (tier, qos) == (expected_tier, expected_qos)

    body = reading_body(
        token=patient_token(), seq=7, spo2=spo2, hr=hr, hrv=hrv, motion=motion
    )
    r = post_reading(body)
    assert r.status_code == 200
    assert r.json() == {"ok": True, "tier": tier, "qos": qos}

    assert len(published) == 1
    entry = published[0]
    topic = f"patient/{PATIENT_ID}/sleep/{tier.lower()}"
    assert entry["patient_id"] == PATIENT_ID
    assert entry["topic"] == topic
    assert entry["qos"] == qos == expected_qos

    payload = entry["payload"]
    assert set(payload) == {
        "sessionId", "patientId", "deviceId", "seq", "publishedAt", "tier",
        "spo2", "heartRate", "hrv", "motion", "timestamp", "reason", "qos",
        "topic",
    }
    assert payload["sessionId"] == mapped_session_id(SESSION_ID)
    assert uuid.UUID(payload["sessionId"]).version == 5
    assert payload["patientId"] == PATIENT_ID
    assert payload["deviceId"] == DEVICE_ID
    assert payload["seq"] == 7
    assert isinstance(payload["publishedAt"], int) and payload["publishedAt"] > 0
    assert payload["tier"] == tier
    assert payload["spo2"] == round(spo2, 1)
    assert payload["heartRate"] == round(hr, 1)
    assert payload["hrv"] == round(hrv, 1)
    assert payload["motion"] == round(motion, 2)
    assert re.fullmatch(r"\d{2}:\d{2} (AM|PM)", payload["timestamp"])
    assert payload["reason"] == reason
    assert payload["qos"] == qos
    assert payload["topic"] == topic


def test_reading_payload_rounds_values(devices, published):
    body = reading_body(
        token=patient_token(), spo2=96.04, hr=62.36, hrv=48.34, motion=0.126
    )
    r = post_reading(body)
    assert r.status_code == 200
    payload = published[0]["payload"]
    assert payload["spo2"] == 96.0
    assert payload["heartRate"] == 62.4
    assert payload["hrv"] == 48.3
    assert payload["motion"] == 0.13


# ── Session start/end ───────────────────────────────────────────

def test_session_start_publishes_expected_payload(devices, published):
    r = post_session(session_body(token=patient_token()))
    assert r.status_code == 200
    assert r.json() == {"ok": True, "event": "start", "qos": 1}

    assert len(published) == 1
    entry = published[0]
    assert entry["patient_id"] == PATIENT_ID
    assert entry["topic"] == f"patient/{PATIENT_ID}/session/start"
    assert entry["qos"] == 1
    payload = entry["payload"]
    assert set(payload) == {
        "sessionId", "event", "patientId", "deviceId", "startedAt"
    }
    assert payload["sessionId"] == mapped_session_id(SESSION_ID)
    assert payload["event"] == "start"
    assert payload["patientId"] == PATIENT_ID
    assert payload["deviceId"] == DEVICE_ID
    assert isinstance(payload["startedAt"], int) and payload["startedAt"] > 0


def test_session_end_publishes_total_and_reason_when_given(devices, published):
    body = session_body(
        token=patient_token(),
        event="end",
        totalReadings=12,
        reason="clean shutdown",
    )
    r = post_session(body)
    assert r.status_code == 200
    assert r.json() == {"ok": True, "event": "end", "qos": 1}

    assert len(published) == 1
    entry = published[0]
    assert entry["patient_id"] == PATIENT_ID
    assert entry["topic"] == f"patient/{PATIENT_ID}/session/end"
    assert entry["qos"] == 1
    payload = entry["payload"]
    assert set(payload) == {
        "sessionId", "event", "patientId", "deviceId", "endedAt",
        "totalReadings", "reason",
    }
    assert payload["event"] == "end"
    assert payload["totalReadings"] == 12
    assert payload["reason"] == "clean shutdown"
    assert isinstance(payload["endedAt"], int) and payload["endedAt"] > 0


def test_session_end_omits_optional_fields_when_absent(devices, published):
    r = post_session(session_body(token=patient_token(), event="end"))
    assert r.status_code == 200
    payload = published[0]["payload"]
    assert set(payload) == {
        "sessionId", "event", "patientId", "deviceId", "endedAt"
    }


def test_session_id_maps_to_shared_deterministic_uuid5(devices, published):
    assert post_reading(reading_body(token=patient_token(), seq=1)).status_code == 200
    api.ciq._last_accepted_at.clear()
    assert post_session(session_body(token=patient_token())).status_code == 200
    assert post_session(
        session_body(token=patient_token(), event="end")
    ).status_code == 200
    assert post_reading(reading_body(token=patient_token(), seq=2)).status_code == 200

    ids = [entry["payload"]["sessionId"] for entry in published]
    assert len(ids) == 4
    expected = mapped_session_id(SESSION_ID)
    assert set(ids) == {expected}
    parsed = uuid.UUID(expected)
    assert parsed.version == 5
    assert str(parsed) == expected


def test_session_id_different_raw_ids_map_to_different_uuids(devices, published):
    other = "ciq-1798765433-12345-9999"
    assert post_reading(reading_body(token=patient_token(), seq=1)).status_code == 200
    api.ciq._last_accepted_at.clear()
    assert post_reading(
        reading_body(token=patient_token(), seq=1, sessionId=other)
    ).status_code == 200
    api.ciq._last_accepted_at.clear()
    assert post_reading(
        reading_body(token=patient_token(), seq=2, sessionId="s" * 80)
    ).status_code == 200

    ids = [entry["payload"]["sessionId"] for entry in published]
    assert len(ids) == 3
    assert len(set(ids)) == 3
    assert ids[0] == mapped_session_id(SESSION_ID)
    assert ids[1] == mapped_session_id(other)
    assert ids[2] == mapped_session_id("s" * 80)


def test_session_auth_role_and_device_gates(devices, published):
    assert post_session(session_body()).status_code == 401
    bad_role = post_session(
        session_body(token=patient_token("doctor", DOCTOR_ID))
    )
    assert bad_role.status_code == 403
    unbound = post_session(
        session_body(token=patient_token(), deviceId="other-watch")
    )
    assert unbound.status_code == 403
    assert published == []


# ── MQTT helper (no broker) ─────────────────────────────────────

def test_resolve_mqtt_credentials_precedence(monkeypatch):
    for key in ("MQTT_USER", "MQTT_PASSWORD", "MQTT_AUTH_SECRET"):
        monkeypatch.delenv(key, raising=False)
    assert api.ciq._resolve_mqtt_credentials(PATIENT_ID) is None

    secret = "s" * 32
    monkeypatch.setenv("MQTT_AUTH_SECRET", secret)
    username = f"p-{PATIENT_ID}"
    assert api.ciq._resolve_mqtt_credentials(PATIENT_ID) == (
        username,
        derive_password(secret, username),
    )

    monkeypatch.setenv("MQTT_USER", "explicit")
    monkeypatch.setenv("MQTT_PASSWORD", "explicit-pass")
    assert api.ciq._resolve_mqtt_credentials(PATIENT_ID) == (
        "explicit",
        "explicit-pass",
    )


class _FakeInfo:
    def __init__(self, published: bool = True):
        self.timeout = None
        self._published = published

    def wait_for_publish(self, timeout=None):
        self.timeout = timeout

    def is_published(self):
        return self._published


class _FakeMqttClient:
    def __init__(self):
        self.info = _FakeInfo()
        self.credentials = None
        self.connection = None
        self.published = []
        self.events = []

    def username_pw_set(self, username, password=None):
        self.credentials = (username, password)

    def connect(self, host, port, keepalive=60):
        self.connection = (host, port, keepalive)

    def loop_start(self):
        self.events.append("loop_start")

    def loop_stop(self):
        self.events.append("loop_stop")

    def publish(self, topic, payload=None, qos=0, retain=False):
        self.published.append((topic, payload, qos))
        return self.info

    def disconnect(self):
        self.events.append("disconnect")


def test_publish_mqtt_serializes_and_uses_env_defaults(monkeypatch):
    for key in ("MQTT_HOST", "MQTT_PORT", "MQTT_USER", "MQTT_PASSWORD",
                "MQTT_AUTH_SECRET"):
        monkeypatch.delenv(key, raising=False)
    fake = _FakeMqttClient()
    monkeypatch.setattr(api.ciq.mqtt, "Client", lambda *args, **kwargs: fake)

    api.ciq.publish_mqtt(PATIENT_ID, "patient/p/sleep/normal", {"k": "v"}, qos=0)

    assert fake.connection == ("localhost", 1883, 30)
    assert fake.credentials is None
    assert fake.published == [("patient/p/sleep/normal", '{"k": "v"}', 0)]
    assert fake.info.timeout == 5
    assert fake.events == ["loop_start", "loop_stop", "disconnect"]


def test_publish_mqtt_raises_when_message_not_published(monkeypatch):
    fake = _FakeMqttClient()
    fake.info = _FakeInfo(published=False)
    monkeypatch.setattr(api.ciq.mqtt, "Client", lambda *args, **kwargs: fake)

    with pytest.raises(TimeoutError):
        api.ciq.publish_mqtt(PATIENT_ID, "patient/p/session/start", {}, qos=1)
    assert fake.events == ["loop_start", "loop_stop", "disconnect"]
