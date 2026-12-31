"""Offline tests for deploy/ciq-provision.py (.SET codec + provisioning CLI).

Fixture A/B are byte-exact captures of real watch-written
SleepCollector.SET files; the remaining tests pin the CLI paths with no
network and no watch (stubbed urlopen / stub mtp-sendfile executable).
"""

from __future__ import annotations

import base64
import importlib.util
import io
import json
import subprocess
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Self

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "deploy" / "ciq-provision.py"

_spec = importlib.util.spec_from_file_location("ciq_provision_under_test", SCRIPT)
assert _spec is not None and _spec.loader is not None
provision = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(provision)

FIXTURE_A_HEX = (
    "abcdabcd"
    "00000036"
    "0006746f6b656e00"
    "000100"
    "0009656e64706f696e7400"
    "001e68747470733a2f2f706f73746d616e2d6563686f2e636f6d2f706f737400"
    "da7ada7a"
    "00000019"
    "0b"
    "00000002"
    "0300000000"
    "0300000008"
    "030000000b"
    "0300000016"
)
FIXTURE_A_PROPS = {"token": "", "endpoint": "https://postman-echo.com/post"}

FIXTURE_B_HEX = (
    "abcdabcd"
    "0000002b"
    "0009656e64706f696e7400"
    "001e68747470733a2f2f706f73746d616e2d6563686f2e636f6d2f706f737400"
    "da7ada7a"
    "0000000f"
    "0b"
    "00000001"
    "0300000000"
    "030000000b"
)
FIXTURE_B_PROPS = {"endpoint": "https://postman-echo.com/post"}


def _b64url(data: dict) -> str:
    raw = json.dumps(data, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _make_jwt(exp: int = 1_900_000_000) -> str:
    header = _b64url({"alg": "HS256", "typ": "JWT"})
    payload = _b64url(
        {
            "sub": "00000000-0000-4000-8000-000000000004",
            "role": "patient",
            "exp": exp,
        }
    )
    return f"{header}.{payload}.{'A' * 43}"


class _FakeResponse:
    def __init__(self, body: bytes):
        self._body = body

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> bool:
        return False


def test_encode_matches_fixture_a():
    encoded = provision.encode_set(FIXTURE_A_PROPS)

    assert encoded == bytes.fromhex(FIXTURE_A_HEX)
    assert len(encoded) == 95


def test_encode_matches_fixture_b():
    encoded = provision.encode_set(FIXTURE_B_PROPS)

    assert encoded == bytes.fromhex(FIXTURE_B_HEX)
    assert len(encoded) == 74


def test_decode_fixture_a():
    assert provision.decode_set(bytes.fromhex(FIXTURE_A_HEX)) == FIXTURE_A_PROPS


def test_decode_fixture_b():
    assert provision.decode_set(bytes.fromhex(FIXTURE_B_HEX)) == FIXTURE_B_PROPS


def test_round_trip_four_properties_with_long_jwt():
    token = _make_jwt()
    props = {
        "endpoint": "https://demo.trycloudflare.com/ciq/reading",
        "sessionEndpoint": "https://demo.trycloudflare.com/ciq/session",
        "deviceId": "venu3-ciq-001",
        "token": token,
    }

    decoded = provision.decode_set(provision.encode_set(props))

    assert decoded == props
    assert list(decoded) == list(props)


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"not-a-set-file",
        bytes.fromhex(FIXTURE_A_HEX)[:40],
        bytes.fromhex(FIXTURE_A_HEX)[:-1],
        bytes.fromhex(FIXTURE_A_HEX)[:8] + b"\x00" * 10,
    ],
)
def test_decode_rejects_corrupt_files(data):
    with pytest.raises(ValueError):
        provision.decode_set(data)


def test_cli_token_base_url_writes_set_and_masks_token(tmp_path, capsys):
    out = tmp_path / "SleepCollector.SET"
    token = _make_jwt()

    rc = provision.main(
        [
            "--token",
            token,
            "--base-url",
            "https://demo.trycloudflare.com/",
            "--device-id",
            "venu3-ciq-001",
            "--out",
            str(out),
        ]
    )

    assert rc == 0
    assert provision.decode_set(out.read_bytes()) == {
        "endpoint": "https://demo.trycloudflare.com/ciq/reading",
        "sessionEndpoint": "https://demo.trycloudflare.com/ciq/session",
        "deviceId": "venu3-ciq-001",
        "token": token,
    }
    stdout = capsys.readouterr().out
    assert str(out) in stdout
    assert "endpoint=https://demo.trycloudflare.com/ciq/reading" in stdout
    assert "sessionEndpoint=https://demo.trycloudflare.com/ciq/session" in stdout
    assert "deviceId=venu3-ciq-001" in stdout
    assert token not in stdout
    exp = datetime.fromtimestamp(1_900_000_000, tz=UTC).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    assert f"token=eyJ…{token[-4:]} (exp {exp})" in stdout


def test_cli_explicit_endpoint_urls(tmp_path):
    out = tmp_path / "SleepCollector.SET"
    token = _make_jwt()

    rc = provision.main(
        [
            "--token",
            token,
            "--endpoint",
            "https://bridge.example/ciq/reading",
            "--session-endpoint",
            "https://bridge.example/ciq/session",
            "--out",
            str(out),
        ]
    )

    assert rc == 0
    props = provision.decode_set(out.read_bytes())
    assert props["endpoint"] == "https://bridge.example/ciq/reading"
    assert props["sessionEndpoint"] == "https://bridge.example/ciq/session"


def test_cli_api_base_writes_property_and_show_outputs_it(tmp_path, capsys):
    out = tmp_path / "SleepCollector.SET"
    token = _make_jwt()

    rc = provision.main(
        [
            "--token",
            token,
            "--base-url",
            "https://bridge.example/",
            "--api-base",
            "https://api.example/",
            "--out",
            str(out),
        ]
    )

    assert rc == 0
    props = provision.decode_set(out.read_bytes())
    assert props == {
        "endpoint": "https://bridge.example/ciq/reading",
        "sessionEndpoint": "https://bridge.example/ciq/session",
        "deviceId": "venu3-ciq-001",
        "apiBase": "https://api.example",
        "token": token,
    }
    stdout = capsys.readouterr().out
    assert "apiBase=https://api.example" in stdout
    assert token not in stdout

    rc = provision.main(["--show", str(out)])
    assert rc == 0
    shown = capsys.readouterr().out
    assert "apiBase=https://api.example" in shown
    assert f"token=eyJ…{token[-4:]}" in shown
    assert token not in shown


def test_cli_api_base_only_provisions_pairing_only_set(tmp_path, capsys):
    out = tmp_path / "SleepCollector.SET"

    rc = provision.main(
        [
            "--api-base",
            "https://api.example/",
            "--out",
            str(out),
        ]
    )

    assert rc == 0
    assert provision.decode_set(out.read_bytes()) == {
        "endpoint": "",
        "sessionEndpoint": "",
        "deviceId": "",
        "apiBase": "https://api.example",
        "token": "",
    }
    assert "apiBase=https://api.example" in capsys.readouterr().out


def test_cli_api_base_only_ignores_legacy_token_and_device_id(tmp_path):
    out = tmp_path / "SleepCollector.SET"
    token = _make_jwt()

    rc = provision.main(
        [
            "--api-base",
            "https://api.example",
            "--token",
            token,
            "--device-id",
            "venu3-ciq-001",
            "--out",
            str(out),
        ]
    )

    assert rc == 0
    props = provision.decode_set(out.read_bytes())
    assert props["apiBase"] == "https://api.example"
    assert props["endpoint"] == ""
    assert props["sessionEndpoint"] == ""
    assert props["deviceId"] == ""
    assert props["token"] == ""


def test_cli_api_base_empty_rejected(capsys):
    rc = provision.main(
        [
            "--token",
            _make_jwt(),
            "--base-url",
            "https://bridge.example",
            "--api-base",
            " / ",
        ]
    )
    assert rc == 2
    assert "--api-base" in capsys.readouterr().err


def test_cli_explicit_endpoint_without_session_endpoint_defaults_empty(tmp_path):
    out = tmp_path / "SleepCollector.SET"

    rc = provision.main(
        [
            "--token",
            _make_jwt(),
            "--endpoint",
            "https://bridge.example/ciq/reading",
            "--out",
            str(out),
        ]
    )

    assert rc == 0
    assert provision.decode_set(out.read_bytes())["sessionEndpoint"] == ""


def test_cli_show_redacts_token(tmp_path, capsys):
    token = _make_jwt()
    path = tmp_path / "SleepCollector.SET"
    path.write_bytes(
        provision.encode_set(
            {
                "endpoint": "https://bridge.example/ciq/reading",
                "sessionEndpoint": "https://bridge.example/ciq/session",
                "deviceId": "venu3-ciq-001",
                "token": token,
            }
        )
    )

    rc = provision.main(["--show", str(path)])

    assert rc == 0
    stdout = capsys.readouterr().out
    assert "endpoint=https://bridge.example/ciq/reading" in stdout
    assert "sessionEndpoint=https://bridge.example/ciq/session" in stdout
    assert "deviceId=venu3-ciq-001" in stdout
    assert f"token=eyJ…{token[-4:]}" in stdout
    assert token not in stdout


def test_cli_login_stubbed_transport(tmp_path, monkeypatch, capsys):
    token = _make_jwt()
    out = tmp_path / "SleepCollector.SET"
    seen: dict[str, object] = {}

    def fake_urlopen(req, timeout=None):
        seen["url"] = req.full_url
        seen["method"] = req.get_method()
        seen["headers"] = {k.lower(): v for k, v in req.header_items()}
        seen["body"] = json.loads(req.data.decode("utf-8"))
        return _FakeResponse(
            json.dumps(
                {
                    "user": {
                        "id": "u1",
                        "email": "patient2@sleep.com",
                        "name": "patient2",
                        "role": "patient",
                    },
                    "token": token,
                    "mqtt": None,
                }
            ).encode()
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    rc = provision.main(
        [
            "--api-url",
            "http://api.test:8000/",
            "--email",
            "patient2@sleep.com",
            "--password",
            "s3cret-pass",
            "--base-url",
            "https://tunnel.example",
            "--out",
            str(out),
        ]
    )

    assert rc == 0
    assert seen["url"] == "http://api.test:8000/auth/login"
    assert seen["method"] == "POST"
    assert seen["headers"]["content-type"] == "application/json"
    assert seen["body"] == {
        "email": "patient2@sleep.com",
        "password": "s3cret-pass",
    }
    assert provision.decode_set(out.read_bytes())["token"] == token
    captured = capsys.readouterr()
    assert "s3cret-pass" not in captured.out + captured.err
    assert token not in captured.out + captured.err


def test_cli_login_http_error_exits_2_without_secrets(monkeypatch, capsys, tmp_path):
    def fake_urlopen(req, timeout=None):
        raise urllib.error.HTTPError(
            req.full_url,
            401,
            "Unauthorized",
            {},
            io.BytesIO(b'{"detail":"Invalid email or password"}'),
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    rc = provision.main(
        [
            "--api-url",
            "http://api.test:8000",
            "--email",
            "patient2@sleep.com",
            "--password",
            "s3cret-pass",
            "--base-url",
            "https://tunnel.example",
            "--out",
            str(tmp_path / "SleepCollector.SET"),
        ]
    )

    assert rc == 2
    captured = capsys.readouterr()
    assert "401" in captured.err
    assert "Invalid email or password" in captured.err
    assert "s3cret-pass" not in captured.out + captured.err


def test_cli_login_network_error_exits_2(monkeypatch, capsys, tmp_path):
    def fake_urlopen(req, timeout=None):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    rc = provision.main(
        [
            "--api-url",
            "http://api.test:8000",
            "--email",
            "patient2@sleep.com",
            "--password",
            "s3cret-pass",
            "--base-url",
            "https://tunnel.example",
            "--out",
            str(tmp_path / "SleepCollector.SET"),
        ]
    )

    assert rc == 2
    err = capsys.readouterr().err
    assert "http://api.test:8000/auth/login" in err
    assert "connection refused" in err


def test_cli_push_calls_mtp_sendfile(tmp_path, capsys):
    tool = tmp_path / "mtp-sendfile"
    tool.write_text(
        "#!/bin/sh\n"
        'printf "%s\\n" "$@" > "${1}.args"\n'
        'echo "mtp-sendfile ok"\n'
    )
    tool.chmod(0o755)
    out = tmp_path / "SleepCollector.SET"

    rc = provision.main(
        [
            "--token",
            _make_jwt(),
            "--endpoint",
            "https://bridge.example/ciq/reading",
            "--out",
            str(out),
            "--push",
            "--mtp-sendfile",
            str(tool),
        ]
    )

    assert rc == 0
    args = Path(f"{out}.args").read_text().splitlines()
    assert args == [str(out), "/GARMIN/Apps/SETTINGS"]
    stdout = capsys.readouterr().out
    assert "mtp-sendfile ok" in stdout
    assert "relaunch" in stdout


def test_cli_push_failure_surfaces_output(tmp_path, capsys):
    tool = tmp_path / "mtp-sendfile"
    tool.write_text("#!/bin/sh\necho 'no MTP device found' >&2\nexit 1\n")
    tool.chmod(0o755)

    rc = provision.main(
        [
            "--token",
            _make_jwt(),
            "--endpoint",
            "https://bridge.example/ciq/reading",
            "--out",
            str(tmp_path / "SleepCollector.SET"),
            "--push",
            "--mtp-sendfile",
            str(tool),
        ]
    )

    assert rc == 2
    err = capsys.readouterr().err
    assert "mtp-sendfile failed" in err
    assert "no MTP device found" in err


def test_cli_push_missing_tool_exits_2(tmp_path, capsys):
    rc = provision.main(
        [
            "--token",
            _make_jwt(),
            "--endpoint",
            "https://bridge.example/ciq/reading",
            "--out",
            str(tmp_path / "SleepCollector.SET"),
            "--push",
            "--mtp-sendfile",
            str(tmp_path / "no-such-mtp-sendfile"),
        ]
    )

    assert rc == 2
    err = capsys.readouterr().err
    assert "mtp-sendfile" in err


def test_cli_rejects_conflicting_or_missing_url_flags(capsys):
    rc = provision.main(
        [
            "--token",
            _make_jwt(),
            "--base-url",
            "https://a.example",
            "--endpoint",
            "https://a.example/ciq/reading",
        ]
    )
    assert rc == 2
    assert "not both" in capsys.readouterr().err

    rc = provision.main(["--token", _make_jwt()])
    assert rc == 2
    assert "--base-url" in capsys.readouterr().err


def test_cli_requires_login_args_without_token(capsys):
    rc = provision.main(
        [
            "--base-url",
            "https://tunnel.example",
        ]
    )

    assert rc == 2
    err = capsys.readouterr().err
    assert "--api-url" in err
    assert "--email" in err
    assert "--password" in err


def test_script_can_be_executed_directly(tmp_path):
    path = tmp_path / "SleepCollector.SET"
    path.write_bytes(bytes.fromhex(FIXTURE_B_HEX))

    result = subprocess.run(
        [str(SCRIPT), "--show", str(path)],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "endpoint=https://postman-echo.com/post"
