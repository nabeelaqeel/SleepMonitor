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
