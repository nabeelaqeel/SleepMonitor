"""Nightly per-patient Garmin Personal API job: fetch, adapt, publish.

Runs on the host (cron/systemd timer), not inside the shared Docker image:
``garmin/`` is deliberately excluded from the public image, so ``psycopg2``
and ``cryptography`` are imported at runtime from the host venv. The fetcher
and adapter modules remain stdlib-only.

CLI:
    .venv-dev/bin/python -m garmin.patient_job --all --date 2026-12-24
    .venv-dev/bin/python -m garmin.patient_job --queued --date 2026-12-24
    .venv-dev/bin/python -m garmin.patient_job --patient-id <uuid> --date 2026-12-24
"""

from __future__ import annotations

import argparse
import logging
import os
import re
import subprocess
import sys
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date as date_type
from pathlib import Path
from typing import Protocol
from urllib.parse import urlsplit, urlunsplit

from garmin import adapter as garmin_adapter
from garmin import fetch_personal_api as fetcher

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ENV_FILE = REPO_ROOT / ".env.development"
DEFAULT_RAW_ROOT = REPO_ROOT / "data" / "garmin" / "raw"
DEFAULT_PATIENTS_ROOT = REPO_ROOT / "data" / "garmin" / "patients"
PUBLISHER_SCRIPT = REPO_ROOT / "publisher" / "publisher.py"

GARMIN_DEVICE_DISPLAY_NAME = "Garmin Connect"
DEVICE_ID_PREFIX = "garmin-"
DEFAULT_PUBLISH_INTERVAL = "0.05"
PUBLISH_TIMEOUT = 600.0

_HTTP_STATUS_RE = re.compile(r"HTTP (\d{3})")
_ENV_KEY_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

log = logging.getLogger("garmin.patient_job")

PublishFn = Callable[[Path, str], bool]


class KeyConfigError(Exception):
    """Local key-storage failure (missing encryption key or undecryptable row)."""


@dataclass(frozen=True)
class KeyRecord:
    """One garmin_keys row: patient id plus the Fernet-encrypted API key."""

    patient_id: str
    api_key_enc: bytes


class KeyStore(Protocol):
    """Injectable persistence boundary for the job (Postgres in production)."""

    def list_active_keys(self) -> list[KeyRecord]:
        """Return every garmin_keys row with status='active'."""

    def list_due_keys(self, calendar_date: str) -> list[KeyRecord]:
        """Return active rows not already fetched ``ok`` for ``calendar_date``."""

    def list_queued_keys(self) -> list[KeyRecord]:
        """Return every active garmin_keys row queued by a key save."""

    def get_key(self, patient_id: str) -> KeyRecord | None:
        """Return the patient's garmin_keys row regardless of status."""

    def bind_garmin_device(self, patient_id: str, device_id: str) -> bool:
        """Upsert the device row; False when bound to a different patient."""

    def record_fetch(
        self, patient_id: str, night: str, status: str, *, invalidate_key: bool
    ) -> None:
        """Record the fetch outcome on the patient's garmin_keys row."""


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
        return value[1:-1]
    return value


def load_env_file(path: Path) -> None:
    """Load simple KEY=VALUE lines into the environment without overriding it."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return
    for raw_line in lines:
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not _ENV_KEY_RE.fullmatch(key):
            continue
        os.environ.setdefault(key, _unquote(value.strip()))


def device_id_for(patient_id: str) -> str:
    """Return the collision-free full-UUID Garmin device id for a patient."""
    return f"{DEVICE_ID_PREFIX}{patient_id}"


def decrypt_api_key(api_key_enc: bytes, enc_key: str) -> str:
    """Decrypt one stored Garmin API key; messages never echo key material."""
    if not enc_key:
        raise KeyConfigError("GARMIN_KEY_ENC_KEY is not set")
    from cryptography.fernet import Fernet, InvalidToken

    try:
        plain = Fernet(enc_key.encode("utf-8")).decrypt(bytes(api_key_enc))
    except (InvalidToken, ValueError, TypeError) as exc:
        raise KeyConfigError("stored Garmin API key could not be decrypted") from exc
    try:
        api_key = plain.decode("utf-8").strip()
    except UnicodeDecodeError as exc:
        raise KeyConfigError("stored Garmin API key is not valid UTF-8") from exc
    if not api_key:
        raise KeyConfigError("stored Garmin API key is empty")
    return api_key


def classify_fetch_error(exc: fetcher.FetchError) -> str:
    """Map a fetcher ``FetchError`` to a bounded ``last_fetch_status`` code.

    Only HTTP 401/403 become ``auth_failed`` (and flip the key to invalid).
    HTTP 429 becomes ``rate_limited``; every other fetch failure, including
    "no sleep data returned", maps to ``no_data`` so the key stays active and
    the next nightly run retries.
    """
    match = _HTTP_STATUS_RE.search(str(exc))
    if match:
        code = int(match.group(1))
        if code in (401, 403):
            return "auth_failed"
        if code == 429:
            return "rate_limited"
    return "no_data"


_COMPOSE_POSTGRES_HOST = "postgres"
_COMPOSE_MQTT_HOSTS = frozenset({"broker", "mosquitto"})
_HOST_LOOPBACK = "127.0.0.1"


def host_mqtt_host(value: str | None) -> str:
    """Map compose-only broker service names to the host-published loopback."""
    host = (value or "").strip()
    if not host or host.lower() in _COMPOSE_MQTT_HOSTS:
        return _HOST_LOOPBACK
    return host


def host_database_url(dsn: str) -> str:
    """Rewrite the compose service host ``postgres`` to ``127.0.0.1``.

    Only the hostname is swapped; userinfo (including percent-encoded
    characters), port, path, query and fragment are preserved verbatim.
    RDS, localhost and empty DSNs pass through unchanged.
    """
    if not dsn:
        return dsn
    try:
        parts = urlsplit(dsn)
        hostname = parts.hostname
    except ValueError:
        return dsn
    if hostname != _COMPOSE_POSTGRES_HOST:
        return dsn
    userinfo, at, hostport = parts.netloc.rpartition("@")
    _host, colon, port = hostport.partition(":")
    netloc = f"{userinfo}{at}{_HOST_LOOPBACK}{colon}{port}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


class PostgresKeyStore:
    """psycopg2-backed store for ``garmin_keys`` and the Garmin device row."""

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

    def list_active_keys(self) -> list[KeyRecord]:
        import psycopg2

        with psycopg2.connect(self._dsn) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT patient_id::text, api_key_enc FROM garmin_keys "
                "WHERE status = 'active' ORDER BY patient_id"
            )
            return [
                KeyRecord(patient_id=row[0], api_key_enc=bytes(row[1]))
                for row in cur.fetchall()
            ]

    def list_due_keys(self, calendar_date: str) -> list[KeyRecord]:
        import psycopg2

        with psycopg2.connect(self._dsn) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT patient_id::text, api_key_enc FROM garmin_keys "
                "WHERE status = 'active' "
                # IS DISTINCT FROM keeps NULL last_fetch_night/status rows due.
                "AND (last_fetch_night IS DISTINCT FROM %s::date "
                "OR last_fetch_status IS DISTINCT FROM 'ok') "
                "ORDER BY patient_id",
                (calendar_date,),
            )
            return [
                KeyRecord(patient_id=row[0], api_key_enc=bytes(row[1]))
                for row in cur.fetchall()
            ]

    def list_queued_keys(self) -> list[KeyRecord]:
        import psycopg2

        with psycopg2.connect(self._dsn) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT patient_id::text, api_key_enc FROM garmin_keys "
                "WHERE status = 'active' AND last_fetch_status = 'queued' "
                "ORDER BY patient_id"
            )
            return [
                KeyRecord(patient_id=row[0], api_key_enc=bytes(row[1]))
                for row in cur.fetchall()
            ]

    def get_key(self, patient_id: str) -> KeyRecord | None:
        import psycopg2

        with psycopg2.connect(self._dsn) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT patient_id::text, api_key_enc FROM garmin_keys "
                "WHERE patient_id = %s",
                (patient_id,),
            )
            row = cur.fetchone()
        return KeyRecord(patient_id=row[0], api_key_enc=bytes(row[1])) if row else None

    def bind_garmin_device(self, patient_id: str, device_id: str) -> bool:
        import psycopg2

        # Same-patient rebind refreshes the display name; a row owned by
        # another patient matches no row (mirroring /devices/bind 409).
        with psycopg2.connect(self._dsn) as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO devices (device_id, patient_id, display_name)
                VALUES (%s, %s, %s)
                ON CONFLICT (device_id) DO UPDATE
                SET display_name = EXCLUDED.display_name
                WHERE devices.patient_id = EXCLUDED.patient_id
                RETURNING device_id
                """,
                (device_id, patient_id, GARMIN_DEVICE_DISPLAY_NAME),
            )
            return cur.fetchone() is not None

    def record_fetch(
        self, patient_id: str, night: str, status: str, *, invalidate_key: bool
    ) -> None:
        import psycopg2

        with psycopg2.connect(self._dsn) as conn, conn.cursor() as cur:
            cur.execute(
                """
                UPDATE garmin_keys
                SET last_fetch_at = NOW(),
                    last_fetch_night = %s::date,
                    last_fetch_status = %s,
                    status = CASE WHEN %s THEN 'invalid' ELSE status END
                WHERE patient_id = %s
                """,
                (night, status, invalidate_key, patient_id),
            )


def run_publisher(csv_path: Path, patient_id: str) -> bool:
    """Run the unchanged publisher once for one patient's adapted CSV."""
    env = dict(os.environ)
    # Explicit creds would override the per-patient derived p-<uuid> credential.
    env.pop("MQTT_USER", None)
    env.pop("MQTT_PASSWORD", None)
    env.update(
        {
            "PATIENT_ID": patient_id,
            "DEVICE_ID": device_id_for(patient_id),
            "CSV_PATH": str(csv_path),
            "LOOP_CSV": "false",
            "PUBLISH_INTERVAL": os.environ.get(
                "GARMIN_PUBLISH_INTERVAL", DEFAULT_PUBLISH_INTERVAL
            ),
            "MQTT_HOST": host_mqtt_host(env.get("MQTT_HOST")),
        }
    )
    try:
        completed = subprocess.run(
            [sys.executable, str(PUBLISHER_SCRIPT)],
            env=env,
            cwd=str(REPO_ROOT),
            timeout=PUBLISH_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.error("patient %s: publisher launch failed (%s)", patient_id, type(exc).__name__)
        return False
    if completed.returncode != 0:
        log.error("patient %s: publisher exited with code %s", patient_id, completed.returncode)
        return False
    return True


def _record_outcome(
    store: KeyStore,
    patient_id: str,
    night: str,
    status: str,
    *,
    dry_run: bool,
) -> None:
    if dry_run:
        return
    try:
        store.record_fetch(
            patient_id, night, status, invalidate_key=(status == "auth_failed")
        )
    except Exception as exc:  # noqa: BLE001 - isolation boundary
        # A status-write failure must not abort the rest of the patient loop.
        log.error(
            "patient %s: could not record status %s (%s)",
            patient_id,
            status,
            type(exc).__name__,
        )


def run_patient(
    record: KeyRecord,
    *,
    night: str,
    store: KeyStore,
    enc_key: str,
    raw_root: Path = DEFAULT_RAW_ROOT,
    patients_root: Path = DEFAULT_PATIENTS_ROOT,
    transport: fetcher.Transport | None = None,
    publish: PublishFn = run_publisher,
    dry_run: bool = False,
) -> str:
    """Fetch, adapt, bind and publish one patient's night; never raises.

    Returns the bounded status recorded on the garmin_keys row: ``ok``,
    ``no_data``, ``auth_failed``, ``rate_limited``,
    ``adapter_refused:<Class>`` or ``publish_failed``. With ``dry_run`` the
    fixture/CSV are written but device upsert, publish and status update are
    skipped.
    """
    patient_id = record.patient_id
    device_id = device_id_for(patient_id)
    patient_dir = Path(patients_root) / patient_id
    raw_dir = Path(raw_root) / patient_id

    def finish(status: str) -> str:
        _record_outcome(store, patient_id, night, status, dry_run=dry_run)
        log.info("patient %s night %s status %s", patient_id, night, status)
        return status

    try:
        api_key = decrypt_api_key(record.api_key_enc, enc_key)
    except KeyConfigError as exc:
        # Operator-level key-storage fault: log + runbook bucket, keep active.
        log.error("patient %s: %s", patient_id, exc)
        return finish("publish_failed")

    try:
        token = fetcher.exchange_api_key(api_key, transport=transport)
        raw = fetcher.fetch_raw(night, token, transport=transport)
        fetcher.save_raw(raw, raw_dir, night)
        fixture = fetcher.normalise_night(raw, night)
        fetcher.write_fixture(fixture, patient_dir)
        result = garmin_adapter.adapt_fixture(fixture)
    except fetcher.FetchError as exc:
        status = classify_fetch_error(exc)
        log.error("patient %s: Garmin fetch failed (%s): %s", patient_id, status, exc)
        return finish(status)
    except garmin_adapter.AdapterError as exc:
        refused = f"adapter_refused:{type(exc).__name__}"
        log.error("patient %s: adapter refused (%s)", patient_id, refused)
        return finish(refused)
    except Exception as exc:  # noqa: BLE001 - isolation boundary
        log.error(
            "patient %s: unexpected fetch/adapt error (%s)", patient_id, type(exc).__name__
        )
        return finish("publish_failed")

    fixture_night = str(fixture.get("night") or night)
    csv_path = patient_dir / f"{fixture_night}.csv"
    try:
        garmin_adapter.write_csv(result.rows, csv_path)
    except OSError as exc:
        log.error("patient %s: could not write CSV (%s)", patient_id, type(exc).__name__)
        return finish("publish_failed")

    if dry_run:
        log.info(
            "patient %s night %s: dry-run ok (fixture + CSV written, publish skipped)",
            patient_id,
            night,
        )
        return finish("ok")

    try:
        device_bound = store.bind_garmin_device(patient_id, device_id)
    except Exception as exc:  # noqa: BLE001 - isolation boundary
        log.error("patient %s: device registry error (%s)", patient_id, type(exc).__name__)
        return finish("publish_failed")
    if not device_bound:
        log.error(
            "patient %s: device %s is bound to another patient — refusing publish",
            patient_id,
            device_id,
        )
        return finish("publish_failed")

    try:
        published = publish(csv_path, patient_id)
    except Exception as exc:  # noqa: BLE001 - isolation boundary
        log.error("patient %s: publisher invocation raised (%s)", patient_id, type(exc).__name__)
        return finish("publish_failed")
    if not published:
        log.error("patient %s: publish failed", patient_id)
        return finish("publish_failed")
    return finish("ok")


def run_job(
    records: Iterable[KeyRecord],
    *,
    night: str,
    store: KeyStore,
    enc_key: str,
    raw_root: Path = DEFAULT_RAW_ROOT,
    patients_root: Path = DEFAULT_PATIENTS_ROOT,
    transport: fetcher.Transport | None = None,
    publish: PublishFn = run_publisher,
    dry_run: bool = False,
) -> list[tuple[str, str]]:
    """Process each patient in order; one patient's failure never aborts the rest."""
    outcomes: list[tuple[str, str]] = []
    for record in records:
        try:
            status = run_patient(
                record,
                night=night,
                store=store,
                enc_key=enc_key,
                raw_root=raw_root,
                patients_root=patients_root,
                transport=transport,
                publish=publish,
                dry_run=dry_run,
            )
        except Exception as exc:  # noqa: BLE001 - isolation boundary
            log.error(
                "patient %s: unhandled job error (%s)", record.patient_id, type(exc).__name__
            )
            status = "publish_failed"
            _record_outcome(store, record.patient_id, night, status, dry_run=dry_run)
        outcomes.append((record.patient_id, status))
    return outcomes


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI parser for the nightly per-patient Garmin job."""
    parser = argparse.ArgumentParser(
        prog="python -m garmin.patient_job",
        description=(
            "Fetch, adapt and publish Garmin Personal API nights for patients "
            "with stored keys through the unchanged MQTT publisher."
        ),
    )
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument(
        "--all",
        action="store_true",
        help=(
            "process active garmin_keys rows not already fetched ok for "
            "--date (safe for cron retries)"
        ),
    )
    selection.add_argument(
        "--queued",
        action="store_true",
        help=(
            "process only garmin_keys rows whose status is active and "
            "last_fetch_status is queued"
        ),
    )
    selection.add_argument(
        "--patient-id",
        metavar="UUID",
        help="process one patient's garmin_keys row regardless of status",
    )
    parser.add_argument(
        "--date",
        default=date_type.today().isoformat(),
        help="sleep calendar date YYYY-MM-DD (default: today, local time)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help=(
            "fetch/adapt and write fixture + CSV only; skip device upsert, "
            "publish and garmin_keys status update"
        ),
    )
    return parser


def _parse_date(value: str) -> str:
    try:
        return date_type.fromisoformat(value).isoformat()
    except ValueError as exc:
        raise ValueError(f"--date must be YYYY-MM-DD, got {value!r}") from exc


def _parse_patient_id(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError as exc:
        raise ValueError(f"--patient-id must be a UUID, got {value!r}") from exc


def main(
    argv: list[str] | None = None,
    *,
    store: KeyStore | None = None,
    transport: fetcher.Transport | None = None,
    publish: PublishFn = run_publisher,
    enc_key: str | None = None,
    raw_root: Path | None = None,
    patients_root: Path | None = None,
) -> int:
    """CLI entry point for the nightly per-patient Garmin job.

    Keyword overrides exist so the offline tests can inject a stub store,
    transport and publish callable without Postgres or a broker.
    """
    args = build_parser().parse_args(argv)

    try:
        night = _parse_date(args.date)
        patient_id = _parse_patient_id(args.patient_id) if args.patient_id else None
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    load_env_file(DEFAULT_ENV_FILE)
    enc_key_value = (
        enc_key if enc_key is not None else os.environ.get("GARMIN_KEY_ENC_KEY", "").strip()
    )
    if not enc_key_value:
        print(
            "error: GARMIN_KEY_ENC_KEY is not set — add it to the repo-root "
            ".env.development or export it in the environment",
            file=sys.stderr,
        )
        return 2

    if store is None:
        # GARMIN_JOB_DATABASE_URL wins over DATABASE_URL when both are set.
        dsn = (
            os.environ.get("GARMIN_JOB_DATABASE_URL", "").strip()
            or os.environ.get("DATABASE_URL", "").strip()
        )
        if not dsn:
            print(
                "error: DATABASE_URL is not set — add it to the repo-root "
                ".env.development or export it in the environment "
                "(GARMIN_JOB_DATABASE_URL overrides DATABASE_URL)",
                file=sys.stderr,
            )
            return 2
        # Host-run job cannot resolve the compose service name; TEST Postgres is
        # published on 127.0.0.1:5432 (DEMO/RDS endpoints pass through).
        store = PostgresKeyStore(host_database_url(dsn))

    try:
        if patient_id is not None:
            record = store.get_key(patient_id)
            if record is None:
                print(f"error: no garmin_keys row for patient {patient_id}", file=sys.stderr)
                return 2
            records = [record]
        elif args.queued:
            records = store.list_queued_keys()
        else:
            records = store.list_due_keys(night)
    except Exception as exc:  # noqa: BLE001 - driver/DB errors
        print(f"error: could not read garmin_keys ({type(exc).__name__})", file=sys.stderr)
        return 2

    if not records:
        if args.queued:
            print("no queued garmin_keys rows — nothing to do")
        else:
            print(f"no due garmin_keys rows for {night} — nothing to do")
        return 0

    outcomes = run_job(
        records,
        night=night,
        store=store,
        enc_key=enc_key_value,
        raw_root=raw_root or DEFAULT_RAW_ROOT,
        patients_root=patients_root or DEFAULT_PATIENTS_ROOT,
        transport=transport,
        publish=publish,
        dry_run=args.dry_run,
    )
    for outcome_patient, status in outcomes:
        print(f"{outcome_patient} {night} {status}")
    return 0


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s — %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
    )
    raise SystemExit(main())
