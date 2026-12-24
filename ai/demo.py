"""AI-recommendation demo / all-patient publisher using the trained model.

This module exists for the demo (the always-on `ai-demo` service in
docker-compose.aws.yml, or a manual host run). It runs the REAL trained model
(`ai/nightly_adapter.get_recommendation`) in two modes:

* The seeded demo patient (`AI_DEMO_PATIENT_ID` env, default
  00000000-0000-0000-0000-000000000002) gets synthetic nights fabricated
  in-process (healthy / monitor / apnea, rotating by default).
* Every other registered patient account gets the real post-night
  recommendation computed from their most recent stored sleep session; a
  patient with no stored session is skipped (no synthetic fallback).

With `--all-patients` the patient accounts come from Postgres (DATABASE_URL);
in `--publish-loop` mode the patient list and each patient's latest session
are re-queried every cycle. Single-patient `--patient-id` mode runs the
synthetic demo for that one account.

Scenario profiles deliberately mirror the research bands of the trained model
(3-class AHI boundaries in ai/config/phase2.yaml: healthy < 5, monitor 5–15,
see_doctor >= 15 events per night), staged over an 8 h night of 30-second
epochs — 960 readings:

    healthy : no clinically meaningful desaturations (≤ 1 small dip)
    monitor : ~9 moderate episodes in the 5–15 range
    apnea   : ~27 deep, frequent episodes (≥ 15 range)

CLI:
    # print the analysis only — nothing is sent anywhere
    .venv-dev/bin/python -m ai.demo --scenario apnea

    # host one-shot synthetic publish to patient/<patient_uuid>/recommendation
    .venv-dev/bin/python -m ai.demo --scenario apnea --publish \
        --patient-id <app-user-patientId>

    # all patients: demo patient synthetic, others last stored session
    .venv-dev/bin/python -m ai.demo --scenario apnea --publish --all-patients

    # container/demo mode: the always-on ai-demo service runs this loop with
    # --all-patients --scenario rotate --retain (manual --patient-id works for one account)
    docker compose -f docker-compose.aws.yml --env-file .env.development up -d

The published payload's patientId must equal the app account's patientId —
the app stores recommendations keyed by that field (SleepContext.js), so a
mismatched id never shows on the Home screen. Synthetic publishes carry extra
`demoScenario` / `synthetic` keys (the app ignores them); last-sleep publishes
match the real `ai.recommend` payload with no demo extras.
"""

from __future__ import annotations

import argparse
import copy
import itertools
import json
import os
import random
import signal
import sys
import time
import uuid
from datetime import UTC, datetime, timedelta

from dotenv import load_dotenv

from .mqtt import publish, recommendation_topic
from .nightly_adapter import get_recommendation
from .recommend import latest_recommendation_for_patient, recommendation_payload

EPOCH_SECONDS = 30          # matches ai/config/phase2.yaml features.epoch_seconds
DEFAULT_EPOCHS = 960        # 8 h night = 960 * 30 s
SCENARIOS = ("healthy", "monitor", "apnea")
SCENARIO_SEEDS = {"healthy": 11, "monitor": 22, "apnea": 33}
DEFAULT_DEMO_PATIENT_ID = "00000000-0000-0000-0000-000000000002"


# ─── synthetic night generator ────────────────────────────────────────────────

class _ScenarioProfile:
    """Episode cadence + physiologic baselines for one scenario."""

    __slots__ = (
        "desat_floor", "drop_min", "episode_every", "episode_max_epochs",
        "hr_range", "hrv_range", "name", "spo2_range",
    )

    def __init__(self, name: str):
        """Fill in episode cadence and physiologic ranges for the requested scenario name."""
        self.name = name
        if name == "healthy":
            self.episode_every = 480      # ≤ 2 shallow dips across the night
            self.episode_max_epochs = 1
            self.drop_min = 1.0
            self.desat_floor = 93.8
            self.spo2_range = (96.2, 98.2)
            self.hr_range = (50.0, 62.0)
            self.hrv_range = (30.0, 55.0)
        elif self.name == "monitor":
            self.episode_every = 70       # ~12 events / 8 h (5–15 range)
            self.episode_max_epochs = 4   # episodes last 1–2 min
            self.drop_min = 3.0
            self.desat_floor = 89.5
            self.spo2_range = (94.0, 95.0)
            self.hr_range = (52.0, 66.0)
            self.hrv_range = (20.0, 50.0)
        else:  # apnea
            self.episode_every = 32       # ~1 event per 16 min -> ~27 / 8 h
            self.episode_max_epochs = 6   # episodes last 1–3 min
            self.drop_min = 6.0
            self.desat_floor = 81.5
            self.spo2_range = (92.6, 94.2)
            self.hr_range = (55.0, 70.0)
            self.hrv_range = (12.0, 45.0)


def synth_night(scenario: str, *, epochs: int = DEFAULT_EPOCHS,
                base_seed: int = 42) -> list[dict]:
    """Epoch-cadence night shaped for `get_recommendation`.

    Each reading carries the canonical adapter names:
    {timestamp, spo2, heart_rate, hrv, motion} (hrv -> rmssd_ms, heart_rate -> hr).
    """
    profile = _ScenarioProfile(scenario)
    profile.name = scenario
    rng = random.Random(base_seed + SCENARIO_SEEDS.get(scenario, 0))

    start = datetime.now(UTC).replace(second=0, microsecond=0)
    start -= timedelta(seconds=(start.minute % 2) * EPOCH_SECONDS)

    def wiggle(value, lo, hi, step):
        """One bounded random-walk step; landing outside [lo, hi] snaps to a fresh uniform draw inside."""
        value += rng.uniform(-step, step)
        if value < lo or value > hi:
            value = rng.uniform(lo, hi)
        return value

    def next_epoch_ts(i: int) -> str:
        """ISO timestamp (Z-suffixed, seconds) of epoch i on the minute-aligned start."""
        ts = start + timedelta(seconds=i * EPOCH_SECONDS)
        return ts.isoformat(timespec="seconds").replace("+00:00", "Z")

    spo2 = rng.uniform(*profile.spo2_range)
    hr = rng.uniform(*profile.hr_range)
    hrv = rng.uniform(*profile.hrv_range)

    readings: list[dict] = []
    # Episode bookkeeping
    ep_start = -1
    ep_len = 0
    ep_spo2_from = ep_spo2_target = 0.0
    ep_extra_hr = 0.0
    ep_hrv_cap = 0.0

    for i in range(epochs):
        ts = next_epoch_ts(i)

        # Episode scheduling (healthy: never)
        start_new = (
            profile.episode_every
            and ep_start < 0
            and i % profile.episode_every == 0
        )
        if start_new:
            ep_len = rng.randint(1, max(1, profile.episode_max_epochs))
            ep_start = i
            ep_spo2_from = spo2
            ep_spo2_target = rng.uniform(
                profile.desat_floor,
                profile.desat_floor + profile.drop_min,
            )
            ep_extra_hr = rng.uniform(8.0, 16.0)
            ep_hrv_cap = rng.uniform(6.0, max(14.0, profile.hrv_range[0] - 6.0))

        if 0 <= ep_start <= i < ep_start + ep_len:
            # Within an episode: SpO2 ramps from baseline to the target floor,
            # heart rate raises (arousal response), RMSSD falls. A 1-epoch
            # episode dips fully in that single epoch.
            progress = (i - ep_start + 1) / max(1, ep_len)
            spo2 = ep_spo2_from + (ep_spo2_target - ep_spo2_from) * progress
            hr = wiggle(hr, profile.hr_range[1] + 4.0,
                        profile.hr_range[1] + ep_extra_hr, 2.0)
            hrv = wiggle(hrv, 5.0, ep_hrv_cap, 3.0)
            motion = rng.uniform(0.0, 0.8)
        else:
            if ep_start >= 0 and ep_len and i >= ep_start + ep_len:
                # Just ended — abrupt rebound to baseline, like real recovery.
                spo2 = rng.uniform(*profile.spo2_range)
                hr = rng.uniform(*profile.hr_range)
                hrv = rng.uniform(*profile.hrv_range)
                ep_start = -1
                ep_len = 0
            spo2 = wiggle(spo2, profile.spo2_range[0], profile.spo2_range[1], 0.15)
            hr = wiggle(hr, profile.hr_range[0], profile.hr_range[1], 0.8)
            hrv = wiggle(hrv, profile.hrv_range[0], profile.hrv_range[1], 1.5)
            motion = rng.uniform(0.0, 0.3)

        readings.append({
            "timestamp":  ts,
            "spo2":       round(min(100.0, max(80.0, spo2)), 1),
            "heart_rate": round(hr, 1),
            "hrv":        round(min(200.0, max(5.0, hrv)), 1),
            "motion":     round(motion, 2),
        })
    return readings


# ─── one scenario through the real model ─────────────────────────────────────

def analyse(scenario: str, *, epochs: int, base_seed: int,
            session_id: str, patient_id: str | None) -> dict:
    """Synthetic readings -> real model -> the payload the app would receive."""
    readings = synth_night(scenario, epochs=epochs, base_seed=base_seed)
    result = get_recommendation(
        readings,
        session_id=session_id,
        patient_id=patient_id,
    )
    payload = recommendation_payload(result)
    payload["demoScenario"] = scenario   # extras are ignored by the app
    payload["synthetic"] = True
    return payload


def describe(payload: dict) -> str:
    """One-line verdict rendering: band, p_positive, any nightly error tag and limited-data caveat."""
    band = payload.get("band")
    p = payload.get("p_positive")
    p = "n/a" if p is None else f"{p:.2f}"
    err = (payload.get("nightly") or {}).get("error")
    tag = f" ({err})" if err else ""
    limited = " limited-data" if payload.get("limitedData") else ""
    return f"band={band!r} p_positive={p}{tag}{limited}"


# ─── patient directory ───────────────────────────────────────────────────────

PATIENT_SQL = """
SELECT user_id
FROM users
WHERE role = 'patient'
ORDER BY user_id;
"""


def list_patient_ids(dsn: str) -> list[str]:
    """Return every patient account's user_id as sorted lowercase UUID strings."""
    if not dsn or not dsn.strip():
        raise RuntimeError(
            "DATABASE_URL is required to list patient accounts (--all-patients)"
        )

    import psycopg2

    with psycopg2.connect(dsn) as conn, conn.cursor() as cur:
        cur.execute(PATIENT_SQL)
        rows = cur.fetchall()
    return sorted(str(row[0]).lower() for row in rows)


# ─── main ────────────────────────────────────────────────────────────────────

def main() -> int:
    """Argparse entry: run synthetic scenario(s) for the demo patient or fan out to every Postgres patient — print-only by default, --publish one-shot, or --publish-loop every --interval seconds for the container mode. In --all-patients the seeded demo patient keeps synthetic bands while every other account gets its latest stored session's recommendation."""
    # Same convention as ai/session_loader / ai/nightly: env comes from
    # .env.development (MQTT host/auth, AI_DEMO_PATIENT_ID, DATABASE_URL).
    load_dotenv(".env.development")
    parser = argparse.ArgumentParser(
        description="AI-recommendation demo publisher (real model; demo patient "
                    "synthetic, other --all-patients accounts from their latest "
                    "stored session)",
    )
    parser.add_argument(
        "--scenario", choices=tuple(SCENARIOS) + ("rotate",), default="rotate",
        help="synthetic night profile for the demo patient; rotate cycles all three (default)",
    )
    who = parser.add_mutually_exclusive_group()
    who.add_argument(
        "--all-patients", action="store_true",
        help="fan out to every patient account in Postgres: the seeded demo "
             "patient gets synthetic bands, other accounts get their latest "
             "stored session; re-queried every cycle in --publish-loop mode",
    )
    who.add_argument(
        "--patient-id",
        default=None,
        help="app-user patientId the synthetic payload pretends to belong to "
             f"(default: AI_DEMO_PATIENT_ID env, else {DEFAULT_DEMO_PATIENT_ID})",
    )
    parser.add_argument("--publish", action="store_true",
        help="publish each result to MQTT (default: print only)")
    parser.add_argument("--publish-loop", action="store_true",
        help="publish forever every --interval seconds (container mode)")
    parser.add_argument("--interval", type=int, default=60, metavar="SECONDS",
        help="seconds between publishes in --publish-loop mode (60)")
    parser.add_argument("--retain", action="store_true",
        help="publish with MQTT retain so the app shows the band on connect")
    parser.add_argument("--topic", default=None,
        help="MQTT topic override (default: patient/<patient_id>/recommendation; "
             "invalid with --all-patients)")
    parser.add_argument("--host", default=None,
        help="MQTT broker host override (default: MQTT_HOST env, "
             "'broker' inside compose / localhost on this machine)")
    parser.add_argument("--port", type=int, default=None,
        help="MQTT broker port override (default: MQTT_PORT env or 1883)")
    parser.add_argument("--epochs", type=int, default=DEFAULT_EPOCHS, metavar="N",
        help=f"30s epochs per night ({DEFAULT_EPOCHS})")
    parser.add_argument("--seed", type=int, default=42, metavar="N",
        help="base random seed (42); each scenario unpacks its own seed")
    args = parser.parse_args()
    if args.all_patients and args.topic:
        parser.error("--topic cannot be combined with --all-patients")
    demo_patient_id = (
        (os.getenv("AI_DEMO_PATIENT_ID") or DEFAULT_DEMO_PATIENT_ID).strip().lower()
        or DEFAULT_DEMO_PATIENT_ID
    )
    patient_id = None if args.all_patients else (args.patient_id or demo_patient_id)
    topic = None if args.all_patients else recommendation_topic(patient_id, args.topic)

    run_state = {"stop": False}

    def _on_stop(_sig, _frame):
        """SIGINT/SIGTERM handler — flips the shared stop flag; the sleep loop picks it up within a second."""
        run_state["stop"] = True

    signal.signal(signal.SIGINT, _on_stop)
    signal.signal(signal.SIGTERM, _on_stop)

    def interruptible_sleep(seconds: int) -> bool:
        """Sleep seconds in 1 s slices so a stop flag ends the wait early; returns True when interrupted."""
        for _ in range(max(1, seconds)):
            if run_state["stop"]:
                return True
            time.sleep(1)
        return False

    def one(scenario: str, target_patient_id: str) -> dict | None:
        """Analyse one synthetic scenario for target_patient_id; errors become a stderr note and None instead of crashing the loop."""
        try:
            return analyse(
                scenario,
                epochs=args.epochs,
                base_seed=args.seed,
                session_id=str(uuid.uuid4()),
                patient_id=target_patient_id or None,
            )
        except Exception as e:  # noqa: BLE001 — report any model/config failure per scenario
            print(f"[ai-demo] scenario={scenario} FAILED patient={target_patient_id}: {e}",
                  file=sys.stderr, flush=True)
            return None

    def emit(payload: dict, publish_patient_id: str,
             publish_topic: str | None = None) -> None:
        """Log a timestamped verdict line (+ the JSON payload) and publish to MQTT in publish modes, with host/topic/retain from args and env."""
        now = datetime.now(UTC).strftime("%H:%M:%SZ")
        scenario = payload.get("demoScenario")
        if scenario:
            summary = f"scenario={scenario:<7} {describe(payload)}"
        else:
            session_id = payload.get("sessionId") or "?"
            summary = f"mode=last-sleep session={session_id} {describe(payload)}"
        line = f"[ai-demo] {now} {summary} patient={publish_patient_id}"
        if args.publish or args.publish_loop:
            host = args.host or os.getenv("MQTT_HOST", "localhost")
            port = args.port or int(os.getenv("MQTT_PORT", "1883"))
            target = publish_topic or recommendation_topic(publish_patient_id)
            publish(target, payload, qos=1, retain=args.retain,
                    host=host, port=port)
            line += f"  → {target} @ {host}:{port} (retain={bool(args.retain)})"
        else:
            line += "  → printed only (add --publish to send)"
        print(line, flush=True)
        print(json.dumps(payload, indent=2, default=str), flush=True)

    def scope_payload(base_payload: dict, target_patient_id: str) -> dict:
        """Copy payload with patient-scoped fields pointing at target_patient_id."""
        payload = copy.deepcopy(base_payload)
        payload["patientId"] = target_patient_id
        nightly = payload.get("nightly")
        if isinstance(nightly, dict):
            nightly["patient_id"] = target_patient_id
        return payload

    no_session_warned: set[str] = set()

    def publish_synthetic(scenario: str, target_patient_id: str) -> None:
        payload = one(scenario, target_patient_id)
        if payload is None:
            return
        try:
            emit(scope_payload(payload, target_patient_id), target_patient_id)
        except Exception as e:  # noqa: BLE001 — keep other patients publishing
            print(f"[ai-demo] publish FAILED patient={target_patient_id}: {e}",
                  file=sys.stderr, flush=True)

    def publish_last_sleep(target_patient_id: str) -> None:
        try:
            payload = latest_recommendation_for_patient(target_patient_id)
        except Exception as e:  # noqa: BLE001 — per-patient failure must not stop fan-out
            print(f"[ai-demo] last-sleep FAILED patient={target_patient_id}: {e}",
                  file=sys.stderr, flush=True)
            return
        if payload is None:
            if target_patient_id not in no_session_warned:
                print(f"[ai-demo] patient={target_patient_id} has no stored session; skipping",
                      file=sys.stderr, flush=True)
                no_session_warned.add(target_patient_id)
            return
        no_session_warned.discard(target_patient_id)
        try:
            emit(scope_payload(payload, target_patient_id), target_patient_id)
        except Exception as e:  # noqa: BLE001 — keep other patients publishing
            print(f"[ai-demo] publish FAILED patient={target_patient_id}: {e}",
                  file=sys.stderr, flush=True)

    def load_patients() -> list[str]:
        """Fetch the current patient directory; raises on DB or DATABASE_URL failure."""
        return list_patient_ids(os.getenv("DATABASE_URL", ""))

    scenarios = SCENARIOS if args.scenario == "rotate" else (args.scenario,)

    if args.publish_loop:
        if args.all_patients:
            print(f"[ai-demo] loop: publish every {args.interval}s to all patient "
                  f"accounts (demo={demo_patient_id} synthetic, others last-sleep; "
                  f"count re-queried each cycle, retain={bool(args.retain)}, "
                  f"scenario={args.scenario})", flush=True)
        else:
            print(f"[ai-demo] loop: publish every {args.interval}s to {topic} "
                  f"(retain={bool(args.retain)}, patientId={patient_id!r}, "
                  f"scenario={args.scenario})", flush=True)
        cycle = itertools.cycle(scenarios)
        while not run_state["stop"]:
            for scenario in cycle:
                if args.all_patients:
                    try:
                        patients = load_patients()
                    except Exception as e:  # noqa: BLE001 — retry next interval
                        print(f"[ai-demo] patient lookup FAILED: {e}; "
                              f"skipping cycle", file=sys.stderr, flush=True)
                        patients = None
                    else:
                        if not patients:
                            print("[ai-demo] warning: no patient accounts found; "
                                  "skipping cycle", file=sys.stderr, flush=True)
                    if patients:
                        for pid in sorted(patients):
                            if pid == demo_patient_id:
                                publish_synthetic(scenario, pid)
                            else:
                                publish_last_sleep(pid)
                else:
                    payload = one(scenario, patient_id)
                    if payload:
                        emit(scope_payload(payload, patient_id), patient_id, topic)
                if interruptible_sleep(args.interval) or run_state["stop"]:
                    break
        print("[ai-demo] demo loop stopped.", flush=True)
        return 0

    if args.all_patients:
        try:
            patients = load_patients()
        except Exception as e:  # noqa: BLE001 — one-shot DB failure is fatal
            print(f"[ai-demo] failed to load patient accounts: {e}",
                  file=sys.stderr, flush=True)
            return 1
        if not patients:
            print("[ai-demo] warning: no patient accounts found; nothing to publish",
                  file=sys.stderr, flush=True)
            return 0
        ordered = sorted(patients)
        if demo_patient_id in ordered:
            for scenario in scenarios:
                publish_synthetic(scenario, demo_patient_id)
        for pid in ordered:
            if pid != demo_patient_id:
                publish_last_sleep(pid)
        return 0

    # One-shot: print (or --publish) each scenario once, in order.
    for scenario in scenarios:
        payload = one(scenario, patient_id)
        if payload:
            emit(scope_payload(payload, patient_id), patient_id, topic)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
