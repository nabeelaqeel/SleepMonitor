"""Contract tests for the mqtt credential block and GET /auth/mqtt-credentials.

DB-free: login/register/google use faked user rows or the shared session
builder, and the credentials endpoint derives purely from JWT claims. The
secret is set via monkeypatch so the tests never depend on the local
.env.development value.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import api.config
import api.main
from api.main import app
from api.mqtt_auth import derive_password
from api.security import create_token, hash_password

client = TestClient(app)

USER_ID = "11111111-1111-1111-1111-111111111111"
EMAIL = "mqtt.user@sleep.com"
NAME = "MQTT User"
PASSWORD = "correct-horse-battery-staple"
PASSWORD_HASH = hash_password(PASSWORD)
SECRET = "mqtt-auth-secret-" + "a" * 32
ROLE_PREFIXES = {"patient": "p", "doctor": "d", "admin": "a"}


def _fake_user(role: str) -> dict:
    return {
        "user_id": USER_ID,
        "email": EMAIL,
        "name": NAME,
        "role": role,
        "password_hash": PASSWORD_HASH,
    }


def _bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.parametrize("role", list(ROLE_PREFIXES))
def test_login_includes_derived_mqtt_credentials(role, monkeypatch):
    """MQTT secret set → caller's own derived credential, never the secret."""
    monkeypatch.setattr(api.config, "MQTT_AUTH_SECRET", SECRET)
    monkeypatch.setattr(api.main, "get_user_by_email", lambda _email: _fake_user(role))
    r = client.post("/auth/login", json={"email": EMAIL, "password": PASSWORD})
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"user", "token", "mqtt"}
    username = f"{ROLE_PREFIXES[role]}-{USER_ID}"
    assert body["mqtt"] == {
        "username": username,
        "password": derive_password(SECRET, username),
    }
    assert SECRET not in r.text


def test_login_has_null_mqtt_when_secret_unset(monkeypatch):
    """Unset secret keeps the key present as null (anonymous dev broker)."""
    monkeypatch.setattr(api.config, "MQTT_AUTH_SECRET", "")
    monkeypatch.setattr(
        api.main, "get_user_by_email", lambda _email: _fake_user("patient")
    )
    r = client.post("/auth/login", json={"email": EMAIL, "password": PASSWORD})
    assert r.status_code == 200
    assert set(r.json()) == {"user", "token", "mqtt"}
    assert r.json()["mqtt"] is None


def test_register_includes_mqtt_credentials(monkeypatch):
    """Register uses the same session builder, so the mqtt block is present."""
    monkeypatch.setattr(api.config, "MQTT_AUTH_SECRET", SECRET)
    monkeypatch.setattr(
        api.main, "create_user", lambda **_kwargs: _fake_user("patient")
    )
    r = client.post(
        "/auth/register",
        json={"email": EMAIL, "password": PASSWORD, "role": "patient"},
    )
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"user", "token", "mqtt"}
    username = f"p-{USER_ID}"
    assert body["mqtt"] == {
        "username": username,
        "password": derive_password(SECRET, username),
    }


def test_google_login_includes_mqtt_credentials(monkeypatch):
    """Google sign-in shares _session_response; known user still gets mqtt."""
    monkeypatch.setattr(api.config, "MQTT_AUTH_SECRET", SECRET)
    monkeypatch.setattr(api.config, "GOOGLE_CLIENT_ID", "test-google-client-id")
    monkeypatch.setattr(api.main, "get_user_by_email", lambda _email: _fake_user("doctor"))
    app.dependency_overrides[api.main.get_google_verifier] = lambda: (
        lambda _id_token, _client_id: {"email": EMAIL, "sub": "google-1"}
    )
    try:
        r = client.post("/auth/google", json={"id_token": "stub-token"})
    finally:
        app.dependency_overrides.pop(api.main.get_google_verifier, None)
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"user", "token", "mqtt"}
    username = f"d-{USER_ID}"
    assert body["mqtt"] == {
        "username": username,
        "password": derive_password(SECRET, username),
    }


@pytest.mark.parametrize("role", list(ROLE_PREFIXES))
def test_mqtt_credentials_derives_from_claims_for_any_role(role, monkeypatch):
    monkeypatch.setattr(api.config, "MQTT_AUTH_SECRET", SECRET)
    token = create_token(USER_ID, role)
    r = client.get("/auth/mqtt-credentials", headers=_bearer(token))
    assert r.status_code == 200
    username = f"{ROLE_PREFIXES[role]}-{USER_ID}"
    assert r.json() == {
        "mqtt": {
            "username": username,
            "password": derive_password(SECRET, username),
        }
    }
    assert SECRET not in r.text


def test_mqtt_credentials_null_when_secret_unset(monkeypatch):
    monkeypatch.setattr(api.config, "MQTT_AUTH_SECRET", "")
    token = create_token(USER_ID, "patient")
    r = client.get("/auth/mqtt-credentials", headers=_bearer(token))
    assert r.status_code == 200
    assert r.json() == {"mqtt": None}


def test_mqtt_credentials_requires_valid_bearer(monkeypatch):
    monkeypatch.setattr(api.config, "MQTT_AUTH_SECRET", SECRET)
    for headers in (
        {},
        {"Authorization": "Token abc123"},
        {"Authorization": "Bearer not-a-jwt"},
    ):
        r = client.get("/auth/mqtt-credentials", headers=headers)
        assert r.status_code == 401


def test_mqtt_credentials_follow_secret_rotation(monkeypatch):
    token = create_token(USER_ID, "patient")
    monkeypatch.setattr(api.config, "MQTT_AUTH_SECRET", SECRET)
    first = client.get("/auth/mqtt-credentials", headers=_bearer(token)).json()
    rotated = "rotated-mqtt-secret-" + "b" * 32
    monkeypatch.setattr(api.config, "MQTT_AUTH_SECRET", rotated)
    second = client.get("/auth/mqtt-credentials", headers=_bearer(token)).json()
    username = f"p-{USER_ID}"
    assert first["mqtt"]["password"] == derive_password(SECRET, username)
    assert second["mqtt"]["password"] == derive_password(rotated, username)
    assert first["mqtt"]["password"] != second["mqtt"]["password"]
