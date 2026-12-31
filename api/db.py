"""PostgreSQL access layer for the auth API.

One short-lived connection per operation; the app only logs in twice a
day, so pooling would be overkill. Startup is idempotent — the same
permissive pattern the ingest worker uses:

  * ensure_setup() adds the password_hash, pairing_code and physical-profile
    columns when missing, rebuilds the users role CHECK around the admin
    role, seeds bcrypt hashes for the four demo users (only when the
    stored hash is empty, so restarts never clobber a password changed
    later), fills the demo patient's profile the same way and mints
    pairing codes for the demo doctors.

The DATABASE_URL comes from .env.development (same as the ingest worker).
"""

from __future__ import annotations

import hashlib
import re
import secrets
import uuid
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta

import psycopg2

from api.config import DATABASE_URL, DEMO_SEEDING_ENABLED

# demo credentials are hashed at API startup; SEED_DEMO_USERS=false disables
# this entirely so deployments can provision their own accounts instead.
SEED_USERS = [
    {
        "user_id": "00000000-0000-0000-0000-000000000001",
        "email": "doctor@sleep.com",
        "name": "Dr. Ahmad",
        "role": "doctor",
        "password": "1234",
    },
    {
        "user_id": "00000000-0000-0000-0000-000000000002",
        "email": "patient@sleep.com",
        "name": "Ali Hassan",
        "role": "patient",
        "password": "1234",
        # Demo-day physical profile so the doctor's detail screen shows real
        # Age/Weight/Height/History instead of placeholders. Doctors carry
        # no profile (they are not patients).
        "profile": {
            "age": 34,
            "weight_kg": 78.0,
            "height_cm": 175.0,
            "medical_history": "Mild obstructive sleep apnea (AHI 14), diagnosed 2024",
        },
    },
    {
        "user_id": "00000000-0000-0000-0000-000000000003",
        "email": "admin@sleep.com",
        "name": "System Admin",
        "role": "admin",
        "password": "1234",
    },
    {
        # Second patient for the Garmin Venu 3 replay stream; the register
        # endpoint's 8-char minimum rules out seeding "1234" through it.
        # No profile seeded — the doctor detail screen renders '—' placeholders.
        "user_id": "00000000-0000-0000-0000-000000000004",
        "email": "patient2@sleep.com",
        "name": "Patient Two",
        "role": "patient",
        "password": "1234",
    },
]

_USER_COLS = ("user_id", "email", "name", "role", "password_hash")


@contextmanager
def connection():
    """Yield a connection with commit-on-success / rollback-on-error."""
    conn = psycopg2.connect(DATABASE_URL)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def ensure_setup(hash_password) -> None:
    """Add password_hash/pairing_code when missing and seed demo users (hash only when empty).

    `hash_password` is injected (security.hash_password) so db.py has no
    dependency on the hashing layer. Demo seeding respects SEED_DEMO_USERS
    (api.config) — schema migration runs regardless.
    """
    with connection() as conn, conn.cursor() as cur:
        cur.execute(
            """
            ALTER TABLE users
            ADD COLUMN IF NOT EXISTS password_hash VARCHAR(255) DEFAULT ''
            """
        )
        cur.execute(
            """
            ALTER TABLE users
            ADD COLUMN IF NOT EXISTS pairing_code VARCHAR(12) UNIQUE
            """
        )
        # Physical-profile columns for the roster/detail screen — same
        # ADD COLUMN IF NOT EXISTS migration path as above, so staging and
        # production databases created before them upgrade on the next API
        # start without a down -v reset.
        cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS age INTEGER")
        cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS weight_kg NUMERIC(5,1)")
        cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS height_cm NUMERIC(5,1)")
        cur.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS medical_history TEXT")
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS devices (
                device_id    VARCHAR(100) PRIMARY KEY,
                patient_id   UUID NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
                display_name VARCHAR(100),
                created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS watches (
                watch_id     UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
                patient_id   UUID NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
                display_name VARCHAR(100),
                created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
            """
        )
        cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_watches_patient ON watches (patient_id)"
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS watch_sources (
                watch_id   UUID NOT NULL REFERENCES watches(watch_id) ON DELETE CASCADE,
                kind       VARCHAR(20) NOT NULL
                           CONSTRAINT watch_sources_kind_check
                           CHECK (kind IN ('garmin_connect', 'connect_iq', 'demo_band')),
                device_id  VARCHAR(100) NOT NULL UNIQUE
                           REFERENCES devices(device_id) ON DELETE CASCADE,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                PRIMARY KEY (watch_id, kind)
            )
            """
        )
        # Widen the kind CHECK to include 'demo_band' (explicit name so legacy
        # inline/auto-named constraints can be replaced deterministically).
        # Widening only: no existing row can fail revalidation; a current
        # constraint is left untouched so restarts are a no-op.
        cur.execute(
            """
            DO $$
            DECLARE
                legacy record;
                has_current boolean := false;
            BEGIN
                FOR legacy IN
                    SELECT conname, pg_get_constraintdef(oid) AS def
                    FROM pg_constraint
                    WHERE conrelid = 'watch_sources'::regclass
                      AND contype = 'c'
                      AND (
                          conname ~ '^watch_sources_kind_check(_[0-9]+)?$'
                          OR pg_get_constraintdef(oid) ILIKE '%kind%'
                      )
                LOOP
                    IF legacy.conname = 'watch_sources_kind_check'
                       AND legacy.def ILIKE '%garmin_connect%'
                       AND legacy.def ILIKE '%connect_iq%'
                       AND legacy.def ILIKE '%demo_band%' THEN
                        has_current := true;
                    ELSE
                        EXECUTE format(
                            'ALTER TABLE watch_sources DROP CONSTRAINT %I',
                            legacy.conname
                        );
                    END IF;
                END LOOP;
                IF NOT has_current THEN
                    EXECUTE 'ALTER TABLE watch_sources ADD CONSTRAINT '
                        || 'watch_sources_kind_check CHECK (kind IN '
                        || '(''garmin_connect'', ''connect_iq'', ''demo_band''))';
                END IF;
            END
            $$;
            """
        )
        _backfill_watches(cur)
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS garmin_keys (
                patient_id        UUID PRIMARY KEY REFERENCES users(user_id) ON DELETE CASCADE,
                api_key_enc       BYTEA NOT NULL,
                key_last4         VARCHAR(4),
                expires_on        DATE,
                status            VARCHAR(16) NOT NULL DEFAULT 'active'
                                  CHECK (status IN ('active', 'invalid')),
                updated_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                last_fetch_at     TIMESTAMPTZ,
                last_fetch_night  DATE,
                last_fetch_status VARCHAR(120)
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS ciq_pairing_requests (
                request_id   UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
                code_hash    CHAR(64) NOT NULL UNIQUE,
                device_id    VARCHAR(100) NOT NULL UNIQUE,
                status       VARCHAR(16) NOT NULL DEFAULT 'pending'
                             CHECK (status IN ('pending', 'confirmed', 'consumed')),
                patient_id   UUID REFERENCES users(user_id) ON DELETE CASCADE,
                created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                expires_at   TIMESTAMPTZ NOT NULL,
                confirmed_at TIMESTAMPTZ,
                consumed_at  TIMESTAMPTZ
            )
            """
        )
        cur.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_ciq_pairing_expires
                ON ciq_pairing_requests (expires_at)
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS ciq_device_tokens (
                token_hash   CHAR(64) PRIMARY KEY,
                device_id    VARCHAR(100) NOT NULL UNIQUE
                             REFERENCES devices(device_id) ON DELETE CASCADE,
                created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                last_used_at TIMESTAMPTZ,
                revoked_at   TIMESTAMPTZ
            )
            """
        )
        # Widen the role CHECK to include 'admin'. The legacy inline CHECK was
        # auto-named users_role_check (Postgres appends _check1, _check2… only
        # when de-duplicating), so drop every name variant before re-adding
        # under one stable explicit name future migrations can target.
        # Running on every start is cheap on the tiny users table, and a
        # widening re-add can only admit more values — never a revalidation
        # failure on rows that passed the narrower set.
        cur.execute(
            """
            DO $$
            DECLARE legacy text;
            BEGIN
                FOR legacy IN
                    SELECT conname
                    FROM pg_constraint
                    WHERE conrelid = 'users'::regclass
                      AND contype = 'c'
                      AND conname ~ '^users_role_check(_[0-9]+)?$'
                LOOP
                    EXECUTE format('ALTER TABLE users DROP CONSTRAINT %I', legacy);
                END LOOP;
            END
            $$;
            """
        )
        cur.execute(
            """
            ALTER TABLE users
            ADD CONSTRAINT users_role_check
            CHECK (role IN ('doctor', 'patient', 'admin'))
            """
        )
        for user in SEED_USERS if DEMO_SEEDING_ENABLED else []:
            cur.execute(
                "SELECT password_hash FROM users WHERE email = %s",
                (user["email"],),
            )
            row = cur.fetchone()
            if row is None:
                # Fresh install: init sql already seeds these rows, but be
                # safe in case the DB predates the seed volume.
                cur.execute(
                    """
                    INSERT INTO users (user_id, email, name, role, password_hash)
                    VALUES (%s, %s, %s, %s, %s)
                    ON CONFLICT (email) DO NOTHING
                    """,
                    (user["user_id"], user["email"], user["name"],
                     user["role"], hash_password(user["password"])),
                )
                # A concurrent insert may have won; re-read to see if the
                # hash still needs filling.
                cur.execute(
                    "SELECT password_hash FROM users WHERE email = %s",
                    (user["email"],),
                )
                row = cur.fetchone()
            # Fill the hash only when empty — never overwrite a real one.
            if row is not None and not (row[0] or ""):
                cur.execute(
                    "UPDATE users SET password_hash = %s WHERE email = %s",
                    (hash_password(user["password"]), user["email"]),
                )
            if user["role"] == "doctor" and row is not None:
                cur.execute(
                    """
                    UPDATE users
                    SET pairing_code = %s
                    WHERE email = %s AND pairing_code IS NULL
                    """,
                    (generate_pairing_code(), user["email"]),
                )
            # Fill the demo profile only where NULL — the same never-clobber
            # rule as the hash seeding, so an edited profile survives restarts.
            profile = user.get("profile")
            if profile and row is not None:
                cur.execute(
                    """
                    UPDATE users
                    SET age = COALESCE(age, %s),
                        weight_kg = COALESCE(weight_kg, %s),
                        height_cm = COALESCE(height_cm, %s),
                        medical_history = COALESCE(medical_history, %s)
                    WHERE email = %s
                    """,
                    (profile["age"], profile["weight_kg"], profile["height_cm"],
                     profile["medical_history"], user["email"]),
                )


def get_user_by_email(email: str) -> dict | None:
    """Case-insensitive lookup; None when absent or ambiguous.

    `users.email` constraints are case-sensitive, so identities differing
    only by case can coexist in principle. Logging into an ambiguous match
    would pick an arbitrary account, so more than one hit also returns None
    — the login endpoint keeps its single generic 401 either way.
    """
    email = email.strip().lower()
    with connection() as conn, conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT {', '.join(_USER_COLS)}
            FROM users
            WHERE lower(email) = lower(%s)
            """,
            (email,),
        )
        rows = cur.fetchall()
    if len(rows) != 1:
        return None  # 0 hits = unknown email; >1 hits = ambiguous identity
    return dict(zip(_USER_COLS, rows[0]))


def get_user_by_id(user_id: str) -> dict | None:
    """Row for an exact user_id; None when unknown.

    Endpoints that must tell "row deleted after token issuance" (401)
    apart from "row exists but the asked-for thing is absent" need this
    — the JWT carries no email, so get_user_by_email can't serve them.
    """
    with connection() as conn, conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT {', '.join(_USER_COLS)}
            FROM users
            WHERE user_id = %s
            """,
            (user_id,),
        )
        row = cur.fetchone()
    return dict(zip(_USER_COLS, row)) if row else None


# Digits 2-9 and letters minus I/L/O keep codes readable when a patient
# types them from a phone screen or reads one aloud (no 0/O, 1/I/l pairs).
_PAIRING_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"


def generate_pairing_code() -> str:
    """Cryptographically random 12-char code, no visually ambiguous characters."""
    return "".join(secrets.choice(_PAIRING_ALPHABET) for _ in range(12))


def create_user(email: str, name: str, role: str, password_hash: str) -> dict | None:
    """Insert a user and return the row shaped like get_user_by_email.

    Emails are stored lowercase so the case-insensitive login lookup can
    never see two identities that differ only by case. Returns None when
    the email is already taken (the UNIQUE constraint is the race-safe
    arbiter — a check-then-insert pair would still let duplicates through).
    """
    with connection() as conn, conn.cursor() as cur:
        try:
            cur.execute(
                """
                INSERT INTO users (email, name, role, password_hash)
                VALUES (%s, %s, %s, %s)
                RETURNING user_id, email, name, role, password_hash
                """,
                (email.strip().lower(), name, role, password_hash),
            )
        except psycopg2.errors.UniqueViolation:
            conn.rollback()
            return None
        row = cur.fetchone()
    return dict(zip(_USER_COLS, row))


def update_user_name(user_id: str, name: str) -> dict | None:
    """Rename the caller; None when user_id is unknown.

    Only `name` is mutable here — id, email and role never move through
    this path, so the bearer token (sub+role only) needs no reissue.
    Returns the row shaped like get_user_by_email.
    """
    with connection() as conn, conn.cursor() as cur:
        cur.execute(
            f"""
            UPDATE users
            SET name = %s
            WHERE user_id = %s
            RETURNING {', '.join(_USER_COLS)}
            """,
            (name, user_id),
        )
        row = cur.fetchone()
    return dict(zip(_USER_COLS, row)) if row else None


def get_or_create_pairing_code(user_id: str) -> str | None:
    """Return the doctor's pairing code, minting one on first use.

    The conditional UPDATE + RETURNING makes concurrent callers converge on
    a single code: whoever loses the race re-reads the winner's value
    instead of overwriting it. None for an unknown user_id.
    """
    with connection() as conn, conn.cursor() as cur:
        for _ in range(3):
            cur.execute(
                "SELECT pairing_code FROM users WHERE user_id = %s",
                (user_id,),
            )
            row = cur.fetchone()
            if row is None:
                return None
            if row[0]:
                return row[0]
            cur.execute(
                """
                UPDATE users
                SET pairing_code = %s
                WHERE user_id = %s AND pairing_code IS NULL
                RETURNING pairing_code
                """,
                (generate_pairing_code(), user_id),
            )
            minted = cur.fetchone()
            if minted is not None:
                return minted[0]
            # Concurrent caller won the UPDATE — loop re-reads their code.
        raise RuntimeError("pairing code generation kept colliding")


def find_user_by_pairing_code(code: str) -> dict | None:
    """Resolve a pairing code to its user row; None when the code is unknown."""
    with connection() as conn, conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT {', '.join(_USER_COLS)}
            FROM users
            WHERE pairing_code = %s
            """,
            (code.strip().upper(),),
        )
        row = cur.fetchone()
    return dict(zip(_USER_COLS, row)) if row else None


def link_doctor(patient_id: str, doctor_id: str) -> None:
    """Attach a patient to a doctor; repeating an existing pair is a no-op."""
    with connection() as conn, conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO doctor_patients (doctor_id, patient_id)
            VALUES (%s, %s)
            ON CONFLICT (doctor_id, patient_id) DO NOTHING
            """,
            (doctor_id, patient_id),
        )


def get_doctor_of_patient(patient_id: str) -> dict | None:
    """The doctor currently linked to this patient; None when unlinked.

    Inverse of link_doctor. A patient may be linked to several doctors —
    the newest assignment wins so "my doctor" stays deterministic. The
    users row is joined live, never snapshotted at link time, so a later
    rename is visible on the very next call.
    """
    with connection() as conn, conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT {', '.join(_USER_COLS)}
            FROM doctor_patients dp
            JOIN users ON users.user_id = dp.doctor_id
            WHERE dp.patient_id = %s
            ORDER BY dp.assigned_at DESC
            LIMIT 1
            """,
            (patient_id,),
        )
        row = cur.fetchone()
    return dict(zip(_USER_COLS, row)) if row else None


def unlink_doctor(patient_id: str) -> int:
    """Remove every doctor link for this patient; returns the deleted row count.

    A patient may be linked to several doctors (and get_doctor_of_patient
    only shows the newest), so deleting one row would leave stale links
    behind. No-op on zero rows keeps the endpoint idempotent.
    """
    with connection() as conn, conn.cursor() as cur:
        cur.execute(
            "DELETE FROM doctor_patients WHERE patient_id = %s",
            (patient_id,),
        )
        return cur.rowcount


_DEVICE_COLS = ("device_id", "patient_id", "display_name", "created_at")


def bind_device(patient_id: str, device_id: str,
                display_name: str | None) -> dict | None:
    """Insert or refresh the caller's registry row for a device.

    Returns None when the device is bound to a DIFFERENT patient —
    rebinding someone else's watch would let one account hijack another's
    data attribution. Same-patient rebinding only refreshes display_name.
    """
    with connection() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT patient_id FROM devices WHERE device_id = %s",
            (device_id,),
        )
        row = cur.fetchone()
        if row is not None and str(row[0]) != str(patient_id):
            return None
        cur.execute(
            """
            INSERT INTO devices (device_id, patient_id, display_name)
            VALUES (%s, %s, %s)
            ON CONFLICT (device_id) DO NOTHING
            """,
            (device_id, patient_id, display_name),
        )
        if cur.rowcount == 0:
            # Lost a concurrent insert race — the owner must be the same
            # patient (the pre-check passed) or the device is hijacked.
            cur.execute(
                "SELECT patient_id FROM devices WHERE device_id = %s",
                (device_id,),
            )
            if str(cur.fetchone()[0]) != str(patient_id):
                return None
        cur.execute(
            """
            UPDATE devices
            SET display_name = COALESCE(%s, display_name)
            WHERE device_id = %s AND patient_id = %s
            RETURNING device_id, patient_id::text, display_name, created_at
            """,
            (display_name, device_id, patient_id),
        )
        out = cur.fetchone()
    return dict(zip(_DEVICE_COLS, out))


def get_device(device_id: str) -> dict | None:
    """Registry row for a device_id; None when the device is not registered."""
    with connection() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT device_id, patient_id::text, display_name, created_at
            FROM devices
            WHERE device_id = %s
            """,
            (device_id,),
        )
        row = cur.fetchone()
    return dict(zip(_DEVICE_COLS, row)) if row else None


_WATCH_KINDS = ("garmin_connect", "connect_iq", "demo_band")


def _attach_watch_source(cur, patient_id: str, kind: str, device_id: str) -> str:
    """Idempotently bind a device row to a source on one of the patient's watches.

    Picks the oldest watch lacking this source kind, else creates a watch.
    Callers must have verified the device belongs to the patient.
    """
    # Serialize attaches per patient so concurrent saves share one watch.
    cur.execute(
        "SELECT pg_advisory_xact_lock(hashtext(%s))",
        (f"sleepmonitor:watch_attach:{patient_id}",),
    )
    cur.execute(
        "SELECT watch_id::text FROM watch_sources WHERE device_id = %s",
        (device_id,),
    )
    existing = cur.fetchone()
    if existing is not None:
        return existing[0]
    cur.execute(
        """
        SELECT w.watch_id::text
        FROM watches w
        WHERE w.patient_id = %s::uuid
          AND NOT EXISTS (
              SELECT 1 FROM watch_sources ws
              WHERE ws.watch_id = w.watch_id AND ws.kind = %s
          )
        ORDER BY w.created_at, w.watch_id
        LIMIT 1
        """,
        (patient_id, kind),
    )
    row = cur.fetchone()
    if row is None:
        cur.execute(
            """
            INSERT INTO watches (patient_id)
            VALUES (%s::uuid)
            RETURNING watch_id::text
            """,
            (patient_id,),
        )
        watch_id = cur.fetchone()[0]
    else:
        watch_id = row[0]
    cur.execute(
        """
        INSERT INTO watch_sources (watch_id, kind, device_id)
        VALUES (%s::uuid, %s, %s)
        ON CONFLICT DO NOTHING
        """,
        (watch_id, kind, device_id),
    )
    if cur.rowcount == 0:
        cur.execute(
            "SELECT watch_id::text FROM watch_sources WHERE device_id = %s",
            (device_id,),
        )
        existing = cur.fetchone()
        if existing is not None:
            return existing[0]
    return watch_id


def _backfill_watches(cur) -> None:
    """Attach legacy device rows to watches on startup (garmin, CIQ, demo band).

    Rows already referenced by watch_sources are skipped, so repeated API
    starts are a no-op; any remaining device row maps as demo_band.
    """
    cur.execute(
        "SELECT pg_advisory_xact_lock(hashtext('sleepmonitor:watch_backfill'))"
    )
    cur.execute(
        """
        SELECT d.device_id, d.patient_id::text
        FROM devices d
        WHERE d.device_id LIKE %s
          AND NOT EXISTS (
              SELECT 1 FROM watch_sources ws WHERE ws.device_id = d.device_id
          )
        ORDER BY d.created_at, d.device_id
        """,
        ("garmin-%",),
    )
    garmin_rows = cur.fetchall()
    cur.execute(
        """
        SELECT d.device_id, d.patient_id::text
        FROM devices d
        WHERE d.device_id = 'venu3-ciq-001'
          AND NOT EXISTS (
              SELECT 1 FROM watch_sources ws WHERE ws.device_id = d.device_id
          )
        """
    )
    ciq_rows = cur.fetchall()
    # Garmin rows first so venu3-ciq-001 joins that patient's new watch.
    for kind, rows in (("garmin_connect", garmin_rows), ("connect_iq", ciq_rows)):
        for device_id, patient_id in rows:
            _attach_watch_source(cur, patient_id, kind, device_id)
    cur.execute(
        """
        SELECT d.device_id, d.patient_id::text
        FROM devices d
        WHERE NOT EXISTS (
            SELECT 1 FROM watch_sources ws WHERE ws.device_id = d.device_id
        )
        ORDER BY d.created_at, d.device_id
        """
    )
    demo_rows = cur.fetchall()
    for device_id, patient_id in demo_rows:
        _attach_watch_source(cur, patient_id, "demo_band", device_id)


def create_watch(patient_id: str, display_name: str | None = None) -> dict:
    """Create an empty watch owned by the patient."""
    with connection() as conn, conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO watches (patient_id, display_name)
            VALUES (%s::uuid, %s)
            RETURNING watch_id::text, display_name, created_at
            """,
            (patient_id, display_name),
        )
        watch_id, name, created_at = cur.fetchone()
    return {
        "watch_id": watch_id,
        "display_name": name,
        "created_at": created_at,
        "sources": [],
    }


def ensure_watch_source(patient_id: str, kind: str, device_id: str) -> str | None:
    """Attach device_id as `kind` to the patient's watch; None if not theirs."""
    if kind not in _WATCH_KINDS:
        raise ValueError(f"unsupported watch source kind: {kind}")
    with connection() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT 1 FROM devices
            WHERE device_id = %s AND patient_id = %s::uuid
            """,
            (device_id, patient_id),
        )
        if cur.fetchone() is None:
            return None
        return _attach_watch_source(cur, patient_id, kind, device_id)


def _watch_rows(
    cur, patient_id: str | None = None, watch_id: str | None = None
) -> list[dict]:
    clauses: list[str] = []
    params: list[str] = []
    if patient_id is not None:
        clauses.append("w.patient_id = %s::uuid")
        params.append(patient_id)
    if watch_id is not None:
        clauses.append("w.watch_id = %s::uuid")
        params.append(watch_id)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    cur.execute(
        f"""
        SELECT w.watch_id::text, w.display_name, w.created_at,
               ws.kind, ws.device_id, d.display_name, ws.created_at
        FROM watches w
        LEFT JOIN watch_sources ws ON ws.watch_id = w.watch_id
        LEFT JOIN devices d ON d.device_id = ws.device_id
        {where}
        ORDER BY w.created_at, w.watch_id, ws.kind
        """,
        tuple(params),
    )
    watches: list[dict] = []
    by_id: dict[str, dict] = {}
    for (
        row_watch_id, watch_name, watch_created,
        kind, device_id, device_name, source_created,
    ) in cur.fetchall():
        watch = by_id.get(row_watch_id)
        if watch is None:
            watch = {
                "watch_id": row_watch_id,
                "display_name": watch_name,
                "created_at": watch_created,
                "sources": [],
            }
            by_id[row_watch_id] = watch
            watches.append(watch)
        if kind is not None:
            watch["sources"].append({
                "kind": kind,
                "device_id": device_id,
                "display_name": device_name,
                "created_at": source_created,
            })
    return watches


def list_watches(patient_id: str) -> list[dict]:
    """The patient's watches with their sources, oldest watch first."""
    with connection() as conn, conn.cursor() as cur:
        return _watch_rows(cur, patient_id=patient_id)


def get_watch(watch_id: str) -> dict | None:
    """One watch with its source rows in the list_watches shape."""
    with connection() as conn, conn.cursor() as cur:
        rows = _watch_rows(cur, watch_id=watch_id)
    return rows[0] if rows else None


def _prune_empty_watches(cur, patient_id: str) -> int:
    cur.execute(
        """
        DELETE FROM watches w
        WHERE w.patient_id = %s::uuid
          AND NOT EXISTS (
              SELECT 1 FROM watch_sources ws WHERE ws.watch_id = w.watch_id
          )
        """,
        (patient_id,),
    )
    return cur.rowcount


def prune_empty_watches(patient_id: str) -> int:
    """Delete the patient's watches that no longer have any source rows."""
    with connection() as conn, conn.cursor() as cur:
        return _prune_empty_watches(cur, patient_id)


def list_devices(patient_id: str) -> list[dict]:
    """The calling patient's bound devices, oldest first."""
    with connection() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT device_id, patient_id::text, display_name, created_at
            FROM devices
            WHERE patient_id = %s
            ORDER BY created_at, device_id
            """,
            (patient_id,),
        )
        rows = cur.fetchall()
    return [dict(zip(_DEVICE_COLS, row)) for row in rows]


def delete_device(
    patient_id: str, device_id: str, *, clear_garmin_key: bool = False
) -> bool:
    """Delete the caller's device row; optionally clear their Garmin key atomically.

    Returns False when the device is absent or owned by another patient so
    callers cannot distinguish the two cases.
    """
    with connection() as conn, conn.cursor() as cur:
        cur.execute(
            """
            DELETE FROM devices
            WHERE device_id = %s AND patient_id = %s
            RETURNING device_id
            """,
            (device_id, patient_id),
        )
        if cur.fetchone() is None:
            return False
        # Explicit token revocation; the devices FK cascade also removes them.
        _delete_ciq_device_tokens(cur, device_id)
        # watch_sources cascade from the device row; drop any watch left sourceless.
        _prune_empty_watches(cur, patient_id)
        if clear_garmin_key:
            cur.execute(
                "DELETE FROM garmin_keys WHERE patient_id = %s",
                (patient_id,),
            )
    return True


CIQ_PAIRING_TTL_SECONDS = 600
CIQ_PAIRING_CONFIRM_EXTEND_SECONDS = 300
CIQ_PAIRING_PENDING_CAP = 200


def sha256_hex(value: str) -> str:
    """SHA-256 hex digest; pairing codes and device tokens are stored hashed only."""
    return hashlib.sha256(value.encode()).hexdigest()


def generate_watch_pairing_code() -> str:
    """8-symbol watch pairing code (40 bits) from the doctor-code alphabet."""
    return "".join(secrets.choice(_PAIRING_ALPHABET) for _ in range(8))


def create_ciq_pairing_request(now: datetime) -> dict | None:
    """Mint a pending watch pairing request; None when the pending cap is full.

    Returns the plaintext code once for the response; only its SHA-256 hash
    and the reserved device_id are stored. Expired pending rows are pruned.
    """
    with connection() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT pg_advisory_xact_lock(hashtext('sleepmonitor:ciq_pairing'))"
        )
        cur.execute(
            """
            DELETE FROM ciq_pairing_requests
            WHERE status = 'pending' AND expires_at <= %s
            """,
            (now,),
        )
        cur.execute(
            """
            SELECT count(*) FROM ciq_pairing_requests
            WHERE status = 'pending' AND expires_at > %s
            """,
            (now,),
        )
        if cur.fetchone()[0] >= CIQ_PAIRING_PENDING_CAP:
            return None
        expires_at = now + timedelta(seconds=CIQ_PAIRING_TTL_SECONDS)
        for _ in range(5):
            code = generate_watch_pairing_code()
            device_id = f"ciq-{uuid.uuid4()}"
            cur.execute(
                """
                INSERT INTO ciq_pairing_requests
                    (code_hash, device_id, status, expires_at)
                VALUES (%s, %s, 'pending', %s)
                ON CONFLICT DO NOTHING
                RETURNING request_id::text, device_id, expires_at
                """,
                (sha256_hex(code), device_id, expires_at),
            )
            row = cur.fetchone()
            if row is not None:
                return {
                    "code": f"{code[:4]}-{code[4:]}",
                    "device_id": row[1],
                    "request_id": row[0],
                    "expires_at": row[2],
                }
        raise RuntimeError("could not mint a unique pairing request")


_PAIRING_REQUEST_COLS = (
    "request_id", "code_hash", "device_id", "status", "patient_id",
    "created_at", "expires_at", "confirmed_at", "consumed_at",
)


def get_ciq_pairing_request(code_hash: str) -> dict | None:
    """Pairing request by code hash; None when unknown."""
    with connection() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT request_id::text, code_hash, device_id, status,
                   patient_id::text, created_at, expires_at,
                   confirmed_at, consumed_at
            FROM ciq_pairing_requests
            WHERE code_hash = %s
            """,
            (code_hash,),
        )
        row = cur.fetchone()
    return dict(zip(_PAIRING_REQUEST_COLS, row)) if row else None


def confirm_ciq_pairing(
    code_hash: str, patient_id: str, display_name: str | None, now: datetime
) -> dict:
    """Atomically bind a pending code to the patient and their watch.

    Returns {"status": "not_found"|"expired"|"conflict"} or
    {"status": "confirmed", "device_id": ..., "watch": <watch object>}.
    """
    with connection() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT request_id::text, device_id, status, patient_id::text,
                   expires_at
            FROM ciq_pairing_requests
            WHERE code_hash = %s
            FOR UPDATE
            """,
            (code_hash,),
        )
        row = cur.fetchone()
        if row is None:
            return {"status": "not_found"}
        request_id, device_id, status, owner_id, expires_at = row
        if status == "consumed":
            return {"status": "conflict"}
        if expires_at <= now:
            return {"status": "expired"}
        if status == "confirmed":
            if owner_id != patient_id:
                return {"status": "conflict"}
            cur.execute(
                """
                SELECT ws.watch_id::text
                FROM watch_sources ws
                JOIN devices d ON d.device_id = ws.device_id
                WHERE ws.device_id = %s AND d.patient_id = %s::uuid
                """,
                (device_id, patient_id),
            )
            watch_row = cur.fetchone()
            if watch_row is None:
                return {"status": "conflict"}
            watch = _watch_rows(cur, watch_id=watch_row[0])
            return {
                "status": "confirmed",
                "device_id": device_id,
                "watch": watch[0],
            }
        cur.execute(
            """
            INSERT INTO devices (device_id, patient_id, display_name)
            VALUES (%s, %s::uuid, %s)
            ON CONFLICT (device_id) DO NOTHING
            """,
            (device_id, patient_id, "Connect IQ"),
        )
        cur.execute(
            "SELECT patient_id::text FROM devices WHERE device_id = %s",
            (device_id,),
        )
        if cur.fetchone()[0] != patient_id:
            return {"status": "conflict"}
        watch_id = _attach_watch_source(cur, patient_id, "connect_iq", device_id)
        if display_name:
            cur.execute(
                """
                UPDATE watches SET display_name = %s
                WHERE watch_id = %s::uuid AND display_name IS NULL
                """,
                (display_name, watch_id),
            )
        extended = max(
            expires_at,
            now + timedelta(seconds=CIQ_PAIRING_CONFIRM_EXTEND_SECONDS),
        )
        cur.execute(
            """
            UPDATE ciq_pairing_requests
            SET status = 'confirmed', patient_id = %s::uuid,
                confirmed_at = %s, expires_at = %s
            WHERE request_id = %s::uuid
            """,
            (patient_id, now, extended, request_id),
        )
        watch = _watch_rows(cur, watch_id=watch_id)
        return {"status": "confirmed", "device_id": device_id, "watch": watch[0]}


def consume_ciq_pairing_request(
    code_hash: str, token_hash: str, now: datetime
) -> dict:
    """Single-use claim: mark confirmed rows consumed and store the token hash.

    Returns {"status": "not_found"|"expired"|"consumed"|"pending"|"claimed",
    "device_id": ...} (device_id present only when claimed).
    """
    with connection() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT request_id::text, device_id, status, expires_at
            FROM ciq_pairing_requests
            WHERE code_hash = %s
            FOR UPDATE
            """,
            (code_hash,),
        )
        row = cur.fetchone()
        if row is None:
            return {"status": "not_found"}
        request_id, device_id, status, expires_at = row
        if status == "consumed":
            return {"status": "consumed"}
        if expires_at <= now:
            return {"status": "expired"}
        if status == "pending":
            return {"status": "pending"}
        cur.execute(
            """
            UPDATE ciq_pairing_requests
            SET status = 'consumed', consumed_at = %s
            WHERE request_id = %s::uuid
            """,
            (now, request_id),
        )
        _upsert_ciq_device_token(cur, token_hash, device_id)
        return {"status": "claimed", "device_id": device_id}


def _upsert_ciq_device_token(cur, token_hash: str, device_id: str) -> None:
    cur.execute(
        """
        INSERT INTO ciq_device_tokens (token_hash, device_id)
        VALUES (%s, %s)
        ON CONFLICT (device_id) DO UPDATE
        SET token_hash = EXCLUDED.token_hash,
            created_at = NOW(),
            last_used_at = NULL,
            revoked_at = NULL
        """,
        (token_hash, device_id),
    )


def insert_ciq_device_token(token_hash: str, device_id: str) -> None:
    """Store a hashed device token for a registered device (upsert)."""
    with connection() as conn, conn.cursor() as cur:
        _upsert_ciq_device_token(cur, token_hash, device_id)


def lookup_ciq_device_token(token_hash: str) -> dict | None:
    """Live token's device_id + patient_id; None when unknown/revoked/deleted."""
    with connection() as conn, conn.cursor() as cur:
        cur.execute(
            """
            UPDATE ciq_device_tokens t
            SET last_used_at = NOW()
            FROM devices d
            WHERE t.token_hash = %s
              AND d.device_id = t.device_id
              AND t.revoked_at IS NULL
            RETURNING t.device_id, d.patient_id::text
            """,
            (token_hash,),
        )
        row = cur.fetchone()
    if row is None:
        return None
    return {"device_id": row[0], "patient_id": row[1]}


def _delete_ciq_device_tokens(cur, device_id: str) -> int:
    cur.execute(
        "DELETE FROM ciq_device_tokens WHERE device_id = %s",
        (device_id,),
    )
    return cur.rowcount


def revoke_ciq_device_tokens(device_id: str) -> int:
    """Delete any device tokens for device_id; idempotent."""
    with connection() as conn, conn.cursor() as cur:
        return _delete_ciq_device_tokens(cur, device_id)


def upsert_garmin_key(
    patient_id: str,
    api_key_enc: bytes,
    key_last4: str,
    expires_on: date | None,
) -> dict:
    """Store a patient's encrypted Garmin API key and queue a fetch.

    Re-saving a key flips status back to active and marks last_fetch_status
    'queued' so the host worker picks up the fresh credentials immediately;
    the plaintext key never reaches the DB layer.
    """
    with connection() as conn, conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO garmin_keys
                (patient_id, api_key_enc, key_last4, expires_on,
                 status, updated_at, last_fetch_status)
            VALUES (%s, %s, %s, %s, 'active', NOW(), 'queued')
            ON CONFLICT (patient_id) DO UPDATE
            SET api_key_enc = EXCLUDED.api_key_enc,
                key_last4 = EXCLUDED.key_last4,
                expires_on = EXCLUDED.expires_on,
                status = 'active',
                updated_at = NOW(),
                last_fetch_status = 'queued'
            RETURNING key_last4, expires_on, updated_at
            """,
            (patient_id, psycopg2.Binary(api_key_enc), key_last4, expires_on),
        )
        key_last4_out, expires_on_out, updated_at = cur.fetchone()
    return {
        "key_last4": key_last4_out,
        "expires_on": expires_on_out.isoformat() if expires_on_out else None,
        "updated_at": updated_at.astimezone(UTC).isoformat(),
    }


def get_garmin_key_status(patient_id: str) -> dict:
    """Display status for a patient's Garmin key; nulls when no row exists.

    Deliberately never selects api_key_enc — responses only ever carry the
    last-4 hint and fetch metadata.
    """
    with connection() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT key_last4, expires_on, updated_at,
                   last_fetch_at, last_fetch_night, last_fetch_status
            FROM garmin_keys
            WHERE patient_id = %s
            """,
            (patient_id,),
        )
        row = cur.fetchone()
    if row is None:
        return {
            "configured": False,
            "key_last4": None,
            "expires_on": None,
            "updated_at": None,
            "last_fetch_at": None,
            "last_fetch_night": None,
            "last_fetch_status": None,
        }
    (key_last4, expires_on, updated_at,
     last_fetch_at, last_fetch_night, last_fetch_status) = row
    return {
        "configured": True,
        "key_last4": key_last4,
        "expires_on": expires_on.isoformat() if expires_on else None,
        "updated_at": updated_at.astimezone(UTC).isoformat(),
        "last_fetch_at": (
            last_fetch_at.astimezone(UTC).isoformat() if last_fetch_at else None
        ),
        "last_fetch_night": (
            last_fetch_night.isoformat() if last_fetch_night else None
        ),
        "last_fetch_status": last_fetch_status,
    }


def delete_garmin_key(patient_id: str) -> None:
    """Delete a patient's Garmin key row; a missing row is a no-op."""
    with connection() as conn, conn.cursor() as cur:
        cur.execute(
            "DELETE FROM garmin_keys WHERE patient_id = %s",
            (patient_id,),
        )


def get_garmin_key_encrypted(patient_id: str) -> bytes | None:
    """Return the Fernet token for the job; None when no key is stored."""
    with connection() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT api_key_enc FROM garmin_keys WHERE patient_id = %s",
            (patient_id,),
        )
        row = cur.fetchone()
    return bytes(row[0]) if row is not None else None


# PatientDetailScreen maps over medicalHistory as {id, date, type, note,
# doctor} records — a bare string would crash its .map, so each TEXT line
# is shaped into one record. A trailing "diagnosed YYYY" becomes the badge
# date instead of sitting inside the note.
_HISTORY_DATE_RE = re.compile(r"[,\s]+(?:diagnosed|treated)\s+(\d{4})$", re.IGNORECASE)


def _history_records(medical_history: str | None) -> list[dict]:
    """Shape users.medical_history lines into the records the app renders."""
    records = []
    for index, line in enumerate(x.strip() for x in (medical_history or "").splitlines()):
        if not line:
            continue
        match = _HISTORY_DATE_RE.search(line)
        note, date = (line[:match.start()].rstrip(" ,"), match.group(1)) if match else (line, "")
        records.append({
            # Stable per line order; the app only uses it as a React key.
            "id": f"mh{index}",
            "date": date,
            "type": "Diagnosis",
            "note": note,
            "doctor": "",
        })
    return records


def list_doctor_patients(doctor_id: str) -> list[dict]:
    """Roster for the calling doctor: linked patients + their data snapshot.

    One LATERAL query per concern keeps this batched (no per-patient
    round-trips); the latest-reading lookup rides the (patient_id, ts
    DESC) index. LEFT JOINs keep freshly paired patients (no devices, no
    data) in the roster — completeness beats activity for the demo. Each
    row also carries the patient's physical profile under the exact keys
    the app reads; BMI is computed client-side, never sent.
    """
    with connection() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT
                u.user_id::text, u.email, u.name,
                u.age, u.weight_kg, u.height_cm, u.medical_history,
                COALESCE(dev.devices, '[]'::json),
                COALESCE(wch.watches, '[]'::json),
                lr.ts, lr.spo2, lr.heart_rate,
                ls.session_id::text, ls.started_at, ls.ended_at,
                COALESCE(ls.total_readings, 0), COALESCE(ls.missing_readings, 0)
            FROM users u
            JOIN doctor_patients dp
                 ON dp.patient_id = u.user_id AND dp.doctor_id = %s::uuid
            LEFT JOIN LATERAL (
                SELECT json_agg(
                           json_build_object('device_id', d.device_id,
                                             'display_name', d.display_name)
                           ORDER BY d.created_at, d.device_id
                       ) AS devices
                FROM devices d
                WHERE d.patient_id = u.user_id
            ) dev ON TRUE
            LEFT JOIN LATERAL (
                SELECT json_agg(
                           json_build_object(
                               'watch_id', w.watch_id::text,
                               'display_name', w.display_name,
                               'created_at', w.created_at,
                               'sources', (
                                   SELECT COALESCE(json_agg(
                                              json_build_object(
                                                  'kind', ws.kind,
                                                  'device_id', ws.device_id,
                                                  'display_name', d.display_name,
                                                  'created_at', ws.created_at
                                              ) ORDER BY ws.kind
                                          ), '[]'::json)
                                   FROM watch_sources ws
                                   JOIN devices d ON d.device_id = ws.device_id
                                   WHERE ws.watch_id = w.watch_id
                               )
                           ) ORDER BY w.created_at, w.watch_id
                       ) AS watches
                FROM watches w
                WHERE w.patient_id = u.user_id
            ) wch ON TRUE
            LEFT JOIN LATERAL (
                SELECT r.ts, r.spo2, r.heart_rate
                FROM readings r
                WHERE r.patient_id = u.user_id
                ORDER BY r.ts DESC
                LIMIT 1
            ) lr ON TRUE
            LEFT JOIN LATERAL (
                SELECT s.session_id, s.started_at, s.ended_at,
                       st.total_readings, st.missing_readings
                FROM sessions s
                LEFT JOIN session_stats st ON st.session_id = s.session_id
                WHERE s.patient_id = u.user_id
                ORDER BY s.started_at DESC
                LIMIT 1
            ) ls ON TRUE
            WHERE u.role = 'patient'
            ORDER BY u.name, u.email
            """,
            (doctor_id,),
        )
        rows = cur.fetchall()
    patients = []
    for (uid, email, name, age, weight, height, history,
         devices, watches, r_ts, spo2, hr,
         s_id, started_at, ended_at, total, missing) in rows:
        patients.append({
            "id": uid,
            "email": email,
            "name": name,
            # NUMERIC arrives as Decimal — float keeps the JSON numbers plain
            # for the app's `${weight} kg` style rendering.
            "age": age,
            "weight": None if weight is None else float(weight),
            "height": None if height is None else float(height),
            "medicalHistory": _history_records(history),
            "devices": devices,
            "watches": watches,
            "last_reading": None if r_ts is None else {
                "ts": r_ts,
                "spo2": spo2,
                "heart_rate": hr,
            },
            "last_session": None if s_id is None else {
                "session_id": s_id,
                "started_at": started_at,
                "ended_at": ended_at,
                "total_readings": total,
                "missing_readings": missing,
            },
        })
    return patients


def list_doctor_alerts(doctor_id: str) -> list[dict]:
    """Alert history for the calling doctor's linked patients, newest first.

    Scoped by the doctor_patients join exactly like list_doctor_patients,
    so alerts of unlinked patients never leak across doctors. Hard cap of
    50 rows, no pagination — the Alerts tab renders a recent-events feed,
    not an archive.
    """
    with connection() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT a.alert_id, a.patient_id::text, u.name,
                   a.severity, a.spo2, a.heart_rate, a.ts, a.session_id::text
            FROM alerts a
            JOIN users u
                 ON u.user_id = a.patient_id AND u.role = 'patient'
            JOIN doctor_patients dp
                 ON dp.patient_id = a.patient_id AND dp.doctor_id = %s::uuid
            ORDER BY a.ts DESC
            LIMIT 50
            """,
            (doctor_id,),
        )
        rows = cur.fetchall()
    # Alerts ride idx_alerts_patient_ts; FLOAT columns arrive as Python
    # floats, so only the UUIDs and the ISO timestamp need shaping.
    return [
        {
            "alert_id": alert_id,
            "patient_id": patient_id,
            "patient_name": name,
            "severity": severity,
            "spo2": spo2,
            "heart_rate": heart_rate,
            # Contract fixes UTC: normalize so a non-UTC server clock can't
            # shift the offset the app receives.
            "ts": ts.astimezone(UTC).isoformat(),
            "session_id": session_id,
        }
        for (alert_id, patient_id, name, severity, spo2, heart_rate,
             ts, session_id) in rows
    ]


_EPOCH_UTC = datetime(1970, 1, 1, tzinfo=UTC)


def _utc_iso(value: datetime | None) -> str | None:
    """UTC ISO-8601 string for TIMESTAMPTZ values; None passes through."""
    return value.astimezone(UTC).isoformat() if value is not None else None


def _epoch_ms(value: datetime | None) -> int | None:
    """TIMESTAMPTZ → epoch milliseconds; integer math avoids float rounding."""
    if value is None:
        return None
    delta = value.astimezone(UTC) - _EPOCH_UTC
    return (delta.days * 86400 + delta.seconds) * 1000 + delta.microseconds // 1000


def _plain_float(value) -> float | None:
    """Cast DB numeric/float to plain float; None passes through."""
    return None if value is None else float(value)


def _reading_entry(
    patient_id: str,
    seq: int,
    ts: datetime,
    published_at: datetime | None,
    tier: str | None,
    spo2,
    heart_rate,
    hrv,
    motion,
    mqtt_topic: str | None,
    reason: str | None,
) -> dict:
    """Shape one persisted reading for the patient's latest-session snapshot."""
    segment = tier.lower() if tier else "background"
    return {
        "seq": seq,
        "ts": _utc_iso(ts),
        "publishedAt": _epoch_ms(published_at),
        "tier": tier,
        "spo2": _plain_float(spo2),
        "heartRate": _plain_float(heart_rate),
        "hrv": _plain_float(hrv),
        "motion": _plain_float(motion),
        # Alert topic wins when the alert carried one; otherwise the canonical
        # topic the publisher used for that tier.
        "topic": mqtt_topic or f"patient/{patient_id}/sleep/{segment}",
        "reason": reason or "",
    }


def latest_patient_session(patient_id: str) -> dict | None:
    """Snapshot of the patient's newest reading-bearing session; None if none.

    A session is selectable only when both `sessions.patient_id` and the
    matching `readings.patient_id` equal the caller, so zero-reading sessions
    are skipped and cross-patient rows can never select or leak into a body.

    `stats` counts persisted readings only, by tier, and `total` is their
    sum — background-stats messages are never stored in `readings`, so this
    intentionally differs from the publisher's live session stats.
    `readings` holds the newest 500 seqs in `seq ASC` order; `latest` is the
    highest-seq reading of the session (same shape as a `readings` entry).
    Timestamps (`ts`, `startedAt`, `endedAt`) are UTC ISO-8601 strings;
    `publishedAt` is integer epoch milliseconds or None.
    """
    with connection() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT s.session_id::text, s.device_id, s.started_at, s.ended_at
            FROM sessions s
            WHERE s.patient_id = %s::uuid
              AND EXISTS (
                  SELECT 1
                  FROM readings r
                  WHERE r.session_id = s.session_id
                    AND r.patient_id = %s::uuid
              )
            ORDER BY s.started_at DESC, s.session_id DESC
            LIMIT 1
            """,
            (patient_id, patient_id),
        )
        session_row = cur.fetchone()
        if session_row is None:
            return None
        session_id, device_id, started_at, ended_at = session_row

        cur.execute(
            """
            SELECT
                COUNT(*) FILTER (WHERE tier = 'Critical'),
                COUNT(*) FILTER (WHERE tier = 'Important'),
                COUNT(*) FILTER (WHERE tier = 'Normal'),
                COUNT(*) FILTER (WHERE tier = 'Background')
            FROM readings
            WHERE session_id = %s::uuid AND patient_id = %s::uuid
            """,
            (session_id, patient_id),
        )
        critical, important, normal, background = cur.fetchone()
        total = critical + important + normal + background

        cur.execute(
            """
            SELECT r.seq, r.ts, r.published_at, r.tier,
                   r.spo2, r.heart_rate, r.hrv, r.motion,
                   a.mqtt_topic, a.reason
            FROM readings r
            LEFT JOIN alerts a
                   ON a.session_id = r.session_id
                  AND a.seq = r.seq
                  AND a.patient_id = r.patient_id
            WHERE r.session_id = %s::uuid
              AND r.patient_id = %s::uuid
            ORDER BY r.seq DESC
            LIMIT 500
            """,
            (session_id, patient_id),
        )
        reading_rows = cur.fetchall()

    readings = [
        _reading_entry(
            patient_id, seq, ts, published_at, tier,
            spo2, heart_rate, hrv, motion, mqtt_topic, reason,
        )
        for (seq, ts, published_at, tier,
             spo2, heart_rate, hrv, motion, mqtt_topic, reason)
        in reversed(reading_rows)
    ]
    return {
        "sessionId": session_id,
        "deviceId": device_id,
        "startedAt": _utc_iso(started_at),
        "endedAt": _utc_iso(ended_at),
        "totalReadings": total,
        "stats": {
            "critical": critical,
            "important": important,
            "normal": normal,
            "background": background,
            "total": total,
        },
        "latest": readings[-1],
        "readings": readings,
    }


DAY_READINGS_LIMIT = 2000
DAY_WINDOW_MAX_SPAN = timedelta(hours=48)


def patient_day_summary(patient_id: str, start: datetime, end: datetime) -> dict:
    """One patient's readings and aggregates for the half-open [start, end) window.

    Every query scopes both readings and their sessions to the caller so a
    cross-patient or unlinked row never counts or leaks. `stats`/`vitals`
    cover all in-window rows while `readings` is capped at the earliest
    DAY_READINGS_LIMIT rows; `truncated` flags the short page.
    """
    limit = DAY_READINGS_LIMIT
    with connection() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT
                COUNT(*) FILTER (WHERE r.tier = 'Critical'),
                COUNT(*) FILTER (WHERE r.tier = 'Important'),
                COUNT(*) FILTER (WHERE r.tier = 'Normal'),
                COUNT(*) FILTER (WHERE r.tier = 'Background'),
                MIN(r.spo2), AVG(r.spo2), MAX(r.spo2),
                MIN(r.heart_rate), AVG(r.heart_rate), MAX(r.heart_rate),
                MIN(r.hrv), AVG(r.hrv), MAX(r.hrv)
            FROM readings r
            JOIN sessions s
              ON s.session_id = r.session_id
             AND s.patient_id = %s::uuid
            WHERE r.patient_id = %s::uuid
              AND r.ts >= %s AND r.ts < %s
            """,
            (patient_id, patient_id, start, end),
        )
        (
            critical, important, normal, background,
            spo2_min, spo2_avg, spo2_max,
            hr_min, hr_avg, hr_max,
            hrv_min, hrv_avg, hrv_max,
        ) = cur.fetchone()

        cur.execute(
            """
            SELECT r.session_id::text, s.started_at, s.ended_at, COUNT(*)
            FROM readings r
            JOIN sessions s
              ON s.session_id = r.session_id
             AND s.patient_id = %s::uuid
            WHERE r.patient_id = %s::uuid
              AND r.ts >= %s AND r.ts < %s
            GROUP BY r.session_id, s.started_at, s.ended_at
            ORDER BY s.started_at ASC, r.session_id ASC
            """,
            (patient_id, patient_id, start, end),
        )
        session_rows = cur.fetchall()

        cur.execute(
            """
            SELECT r.seq, r.session_id::text, r.ts, r.published_at, r.tier,
                   r.spo2, r.heart_rate, r.hrv, r.motion
            FROM readings r
            JOIN sessions s
              ON s.session_id = r.session_id
             AND s.patient_id = %s::uuid
            WHERE r.patient_id = %s::uuid
              AND r.ts >= %s AND r.ts < %s
            ORDER BY r.ts ASC, r.seq ASC
            LIMIT %s
            """,
            (patient_id, patient_id, start, end, limit),
        )
        reading_rows = cur.fetchall()

    def metric(low, avg, high) -> dict:
        return {
            "min": _plain_float(low),
            "avg": round(float(avg), 1) if avg is not None else None,
            "max": _plain_float(high),
        }

    total = critical + important + normal + background
    readings = [
        {
            "seq": seq,
            "sessionId": session_id,
            "ts": _utc_iso(ts),
            "publishedAt": _epoch_ms(published_at),
            "tier": tier,
            "spo2": _plain_float(spo2),
            "heartRate": _plain_float(heart_rate),
            "hrv": _plain_float(hrv),
            "motion": _plain_float(motion),
        }
        for (seq, session_id, ts, published_at, tier,
             spo2, heart_rate, hrv, motion) in reading_rows
    ]
    return {
        "window": {"from": _utc_iso(start), "to": _utc_iso(end)},
        "stats": {
            "critical": critical,
            "important": important,
            "normal": normal,
            "background": background,
            "total": total,
        },
        "vitals": {
            "spo2": metric(spo2_min, spo2_avg, spo2_max),
            "heartRate": metric(hr_min, hr_avg, hr_max),
            "hrv": metric(hrv_min, hrv_avg, hrv_max),
        },
        "sessions": [
            {
                "sessionId": session_id,
                "startedAt": _utc_iso(started_at),
                "endedAt": _utc_iso(ended_at),
                "readings": count,
            }
            for (session_id, started_at, ended_at, count) in session_rows
        ],
        "readings": readings,
        "truncated": total > len(readings),
        "totalReadings": total,
    }


# ── Admin (system-operator) queries ────────────────────────────
# Every /admin/* endpoint routes through these; like the user-scoped ones
# above they never return password_hash in a shaped response.

def list_users() -> list[dict]:
    """Every account for GET /admin/users, oldest first.

    Exactly the five operator fields — password_hash is never selected, so
    it cannot leak into a response shape by accident.
    """
    with connection() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT user_id::text, email, name, role, created_at
            FROM users
            ORDER BY created_at, email
            """
        )
        rows = cur.fetchall()
    return [
        {
            "id": user_id,
            "email": email,
            "name": name,
            "role": role,
            "created_at": created.astimezone(UTC).isoformat(),
        }
        for (user_id, email, name, role, created) in rows
    ]


def update_user_password(user_id: str, password_hash: str) -> dict | None:
    """Overwrite the stored hash for admin password reset; None when unknown.

    Deliberately separate from update_user_name so a rename can never carry
    a credential write. Returns the row shaped like get_user_by_email; the
    hash stays server-side as everywhere else.
    """
    with connection() as conn, conn.cursor() as cur:
        cur.execute(
            f"""
            UPDATE users
            SET password_hash = %s
            WHERE user_id = %s
            RETURNING {', '.join(_USER_COLS)}
            """,
            (password_hash, user_id),
        )
        row = cur.fetchone()
    return dict(zip(_USER_COLS, row)) if row else None


def delete_user(user_id: str) -> dict | None:
    """Hard-delete an account; dependent rows cascade from the schema.

    Returns the deleted row shaped like update_user_password, or None when
    unknown. Broker ACLs are regenerated from users + doctor_patients by
    deploy/sync-mqtt-auth.sh — derived MQTT credentials for the deleted uuid
    stay valid at the broker until that sync, same operational contract as
    link/unlink doctor.
    """
    with connection() as conn, conn.cursor() as cur:
        cur.execute(
            f"""
            DELETE FROM users
            WHERE user_id = %s
            RETURNING {', '.join(_USER_COLS)}
            """,
            (user_id,),
        )
        row = cur.fetchone()
    return dict(zip(_USER_COLS, row)) if row else None


def db_health() -> dict:
    """DB reachability + newest-reading timestamp for GET /admin/health.

    Wrapped so a down database degrades to reachable=false instead of a
    500 — a health endpoint must describe failures, not raise them. The
    MAX(ts) over readings doubles as the ingest-liveness proxy: null means
    the pipeline has never persisted a reading.
    """
    out: dict = {"reachable": False, "last_data_received": None}
    row = None
    try:
        with connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT 1")
            cur.fetchone()
            out["reachable"] = True
            cur.execute("SELECT MAX(ts) FROM readings")
            row = cur.fetchone()
    except psycopg2.Error:
        return out
    if row is not None and row[0] is not None:
        out["last_data_received"] = row[0].astimezone(UTC).isoformat()
    return out


def list_recent_qos_sessions(limit: int = 20) -> list[dict]:
    """Recent QoS delivery accounting (session_stats), newest computed first.

    GET /admin/qos-sessions — the pipeline-health view of the ingest
    worker's accounting: expected = last publisher seq + 1, received = rows
    persisted, missing = QoS 0 packets dropped in transit. delivery_pct is
    null while nothing was expected, since an empty session has no
    meaningful delivery ratio. Hard cap keeps it a health view, not an
    archive.
    """
    with connection() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT st.session_id::text,
                   st.expected_readings, st.received_readings, st.missing_readings,
                   CASE WHEN st.expected_readings > 0
                        THEN ROUND(st.received_readings * 100.0
                                   / st.expected_readings, 1)
                        ELSE NULL END,
                   st.computed_at
            FROM session_stats st
            ORDER BY st.computed_at DESC
            LIMIT %s
            """,
            (limit,),
        )
        rows = cur.fetchall()
    return [
        {
            "session_id": session_id,
            "expected_readings": expected,
            "received_readings": received,
            "missing_readings": missing,
            # ROUND(numeric) arrives as Decimal — float keeps plain JSON.
            "delivery_pct": None if pct is None else float(pct),
            "computed_at": computed.astimezone(UTC).isoformat(),
        }
        for (session_id, expected, received, missing, pct, computed) in rows
    ]
