"""Unit tests for the AI demo --all-patients fan-out, last-sleep path and patient directory."""

from __future__ import annotations

import io
import json
import os
import signal
import sys
import unittest
import uuid
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

from ai import demo, recommend
from ai.demo import list_patient_ids

TEST_DSN = "postgresql://user:password@localhost:5432/test"
DEMO_PATIENT = "00000000-0000-0000-0000-000000000002"
PATIENT_A = "00000000-0000-0000-0000-00000000000a"
PATIENT_B = "00000000-0000-0000-0000-00000000000b"
PATIENT_C = "00000000-0000-0000-0000-00000000000c"


def _synthetic_payload(scenario: str = "healthy") -> dict:
    return {
        "demoScenario": scenario,
        "band": "monitor",
        "p_positive": 0.5,
        "patientId": None,
        "nightly": {"session_id": "sid-synth", "patient_id": None},
        "synthetic": True,
    }


def _last_sleep_payload(session_id: str = "sid-real", band: str = "healthy",
                        p_positive: float = 0.2) -> dict:
    return {
        "sessionId": session_id,
        "patientId": None,
        "band": band,
        "p_positive": p_positive,
        "thresholdFlagged": False,
        "threshold": 0.5,
        "nightly": {"session_id": session_id, "patient_id": None},
        "window": {
            "start": "2026-12-23T01:00:00+00:00",
            "end": "2026-12-23T07:00:00+00:00",
        },
        "modelVersion": "rf_phase2.joblib",
        "trainedOn": "test",
        "disclaimer": "test",
        "computedAt": "2026-12-24T00:00:00+00:00",
    }


def _compressed_readings(count: int, *, step_seconds: float = 0.01,
                         spo2: float = 95.0, heart_rate: float = 60.0,
                         hrv: float = 40.0, motion: float = 0.1) -> list[dict]:
    """Stored-reading rows whose wall-clock ts are compressed (e.g. replay bursts)."""
    base = datetime(2026, 12, 23, 1, 0, 0, tzinfo=UTC)
    readings = []
    for index in range(count):
        ts = (base + timedelta(seconds=index * step_seconds)).isoformat()
        readings.append({
            "ts": ts,
            "spo2": spo2,
            "heart_rate": heart_rate,
            "hrv": hrv,
            "motion": motion,
        })
    return readings


class ListPatientIdsTestCase(unittest.TestCase):
    def test_queries_only_patient_role_and_returns_sorted_lowercase_ids(self):
        """Patient lookup restricts SQL to role='patient' and returns sorted lowercase UUID strings."""
        cursor = MagicMock()
        cursor.fetchall.return_value = [
            (uuid.UUID(PATIENT_B),),
            (PATIENT_C.upper(),),
            (PATIENT_A,),
        ]
        conn = MagicMock()
        conn.__enter__.return_value = conn
        conn.cursor.return_value.__enter__.return_value = cursor

        with patch("psycopg2.connect", return_value=conn) as connect:
            ids = list_patient_ids(TEST_DSN)

        connect.assert_called_once_with(TEST_DSN)
        self.assertEqual(ids, [PATIENT_A, PATIENT_B, PATIENT_C])
        sql = " ".join(cursor.execute.call_args.args[0].split())
        self.assertIn("FROM users", sql)
        self.assertIn("WHERE role = 'patient'", sql)
        self.assertIn("ORDER BY user_id", sql)

    def test_empty_dsn_raises_clear_error_naming_database_url(self):
        """Missing/blank DATABASE_URL is a clear error naming the env var."""
        for dsn in ("", "   "):
            with self.assertRaises(RuntimeError) as ctx:
                list_patient_ids(dsn)
            self.assertIn("DATABASE_URL", str(ctx.exception))


class LatestRecommendationForPatientTestCase(unittest.TestCase):
    def test_builds_payload_from_latest_stored_session(self):
        """Helper returns the real post-night payload with window and no demo extras."""
        readings = [
            {
                "timestamp": "2026-12-23T01:00:00Z",
                "spo2": 96.0,
                "heart_rate": 58.0,
                "hrv": 40.0,
                "motion": 0.1,
            },
            {
                "timestamp": "2026-12-23T07:00:00Z",
                "spo2": 97.0,
                "heart_rate": 60.0,
                "hrv": 42.0,
                "motion": 0.2,
            },
        ]
        result = {
            "session_id": "sid-stored",
            "patient_id": PATIENT_A,
            "band": "healthy",
            "p_positive": 0.12,
            "flagged_positive": False,
            "threshold": 0.5,
            "nightly": {
                "session_id": "sid-stored",
                "patient_id": PATIENT_A,
                "hr_median": 59.0,
            },
            "model_version": "rf_phase2.joblib",
            "trained_on": "test",
            "disclaimer": "test",
        }

        with (
            patch("ai.recommend.latest_session_for_patient",
                  return_value="sid-stored") as latest_mock,
            patch("ai.recommend.session_readings",
                  return_value=readings) as readings_mock,
            patch("ai.recommend.get_recommendation",
                  return_value=result) as rec_mock,
        ):
            payload = recommend.latest_recommendation_for_patient(PATIENT_A)

        latest_mock.assert_called_once_with(PATIENT_A, missing_ok=True)
        readings_mock.assert_called_once_with("sid-stored")
        rec_mock.assert_called_once()
        self.assertEqual(
            rec_mock.call_args.kwargs,
            {"session_id": "sid-stored", "patient_id": PATIENT_A},
        )
        timed = rec_mock.call_args.args[0]
        self.assertEqual(len(timed), 2)
        self.assertIsNot(timed, readings)
        stamps = [datetime.fromisoformat(entry["timestamp"]) for entry in timed]
        self.assertEqual((stamps[1] - stamps[0]).total_seconds(), 30.0)
        self.assertEqual(timed[0]["timestamp"], timed[0]["ts"])
        self.assertEqual(timed[0]["spo2"], readings[0]["spo2"])
        self.assertEqual(payload["patientId"], PATIENT_A)
        self.assertEqual(payload["sessionId"], "sid-stored")
        self.assertEqual(payload["band"], "healthy")
        self.assertEqual(
            payload["window"],
            {
                "start": "2026-12-23T01:00:00+00:00",
                "end": "2026-12-23T07:00:00+00:00",
            },
        )
        self.assertNotIn("limitedData", payload)
        self.assertNotIn("quality", payload)
        self.assertNotIn("demoScenario", payload)
        self.assertNotIn("synthetic", payload)

    def test_dense_compressed_session_passes_normal_path(self):
        """A dense night with compressed stored timestamps passes gates via the epoch timeline."""
        readings = _compressed_readings(260, step_seconds=0.01)
        with (
            patch("ai.recommend.latest_session_for_patient",
                  return_value="sid-dense"),
            patch("ai.recommend.session_readings", return_value=readings),
        ):
            payload = recommend.latest_recommendation_for_patient(PATIENT_A)

        self.assertIsNotNone(payload)
        self.assertIsNotNone(payload["band"])
        self.assertNotIn("limitedData", payload)
        self.assertNotIn("quality", payload)
        self.assertNotIn("demoScenario", payload)
        self.assertNotIn("synthetic", payload)
        self.assertEqual(payload["patientId"], PATIENT_A)
        self.assertEqual(payload["sessionId"], "sid-dense")
        self.assertEqual(payload["window"]["start"], "2026-12-23T01:00:00+00:00")
        self.assertTrue(payload["window"]["end"].startswith("2026-12-23T01:00:02.59"))
        json.dumps(payload, allow_nan=False)

    def test_sparse_compressed_session_uses_limited_data_fallback(self):
        """A sparse 41-row compressed night gets a best-effort real-model band plus quality caveat."""
        readings = _compressed_readings(
            41, step_seconds=0.01, spo2=94.0, heart_rate=63.0, hrv=43.0, motion=0.0
        )
        with (
            patch("ai.recommend.latest_session_for_patient",
                  return_value="sid-sparse"),
            patch("ai.recommend.session_readings", return_value=readings),
        ):
            payload = recommend.latest_recommendation_for_patient(PATIENT_A)

        self.assertIsNotNone(payload)
        self.assertIsNotNone(payload["band"])
        self.assertIs(payload["limitedData"], True)
        quality = payload["quality"]
        self.assertIs(quality["limitedData"], True)
        self.assertEqual(quality["reason"], "session shorter than min_tst_h")
        self.assertEqual(quality["readingsCount"], 41)
        self.assertAlmostEqual(quality["durationHours"], 40 * 30 / 3600)
        self.assertAlmostEqual(quality["coverage"], 41 / 40)
        self.assertEqual(quality["maxGapSeconds"], 30.0)
        self.assertEqual(quality["minTstHours"], 2.0)
        self.assertEqual(quality["minValidReadingCoverage"], 0.5)
        self.assertEqual(quality["maxAllowedGapSeconds"], 60.0)
        self.assertEqual(payload["patientId"], PATIENT_A)
        self.assertEqual(payload["sessionId"], "sid-sparse")
        self.assertIsNotNone(payload["window"])
        self.assertEqual(payload["window"]["start"], "2026-12-23T01:00:00+00:00")
        self.assertNotIn("demoScenario", payload)
        self.assertNotIn("synthetic", payload)
        json.dumps(payload, allow_nan=False)

    def test_returns_none_when_patient_has_no_session(self):
        """No stored session returns None without reading a session or running the model."""
        with (
            patch("ai.recommend.latest_session_for_patient",
                  return_value=None) as latest_mock,
            patch("ai.recommend.session_readings") as readings_mock,
            patch("ai.recommend.get_recommendation") as rec_mock,
        ):
            payload = recommend.latest_recommendation_for_patient(PATIENT_A)

        self.assertIsNone(payload)
        latest_mock.assert_called_once_with(PATIENT_A, missing_ok=True)
        readings_mock.assert_not_called()
        rec_mock.assert_not_called()

    def test_returns_none_when_session_has_no_readings(self):
        """An empty stored session yields no recommendation rather than an empty band."""
        with (
            patch("ai.recommend.latest_session_for_patient",
                  return_value="sid-empty"),
            patch("ai.recommend.session_readings", return_value=[]),
            patch("ai.recommend.get_recommendation") as rec_mock,
        ):
            payload = recommend.latest_recommendation_for_patient(PATIENT_A)

        self.assertIsNone(payload)
        rec_mock.assert_not_called()


class DescribeTestCase(unittest.TestCase):
    def test_describe_appends_limited_data_marker(self):
        """Real-session log lines flag limited-data payloads."""
        base = {"band": "monitor", "p_positive": 0.2, "nightly": {}}
        self.assertNotIn("limited-data", demo.describe(base))
        self.assertIn("limited-data", demo.describe({**base, "limitedData": True}))


class AllPatientsOneShotTestCase(unittest.TestCase):
    def _run_main(self, argv, *, patients=None, latest=None, analyse=None,
                  env=None):
        env_vars = {"AI_DEMO_PATIENT_ID": DEMO_PATIENT}
        if env:
            env_vars.update(env)
        anal = analyse or (lambda scenario, **kwargs: _synthetic_payload(scenario))
        latest_fn = latest or (lambda _pid: None)
        publish_mock = MagicMock()
        list_mock = MagicMock(return_value=list(patients or []))
        analyse_mock = MagicMock(side_effect=anal)
        latest_mock = MagicMock(side_effect=latest_fn)
        with (
            patch.object(sys, "argv", ["ai.demo", *argv]),
            patch.dict(os.environ, env_vars),
            patch("ai.demo.load_dotenv"),
            patch("ai.demo.signal.signal"),
            patch("ai.demo.list_patient_ids", list_mock),
            patch("ai.demo.analyse", analyse_mock),
            patch("ai.demo.latest_recommendation_for_patient", latest_mock),
            patch("ai.demo.publish", publish_mock),
            redirect_stdout(io.StringIO()) as out,
            redirect_stderr(io.StringIO()) as err,
        ):
            rc = demo.main()
        return (
            rc, publish_mock, list_mock, analyse_mock, latest_mock,
            out.getvalue(), err.getvalue(),
        )

    def _published(self, publish_mock):
        return [
            (call.args[0], call.args[1], call.kwargs)
            for call in publish_mock.call_args_list
        ]

    def test_demo_patient_synthetic_and_other_patients_last_sleep(self):
        """Demo patient gets synthetic data; every other account gets its latest stored session."""
        latest_calls = []

        def latest(pid):
            latest_calls.append(pid)
            return _last_sleep_payload(session_id=f"sid-{pid}", band="monitor")

        rc, publish_mock, _, analyse_mock, latest_mock, out, err = self._run_main(
            ["--scenario", "healthy", "--all-patients", "--publish", "--retain"],
            patients=[PATIENT_B, DEMO_PATIENT, PATIENT_A],
            latest=latest,
        )

        self.assertEqual(rc, 0)
        self.assertEqual(err, "")
        self.assertEqual(analyse_mock.call_count, 1)
        self.assertEqual(analyse_mock.call_args.args[0], "healthy")
        self.assertEqual(analyse_mock.call_args.kwargs["patient_id"], DEMO_PATIENT)
        self.assertEqual(latest_calls, [PATIENT_A, PATIENT_B])
        self.assertEqual(latest_mock.call_count, 2)
        published = self._published(publish_mock)
        self.assertEqual(len(published), 3)

        topic, payload, kwargs = published[0]
        self.assertEqual(topic, f"patient/{DEMO_PATIENT}/recommendation")
        self.assertEqual(payload["patientId"], DEMO_PATIENT)
        self.assertEqual(payload["nightly"]["patient_id"], DEMO_PATIENT)
        self.assertEqual(payload["demoScenario"], "healthy")
        self.assertTrue(payload["synthetic"])
        self.assertEqual(kwargs["qos"], 1)
        self.assertEqual(kwargs["retain"], True)

        for call, pid in zip(published[1:], (PATIENT_A, PATIENT_B)):
            topic, payload, kwargs = call
            self.assertEqual(topic, f"patient/{pid}/recommendation")
            self.assertEqual(payload["patientId"], pid)
            self.assertEqual(payload["nightly"]["patient_id"], pid)
            self.assertEqual(payload["sessionId"], f"sid-{pid}")
            self.assertEqual(payload["band"], "monitor")
            self.assertNotIn("demoScenario", payload)
            self.assertNotIn("synthetic", payload)
            self.assertEqual(kwargs["qos"], 1)
            self.assertEqual(kwargs["retain"], True)

        self.assertIn("scenario=healthy", out)
        self.assertIn(f"mode=last-sleep session=sid-{PATIENT_A}", out)
        self.assertIn(f"patient/{PATIENT_A}/recommendation", out)

    def test_rotate_publishes_every_scenario_to_demo_patient_once(self):
        """One-shot rotate sends all three scenarios to the demo patient and one last-sleep payload per other patient."""
        rc, publish_mock, _, analyse_mock, latest_mock, _, _ = self._run_main(
            ["--scenario", "rotate", "--all-patients", "--publish"],
            patients=[DEMO_PATIENT, PATIENT_A],
            analyse=lambda scenario, **kwargs: _synthetic_payload(scenario),
            latest=lambda pid: _last_sleep_payload(session_id=f"sid-{pid}"),
        )

        self.assertEqual(rc, 0)
        self.assertEqual(
            [call.args[0] for call in analyse_mock.call_args_list],
            ["healthy", "monitor", "apnea"],
        )
        self.assertEqual(latest_mock.call_count, 1)
        published = self._published(publish_mock)
        demo_publishes = [
            payload for topic, payload, _ in published
            if topic == f"patient/{DEMO_PATIENT}/recommendation"
        ]
        self.assertEqual(
            [payload["demoScenario"] for payload in demo_publishes],
            ["healthy", "monitor", "apnea"],
        )
        other_publishes = [
            payload for topic, payload, _ in published
            if topic == f"patient/{PATIENT_A}/recommendation"
        ]
        self.assertEqual(len(other_publishes), 1)
        self.assertNotIn("demoScenario", other_publishes[0])

    def test_no_session_patient_skipped_while_others_publish(self):
        """A patient with no stored session is skipped with a notice; other patients still publish."""
        def latest(pid):
            if pid == PATIENT_B:
                return None
            return _last_sleep_payload(session_id=f"sid-{pid}")

        rc, publish_mock, _, _, latest_mock, _, err = self._run_main(
            ["--scenario", "healthy", "--all-patients", "--publish"],
            patients=[DEMO_PATIENT, PATIENT_A, PATIENT_B],
            latest=latest,
        )

        self.assertEqual(rc, 0)
        self.assertEqual(latest_mock.call_count, 2)
        topics = [call.args[0] for call in publish_mock.call_args_list]
        self.assertEqual(
            topics,
            [
                f"patient/{DEMO_PATIENT}/recommendation",
                f"patient/{PATIENT_A}/recommendation",
            ],
        )
        self.assertNotIn(f"patient/{PATIENT_B}/recommendation", topics)
        self.assertIn("no stored session", err)
        self.assertIn(PATIENT_B, err)

    def test_env_override_changes_which_account_gets_synthetic(self):
        """AI_DEMO_PATIENT_ID (normalized lowercase) picks the synthetic demo account."""
        rc, publish_mock, _, analyse_mock, latest_mock, _, _ = self._run_main(
            ["--scenario", "healthy", "--all-patients", "--publish"],
            patients=[DEMO_PATIENT, PATIENT_A],
            env={"AI_DEMO_PATIENT_ID": PATIENT_A.upper()},
            latest=lambda pid: _last_sleep_payload(session_id=f"sid-{pid}"),
        )

        self.assertEqual(rc, 0)
        self.assertEqual(analyse_mock.call_args.kwargs["patient_id"], PATIENT_A)
        latest_mock.assert_called_once_with(DEMO_PATIENT)
        by_topic = {call.args[0]: call.args[1]
                    for call in publish_mock.call_args_list}
        synth = by_topic[f"patient/{PATIENT_A}/recommendation"]
        real = by_topic[f"patient/{DEMO_PATIENT}/recommendation"]
        self.assertEqual(synth["demoScenario"], "healthy")
        self.assertTrue(synth["synthetic"])
        self.assertNotIn("demoScenario", real)
        self.assertNotIn("synthetic", real)

    def test_db_failure_returns_nonzero_and_prints_clear_error(self):
        """A patient-directory DB failure in one-shot mode is reported on stderr and exits non-zero."""
        with (
            patch.object(sys, "argv", [
                "ai.demo", "--scenario", "healthy", "--all-patients", "--publish",
            ]),
            patch("ai.demo.load_dotenv"),
            patch("ai.demo.signal.signal"),
            patch("ai.demo.list_patient_ids",
                  side_effect=RuntimeError("connection refused")),
            patch("ai.demo.publish") as publish_mock,
            redirect_stdout(io.StringIO()),
            redirect_stderr(io.StringIO()) as err,
        ):
            rc = demo.main()

        self.assertEqual(rc, 1)
        publish_mock.assert_not_called()
        self.assertIn("[ai-demo]", err.getvalue())
        self.assertIn("connection refused", err.getvalue())

    def test_missing_database_url_reports_clear_error(self):
        """Unset DATABASE_URL surfaces a clear error naming it and a non-zero exit."""
        with (
            patch.dict(os.environ),
            patch.object(sys, "argv", [
                "ai.demo", "--scenario", "healthy", "--all-patients", "--publish",
            ]),
            patch("ai.demo.load_dotenv"),
            patch("ai.demo.signal.signal"),
            patch("ai.demo.publish") as publish_mock,
            redirect_stdout(io.StringIO()),
            redirect_stderr(io.StringIO()) as err,
        ):
            os.environ.pop("DATABASE_URL", None)
            rc = demo.main()

        self.assertNotEqual(rc, 0)
        publish_mock.assert_not_called()
        self.assertIn("DATABASE_URL", err.getvalue())

    def test_empty_patient_directory_warns_without_publishing(self):
        """No patient accounts is a warning, not a crash or a publish."""
        rc, publish_mock, _, analyse_mock, latest_mock, _, err = self._run_main(
            ["--scenario", "healthy", "--all-patients", "--publish"],
            patients=[],
        )

        self.assertEqual(rc, 0)
        analyse_mock.assert_not_called()
        latest_mock.assert_not_called()
        publish_mock.assert_not_called()
        self.assertIn("no patient accounts", err)


class AllPatientsLoopTestCase(unittest.TestCase):
    def _run_loop(self, argv, list_side_effect, stop_after, *, analyse=None,
                  latest=None, env=None):
        handlers = {}
        published = []

        def capture_signal(sig, handler):
            handlers[sig] = handler

        def fake_publish(topic, payload, **kwargs):
            published.append((topic, payload, kwargs))
            if len(published) >= stop_after:
                handlers[signal.SIGTERM](None, None)

        env_vars = {"AI_DEMO_PATIENT_ID": DEMO_PATIENT}
        if env:
            env_vars.update(env)
        anal = analyse or (lambda scenario, **kwargs: _synthetic_payload(scenario))
        latest_fn = latest or (lambda _pid: None)
        with (
            patch.object(sys, "argv", ["ai.demo", *argv]),
            patch.dict(os.environ, env_vars),
            patch("ai.demo.load_dotenv"),
            patch("ai.demo.signal.signal", side_effect=capture_signal),
            patch("ai.demo.list_patient_ids",
                  side_effect=list_side_effect) as list_mock,
            patch("ai.demo.analyse", side_effect=anal) as analyse_mock,
            patch("ai.demo.latest_recommendation_for_patient",
                  side_effect=latest_fn) as latest_mock,
            patch("ai.demo.publish", side_effect=fake_publish),
            patch("ai.demo.time.sleep", return_value=None),
            redirect_stdout(io.StringIO()) as out,
            redirect_stderr(io.StringIO()) as err,
        ):
            rc = demo.main()
        return (
            rc, published, list_mock, analyse_mock, latest_mock,
            out.getvalue(), err.getvalue(),
        )

    def test_loop_requeries_patients_and_latest_sessions_each_cycle(self):
        """Loop re-queries patients and sessions every cycle; new sessions and new patients reach MQTT."""
        a_calls = []

        def latest(pid):
            if pid == PATIENT_A:
                first = not a_calls
                session = "sid-a-v1" if first else "sid-a-v2"
                band = "monitor" if first else "apnea"
                a_calls.append(session)
                return _last_sleep_payload(session_id=session, band=band)
            if pid == PATIENT_B:
                return _last_sleep_payload(session_id="sid-b-v1", band="healthy")
            raise AssertionError(f"unexpected patient {pid}")

        rc, published, list_mock, analyse_mock, latest_mock, out, err = self._run_loop(
            ["--scenario", "rotate", "--all-patients", "--publish-loop",
             "--interval", "1"],
            [[DEMO_PATIENT, PATIENT_A], [DEMO_PATIENT, PATIENT_A, PATIENT_B]],
            stop_after=5,
            analyse=lambda scenario, **kwargs: _synthetic_payload(scenario),
            latest=latest,
        )

        self.assertEqual(rc, 0)
        self.assertEqual(err, "")
        self.assertEqual(list_mock.call_count, 2)
        self.assertEqual(analyse_mock.call_count, 2)
        self.assertEqual(
            [call.args[0] for call in analyse_mock.call_args_list],
            ["healthy", "monitor"],
        )
        self.assertEqual(latest_mock.call_count, 3)
        self.assertEqual(
            [(topic, payload["patientId"]) for topic, payload, _ in published],
            [
                (f"patient/{DEMO_PATIENT}/recommendation", DEMO_PATIENT),
                (f"patient/{PATIENT_A}/recommendation", PATIENT_A),
                (f"patient/{DEMO_PATIENT}/recommendation", DEMO_PATIENT),
                (f"patient/{PATIENT_A}/recommendation", PATIENT_A),
                (f"patient/{PATIENT_B}/recommendation", PATIENT_B),
            ],
        )
        payloads = [payload for _, payload, _ in published]
        self.assertEqual(payloads[0]["demoScenario"], "healthy")
        self.assertTrue(payloads[0]["synthetic"])
        self.assertEqual(payloads[2]["demoScenario"], "monitor")
        self.assertEqual(payloads[1]["sessionId"], "sid-a-v1")
        self.assertEqual(payloads[1]["band"], "monitor")
        self.assertEqual(payloads[3]["sessionId"], "sid-a-v2")
        self.assertEqual(payloads[3]["band"], "apnea")
        self.assertEqual(payloads[4]["sessionId"], "sid-b-v1")
        for payload in (payloads[1], payloads[3], payloads[4]):
            self.assertNotIn("demoScenario", payload)
            self.assertNotIn("synthetic", payload)
        for _, _, kwargs in published:
            self.assertEqual(kwargs["qos"], 1)
        self.assertIn("all patient", out.lower())

    def test_loop_rotates_demo_patient_scenarios(self):
        """The demo account keeps rotating healthy -> monitor -> apnea synthetic scenarios."""
        rc, published, list_mock, analyse_mock, latest_mock, _, _ = self._run_loop(
            ["--scenario", "rotate", "--all-patients", "--publish-loop",
             "--interval", "1"],
            [[DEMO_PATIENT]] * 3,
            stop_after=3,
            analyse=lambda scenario, **kwargs: _synthetic_payload(scenario),
        )

        self.assertEqual(rc, 0)
        self.assertEqual(list_mock.call_count, 3)
        self.assertEqual(analyse_mock.call_count, 3)
        self.assertEqual(latest_mock.call_count, 0)
        self.assertEqual(
            [payload["demoScenario"] for _, payload, _ in published],
            ["healthy", "monitor", "apnea"],
        )
        for topic, payload, _ in published:
            self.assertEqual(topic, f"patient/{DEMO_PATIENT}/recommendation")
            self.assertEqual(payload["patientId"], DEMO_PATIENT)

    def test_loop_survives_db_error_and_publishes_after_recovery(self):
        """A transient patient-directory DB failure logs to stderr, skips the cycle, then publishes on recovery."""
        attempts = []

        def flaky_lookup(_dsn):
            attempts.append(1)
            if len(attempts) == 1:
                raise RuntimeError("db unavailable")
            return [DEMO_PATIENT]

        rc, published, list_mock, _, _, _, err = self._run_loop(
            ["--scenario", "healthy", "--all-patients", "--publish-loop",
             "--interval", "1"],
            flaky_lookup,
            stop_after=1,
            analyse=lambda scenario, **kwargs: _synthetic_payload(scenario),
        )

        self.assertEqual(rc, 0)
        self.assertEqual(list_mock.call_count, 2)
        self.assertEqual(len(published), 1)
        self.assertEqual(published[0][0], f"patient/{DEMO_PATIENT}/recommendation")
        self.assertEqual(published[0][1]["demoScenario"], "healthy")
        self.assertIn("[ai-demo]", err)
        self.assertIn("db unavailable", err)

    def test_loop_warns_on_empty_patient_list_and_continues(self):
        """An empty patient directory warns and keeps looping until accounts appear."""
        rc, published, list_mock, _, _, _, err = self._run_loop(
            ["--scenario", "healthy", "--all-patients", "--publish-loop",
             "--interval", "1"],
            [[], [DEMO_PATIENT]],
            stop_after=1,
            analyse=lambda scenario, **kwargs: _synthetic_payload(scenario),
        )

        self.assertEqual(rc, 0)
        self.assertEqual(list_mock.call_count, 2)
        self.assertEqual(len(published), 1)
        self.assertEqual(published[0][1]["patientId"], DEMO_PATIENT)
        self.assertIn("no patient accounts", err)

    def test_loop_logs_patient_error_and_publishes_other_patients(self):
        """One patient's DB/model exception is logged without blocking the rest of the cycle."""
        def latest(pid):
            if pid == PATIENT_A:
                raise RuntimeError("model exploded")
            if pid == PATIENT_B:
                return _last_sleep_payload(session_id="sid-b")
            raise AssertionError(pid)

        rc, published, _, _, latest_mock, _, err = self._run_loop(
            ["--scenario", "healthy", "--all-patients", "--publish-loop",
             "--interval", "1"],
            [[DEMO_PATIENT, PATIENT_A, PATIENT_B]],
            stop_after=2,
            analyse=lambda scenario, **kwargs: _synthetic_payload(scenario),
            latest=latest,
        )

        self.assertEqual(rc, 0)
        self.assertEqual(latest_mock.call_count, 2)
        self.assertEqual(
            [topic for topic, _, _ in published],
            [
                f"patient/{DEMO_PATIENT}/recommendation",
                f"patient/{PATIENT_B}/recommendation",
            ],
        )
        self.assertIn("[ai-demo]", err)
        self.assertIn("model exploded", err)
        self.assertIn(PATIENT_A, err)

    def test_loop_skips_no_session_patient_and_does_not_spam_notice(self):
        """A no-session account is skipped every cycle with a single notice while others republish."""
        def latest(pid):
            if pid == PATIENT_A:
                return None
            if pid == PATIENT_B:
                return _last_sleep_payload(session_id="sid-b")
            raise AssertionError(pid)

        rc, published, list_mock, _, latest_mock, _, err = self._run_loop(
            ["--scenario", "healthy", "--all-patients", "--publish-loop",
             "--interval", "1"],
            [[DEMO_PATIENT, PATIENT_A, PATIENT_B]] * 2,
            stop_after=4,
            analyse=lambda scenario, **kwargs: _synthetic_payload(scenario),
            latest=latest,
        )

        self.assertEqual(rc, 0)
        self.assertEqual(list_mock.call_count, 2)
        self.assertEqual(latest_mock.call_count, 4)
        topics = [topic for topic, _, _ in published]
        self.assertEqual(
            topics,
            [
                f"patient/{DEMO_PATIENT}/recommendation",
                f"patient/{PATIENT_B}/recommendation",
                f"patient/{DEMO_PATIENT}/recommendation",
                f"patient/{PATIENT_B}/recommendation",
            ],
        )
        self.assertNotIn(f"patient/{PATIENT_A}/recommendation", topics)
        self.assertEqual(err.count("no stored session"), 1)


class AllPatientsArgparseTestCase(unittest.TestCase):
    def test_all_patients_rejects_patient_id(self):
        """--all-patients and --patient-id are mutually exclusive (argparse exit 2)."""
        with (
            patch.object(sys, "argv", [
                "ai.demo", "--scenario", "healthy", "--all-patients",
                "--patient-id", PATIENT_A,
            ]),
            patch("ai.demo.load_dotenv"),
            patch("ai.demo.list_patient_ids") as list_mock,
            patch("ai.demo.publish") as publish_mock,
            redirect_stdout(io.StringIO()),
            redirect_stderr(io.StringIO()) as err,
            self.assertRaises(SystemExit) as ctx,
        ):
            demo.main()

        self.assertEqual(ctx.exception.code, 2)
        list_mock.assert_not_called()
        publish_mock.assert_not_called()
        self.assertNotEqual(err.getvalue(), "")

    def test_all_patients_rejects_topic_override(self):
        """--all-patients cannot target a single --topic override (argparse exit 2)."""
        with (
            patch.object(sys, "argv", [
                "ai.demo", "--scenario", "healthy", "--all-patients",
                "--topic", "custom/topic",
            ]),
            patch("ai.demo.load_dotenv"),
            patch("ai.demo.list_patient_ids") as list_mock,
            patch("ai.demo.publish") as publish_mock,
            redirect_stdout(io.StringIO()),
            redirect_stderr(io.StringIO()) as err,
            self.assertRaises(SystemExit) as ctx,
        ):
            demo.main()

        self.assertEqual(ctx.exception.code, 2)
        list_mock.assert_not_called()
        publish_mock.assert_not_called()
        self.assertIn("--topic", err.getvalue())


if __name__ == "__main__":
    unittest.main()
