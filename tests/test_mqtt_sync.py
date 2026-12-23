"""Offline + local-Postgres checks for deploy/sync-mqtt-auth.sh.

No test writes into the repo's mosquitto/ directory: script tests copy the
script + api/mqtt_auth.py into a temp repo layout. DB-backed dry-run uses the
shared `pg` fixture, so it skips cleanly when local Postgres is unreachable.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from urllib.parse import quote

import psycopg2
import pytest

from api.mqtt_auth import derive_password

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "deploy" / "sync-mqtt-auth.sh"
BOOTSTRAP = REPO_ROOT / "deploy" / "bootstrap.sh"
SECRET = "stage1-unit-test-secret"
SEEDED_USERNAMES = (
    "p-00000000-0000-0000-0000-000000000002",
    "d-00000000-0000-0000-0000-000000000001",
    "a-00000000-0000-0000-0000-000000000003",
    "svc-ingest",
    "svc-echo",
    "svc-ai",
)


def _clean_env(**overrides: str) -> dict[str, str]:
    env = os.environ.copy()
    env.pop("MQTT_AUTH_SECRET", None)
    env.pop("DATABASE_URL", None)
    env.pop("MQTT_USER", None)
    env.pop("MQTT_PASSWORD", None)
    env.update(overrides)
    return env


def _temp_repo(tmp_path: Path, env_content: str) -> Path:
    root = tmp_path / "repo"
    (root / "deploy").mkdir(parents=True)
    (root / "api").mkdir()
    (root / "mosquitto").mkdir()
    shutil.copy2(SCRIPT, root / "deploy" / SCRIPT.name)
    shutil.copy2(REPO_ROOT / "api" / "mqtt_auth.py", root / "api" / "mqtt_auth.py")
    (root / ".env.development").write_text(env_content)
    return root


def _run_script(
    root: Path, args: list[str], cwd: Path, env: dict[str, str]
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(root / "deploy" / SCRIPT.name), *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _dsn_url(dsn: str) -> str:
    params = psycopg2.extensions.parse_dsn(dsn)
    return (
        "postgresql://{user}:{password}@{host}:{port}/{dbname}".format(
            user=quote(params.get("user", ""), safe=""),
            password=quote(params.get("password", ""), safe=""),
            host=params.get("host", "127.0.0.1"),
            port=params.get("port", 5432),
            dbname=params.get("dbname", "sleep_monitor"),
        )
    )


def test_shell_scripts_parse():
    for path in (SCRIPT, BOOTSTRAP):
        result = subprocess.run(
            ["bash", "-n", str(path)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, f"{path.name}: {result.stderr}"


def test_help_lists_flags_without_env_or_database(tmp_path):
    result = subprocess.run(
        ["bash", str(SCRIPT), "--help"],
        cwd=tmp_path,
        env=_clean_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    for flag in ("--dry-run", "--no-reload", "--help"):
        assert flag in result.stdout


def test_unknown_flag_is_rejected(tmp_path):
    result = subprocess.run(
        ["bash", str(SCRIPT), "--bogus"],
        cwd=tmp_path,
        env=_clean_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2
    assert "unknown flag" in result.stderr


def test_missing_secret_fails_before_any_writes(tmp_path):
    root = _temp_repo(
        tmp_path,
        "DATABASE_URL=postgresql://user:pass@127.0.0.1:5432/db\n"
        "MQTT_AUTH_SECRET=\n",
    )
    result = _run_script(
        root, ["--dry-run", "--no-reload"], tmp_path, _clean_env()
    )
    assert result.returncode != 0
    combined = result.stdout + result.stderr
    assert "MQTT_AUTH_SECRET" in combined
    assert "pass" not in combined.split("MQTT_AUTH_SECRET", 1)[1]
    assert list((root / "mosquitto").iterdir()) == []


def test_dry_run_against_local_postgres_prints_usernames_not_passwords(pg, tmp_path):
    if shutil.which("psql") is None:
        pytest.skip("psql client unavailable — dry-run DB test skipped")
    root = _temp_repo(
        tmp_path,
        f"DATABASE_URL={_dsn_url(pg.dsn)}\nMQTT_AUTH_SECRET=\n",
    )
    result = _run_script(
        root,
        ["--dry-run"],
        tmp_path,
        _clean_env(MQTT_AUTH_SECRET=SECRET),
    )
    assert result.returncode == 0, result.stderr
    output = result.stdout + result.stderr
    assert "[dry-run] counts:" in output
    for username in SEEDED_USERNAMES:
        assert f"username: {username}" in output
        assert derive_password(SECRET, username) not in output
    assert list((root / "mosquitto").iterdir()) == []


LEGACY_USER = "sm-user-9f2c7a"
LEGACY_PASSWORD = "sm-pass-9f2c7a"
LEGACY_PREFIX = "# [legacy shared-broker override disabled by bootstrap] "
BOOTSTRAP_ENV = (
    "DATABASE_URL=postgresql://sleep_user:test@postgres:5432/sleep_monitor\n"
    "MQTT_AUTH_SECRET=unit-test-auth-secret\n"
    "GARMIN_KEY_ENC_KEY=unit-test-garmin-key\n"
    f"MQTT_USER={LEGACY_USER}\n"
    f"MQTT_PASSWORD={LEGACY_PASSWORD}\n"
    "INGEST_CLIENT_ID=sleep-ingest-001\n"
)


def _write_exe(path: Path, content: str) -> None:
    path.write_text(content)
    path.chmod(0o755)


def _temp_bootstrap_repo(
    tmp_path: Path, env_content: str
) -> tuple[Path, dict[str, str]]:
    """Bootstrap repo layout with docker/free/ss/openssl shims (no daemon, no sudo)."""
    root = tmp_path / "repo"
    (root / "deploy").mkdir(parents=True)
    (root / "mosquitto").mkdir()
    shutil.copy2(BOOTSTRAP, root / "deploy" / BOOTSTRAP.name)
    _write_exe(
        root / "deploy" / SCRIPT.name,
        "#!/usr/bin/env bash\necho 'unexpected sync-mqtt-auth.sh invocation' >&2\nexit 1\n",
    )
    (root / "docker-compose.aws.yml").write_text("{}\n")
    (root / "mosquitto" / "mosquitto.conf").write_text("# test stub\n")
    (root / "mosquitto" / "passwd").write_text("# test stub\n")
    (root / "mosquitto" / "acl").write_text("# test stub\n")
    (root / ".env.development").write_text(env_content)

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _write_exe(bin_dir / "docker", "#!/usr/bin/env bash\nexit 0\n")
    _write_exe(bin_dir / "ss", "#!/usr/bin/env bash\nexit 0\n")
    _write_exe(
        bin_dir / "free",
        "#!/usr/bin/env bash\n"
        "printf '               total        used        free      shared  buff/cache   available\\n'\n"
        "printf 'Mem:             800          10         790           0           0         790\\n'\n"
        "printf 'Swap:           4096           0        4096\\n'\n",
    )
    _write_exe(
        bin_dir / "openssl",
        "#!/usr/bin/env bash\necho 'unexpected openssl invocation' >&2\nexit 1\n",
    )
    path = f"{bin_dir}:{os.environ.get('PATH', '')}"
    return root, _clean_env(PATH=path)


def _run_bootstrap(
    root: Path, args: list[str], cwd: Path, env: dict[str, str]
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(root / "deploy" / BOOTSTRAP.name), *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_bootstrap_dry_run_reports_legacy_mqtt_overrides_without_writing(tmp_path):
    root, env = _temp_bootstrap_repo(tmp_path, BOOTSTRAP_ENV)
    env_file = root / ".env.development"
    before = env_file.read_text()

    result = _run_bootstrap(
        root, ["--dry-run", "--no-start", "--ip", "127.0.0.1"], tmp_path, env
    )
    assert result.returncode == 0, result.stderr
    output = result.stdout + result.stderr
    assert "[dry-run]" in output
    assert "MQTT_USER" in output and "MQTT_PASSWORD" in output
    assert "would comment them out" in output
    assert LEGACY_USER not in output
    assert LEGACY_PASSWORD not in output
    assert env_file.read_text() == before


def test_bootstrap_comments_out_legacy_mqtt_overrides_idempotently(tmp_path):
    root, env = _temp_bootstrap_repo(tmp_path, BOOTSTRAP_ENV)
    env_file = root / ".env.development"
    args = ["--no-start", "--ip", "127.0.0.1"]

    result = _run_bootstrap(root, args, tmp_path, env)
    assert result.returncode == 0, result.stderr
    output = result.stdout + result.stderr
    assert "MQTT_USER" in output and "MQTT_PASSWORD" in output
    assert "commented out" in output
    assert LEGACY_USER not in output
    assert LEGACY_PASSWORD not in output

    lines = env_file.read_text().splitlines()
    assert f"{LEGACY_PREFIX}MQTT_USER={LEGACY_USER}" in lines
    assert f"{LEGACY_PREFIX}MQTT_PASSWORD={LEGACY_PASSWORD}" in lines
    assert "MQTT_AUTH_SECRET=unit-test-auth-secret" in lines
    assert "GARMIN_KEY_ENC_KEY=unit-test-garmin-key" in lines
    assert (
        "DATABASE_URL=postgresql://sleep_user:test@postgres:5432/sleep_monitor"
        in lines
    )
    assert not any(
        line.startswith(("MQTT_USER=", "MQTT_PASSWORD=")) for line in lines
    )

    after_first = env_file.read_bytes()
    second = _run_bootstrap(root, args, tmp_path, env)
    assert second.returncode == 0, second.stderr
    assert env_file.read_bytes() == after_first
    second_output = second.stdout + second.stderr
    assert "disabled by bootstrap" not in second_output
    assert "would comment them out" not in second_output


def test_bootstrap_leaves_empty_and_already_commented_overrides_alone(tmp_path):
    content = (
        "MQTT_AUTH_SECRET=unit-test-auth-secret\n"
        "GARMIN_KEY_ENC_KEY=unit-test-garmin-key\n"
        "MQTT_USER=\n"
        "MQTT_PASSWORD=\n"
        "# MQTT_USER=already-commented\n"
    )
    root, env = _temp_bootstrap_repo(tmp_path, content)
    env_file = root / ".env.development"

    result = _run_bootstrap(
        root, ["--no-start", "--ip", "127.0.0.1"], tmp_path, env
    )
    assert result.returncode == 0, result.stderr
    assert env_file.read_text() == content
    assert "legacy" not in (result.stdout + result.stderr)
