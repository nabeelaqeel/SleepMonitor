"""Per-account MQTT credential derivation and broker ACL generation.

All account credentials come from one server-side secret: the username is
derived from the account row (role prefix + UUID) or a fixed service name,
and the password is an HMAC-SHA256 of the username. Nothing secret is stored
in the database. Stdlib only so deploy/sync-mqtt-auth.sh can import it with
plain python3.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
from collections.abc import Iterable, Mapping

_ROLE_PREFIXES = {"patient": "p", "doctor": "d", "admin": "a"}
_SERVICE_USERNAMES = {"ingest": "svc-ingest", "echo": "svc-echo", "ai": "svc-ai"}
_SERVICE_ORDER = ("ingest", "echo", "ai")


def username_for_user(role: str, user_id: str) -> str:
    """Return the MQTT username for an account: role prefix + lowercase UUID.

    patient → p-<uuid>, doctor → d-<uuid>, admin → a-<uuid>. Raises
    ValueError for an unknown role or an empty user id.
    """
    prefix = _ROLE_PREFIXES.get(role)
    if prefix is None:
        raise ValueError(f"unknown user role: {role!r}")
    normalized = user_id.strip().lower()
    if not normalized:
        raise ValueError("user_id must not be empty")
    return f"{prefix}-{normalized}"


def username_for_service(service: str) -> str:
    """Return the fixed MQTT username for a service account.

    ingest → svc-ingest, echo → svc-echo, ai → svc-ai; ValueError otherwise.
    """
    try:
        return _SERVICE_USERNAMES[service]
    except KeyError:
        raise ValueError(f"unknown service: {service!r}") from None


def derive_password(secret: str, username: str) -> str:
    """Derive an account password: unpadded base64url HMAC-SHA256(secret, username).

    Always 43 characters (32-byte digest without `=` padding) — deterministic
    so both the auth API and the broker sync script compute the same value.
    """
    digest = hmac.new(
        secret.encode(), username.encode(), hashlib.sha256
    ).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def credentials_for_user(
    role: str, user_id: str, secret: str | None
) -> dict[str, str] | None:
    """Return {"username", "password"} for a user, or None when secret is unset."""
    if not secret:
        return None
    username = username_for_user(role, user_id)
    return {"username": username, "password": derive_password(secret, username)}


def credentials_for_service(
    service: str, secret: str | None
) -> dict[str, str] | None:
    """Return {"username", "password"} for a service, or None when secret is unset."""
    if not secret:
        return None
    username = username_for_service(service)
    return {"username": username, "password": derive_password(secret, username)}


def _account_id(account: object) -> str:
    if isinstance(account, str):
        raw = account
    elif isinstance(account, Mapping):
        try:
            raw = str(account["user_id"])
        except KeyError as exc:
            raise ValueError("account row missing user_id") from exc
    else:
        raise TypeError(f"unsupported account row: {account!r}")
    normalized = raw.strip().lower()
    if not normalized:
        raise ValueError("account id must not be empty")
    return normalized


def _link_pair(link: object) -> tuple[str, str]:
    if isinstance(link, Mapping):
        try:
            return _account_id(link["doctor_id"]), _account_id(link["patient_id"])
        except KeyError as exc:
            raise ValueError("link row needs doctor_id and patient_id") from exc
    if isinstance(link, str):
        raise TypeError("link must be a (doctor_id, patient_id) pair")
    try:
        doctor_id, patient_id = link  # type: ignore[misc]
    except (TypeError, ValueError) as exc:
        raise ValueError("link must be a (doctor_id, patient_id) pair") from exc
    return _account_id(doctor_id), _account_id(patient_id)


def _blocks(blocks: list[list[str]]) -> list[str]:
    lines: list[str] = []
    for index, block in enumerate(blocks):
        if index:
            lines.append("")
        lines.extend(block)
    return lines


def acl_for_accounts(
    patients: Iterable[object],
    doctors: Iterable[object],
    links: Iterable[object],
    admins: Iterable[object],
) -> str:
    """Build the deterministic Mosquitto ACL file text for the given accounts.

    patients/doctors/admins accept account UUID strings or user-row mappings
    with a ``user_id`` key. links accept ``(doctor_id, patient_id)`` pairs or
    mappings with ``doctor_id``/``patient_id`` keys; links referencing accounts
    not present in patients/doctors are ignored. Output is sorted so repeated
    runs produce an identical file, and every permission is explicit because
    loading an acl_file flips Mosquitto's default to deny.
    """
    patient_ids = sorted({_account_id(account) for account in patients})
    doctor_ids = {_account_id(account) for account in doctors}
    admin_ids = sorted({_account_id(account) for account in admins})
    patient_id_set = set(patient_ids)
    link_pairs = sorted(
        {
            (doctor_id, patient_id)
            for doctor_id, patient_id in (_link_pair(link) for link in links)
            if doctor_id in doctor_ids and patient_id in patient_id_set
        }
    )

    doctor_links: dict[str, list[str]] = {}
    for doctor_id, patient_id in link_pairs:
        doctor_links.setdefault(doctor_id, []).append(patient_id)

    patient_blocks: list[list[str]] = []
    for patient_id in patient_ids:
        patient_blocks.append(
            [
                f"user {username_for_user('patient', patient_id)}",
                f"topic read patient/{patient_id}/#",
                f"topic write patient/{patient_id}/sleep/#",
                f"topic write patient/{patient_id}/session/#",
                f"topic write patient/{patient_id}/qos/ping",
            ]
        )

    doctor_blocks: list[list[str]] = []
    for doctor_id in sorted(doctor_links):
        block = [f"user {username_for_user('doctor', doctor_id)}"]
        for patient_id in sorted(set(doctor_links[doctor_id])):
            block.extend(
                [
                    f"topic read patient/{patient_id}/sleep/#",
                    f"topic read patient/{patient_id}/session/#",
                    f"topic read patient/{patient_id}/recommendation",
                ]
            )
        doctor_blocks.append(block)

    admin_blocks: list[list[str]] = []
    for admin_id in admin_ids:
        admin_blocks.append(
            [
                f"user {username_for_user('admin', admin_id)}",
                "topic read patient/+/sleep/#",
                "topic read patient/+/session/#",
                "topic read patient/+/recommendation",
            ]
        )

    ingest = username_for_service("ingest")
    echo = username_for_service("echo")
    ai = username_for_service("ai")
    service_blocks = [
        [
            f"user {ingest}",
            "topic read patient/+/sleep/#",
            "topic read patient/+/session/#",
        ],
        [
            f"user {echo}",
            "topic read patient/+/qos/ping",
            "topic write patient/+/qos/pong",
        ],
        [
            f"user {ai}",
            "topic write patient/+/recommendation",
        ],
    ]

    sections = [
        [
            (
                "# Generated by deploy/sync-mqtt-auth.sh from users + "
                "doctor_patients — do not edit."
            ),
            "# Default deny: every permission is listed explicitly.",
        ],
        [
            "# Patients (one block per role='patient')",
            *_blocks(patient_blocks),
        ],
        [
            "# Doctors (3 read lines per doctor_patients row)",
            *_blocks(doctor_blocks),
        ],
        [
            "# Admins (pilot choice — read-only live view; open question 3)",
            *_blocks(admin_blocks),
        ],
        [
            "# Service accounts",
            *_blocks(service_blocks),
        ],
    ]
    return "\n\n".join("\n".join(section) for section in sections) + "\n"
