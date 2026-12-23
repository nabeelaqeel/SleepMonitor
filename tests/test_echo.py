"""Offline tests for the MQTT ping/echo responder's namespaced topics and credentials.

publisher/echo.py is loaded fresh by file path per test (same pattern as
test_publisher_contract.py) so module-level env config is re-read per case.
No broker or network is touched.
"""

from __future__ import annotations

import importlib.util
import itertools
import json
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

from api.mqtt_auth import derive_password

REPO_ROOT = Path(__file__).resolve().parents[1]
ECHO_FILE = REPO_ROOT / "publisher" / "echo.py"
_counter = itertools.count()

PATIENT_UUID = "00000000-0000-0000-0000-000000000002"


def _load_echo(monkeypatch, **env):
    """Load echo.py as a fresh module with `env` exported; return it."""
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    spec = importlib.util.spec_from_file_location(
        f"publisher_echo_under_test_{next(_counter)}", ECHO_FILE
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _StubMqttClient:
    """Records constructor args and resolved credentials for build_client()."""

    def __init__(self, callback_api_version, client_id="", protocol=None):
        self.client_id = client_id
        self.credentials = None

    def username_pw_set(self, user, password=None):
        self.credentials = (user, password)


def _build_with_stub_mqtt(monkeypatch, module):
    """Swap the module's paho handle for a stub namespace so build_client() stays offline."""
    fake_mqtt = SimpleNamespace(
        CallbackAPIVersion=SimpleNamespace(VERSION2=object()),
        MQTTv5=object(),
        Client=_StubMqttClient,
    )
    monkeypatch.setattr(module, "mqtt", fake_mqtt)
    return module.build_client()


class _RecordingClient:
    """In-memory client recording subscribe/publish calls."""

    def __init__(self):
        self.published = []
        self.subscribed = []

    def publish(self, topic, payload=None, qos=0, retain=False):
        self.published.append((topic, payload, qos))

    def subscribe(self, topic, qos=0):
        self.subscribed.append((topic, qos))


class _AuthFailureReason:
    is_failure = True
    value = 134

    def __str__(self):
        return "Bad User Name or Password"


@pytest.mark.parametrize(
    ("ping_topic", "expected"),
    [
        (f"patient/{PATIENT_UUID}/qos/ping", f"patient/{PATIENT_UUID}/qos/pong"),
        ("patient/abc/qos/ping", "patient/abc/qos/pong"),
    ],
)
def test_pong_topic_translates_incoming_patient_ping(monkeypatch, ping_topic, expected):
    module = _load_echo(monkeypatch)
    assert module.pong_topic_for(ping_topic) == expected


@pytest.mark.parametrize(
    "topic",
    [
        "qos/ping",
        "qos/pong",
        "patient//qos/ping",
        "patient/abc/sleep/normal",
        "patient/abc/qos/ping/extra",
        "patient/abc/qos/pong",
    ],
)
def test_pong_topic_rejects_non_ping_topics(monkeypatch, topic):
    module = _load_echo(monkeypatch)
    assert module.pong_topic_for(topic) is None


def test_connect_subscribes_to_patient_ping_wildcard_qos2(monkeypatch):
    module = _load_echo(monkeypatch)
    client = _RecordingClient()
    module.on_connect(client, None, None, SimpleNamespace(is_failure=False))
    assert client.subscribed == [("patient/+/qos/ping", 2)]


def test_message_republishes_verbatim_to_namespaced_pong(monkeypatch):
    module = _load_echo(monkeypatch)
    client = _RecordingClient()
    raw = json.dumps({"pingId": "p1", "qos": 2}).encode()
    msg = SimpleNamespace(topic=f"patient/{PATIENT_UUID}/qos/ping", payload=raw)
    module.on_message(client, None, msg)
    assert client.published == [
        (f"patient/{PATIENT_UUID}/qos/pong", raw, 2)
    ]


def test_message_drops_non_json_and_malformed_topic(monkeypatch):
    module = _load_echo(monkeypatch)
    client = _RecordingClient()
    module.on_message(
        client, None, SimpleNamespace(topic="qos/ping", payload=b'{"qos": 1}')
    )
    module.on_message(
        client,
        None,
        SimpleNamespace(topic=f"patient/{PATIENT_UUID}/qos/ping", payload=b"not json"),
    )
    assert client.published == []


def test_credentials_explicit_env_override_wins(monkeypatch):
    module = _load_echo(
        monkeypatch,
        MQTT_USER="ad-hoc-user",
        MQTT_PASSWORD="ad-hoc-pass",
        MQTT_AUTH_SECRET="unit-secret",
    )
    client = _build_with_stub_mqtt(monkeypatch, module)
    assert client.credentials == ("ad-hoc-user", "ad-hoc-pass")


def test_credentials_derive_svc_echo_from_secret(monkeypatch):
    secret = "unit-secret"
    module = _load_echo(
        monkeypatch, MQTT_USER="", MQTT_PASSWORD="", MQTT_AUTH_SECRET=secret
    )
    client = _build_with_stub_mqtt(monkeypatch, module)
    assert client.credentials == ("svc-echo", derive_password(secret, "svc-echo"))


def test_credentials_anonymous_without_override_or_secret(monkeypatch):
    module = _load_echo(
        monkeypatch, MQTT_USER="", MQTT_PASSWORD="", MQTT_AUTH_SECRET=""
    )
    client = _build_with_stub_mqtt(monkeypatch, module)
    assert client.credentials is None


def test_connect_auth_failure_logs_clear_error_without_secret(monkeypatch, caplog):
    module = _load_echo(
        monkeypatch, MQTT_USER="", MQTT_PASSWORD="", MQTT_AUTH_SECRET="super-secret-value"
    )
    caplog.set_level(logging.ERROR)
    with pytest.raises(SystemExit):
        module.on_connect(_RecordingClient(), None, None, _AuthFailureReason())
    assert "credentials" in caplog.text.lower()
    assert "super-secret-value" not in caplog.text
