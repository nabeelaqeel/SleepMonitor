"""Connect IQ in-app pairing endpoints (request / claim / confirm).

Offline checks cover code/token formats and normalization; endpoint tests are
DB-backed through conftest.py's `pg` fixture and self-skip when local Postgres
is unreachable (repo convention).
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

import api.ciq
import api.config
import api.db
from api.main import app
from api.security import create_token

client = TestClient(app)

DOCTOR_ID = "66666666-6666-4666-8666-666666666666"
ADMIN_ID = "77777777-7777-4777-8777-777777777777"


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _hash_code(code: str) -> str:
    return hashlib.sha256(
        code.replace("-", "").upper().encode()
    ).hexdigest()


@pytest.fixture(autouse=True)
def _reset_pairing_limits():
    for bucket in (
        api.ciq._pair_request_hits,
        api.ciq._pair_claim_failed_hits,
        api.ciq._pair_confirm_hits,
    ):
        bucket.clear()
    api.ciq._pair_claim_poll_at.clear()
    api.ciq._last_accepted_at.clear()
    yield
    for bucket in (
        api.ciq._pair_request_hits,
        api.ciq._pair_claim_failed_hits,
        api.ciq._pair_confirm_hits,
    ):
        bucket.clear()
    api.ciq._pair_claim_poll_at.clear()


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(api.ciq, "_now", lambda: now[0])
    return now


@pytest.fixture
def wall_clock(monkeypatch):
    now = [datetime(2026, 12, 31, 12, 0, tzinfo=UTC)]
    monkeypatch.setattr(api.ciq, "_utc_now", lambda: now[0])
    return now


class PairingTracker:
    """Deletes pairing rows and reserved devices created by one test."""

    def __init__(self, pg):
        self.pg = pg
        self.code_hashes: set[str] = set()
        self.device_ids: set[str] = set()

    def track_code(self, code: str) -> str:
        canonical = code.replace("-", "").upper()
        code_hash = api.db.sha256_hex(canonical)
        self.code_hashes.add(code_hash)
        rows = self.pg.query(
            "SELECT device_id FROM ciq_pairing_requests WHERE code_hash = %s",
            (code_hash,),
        )
        if rows:
            self.device_ids.add(rows[0][0])
        return canonical

    def track_response(self, response) -> str:
        assert response.status_code == 200, response.text
        return self.track_code(response.json()["code"])

    def track_device(self, device_id: str) -> None:
        self.device_ids.add(device_id)

    def cleanup(self) -> None:
        if self.code_hashes:
            self.pg.execute(
                "DELETE FROM ciq_pairing_requests "
                "WHERE code_hash::text = ANY(%s)",
                (list(self.code_hashes),),
            )
        if self.device_ids:
            self.pg.execute(
                "DELETE FROM devices WHERE device_id = ANY(%s)",
                (list(self.device_ids),),
            )


@pytest.fixture
def pairing(pg):
    tracker = PairingTracker(pg)
    yield tracker
    tracker.cleanup()


def _make_user(pg, role: str = "patient") -> tuple[str, str]:
    email = pg.unique_email(f"pair-{role}")
    user = api.db.create_user(email, f"Pair {role}", role, "")
    assert user is not None
    user_id = str(user["user_id"])
    return user_id, create_token(user_id, role)


def _request_code(pairing) -> str:
    r = client.post(
        "/ciq/pair/request",
        json={"client": "ciq-collector", "version": 1},
    )
    pairing.track_response(r)
    return r.json()["code"]


def _confirm(code: str, token: str, display_name: str | None = None):
    body: dict = {"code": code}
    if display_name is not None:
        body["display_name"] = display_name
    return client.post("/ciq/pair/confirm", json=body, headers=_auth(token))


# ── Formats (offline) ───────────────────────────────────────────

def test_pairing_code_format_and_normalization():
    alphabet = set("23456789ABCDEFGHJKLMNPQRSTUVWXYZ")
    for _ in range(50):
        code = api.db.generate_watch_pairing_code()
        assert len(code) == 8
        assert set(code) <= alphabet
        assert not (set(code) & set("01IO"))
    assert api.ciq._normalize_pairing_code("abcd-efgh") == "ABCDEFGH"
    assert api.ciq._normalize_pairing_code("AB CD EF GH") == "ABCDEFGH"
    assert api.ciq._normalize_pairing_code("abcdefgh") == "ABCDEFGH"
    assert api.ciq._normalize_pairing_code("ABCD-EFG") is None
    assert api.ciq._normalize_pairing_code("ABCD-EFG0") is None
    assert api.ciq._normalize_pairing_code("ABCD-EFGI") is None


def test_device_token_format():
    token = api.ciq.generate_ciq_device_token()
    assert token.startswith("smon_ciq_v1_")
    suffix = token[len("smon_ciq_v1_"):]
    assert len(suffix) == 43
    assert re.fullmatch(r"[A-Za-z0-9_-]{43}", suffix)
    assert "=" not in token
    assert token != api.ciq.generate_ciq_device_token()


# ── Request ─────────────────────────────────────────────────────

def test_pair_request_mints_pending_row_with_hash_only(
    pairing, pg, wall_clock
):
    before = wall_clock[0]
    r = client.post(
        "/ciq/pair/request",
        json={
            "client": "ciq-collector",
            "version": 1,
            "deviceLabel": "ignored label",
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"code", "expiresInSeconds"}
    assert body["expiresInSeconds"] == 600
    assert re.fullmatch(r"[2-9A-HJ-NP-Z]{4}-[2-9A-HJ-NP-Z]{4}", body["code"])
    pairing.track_code(body["code"])
    canonical = body["code"].replace("-", "")
    code_hash = hashlib.sha256(canonical.encode()).hexdigest()

    rows = pg.query(
        "SELECT code_hash, device_id, status, patient_id, expires_at "
        "FROM ciq_pairing_requests WHERE code_hash = %s",
        (code_hash,),
    )
    assert len(rows) == 1
    stored_hash, device_id, status, patient_id, expires_at = rows[0]
    assert stored_hash.strip() == code_hash
    assert device_id.startswith("ciq-")
    assert uuid.UUID(device_id[4:]).version == 4
    pairing.track_device(device_id)
    assert status == "pending"
    assert patient_id is None
    assert expires_at.astimezone(UTC) - before == timedelta(seconds=600)

    columns = {
        row[0]
        for row in pg.query(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name = 'ciq_pairing_requests'"
        )
    }
    assert "code" not in columns
    assert "code_plaintext" not in columns
    row_text = " ".join(str(v) for v in rows[0])
    assert canonical not in row_text
    assert body["code"] not in row_text


@pytest.mark.parametrize(
    "headers",
    [
        pytest.param({}, id="no-content-type"),
        pytest.param(
            {"Content-Type": "application/x-www-form-urlencoded"},
            id="urlencoded",
        ),
    ],
)
def test_pair_request_accepts_watch_content_types(pairing, headers):
    r = client.post(
        "/ciq/pair/request",
        content=json.dumps({"client": "ciq-collector", "version": 1}),
        headers=headers,
    )
    assert r.status_code == 200
    pairing.track_response(r)


@pytest.mark.parametrize(
    "content",
    [
        b'{"client":',
        b"{}",
        b'{"client":"other","version":1}',
        b'{"client":"ciq-collector","version":2}',
        b'{"client":"ciq-collector","version":1,"deviceLabel":5}',
        b"[]",
    ],
    ids=[
        "truncated",
        "empty-object",
        "wrong-client",
        "wrong-version",
        "bad-label",
        "array",
    ],
)
def test_pair_request_validation_422(content):
    r = client.post(
        "/ciq/pair/request",
        content=content,
        headers={"Content-Type": "application/json"},
    )
    assert r.status_code == 422


def test_pair_request_rate_limit_5_per_minute(pairing, clock):
    for _ in range(5):
        r = client.post(
            "/ciq/pair/request",
            json={"client": "ciq-collector", "version": 1},
        )
        assert r.status_code == 200
        pairing.track_response(r)
    blocked = client.post(
        "/ciq/pair/request",
        json={"client": "ciq-collector", "version": 1},
    )
    assert blocked.status_code == 429
    clock[0] += 60.0
    allowed = client.post(
        "/ciq/pair/request",
        json={"client": "ciq-collector", "version": 1},
    )
    assert allowed.status_code == 200
    pairing.track_response(allowed)


def test_pair_request_prunes_expired_pending_rows(pairing, pg):
    expired_hash = hashlib.sha256(b"expired-pairing-code").hexdigest()
    expired_device = f"ciq-{uuid.uuid4()}"
    pairing.code_hashes.add(expired_hash)
    pg.execute(
        "INSERT INTO ciq_pairing_requests "
        "(code_hash, device_id, status, expires_at) "
        "VALUES (%s, %s, 'pending', NOW() - interval '1 minute')",
        (expired_hash, expired_device),
    )
    r = client.post(
        "/ciq/pair/request",
        json={"client": "ciq-collector", "version": 1},
    )
    assert r.status_code == 200
    pairing.track_response(r)
    assert pg.query(
        "SELECT 1 FROM ciq_pairing_requests WHERE code_hash = %s",
        (expired_hash,),
    ) == []


def test_pair_request_pending_cap_200(pairing, pg):
    prefix = f"cap-{uuid.uuid4().hex[:8]}"
    try:
        pg.execute(
            """
            INSERT INTO ciq_pairing_requests
                (code_hash, device_id, status, expires_at)
            SELECT repeat(md5(%s || g::text), 2),
                   %s || g::text,
                   'pending',
                   NOW() + interval '10 minutes'
            FROM generate_series(1, 200) AS g
            """,
            (prefix, prefix + "-"),
        )
        r = client.post(
            "/ciq/pair/request",
            json={"client": "ciq-collector", "version": 1},
        )
        assert r.status_code == 429
        assert "pending" in r.json()["detail"].lower()
    finally:
        pg.execute(
            "DELETE FROM ciq_pairing_requests WHERE device_id LIKE %s",
            (prefix + "%",),
        )


# ── Claim ───────────────────────────────────────────────────────

def test_claim_unknown_and_malformed_404(pg):
    for code in ("2345-6789", "nope", "0000-0000"):
        r = client.post("/ciq/pair/claim", json={"code": code})
        assert r.status_code == 404
    assert client.post("/ciq/pair/claim", json={}).status_code == 422
    assert client.post("/ciq/pair/claim", json={"code": 123}).status_code == 422
    assert client.post("/ciq/pair/claim", content=b"{").status_code == 422


def test_claim_pending_202_poll_limit_and_normalization(pairing, clock):
    code = _request_code(pairing)
    first = client.post("/ciq/pair/claim", json={"code": code})
    assert first.status_code == 202
    assert first.json() == {"status": "pending", "retryAfterSeconds": 5}

    too_fast = client.post("/ciq/pair/claim", json={"code": code})
    assert too_fast.status_code == 429

    clock[0] += 5.0
    canonical = code.replace("-", "").lower()
    normalized = f" {canonical[:4]} {canonical[4:]} "
    second = client.post("/ciq/pair/claim", json={"code": normalized})
    assert second.status_code == 202
    assert second.json() == {"status": "pending", "retryAfterSeconds": 5}


def test_claim_expired_410(pairing, pg):
    code = _request_code(pairing)
    pg.execute(
        "UPDATE ciq_pairing_requests "
        "SET expires_at = NOW() - interval '1 minute' "
        "WHERE code_hash = %s",
        (_hash_code(code),),
    )
    r = client.post("/ciq/pair/claim", json={"code": code})
    assert r.status_code == 410
    assert r.json() == {"status": "expired"}


def test_claim_confirmed_returns_token_once_and_stores_hash_only(
    pairing, pg
):
    patient_id, patient_token = _make_user(pg)
    code = _request_code(pairing)
    confirm = _confirm(code, patient_token)
    assert confirm.status_code == 200, confirm.text
    device_id = confirm.json()["deviceId"]
    pairing.track_device(device_id)

    claimed = client.post("/ciq/pair/claim", json={"code": code})
    assert claimed.status_code == 200
    body = claimed.json()
    assert set(body) == {
        "status", "deviceId", "token", "endpoint", "sessionEndpoint",
    }
    assert body["status"] == "claimed"
    assert body["deviceId"] == device_id
    token = body["token"]
    assert re.fullmatch(r"smon_ciq_v1_[A-Za-z0-9_-]{43}", token)
    assert body["endpoint"] == "http://testserver/ciq/reading"
    assert body["sessionEndpoint"] == "http://testserver/ciq/session"

    token_hash = hashlib.sha256(token.encode()).hexdigest()
    rows = pg.query(
        "SELECT token_hash, device_id, revoked_at "
        "FROM ciq_device_tokens WHERE device_id = %s",
        (device_id,),
    )
    assert len(rows) == 1
    assert rows[0][0].strip() == token_hash
    assert rows[0][1] == device_id
    assert rows[0][2] is None
    columns = {
        row[0]
        for row in pg.query(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name = 'ciq_device_tokens'"
        )
    }
    assert "token" not in columns
    assert "token_plain" not in columns
    assert token not in " ".join(str(v) for v in rows[0])

    request_row = pg.query(
        "SELECT status, patient_id::text, consumed_at "
        "FROM ciq_pairing_requests WHERE code_hash = %s",
        (_hash_code(code),),
    )[0]
    assert request_row == ("consumed", patient_id, request_row[2])
    assert request_row[2] is not None
    assert api.db.lookup_ciq_device_token(token_hash) == {
        "device_id": device_id,
        "patient_id": patient_id,
    }

    replay = client.post("/ciq/pair/claim", json={"code": code})
    assert replay.status_code == 410
    assert replay.json() == {"status": "consumed"}


def test_claim_endpoint_uses_configured_public_base_url(
    pairing, pg, monkeypatch
):
    _patient_id, patient_token = _make_user(pg)
    monkeypatch.setattr(
        api.config, "CIQ_PUBLIC_BASE_URL", "https://sleep.example.test/"
    )
    code = _request_code(pairing)
    assert _confirm(code, patient_token).status_code == 200
    claimed = client.post("/ciq/pair/claim", json={"code": code})
    assert claimed.status_code == 200
    body = claimed.json()
    assert body["endpoint"] == "https://sleep.example.test/ciq/reading"
    assert body["sessionEndpoint"] == "https://sleep.example.test/ciq/session"


def test_claim_failed_lookup_limit_20_per_minute(pg):
    for _ in range(20):
        r = client.post("/ciq/pair/claim", json={"code": "ZZZZ-ZZZZ"})
        assert r.status_code == 404
    blocked = client.post("/ciq/pair/claim", json={"code": "ZZZZ-ZZZZ"})
    assert blocked.status_code == 429


def test_consume_pairing_request_is_single_use(pairing, pg):
    _patient_id, patient_token = _make_user(pg)
    code = _request_code(pairing)
    confirm = _confirm(code, patient_token)
    assert confirm.status_code == 200
    device_id = confirm.json()["deviceId"]
    pairing.track_device(device_id)
    code_hash = _hash_code(code)
    now = api.ciq._utc_now()
    hashes = [api.db.sha256_hex(f"token-{i}") for i in range(2)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(
                lambda token_hash: api.db.consume_ciq_pairing_request(
                    code_hash, token_hash, now
                ),
                hashes,
            )
        )
    assert sorted(result["status"] for result in results) == [
        "claimed", "consumed",
    ]
    token_rows = pg.query(
        "SELECT token_hash FROM ciq_device_tokens WHERE device_id = %s",
        (device_id,),
    )
    assert len(token_rows) == 1
    assert token_rows[0][0].strip() in hashes


# ── Confirm ─────────────────────────────────────────────────────

def test_confirm_auth_gates(pg):
    body = {"code": "2345-6789"}
    for headers in (
        {},
        {"Authorization": "Token abc123"},
        {"Authorization": "Bearer not-a-jwt"},
    ):
        r = client.post("/ciq/pair/confirm", json=body, headers=headers)
        assert r.status_code == 401
    doctor = create_token(DOCTOR_ID, "doctor")
    admin = create_token(ADMIN_ID, "admin")
    assert client.post(
        "/ciq/pair/confirm", json=body, headers=_auth(doctor)
    ).status_code == 403
    assert client.post(
        "/ciq/pair/confirm", json=body, headers=_auth(admin)
    ).status_code == 403


def test_confirm_bad_body_422(pairing, pg):
    _patient_id, patient_token = _make_user(pg)
    assert client.post(
        "/ciq/pair/confirm",
        json={"code": "123"},
        headers=_auth(patient_token),
    ).status_code == 422
    assert client.post(
        "/ciq/pair/confirm",
        json={"code": "2345-6789", "display_name": "x" * 101},
        headers=_auth(patient_token),
    ).status_code == 422
    assert client.post(
        "/ciq/pair/confirm",
        json={"display_name": "x"},
        headers=_auth(patient_token),
    ).status_code == 422
    assert client.post(
        "/ciq/pair/confirm",
        content=b"{",
        headers={**_auth(patient_token), "Content-Type": "application/json"},
    ).status_code == 422


def test_confirm_unknown_404_and_expired_410(pairing, pg, wall_clock):
    _patient_id, patient_token = _make_user(pg)
    unknown = _confirm("2345-6789", patient_token)
    assert unknown.status_code == 404

    code = _request_code(pairing)
    wall_clock[0] += timedelta(minutes=11)
    expired = _confirm(code, patient_token)
    assert expired.status_code == 410
    device_rows = pg.query(
        "SELECT device_id FROM ciq_pairing_requests WHERE code_hash = %s",
        (_hash_code(code),),
    )
    device_id = device_rows[0][0]
    assert pg.query(
        "SELECT 1 FROM devices WHERE device_id = %s", (device_id,)
    ) == []


def test_confirm_creates_one_watch_device_source_and_extends_expiry(
    pairing, pg, wall_clock
):
    patient_id, patient_token = _make_user(pg)
    code = _request_code(pairing)
    wall_clock[0] += timedelta(minutes=8)
    confirm = _confirm(code, patient_token, display_name="Venu 3 watch")
    assert confirm.status_code == 200
    body = confirm.json()
    assert set(body) == {"watch", "deviceId"}
    device_id = body["deviceId"]
    pairing.track_device(device_id)
    assert device_id.startswith("ciq-")
    assert uuid.UUID(device_id[4:]).version == 4

    watch = body["watch"]
    assert set(watch) == {"watch_id", "display_name", "created_at", "sources"}
    assert watch["display_name"] == "Venu 3 watch"
    assert len(watch["sources"]) == 1
    source = watch["sources"][0]
    assert set(source) == {"kind", "device_id", "display_name", "created_at"}
    assert source["kind"] == "connect_iq"
    assert source["device_id"] == device_id
    assert source["display_name"] == "Connect IQ"

    assert pg.query(
        "SELECT patient_id::text, display_name FROM devices WHERE device_id = %s",
        (device_id,),
    ) == [(patient_id, "Connect IQ")]
    assert pg.query(
        "SELECT count(*) FROM watches WHERE patient_id = %s::uuid",
        (patient_id,),
    ) == [(1,)]
    assert pg.query(
        "SELECT watch_id::text, kind, device_id FROM watch_sources "
        "WHERE device_id = %s",
        (device_id,),
    ) == [(watch["watch_id"], "connect_iq", device_id)]

    request_row = pg.query(
        "SELECT status, patient_id::text, confirmed_at, expires_at "
        "FROM ciq_pairing_requests WHERE code_hash = %s",
        (_hash_code(code),),
    )[0]
    status, owner_id, confirmed_at, expires_at = request_row
    assert status == "confirmed"
    assert owner_id == patient_id
    assert confirmed_at == wall_clock[0]
    assert expires_at >= confirmed_at + timedelta(minutes=5)


def test_confirm_idempotent_for_same_patient_and_conflict_otherwise(
    pairing, pg
):
    patient_id, patient_token = _make_user(pg)
    other_id, other_token = _make_user(pg)
    code = _request_code(pairing)
    first = _confirm(code, patient_token)
    assert first.status_code == 200
    pairing.track_device(first.json()["deviceId"])

    again = _confirm(code, patient_token)
    assert again.status_code == 200
    assert again.json() == first.json()
    assert pg.query(
        "SELECT count(*) FROM devices WHERE device_id = %s",
        (first.json()["deviceId"],),
    ) == [(1,)]
    assert pg.query(
        "SELECT count(*) FROM watches WHERE patient_id = %s::uuid",
        (patient_id,),
    ) == [(1,)]
    assert pg.query(
        "SELECT count(*) FROM watch_sources "
        "WHERE watch_id = %s::uuid",
        (first.json()["watch"]["watch_id"],),
    ) == [(1,)]

    other = _confirm(code, other_token)
    assert other.status_code == 409
    assert other_id != patient_id

    claimed = client.post("/ciq/pair/claim", json={"code": code})
    assert claimed.status_code == 200
    assert _confirm(code, patient_token).status_code == 409
    assert _confirm(code, other_token).status_code == 409


def test_confirm_attaches_to_existing_watch_lacking_connect_iq(
    pairing, pg
):
    patient_id, patient_token = _make_user(pg)
    garmin_id = f"garmin-{patient_id}"
    api.db.bind_device(patient_id, garmin_id, "Garmin Connect")
    pairing.track_device(garmin_id)
    existing_watch = api.db.ensure_watch_source(
        patient_id, "garmin_connect", garmin_id
    )
    assert existing_watch is not None

    code = _request_code(pairing)
    confirm = _confirm(code, patient_token)
    assert confirm.status_code == 200
    pairing.track_device(confirm.json()["deviceId"])
    watch = confirm.json()["watch"]
    assert watch["watch_id"] == existing_watch
    assert [s["kind"] for s in watch["sources"]] == [
        "connect_iq", "garmin_connect",
    ]
    assert pg.query(
        "SELECT count(*) FROM watches WHERE patient_id = %s::uuid",
        (patient_id,),
    ) == [(1,)]


def test_confirm_rate_limit_10_per_minute(pairing, pg, clock):
    _patient_id, patient_token = _make_user(pg)
    code = _request_code(pairing)
    first = _confirm(code, patient_token)
    assert first.status_code == 200
    for _ in range(9):
        assert _confirm(code, patient_token).status_code == 200
    blocked = _confirm(code, patient_token)
    assert blocked.status_code == 429
    clock[0] += 60.0
    assert _confirm(code, patient_token).status_code == 200
