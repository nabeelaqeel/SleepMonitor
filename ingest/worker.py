"""Sleep Monitor — PostgreSQL ingest worker.

Bridges MQTT and Postgres: subscribes to the namespaced patient topics and
persists readings/alerts into the database.

Design notes
------------
* The **publisher owns the session lifecycle** — it emits session/start
  and session/end (with an MQTT Last Will as a crash fallback). This
  worker never invents or ends a session on its own; on shutdown it
  simply flushes what it has and leaves the session open for the broker
  to redeliver.
* MQTT runs on Paho's network thread and only *enqueues* messages;
  the main thread is the single writer to Postgres (no DB locking).
* MQTTv5 persistent session (clean_start=False + SessionExpiryInterval)
  means the broker queues QoS 1/2 messages while the worker is down.
* Reads/inserts are idempotent on (session_id, seq), so redelivery and
  restarts are safe.
* Attribution: the topic's `patient/<uuid>/...` namespace is authoritative.
  The payload patientId must match or the message is dropped; the device
  registry is only cross-checked (mismatched or unbound devices warn while
  the topic patient still wins).
"""

from __future__ import annotations

import json
import logging
import os
import queue
import re
import signal
import sys
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import paho.mqtt.client as mqtt
from db import (
    connect,
    ensure_registry,
    finalize_session,
    insert_alerts,
    insert_readings,
    patient_for_device,
    upsert_session,
    user_exists,
)
from dotenv import load_dotenv
from paho.mqtt.packettypes import PacketTypes
from paho.mqtt.properties import Properties

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.append(str(_REPO_ROOT))

from api.mqtt_auth import credentials_for_service

load_dotenv(".env.development")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s — %(message)s",
    datefmt="%Y-%m-%dT%H:%M:%S",
)
log = logging.getLogger("ingest.worker")

# ── Config ────────────────────────────────────────────────────
MQTT_HOST        = os.getenv("MQTT_HOST", "localhost")
MQTT_PORT        = int(os.getenv("MQTT_PORT", "1883"))
MQTT_USER        = os.getenv("MQTT_USER", "")
MQTT_PASSWORD    = os.getenv("MQTT_PASSWORD", "")
MQTT_AUTH_SECRET = os.getenv("MQTT_AUTH_SECRET", "").strip()
CLIENT_ID        = os.getenv("INGEST_CLIENT_ID", "sleep-ingest-001")
SESSION_EXPIRY   = int(os.getenv("SESSION_EXPIRY", "3600"))
FLUSH_INTERVAL   = float(os.getenv("FLUSH_INTERVAL", "1.0"))
FLUSH_MAX        = int(os.getenv("FLUSH_MAX", "50"))

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql://sleep_user:changeme@localhost:5432/sleep_monitor",
)
DEVICE_ID = os.getenv("DEVICE_ID", "sleepband-001")

# ── State ─────────────────────────────────────────────────────
q = queue.Queue()
_stop = threading.Event()
_seq = 0  # running counter for logging only


@dataclass(frozen=True)
class ParsedTopic:
    patient_id: str
    channel: str
    leaf: str


_NAMESPACED_TOPIC_RE = re.compile(r"^patient/([^/]+)/(sleep|session|qos)/(.+)$")
_RECOMMENDATION_TOPIC_RE = re.compile(r"^patient/([^/]+)/recommendation$")


def parse_topic(topic: str) -> ParsedTopic | None:
    """Parse `patient/<uuid>/<channel>[/<leaf>]`; None when outside the namespace."""
    match = _NAMESPACED_TOPIC_RE.match(topic)
    if match:
        return ParsedTopic(match.group(1).lower(), match.group(2), match.group(3))
    match = _RECOMMENDATION_TOPIC_RE.match(topic)
    if match:
        return ParsedTopic(match.group(1).lower(), "recommendation", "")
    return None


def resolve_mqtt_credentials(
    user: str, password: str, secret: str
) -> tuple[str, str] | None:
    """Explicit MQTT_USER/MQTT_PASSWORD wins; otherwise derive svc-ingest; unset secret → anonymous."""
    if user:
        return user, password
    creds = credentials_for_service("ingest", secret.strip() or None)
    if creds is None:
        return None
    return creds["username"], creds["password"]


def to_dt(ms) -> datetime:
    """Epoch milliseconds to an aware UTC datetime; None (payload with no timestamp) falls back to 'now'."""
    if ms is None:
        return datetime.now(UTC)
    return datetime.fromtimestamp(ms / 1000.0, tz=UTC)


# ── MQTT callbacks (network thread — enqueue only) ────────────

def on_connect(client, userdata, connect_flags, reason_code, properties=None):
    """MQTT connect callback (CallbackAPI v2): refuse-on-failure exits the process; on success subscribe to the namespaced sleep (QoS 2) and session (QoS 1) topics."""
    if reason_code.is_failure:
        log.error("Connection refused — %s", reason_code)
        sys.exit(1)
    log.info("Connected to broker %s:%d", MQTT_HOST, MQTT_PORT)
    client.subscribe("patient/+/sleep/#", qos=2)
    client.subscribe("patient/+/session/#", qos=1)
    log.info("Subscribed: patient/+/sleep/# (QoS 2), patient/+/session/# (QoS 1)")


def on_message(client, userdata, msg):
    """Network-thread callback: parse the namespaced topic, validate the payload identity and enqueue work only. Session topics yield start/end items; sleep topics are persisted readings (+ alert rows for Critical/Important tiers); seq-less sleep/background statistics are skipped."""
    topic = msg.topic
    parsed = parse_topic(topic)
    if parsed is None:
        log.warning("Unknown/malformed topic %s — dropped", topic)
        return
    if parsed.channel not in ("sleep", "session"):
        return
    patient_id = parsed.patient_id

    try:
        data = json.loads(msg.payload.decode())
    except (ValueError, UnicodeDecodeError):
        log.warning("Non-JSON payload on %s — dropped", topic)
        return
    if not isinstance(data, dict):
        log.warning("Non-object JSON payload on %s — dropped", topic)
        return

    payload_patient = data.get("patientId")
    if not isinstance(payload_patient, str) or payload_patient.strip().lower() != patient_id:
        log.warning(
            "Payload patientId %r contradicts topic patient %s on %s — dropped",
            payload_patient, patient_id, topic,
        )
        return

    # ── Session lifecycle ─────────────────────────────────────
    if parsed.channel == "session":
        sid = data.get("sessionId")
        if not sid:
            return
        if parsed.leaf == "start":
            q.put({
                "kind":       "session_start",
                "session_id": sid,
                "patient_id": patient_id,
                "started_at": to_dt(data.get("startedAt")),
                "device_id":  data.get("deviceId", DEVICE_ID),
            })
        elif parsed.leaf == "end":
            end_item = {
                "kind":       "session_end",
                "session_id": sid,
                "patient_id": patient_id,
                "ended_at":   to_dt(data.get("endedAt")),
                "expected":   data.get("totalReadings"),
            }
            # Only present when the payload carries it — the Last-Will
            # recovery path otherwise resolves via the DEVICE_ID config.
            if data.get("deviceId"):
                end_item["device_id"] = data["deviceId"]
            q.put(end_item)
        else:
            log.warning("Unknown session event on %s — dropped", topic)
        return

    # ── sleep/background now carries two message types: Background-tier
    #    readings (out-of-band values, published WITH seq) and periodic
    #    statistics (no seq). Persist the readings; skip the statistics —
    #    session_stats are computed from readings. ───────────────────
    if parsed.leaf == "background" and data.get("seq") is None:
        return

    sid = data.get("sessionId")
    seq = data.get("seq")
    if sid is None or seq is None:
        log.warning("Reading without sessionId/seq on %s — dropped", topic)
        return

    tier = data.get("tier", "Normal")
    reading = (
        sid, patient_id, int(seq), data.get("publishedAt"),
        data.get("spo2"), data.get("heartRate"), data.get("hrv"), data.get("motion"),
        tier, data.get("qos", 0),
    )

    item = {
        "kind":       "reading",
        "row":        reading,
        "session_id": sid,
        "patient_id": patient_id,
        "device_id":  data.get("deviceId", DEVICE_ID),
    }
    if tier in ("Critical", "Important"):
        item["alert_row"] = (
            sid, patient_id, int(seq), tier,
            data.get("spo2"), data.get("heartRate"), data.get("hrv"),
            data.get("reason", ""), topic, json.dumps(data),
        )
    q.put(item)


# ── MQTT client setup ─────────────────────────────────────────

def build_client() -> mqtt.Client:
    """Assemble the v5 client under a persistent client id and clean_start=False with the 12 h session expiry, retrying broker connect for a bounded startup window."""
    client = mqtt.Client(
        mqtt.CallbackAPIVersion.VERSION2,
        client_id=CLIENT_ID,
        protocol=mqtt.MQTTv5,
    )
    creds = resolve_mqtt_credentials(MQTT_USER, MQTT_PASSWORD, MQTT_AUTH_SECRET)
    if creds:
        client.username_pw_set(*creds)

    client.on_connect = on_connect
    client.on_message = on_message

    props = Properties(PacketTypes.CONNECT)
    props.SessionExpiryInterval = SESSION_EXPIRY

    for attempt in range(1, 11):
        try:
            client.connect(
                MQTT_HOST, MQTT_PORT, keepalive=60,
                clean_start=False, properties=props,
            )
            return client
        except (ConnectionRefusedError, OSError) as exc:
            log.warning("Broker not ready (attempt %d/10): %s — retrying in 5s", attempt, exc)
            time.sleep(5)

    log.error("Could not connect to broker after 10 attempts. Exiting.")
    sys.exit(1)


# ── DB writer (main thread) ───────────────────────────────────

def flush(conn, readings, alerts):
    """Commit any stale reading/alert batches and log inserted vs offered counts."""
    if readings:
        n = insert_readings(conn, readings)
        log.info("Flushed %d/%d readings", n, len(readings))
    if alerts:
        n = insert_alerts(conn, alerts)
        log.info("Flushed %d/%d alerts", n, len(alerts))


def resolve_session_patient(conn, session_id: str, topic_patient: str,
                            device_id: str, cache: dict, warned: set) -> str | None:
    """Resolve a session's patient from the topic patient, once per session.

    Unknown topic patients drop the session (None) so a rogue namespace
    cannot hit an FK constraint. The registry is cross-checked: a device
    bound elsewhere warns and keeps the topic patient, and an unbound
    device warns once per device.
    """
    if session_id in cache:
        return cache[session_id]
    patient = topic_patient.strip().lower()
    if not user_exists(conn, patient):
        log.warning(
            "Topic patient %s does not exist in users — dropping session %s",
            patient, session_id,
        )
        cache[session_id] = None
        return None
    bound = patient_for_device(conn, device_id)
    if bound is None:
        if device_id not in warned:
            warned.add(device_id)
            log.warning(
                "Device %s is not bound in the registry — keeping topic patient %s for session %s",
                device_id, patient, session_id,
            )
    elif bound != patient:
        log.warning(
            "Device %s is bound to patient %s but session %s is under topic patient %s — keeping topic patient",
            device_id, bound, session_id, patient,
        )
    cache[session_id] = patient
    return patient


def _attribute(row: tuple, patient: str) -> tuple:
    """Swap the session's resolved patient into a row (patient rides index 1)."""
    if row[1] == patient:
        return row
    return (row[0], patient, *row[2:])


def writer_loop(conn):
    """Main-thread drain: batch queued rows into the DB, restoring FK targets on first sight per session, flush at size or time thresholds, and finalize on session/end. Keeps draining after stop until the queue empties."""
    global _seq
    readings: list[tuple] = []
    alerts: list[tuple] = []
    seen_sessions: set[str] = set()
    session_patients: dict[str, str | None] = {}
    warned_unbound: set[str] = set()
    last_flush = time.time()

    while not _stop.is_set() or not q.empty():
        try:
            item = q.get(timeout=0.2)
        except queue.Empty:
            item = None

        if item is not None:
            kind = item["kind"]

            if kind == "reading":
                sid = item["session_id"]
                patient = resolve_session_patient(
                    conn, sid, item["patient_id"], item["device_id"],
                    session_patients, warned_unbound,
                )
                if patient is not None:
                    # Guarantee the FK target exists even if we joined mid-session.
                    if sid not in seen_sessions:
                        upsert_session(
                            conn, sid, patient,
                            item["device_id"], to_dt(item["row"][3]),
                        )
                        seen_sessions.add(sid)
                    readings.append(_attribute(item["row"], patient))
                    if "alert_row" in item:
                        alerts.append(_attribute(item["alert_row"], patient))
                    _seq += 1

            elif kind == "session_start":
                flush(conn, readings, alerts); readings.clear(); alerts.clear()
                patient = resolve_session_patient(
                    conn, item["session_id"], item["patient_id"], item["device_id"],
                    session_patients, warned_unbound,
                )
                if patient is not None:
                    upsert_session(
                        conn, item["session_id"], patient,
                        item["device_id"], item["started_at"],
                    )
                    seen_sessions.add(item["session_id"])
                    log.info("Session %s started (patient %s)", item["session_id"], patient)

            elif kind == "session_end":
                flush(conn, readings, alerts); readings.clear(); alerts.clear()
                sid = item["session_id"]
                if sid not in seen_sessions:
                    # Last-Will recovery: recreate the session row so the
                    # stats FK has a target; started_at is unknowable, so
                    # ended_at stands in. The topic patient owns attribution;
                    # deviceId only falls back to config when the payload omits it.
                    device_id = item.get("device_id", DEVICE_ID)
                    patient = resolve_session_patient(
                        conn, sid, item["patient_id"], device_id,
                        session_patients, warned_unbound,
                    )
                    if patient is not None:
                        upsert_session(conn, sid, patient, device_id, item["ended_at"])
                        seen_sessions.add(sid)
                if sid in seen_sessions:
                    stats = finalize_session(
                        conn, item["session_id"], item["ended_at"],
                        declared_total=item.get("expected"),
                    )
                    log.info(
                        "Session %s ended — received=%d expected=%d missing=%d "
                        "(critical=%d important=%d)",
                        item["session_id"], stats["received"], stats["expected"],
                        stats["missing"], stats["critical"], stats["important"],
                    )

        if (readings or alerts) and (
            len(readings) + len(alerts) >= FLUSH_MAX
            or time.time() - last_flush >= FLUSH_INTERVAL
        ):
                flush(conn, readings, alerts)
                readings.clear(); alerts.clear()
                last_flush = time.time()

    flush(conn, readings, alerts)


def main() -> None:
    """Bootstrap the connection, MQTT client and signal handlers, then run the writer loop until drained and cleaned up."""
    conn = connect(DATABASE_URL)
    ensure_registry(conn)

    client = build_client()
    client.loop_start()

    def handle_signal(sig, frame):
        """SIGTERM/SIGINT handler: request a clean stop; the running session is deliberately left open for the next worker."""
        log.info("Signal %s received — shutting down (session stays open)", sig)
        _stop.set()

    signal.signal(signal.SIGTERM, handle_signal)
    signal.signal(signal.SIGINT, handle_signal)

    log.info("Ingest worker started — client_id=%s db=%s", CLIENT_ID, DATABASE_URL.split("@")[-1])

    try:
        writer_loop(conn)
    finally:
        client.loop_stop()
        client.disconnect()
        conn.close()
        log.info("Ingest worker stopped — total readings seen=%d", _seq)


if __name__ == "__main__":
    main()
