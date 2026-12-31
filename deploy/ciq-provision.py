#!/usr/bin/env python3
"""Provision the Connect IQ SleepCollector.SET app-properties file.

Logs in to the auth API (or reuses --token), encodes endpoint /
sessionEndpoint / deviceId / token (and optional apiBase) into the watch's
binary .SET format and optionally pushes it to the watch over MTP, so the
normal token-free PRG picks up fresh values at launch without a Monkey C
rebuild.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from datetime import UTC, datetime
from typing import Any

SET_NAME = "SleepCollector.SET"
MAGIC = b"\xab\xcd\xab\xcd"
SECTION_MARKER = b"\xda\x7a\xda\x7a"
RECORD_MARKER = 0x0B
STRING_TAG = 0x03
DEFAULT_DEVICE_ID = "venu3-ciq-001"
MTP_DESTINATION = "/GARMIN/Apps/SETTINGS"
LOGIN_TIMEOUT = 15
PUSH_TIMEOUT = 60


class CliError(RuntimeError):
    """User-facing failure: main() prints it to stderr and returns 2."""


def encode_set(props: dict[str, str]) -> bytes:
    """Encode string app properties into Garmin's RegisterManager .SET layout."""
    strings: list[str] = []
    for key, value in props.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise TypeError("SET properties must be str -> str")
        strings.extend((key, value))

    table = bytearray()
    offsets: list[int] = []
    for text in strings:
        # Offsets are from the first character of the first string: the
        # content starts two length bytes into the entry.
        offsets.append(len(table))
        raw = text.encode("utf-8") + b"\0"
        if len(raw) > 0xFFFF:
            raise ValueError("string too long for the u16 .SET length field")
        table += struct.pack(">H", len(raw)) + raw

    tail = bytearray([RECORD_MARKER])
    tail += struct.pack(">I", len(props))
    for i in range(len(props)):
        tail += bytes([STRING_TAG]) + struct.pack(">I", offsets[2 * i])
        tail += bytes([STRING_TAG]) + struct.pack(">I", offsets[2 * i + 1])

    return (
        MAGIC
        + struct.pack(">I", len(table))
        + bytes(table)
        + SECTION_MARKER
        + struct.pack(">I", len(tail))
        + bytes(tail)
    )


def _parse_string_table(block: bytes) -> dict[int, str]:
    strings: dict[int, str] = {}
    pos = 0
    while pos < len(block):
        if pos + 2 > len(block):
            raise ValueError("truncated string table entry length")
        (length,) = struct.unpack_from(">H", block, pos)
        start = pos + 2
        end = start + length
        if length == 0 or end > len(block):
            raise ValueError("invalid string table entry")
        raw = block[start:end]
        if raw[-1] != 0:
            raise ValueError("string table entry missing NUL terminator")
        strings[start - 2] = raw[:-1].decode("utf-8")
        pos = end
    return strings


def decode_set(data: bytes) -> dict[str, str]:
    """Decode a string-only .SET file back into an ordered property dict."""
    data = bytes(data)
    if len(data) < 8 or data[:4] != MAGIC:
        raise ValueError("not a SleepCollector SET file (bad magic)")
    (table_len,) = struct.unpack_from(">I", data, 4)
    table_start = 8
    table_end = table_start + table_len
    if table_end + 8 > len(data):
        raise ValueError("truncated SET file")
    if data[table_end : table_end + 4] != SECTION_MARKER:
        raise ValueError("bad SET section marker")
    (tail_len,) = struct.unpack_from(">I", data, table_end + 4)
    tail_start = table_end + 8
    if tail_start + tail_len != len(data):
        raise ValueError("SET tail length does not match file size")

    strings = _parse_string_table(data[table_start:table_end])
    tail = data[tail_start:]
    if len(tail) < 5 or tail[0] != RECORD_MARKER:
        raise ValueError("bad SET record marker")
    (count,) = struct.unpack_from(">I", tail, 1)
    pos = 5
    props: dict[str, str] = {}
    for _ in range(count):
        if pos + 10 > len(tail):
            raise ValueError("truncated SET property record")
        if tail[pos] != STRING_TAG or tail[pos + 5] != STRING_TAG:
            raise ValueError("unsupported SET property type")
        (name_off,) = struct.unpack_from(">I", tail, pos + 1)
        (value_off,) = struct.unpack_from(">I", tail, pos + 6)
        pos += 10
        if name_off not in strings or value_off not in strings:
            raise ValueError("SET property offset out of range")
        props[strings[name_off]] = strings[value_off]
    if pos != len(tail):
        raise ValueError("trailing bytes in SET property block")
    return props


def jwt_payload(token: str) -> dict[str, Any] | None:
    """Decode an unverified JWT payload for display only."""
    parts = token.split(".")
    if len(parts) != 3:
        return None
    try:
        padded = parts[1] + "=" * (-len(parts[1]) % 4)
        decoded = base64.urlsafe_b64decode(padded.encode("ascii"))
        payload = json.loads(decoded)
    except (ValueError, UnicodeDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def mask_token(token: str) -> str:
    if not token:
        return ""
    if len(token) <= 8:
        return "…"
    return token[:3] + "…" + token[-4:]


def token_summary(token: str) -> str:
    masked = mask_token(token)
    payload = jwt_payload(token)
    exp = payload.get("exp") if payload else None
    if isinstance(exp, (int, float)) and not isinstance(exp, bool):
        when = datetime.fromtimestamp(exp, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        return f"{masked} (exp {when})"
    return masked


def _error_detail(exc: urllib.error.HTTPError) -> str:
    try:
        body = exc.read().decode("utf-8", "replace")
    except OSError:
        return ""
    try:
        parsed = json.loads(body)
    except json.JSONDecodeError:
        return ""
    if isinstance(parsed, dict):
        detail = parsed.get("detail")
        if isinstance(detail, str):
            return f" — {detail}"
        if detail is not None:
            return f" — {json.dumps(detail)}"
    return ""


def login(api_url: str, email: str, password: str) -> str:
    url = api_url.rstrip("/") + "/auth/login"
    body = json.dumps({"email": email, "password": password}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=LOGIN_TIMEOUT) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        detail = _error_detail(exc)
        raise CliError(f"login failed at {url}: HTTP {exc.code}{detail}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        raise CliError(f"login request to {url} failed: {reason}") from None
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise CliError(f"login at {url} returned invalid JSON") from None
    token = payload.get("token") if isinstance(payload, dict) else None
    if not isinstance(token, str) or not token:
        raise CliError(f"login response from {url} has no token field")
    return token


def push_set(set_path: str, mtp_sendfile: str | None) -> str:
    if os.path.basename(set_path) != SET_NAME:
        raise CliError(
            f"--push needs the file basename to be {SET_NAME} "
            f"(got {os.path.basename(set_path)})"
        )
    if mtp_sendfile:
        tool = shutil.which(mtp_sendfile)
        if not tool:
            raise CliError(
                f"mtp-sendfile not found or not executable at {mtp_sendfile}"
            )
    else:
        tool = shutil.which("mtp-sendfile")
        if not tool:
            raise CliError(
                "mtp-sendfile not found on PATH; install mtp-tools "
                "(e.g. 'sudo apt install mtp-tools') or pass "
                "--mtp-sendfile /path/to/mtp-sendfile"
            )
    cmd = [tool, set_path, MTP_DESTINATION]
    try:
        result = subprocess.run(
            cmd,
            check=False,
            capture_output=True,
            text=True,
            timeout=PUSH_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        raise CliError(f"mtp-sendfile timed out after {PUSH_TIMEOUT}s") from None
    except OSError as exc:
        raise CliError(f"could not run mtp-sendfile: {exc}") from None
    out = (result.stdout or "").strip()
    err = (result.stderr or "").strip()
    if result.returncode != 0:
        detail = "\n".join(p for p in (out, err) if p) or "no output"
        raise CliError(f"mtp-sendfile failed (exit {result.returncode}): {detail}")
    if out:
        print(out)
    if err:
        print(err, file=sys.stderr)
    return f"pushed to {MTP_DESTINATION}/{SET_NAME}"


def show_set(path: str) -> None:
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError as exc:
        raise CliError(f"cannot read {path}: {exc}") from None
    try:
        props = decode_set(data)
    except ValueError as exc:
        raise CliError(f"{path}: {exc}") from None
    for key, value in props.items():
        shown = mask_token(value) if key == "token" else value
        print(f"{key}={shown}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Write (and optionally push) the Connect IQ SleepCollector.SET "
            "app-properties file without rebuilding the PRG."
        )
    )
    parser.add_argument(
        "--api-url",
        help="Auth API base URL, e.g. http://103.40.205.212:8000",
    )
    parser.add_argument("--email", help="Account email for POST /auth/login")
    parser.add_argument(
        "--password", help="Account password for POST /auth/login (never printed)"
    )
    parser.add_argument(
        "--device-id",
        default=DEFAULT_DEVICE_ID,
        help=f"deviceId property (default: {DEFAULT_DEVICE_ID})",
    )
    parser.add_argument(
        "--base-url",
        help=(
            "Bridge base URL: sets endpoint=<base>/ciq/reading and "
            "sessionEndpoint=<base>/ciq/session"
        ),
    )
    parser.add_argument(
        "--api-base",
        help=(
            "Pairing API base URL: also writes the apiBase app property "
            "(watch app pairs against <api-base> when credentials are absent)"
        ),
    )
    parser.add_argument(
        "--endpoint", help="Explicit endpoint URL (alternative to --base-url)"
    )
    parser.add_argument(
        "--session-endpoint",
        help="Explicit sessionEndpoint URL (only with --endpoint; default empty)",
    )
    parser.add_argument(
        "--token", help="Existing patient JWT; skips the /auth/login request"
    )
    parser.add_argument(
        "--out",
        help=f"Path of the {SET_NAME} file to write (default: new temp dir)",
    )
    parser.add_argument(
        "--push",
        action="store_true",
        help=f"Upload the SET to {MTP_DESTINATION} via mtp-sendfile",
    )
    parser.add_argument(
        "--mtp-sendfile",
        help="Path/name of the mtp-sendfile executable (default: search PATH)",
    )
    parser.add_argument(
        "--show",
        metavar="FILE",
        help="Decode an existing .SET file and print key=value (token redacted)",
    )
    return parser


def _resolve_urls(args: argparse.Namespace) -> tuple[str, str]:
    if args.base_url and args.endpoint:
        raise CliError("use either --base-url or --endpoint, not both")
    if args.session_endpoint and not args.endpoint:
        raise CliError("--session-endpoint is only valid with --endpoint")
    if args.base_url:
        base = args.base_url.rstrip("/")
        if not base:
            raise CliError("--base-url is empty")
        return base + "/ciq/reading", base + "/ciq/session"
    if args.endpoint:
        return args.endpoint, args.session_endpoint or ""
    if args.api_base:
        # Pairing-only provisioning needs just apiBase; legacy endpoints stay empty.
        return "", ""
    raise CliError("one of --base-url, --endpoint or --api-base is required")


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.show is not None:
            show_set(args.show)
            return 0

        api_base = None
        if args.api_base is not None:
            api_base = args.api_base.strip().rstrip("/")
            if not api_base:
                raise CliError("--api-base must not be empty")
        pairing_only = bool(api_base) and not args.base_url and not args.endpoint
        endpoint, session_endpoint = _resolve_urls(args)

        if pairing_only:
            # Pairing-only SET must boot the watch into PAIR_REQUEST, so clear
            # every legacy property instead of inheriting defaults/credentials.
            device_id = ""
            token = ""
            props = {
                "endpoint": "",
                "sessionEndpoint": "",
                "deviceId": "",
                "apiBase": api_base,
                "token": "",
            }
        else:
            if not args.device_id:
                raise CliError("--device-id must not be empty")
            device_id = args.device_id
            if args.token is not None:
                if not args.token:
                    raise CliError("--token must not be empty")
                token = args.token
            else:
                missing = [
                    flag
                    for flag, value in (
                        ("--api-url", args.api_url),
                        ("--email", args.email),
                        ("--password", args.password),
                    )
                    if not value
                ]
                if missing:
                    raise CliError(
                        "missing " + ", ".join(missing)
                        + " (or pass --token to skip login)"
                    )
                token = login(args.api_url, args.email, args.password)
            props = {
                "endpoint": endpoint,
                "sessionEndpoint": session_endpoint,
                "deviceId": device_id,
            }
            if api_base:
                props["apiBase"] = api_base
            props["token"] = token
        data = encode_set(props)
        out_path = args.out
        if not out_path:
            out_path = os.path.join(
                tempfile.mkdtemp(prefix="ciq-provision-"), SET_NAME
            )
        parent = os.path.dirname(os.path.abspath(out_path))
        os.makedirs(parent, exist_ok=True)
        try:
            with open(out_path, "wb") as fh:
                fh.write(data)
        except OSError as exc:
            raise CliError(f"cannot write {out_path}: {exc}") from None

        print(f"wrote {out_path} ({len(data)} bytes)")
        print(f"endpoint={props['endpoint']}")
        print(f"sessionEndpoint={props['sessionEndpoint']}")
        print(f"deviceId={props['deviceId']}")
        if api_base:
            print(f"apiBase={api_base}")
        print(f"token={token_summary(token)}")

        if args.push:
            status = push_set(out_path, args.mtp_sendfile)
            print(status)
            print(
                "relaunch the Sleep Collector app on the watch "
                "(exit, then reopen) to load the new properties"
            )
        return 0
    except CliError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
