"""Unit tests for the ingest worker's MQTT callbacks and topic parsing — DB-free on purpose.

worker.py is written as a script (`python worker.py` from ingest/): its
`from db import ...` assumes the ingest directory is on sys.path, so this
module imports it the benchmark suite's way — insert the path, import
the module by top-level name. Nothing here touches Postgres:

  * on_message is exercised directly (it is what the network thread
    calls): only parse/validate/enqueue should happen, with the module's
    shared queue drained before AND after each test (autouse) so
    redeliveries from one test can never leak into the next.
  * on_connect needs only a fake client and a namespace-like reason
    code — a plain MagicMock's attributes are truthy, so the failure
    case uses a real SimpleNamespace (a MagicMock would exit too).
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from api.mqtt_auth import derive_password

INGEST_DIR = Path(__file__).resolve().parents[1] / "ingest"
if str(INGEST_DIR) not in sys.path:
    sys.path.insert(0, str(INGEST_DIR))

import worker as w

TOPIC_PATIENT = "00000000-0000-0000-0000-000000000002"
OTHER_PATIENT = "00000000-0000-0000-0000-000000000004"


@pytest.fixture(autouse=True)
def _drain_queue():
    """Empty the module-level queue before AND after each test — it is global."""
    while not w.q.empty():
        w.q.get_nowait()
    yield
    while not w.q.empty():
        w.q.get_nowait()


def message(topic: str, payload) -> SimpleNamespace:
    """A paho-shaped msg: only .topic and .payload(bytes) are ever touched."""
    return SimpleNamespace(topic=topic, payload=json.dumps(payload).encode())


READING_PAYLOAD = {
    "sessionId": "sess-unit",
    "patientId": TOPIC_PATIENT,
    "seq": 7,
    "publishedAt": 1000000000000,
    "spo2": 97.0,
    "heartRate": 62.0,
    "hrv": 42.0,
    "motion": 1.5,
    "tier": "Normal",
    "qos": 0,
}


def reading_topic(tier: str = "normal", patient: str = TOPIC_PATIENT) -> str:
    return f"patient/{patient}/sleep/{tier}"


def session_topic(event: str, patient: str = TOPIC_PATIENT) -> str:
    return f"patient/{patient}/session/{event}"


# ── to_dt ────────────────────────────────────────────────────────

def test_to_dt_converts_epoch_ms():
    """A fixed epoch (2001-09-09 01:46:40 UTC) survives the ms → s division."""
    assert w.to_dt(1_000_000_000_000) == datetime(2001, 9, 9, 1, 46, 40, tzinfo=UTC)


def test_to_dt_none_falls_back_to_now():
    """No timestamp in the payload means 'around now' — still UTC-aware."""
    before = datetime.now(UTC)
    got = w.to_dt(None)
    assert got.tzinfo is UTC
    assert abs((got - before).total_seconds()) < 60


# ── parse_topic ──────────────────────────────────────────────────

@pytest.mark.parametrize(
    ("topic", "expected"),
    [
        (f"patient/{TOPIC_PATIENT}/sleep/critical", (TOPIC_PATIENT, "sleep", "critical")),
        (f"patient/{TOPIC_PATIENT}/sleep/important", (TOPIC_PATIENT, "sleep", "important")),
        (f"patient/{TOPIC_PATIENT}/sleep/normal", (TOPIC_PATIENT, "sleep", "normal")),
        (f"patient/{TOPIC_PATIENT}/sleep/background", (TOPIC_PATIENT, "sleep", "background")),
        (f"patient/{TOPIC_PATIENT}/session/start", (TOPIC_PATIENT, "session", "start")),
        (f"patient/{TOPIC_PATIENT}/session/end", (TOPIC_PATIENT, "session", "end")),
        (f"patient/{TOPIC_PATIENT}/qos/ping", (TOPIC_PATIENT, "qos", "ping")),
        (f"patient/{TOPIC_PATIENT}/qos/pong", (TOPIC_PATIENT, "qos", "pong")),
        (f"patient/{TOPIC_PATIENT}/recommendation", (TOPIC_PATIENT, "recommendation", "")),
        (f"patient/{TOPIC_PATIENT.upper()}/sleep/normal", (TOPIC_PATIENT, "sleep", "normal")),
    ],
)
def test_parse_topic_maps_namespaced_topics(topic, expected):
    """Every patient-namespace branch maps to patient/channel/leaf."""
    parsed = w.parse_topic(topic)
    assert parsed is not None
    assert (parsed.patient_id, parsed.channel, parsed.leaf) == expected


@pytest.mark.parametrize(
    "topic",
    [
        "sleep/normal",
        "session/start",
        "patient//sleep/normal",
        "patient/x/sleep",
        "patient/x/unknown/leaf",
    ],
)
def test_parse_topic_rejects_legacy_or_malformed_topics(topic):
    assert w.parse_topic(topic) is None


# ── on_message: session lifecycle ────────────────────────────────

def test_session_start_enqueues_start_item():
    """session/start with an id becomes a start item carrying the topic patient."""
    w.on_message(MagicMock(), None, message(
        session_topic("start"),
        {"sessionId": "sess-42", "event": "start", "patientId": TOPIC_PATIENT,
         "startedAt": 1_000_000_000_000},
    ))
    item = w.q.get_nowait()
    assert item == {
        "kind": "session_start",
        "session_id": "sess-42",
        "patient_id": TOPIC_PATIENT,
        "started_at": datetime(2001, 9, 9, 1, 46, 40, tzinfo=UTC),
        "device_id": w.DEVICE_ID,  # omitted deviceId falls back to config
    }


def test_session_end_enqueues_end_item():
    """session/end carries the ended timestamp, topic patient and expected count."""
    w.on_message(MagicMock(), None, message(
        session_topic("end"),
        {"sessionId": "sess-42", "event": "end", "patientId": TOPIC_PATIENT,
         "endedAt": 1_000_000_000_000, "totalReadings": 500},
    ))
    item = w.q.get_nowait()
    assert item == {
        "kind": "session_end",
        "session_id": "sess-42",
        "patient_id": TOPIC_PATIENT,
        "ended_at": datetime(2001, 9, 9, 1, 46, 40, tzinfo=UTC),
        "expected": 500,
    }


def test_session_end_keeps_payload_device_id_when_present():
    w.on_message(MagicMock(), None, message(
        session_topic("end"),
        {"sessionId": "sess-42", "event": "end", "patientId": TOPIC_PATIENT,
         "deviceId": "watch-7", "endedAt": 1_000_000_000_000},
    ))
    item = w.q.get_nowait()
    assert item["device_id"] == "watch-7"


def test_session_event_without_id_is_ignored():
    """No sessionId → nothing enqueued, whatever the event says."""
    w.on_message(MagicMock(), None, message(
        session_topic("start"),
        {"event": "start", "patientId": TOPIC_PATIENT, "startedAt": 1_000_000_000_000},
    ))
    assert w.q.empty()


def test_unknown_session_event_is_dropped(caplog):
    """Events other than start/end drop with a warning."""
    with caplog.at_level(logging.WARNING, logger="ingest.worker"):
        w.on_message(MagicMock(), None, message(
            session_topic("restart"),
            {"sessionId": "sess-42", "event": "restart", "patientId": TOPIC_PATIENT},
        ))
    assert w.q.empty()
    assert any("session event" in r.getMessage() for r in caplog.records)


def test_session_payload_patient_mismatch_is_dropped(caplog):
    """A contradicting payload patientId never reaches the writer."""
    with caplog.at_level(logging.WARNING, logger="ingest.worker"):
        w.on_message(MagicMock(), None, message(
            session_topic("start"),
            {"sessionId": "sess-42", "patientId": OTHER_PATIENT,
             "startedAt": 1_000_000_000_000},
        ))
    assert w.q.empty()
    assert any("patientId" in r.getMessage() for r in caplog.records)


# ── on_message: readings ─────────────────────────────────────────

def test_reading_defaults_to_normal_tier_without_alert():
    """A payload omitting tier/qos is a Normal QoS-0 reading under the topic patient."""
    payload = dict(READING_PAYLOAD)
    del payload["tier"], payload["qos"]
    w.on_message(MagicMock(), None, message(reading_topic("normal"), payload))

    item = w.q.get_nowait()
    assert item["kind"] == "reading"
    assert item["patient_id"] == TOPIC_PATIENT
    assert "alert_row" not in item
    assert item["row"] == (
        "sess-unit", TOPIC_PATIENT, 7, 1000000000000,
        97.0, 62.0, 42.0, 1.5,
        "Normal", 0,
    )


def test_critical_reading_also_enqueues_alert_row():
    """Critical/Important tiers produce BOTH the reading and an alert row whose
    reason/topic/joined-payload let the dashboard explain the alert later."""
    payload = dict(READING_PAYLOAD) | {"tier": "Critical", "qos": 2,
                                       "reason": "SpO2 critically low"}
    topic = reading_topic("critical")
    w.on_message(MagicMock(), None, message(topic, payload))

    item = w.q.get_nowait()
    assert item["row"][1] == TOPIC_PATIENT
    assert item["row"][-2:] == ("Critical", 2)
    assert item["alert_row"] == (
        "sess-unit", TOPIC_PATIENT, 7, "Critical",
        97.0, 62.0, 42.0,
        "SpO2 critically low", topic, json.dumps(payload),
    )


def test_background_statistics_without_seq_are_skipped():
    """sleep/background without seq is a periodic statistic — not persisted.

    session_stats are computed from readings; draining the stats spam at
    the queue is what keeps the DB free of them.
    """
    w.on_message(MagicMock(), None, message(
        reading_topic("background"),
        {"sessionId": "sess-unit", "patientId": TOPIC_PATIENT, "avgSpo2": 97.1},
    ))
    assert w.q.empty()


def test_background_reading_with_seq_is_persisted():
    """A Background-tier reading published WITH seq is a real row."""
    payload = dict(READING_PAYLOAD) | {"tier": "Background", "qos": 0}
    w.on_message(MagicMock(), None, message(reading_topic("background"), payload))
    item = w.q.get_nowait()
    assert item["kind"] == "reading"
    assert item["row"][1] == TOPIC_PATIENT
    assert "alert_row" not in item  # Background never alerts


def test_reading_without_session_id_or_seq_is_dropped():
    """Vitals missing their identity keys never reach the DB writer."""
    no_sid = {k: v for k, v in READING_PAYLOAD.items() if k != "sessionId"}
    no_seq = {k: v for k, v in READING_PAYLOAD.items() if k != "seq"}
    w.on_message(MagicMock(), None, message(reading_topic(), no_sid))
    w.on_message(MagicMock(), None, message(reading_topic(), no_seq))
    assert w.q.empty()


def test_payload_patient_mismatch_is_dropped(caplog):
    """Topic patient wins only when the payload agrees; mismatch is dropped."""
    payload = dict(READING_PAYLOAD) | {"patientId": OTHER_PATIENT}
    with caplog.at_level(logging.WARNING, logger="ingest.worker"):
        w.on_message(MagicMock(), None, message(reading_topic(), payload))
    assert w.q.empty()
    msgs = [r.getMessage() for r in caplog.records]
    assert any(OTHER_PATIENT in msg and TOPIC_PATIENT in msg for msg in msgs)


def test_payload_patient_missing_is_dropped(caplog):
    """No payload patientId cannot be cross-checked → dropped."""
    payload = {k: v for k, v in READING_PAYLOAD.items() if k != "patientId"}
    with caplog.at_level(logging.WARNING, logger="ingest.worker"):
        w.on_message(MagicMock(), None, message(reading_topic(), payload))
    assert w.q.empty()
    assert any("patientId" in r.getMessage() for r in caplog.records)


def test_non_json_payload_is_dropped():
    """Garbage bytes on a subscribed topic are a warning, not a crash."""
    bad = SimpleNamespace(topic=reading_topic(), payload=b"{not json")
    w.on_message(MagicMock(), None, bad)
    assert w.q.empty()


@pytest.mark.parametrize(
    "topic",
    ["sleep/normal", "session/start", "patient//sleep/normal", "bogus"],
)
def test_unknown_or_legacy_topic_is_dropped_with_warning(topic, caplog):
    with caplog.at_level(logging.WARNING, logger="ingest.worker"):
        w.on_message(MagicMock(), None, message(topic, READING_PAYLOAD))
    assert w.q.empty()
    assert any("topic" in r.getMessage() for r in caplog.records)


def test_qos_and_recommendation_topics_are_ignored(caplog):
    """Known non-ingest namespaces are ignored silently."""
    with caplog.at_level(logging.WARNING, logger="ingest.worker"):
        w.on_message(MagicMock(), None, message(
            f"patient/{TOPIC_PATIENT}/qos/ping",
            {"patientId": TOPIC_PATIENT, "pingId": "p1", "qos": 1},
        ))
        w.on_message(MagicMock(), None, message(
            f"patient/{TOPIC_PATIENT}/recommendation",
            {"patientId": TOPIC_PATIENT},
        ))
    assert w.q.empty()
    assert not [r for r in caplog.records if r.name == "ingest.worker"]


# ── on_connect ───────────────────────────────────────────────────

def test_on_connect_subscribes_with_the_qos_split():
    """Success path: patient/+/sleep/# rides QoS 2, patient/+/session/# QoS 1."""
    client = MagicMock()
    reason = SimpleNamespace(is_failure=False)
    w.on_connect(client, None, None, reason)
    assert [c.args[0] for c in client.subscribe.call_args_list] == [
        "patient/+/sleep/#", "patient/+/session/#",
    ]
    assert [c.kwargs["qos"] for c in client.subscribe.call_args_list] == [2, 1]


def test_on_connect_refusal_exits_the_process():
    """A refused connection is fatal (systemd restarts it) — sys.exit(1)."""
    reason = SimpleNamespace(is_failure=True)
    with pytest.raises(SystemExit) as exc:
        w.on_connect(MagicMock(), None, None, reason)
    assert exc.value.code == 1


# ── MQTT credential selection ────────────────────────────────────

def test_resolve_mqtt_credentials_prefers_explicit_override():
    assert w.resolve_mqtt_credentials("sm-user", "sm-pass", "secret") == (
        "sm-user", "sm-pass",
    )
    assert w.resolve_mqtt_credentials("explicit", "", "secret") == ("explicit", "")


def test_resolve_mqtt_credentials_derives_ingest_service():
    secret = "unit-test-mqtt-auth-secret"
    assert w.resolve_mqtt_credentials("", "", secret) == (
        "svc-ingest", derive_password(secret, "svc-ingest"),
    )


@pytest.mark.parametrize("secret", ["", "   "])
def test_resolve_mqtt_credentials_is_none_without_secret(secret):
    assert w.resolve_mqtt_credentials("", "", secret) is None


# ── resolve_session_patient (DB-free stubs) ──────────────────────

def test_resolve_session_patient_registry_match_is_quiet(monkeypatch, caplog):
    monkeypatch.setattr(w, "user_exists", lambda conn, p: True)
    monkeypatch.setattr(w, "patient_for_device", lambda conn, d: TOPIC_PATIENT)
    cache: dict = {}
    warned: set = set()
    with caplog.at_level(logging.WARNING, logger="ingest.worker"):
        got = w.resolve_session_patient(
            object(), "sess-1", TOPIC_PATIENT, "watch-1", cache, warned,
        )
    assert got == TOPIC_PATIENT
    assert cache["sess-1"] == TOPIC_PATIENT
    assert not [r for r in caplog.records if r.name == "ingest.worker"]


def test_resolve_session_patient_registry_mismatch_keeps_topic_patient(
    monkeypatch, caplog,
):
    monkeypatch.setattr(w, "user_exists", lambda conn, p: True)
    monkeypatch.setattr(w, "patient_for_device", lambda conn, d: OTHER_PATIENT)
    cache: dict = {}
    warned: set = set()
    with caplog.at_level(logging.WARNING, logger="ingest.worker"):
        got = w.resolve_session_patient(
            object(), "sess-1", TOPIC_PATIENT, "watch-1", cache, warned,
        )
    assert got == TOPIC_PATIENT
    msgs = [r.getMessage() for r in caplog.records if r.name == "ingest.worker"]
    assert len(msgs) == 1
    assert "watch-1" in msgs[0]
    assert OTHER_PATIENT in msgs[0] and TOPIC_PATIENT in msgs[0]


def test_resolve_session_patient_unbound_keeps_topic_patient_once_per_device(
    monkeypatch, caplog,
):
    monkeypatch.setattr(w, "user_exists", lambda conn, p: True)
    monkeypatch.setattr(w, "patient_for_device", lambda conn, d: None)
    cache: dict = {}
    warned: set = set()
    with caplog.at_level(logging.WARNING, logger="ingest.worker"):
        first = w.resolve_session_patient(
            object(), "sess-a", TOPIC_PATIENT, "ghost", cache, warned,
        )
        second = w.resolve_session_patient(
            object(), "sess-b", TOPIC_PATIENT, "ghost", cache, warned,
        )
    assert first == second == TOPIC_PATIENT
    msgs = [r.getMessage() for r in caplog.records if r.name == "ingest.worker"]
    assert len(msgs) == 1  # once per device, not per session
    assert "ghost" in msgs[0] and TOPIC_PATIENT in msgs[0]


def test_resolve_session_patient_unknown_topic_patient_drops_session(
    monkeypatch, caplog,
):
    monkeypatch.setattr(w, "user_exists", lambda conn, p: False)

    def _should_not_query_registry(conn, device_id):
        raise AssertionError("registry lookup should not run for unknown patient")

    monkeypatch.setattr(w, "patient_for_device", _should_not_query_registry)
    cache: dict = {}
    warned: set = set()
    with caplog.at_level(logging.WARNING, logger="ingest.worker"):
        first = w.resolve_session_patient(
            object(), "sess-x", TOPIC_PATIENT, "watch-1", cache, warned,
        )
        second = w.resolve_session_patient(
            object(), "sess-x", TOPIC_PATIENT, "watch-1", cache, warned,
        )
    assert first is None and second is None
    assert cache["sess-x"] is None
    msgs = [r.getMessage() for r in caplog.records if r.name == "ingest.worker"]
    assert len(msgs) == 1
    assert TOPIC_PATIENT in msgs[0]
