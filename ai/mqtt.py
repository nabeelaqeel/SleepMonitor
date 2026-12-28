"""Lightweight MQTT publisher used only by the AI recommendation module."""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import paho.mqtt.client as mqtt

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from api.mqtt_auth import credentials_for_service

AI_CLIENT_ID_PREFIX = "sleep-ai-recommendation-"


def recommendation_topic(patient_id: str, explicit_topic: str | None = None) -> str:
    """Return the AI recommendation topic: explicit override wins, else patient/<patient_id>/recommendation."""
    if explicit_topic:
        return explicit_topic
    patient = (patient_id or "").strip()
    if not patient:
        raise ValueError("patient_id is required to build a recommendation topic")
    return f"patient/{patient}/recommendation"


def resolve_credentials(
    env_user: str | None,
    env_password: str | None,
    auth_secret: str | None,
) -> tuple[str, str] | None:
    """Pick MQTT credentials: explicit env override > derived svc-ai credential > anonymous."""
    if env_user:
        return env_user, env_password or ""
    if auth_secret:
        creds = credentials_for_service("ai", auth_secret)
        if creds:
            return creds["username"], creds["password"]
    return None


def build_client() -> mqtt.Client:
    """CallbackAPI v2 client with a per-process client id and credentials resolved from env/secret."""
    client = mqtt.Client(
        mqtt.CallbackAPIVersion.VERSION2,
        client_id=AI_CLIENT_ID_PREFIX + str(os.getpid()),
    )
    credentials = resolve_credentials(
        os.getenv("MQTT_USER"),
        os.getenv("MQTT_PASSWORD"),
        os.getenv("MQTT_AUTH_SECRET"),
    )
    if credentials:
        client.username_pw_set(*credentials)
    return client


def publish(
    topic: str,
    payload: Mapping[str, Any],
    *,
    qos: int = 1,
    retain: bool = False,
    timeout: float = 5.0,
    host: str | None = None,
    port: int | None = None,
) -> None:
    """Synchronous one-shot publish: connect, publish, wait within timeout (QoS 1/2: up to the broker ack — RuntimeError while unconfirmed), tear down either way. QoS 0 has NO ack in the protocol: "published" only means the client handed the message off, so delivery is unconfirmed. Host/port default to MQTT_HOST / MQTT_PORT env."""
    broker_host = host or os.getenv("MQTT_HOST", "localhost")
    broker_port = port if port is not None else int(os.getenv("MQTT_PORT", "1883"))
    client = build_client()
    client.connect(broker_host, broker_port, keepalive=60)
    try:
        client.loop_start()
        info = client.publish(topic, json.dumps(payload, default=str), qos=qos, retain=retain)
        info.wait_for_publish(timeout=timeout)
        if not info.is_published():
            raise RuntimeError(
                f"MQTT publish to {topic} did not complete within {timeout}s"
            )
    finally:
        client.loop_stop()
        client.disconnect()
