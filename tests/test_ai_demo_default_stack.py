"""Default-on wiring for the AI demo band publisher (compose + deploy scripts)."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
COMPOSE = REPO_ROOT / "docker-compose.aws.yml"
DEPLOY_UPDATE = REPO_ROOT / "deploy" / "deploy-update.sh"
BOOTSTRAP = REPO_ROOT / "deploy" / "bootstrap.sh"
ENV_EXAMPLE = REPO_ROOT / ".env.example"


def _clean_env(**overrides: str) -> dict[str, str]:
    env = os.environ.copy()
    for key in ("MQTT_AUTH_SECRET", "DATABASE_URL", "MQTT_USER", "MQTT_PASSWORD"):
        env.pop(key, None)
    env.update(overrides)
    return env


def _write_exe(path: Path, content: str) -> None:
    path.write_text(content)
    path.chmod(0o755)


def test_compose_ai_demo_runs_by_default_for_all_patients():
    text = COMPOSE.read_text()
    compose = yaml.safe_load(text)
    svc = compose["services"]["ai-demo"]

    assert "profiles" not in svc
    assert svc["container_name"] == "sleep-ai-demo"
    command = svc["command"]
    for arg in (
        "--all-patients",
        "--publish-loop",
        "--retain",
        "rotate",
    ):
        assert arg in command
    assert "${AI_DEMO_INTERVAL:-60}" in command
    assert "--patient-id" not in command
    assert "AI_DEMO_PATIENT_ID" not in " ".join(command)
    assert "postgres" not in (svc.get("depends_on") or [])

    assert "AI_DEMO_PATIENT_ID" in text
    assert "--profile ai-demo" not in text
    assert "profiles: [ai-demo]" not in text


def test_env_example_configures_demo_patient_and_interval():
    text = ENV_EXAMPLE.read_text()
    lines = text.splitlines()
    assert "AI_DEMO_INTERVAL=60" in lines
    assert "AI_DEMO_PATIENT_ID=00000000-0000-0000-0000-000000000002" in lines


def test_shell_scripts_parse():
    for path in (DEPLOY_UPDATE, BOOTSTRAP):
        result = subprocess.run(
            ["bash", "-n", str(path)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, f"{path.name}: {result.stderr}"


def test_deploy_update_verifies_ai_demo_unconditionally():
    text = DEPLOY_UPDATE.read_text()
    expected_lines = [
        line for line in text.splitlines() if line.startswith("EXPECTED=(")
    ]
    assert len(expected_lines) == 1
    assert "sleep-ai-demo" in expected_lines[0]
    assert "AI_DEMO" not in text
    assert "--profile ai-demo" not in text


def _deploy_update_repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "deploy").mkdir(parents=True)
    shutil.copy2(DEPLOY_UPDATE, root / "deploy" / DEPLOY_UPDATE.name)
    (root / "docker-compose.aws.yml").write_text("{}\n")
    return root


def test_deploy_update_accepts_legacy_ai_demo_flag_as_noop(tmp_path):
    root = _deploy_update_repo(tmp_path)
    result = subprocess.run(
        ["bash", str(root / "deploy" / DEPLOY_UPDATE.name), "--skip-pull", "--ai-demo"],
        cwd=tmp_path,
        env=_clean_env(SM_BOOTSTRAP_DRY="1"),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    output = result.stdout + result.stderr
    assert "deprecated" in output
    assert "ignored" in output
    assert "mode: TEST" in output
    assert "--profile ai-demo" not in output


def _temp_bootstrap_repo(
    tmp_path: Path, env_content: str | None
) -> tuple[Path, dict[str, str]]:
    root = tmp_path / "repo"
    (root / "deploy").mkdir(parents=True)
    (root / "mosquitto").mkdir()
    shutil.copy2(BOOTSTRAP, root / "deploy" / BOOTSTRAP.name)
    _write_exe(
        root / "deploy" / "sync-mqtt-auth.sh",
        "#!/usr/bin/env bash\necho 'unexpected sync-mqtt-auth.sh invocation' >&2\nexit 1\n",
    )
    (root / "docker-compose.aws.yml").write_text("{}\n")
    (root / "mosquitto" / "mosquitto.conf").write_text("# test stub\n")
    (root / "mosquitto" / "passwd").write_text("# test stub\n")
    (root / "mosquitto" / "acl").write_text("# test stub\n")
    if env_content is not None:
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
        "#!/usr/bin/env bash\n"
        'if [ "$1" = rand ] && [ "$2" = -hex ]; then\n'
        "  printf '0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef\\n'\n"
        "  exit 0\n"
        "fi\n"
        'if [ "$1" = rand ] && [ "$2" = -base64 ]; then\n'
        "  printf 'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=\\n'\n"
        "  exit 0\n"
        "fi\n"
        "exit 1\n",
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


def test_bootstrap_fresh_env_enables_ai_demo_by_default(tmp_path):
    root, env = _temp_bootstrap_repo(tmp_path, None)
    result = _run_bootstrap(
        root, ["--no-start", "--ip", "127.0.0.1"], tmp_path, env
    )
    assert result.returncode == 0, result.stderr

    lines = (root / ".env.development").read_text().splitlines()
    assert "AI_DEMO_INTERVAL=60" in lines
    assert "AI_DEMO_PATIENT_ID=00000000-0000-0000-0000-000000000002" in lines
    assert not any("<FILL" in line for line in lines if not line.startswith("#"))


def test_bootstrap_accepts_legacy_ai_demo_flag_as_noop(tmp_path):
    root, env = _temp_bootstrap_repo(tmp_path, None)
    first = _run_bootstrap(
        root, ["--no-start", "--ip", "127.0.0.1"], tmp_path, env
    )
    assert first.returncode == 0, first.stderr
    env_file = root / ".env.development"
    before = env_file.read_bytes()

    result = _run_bootstrap(
        root,
        ["--no-start", "--ip", "127.0.0.1", "--ai-demo"],
        tmp_path,
        env,
    )
    assert result.returncode == 0, result.stderr
    output = result.stdout + result.stderr
    assert "deprecated" in output
    assert "ignored" in output
    assert env_file.read_bytes() == before
