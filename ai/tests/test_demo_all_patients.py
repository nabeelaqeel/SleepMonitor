"""Unit tests for the AI demo --all-patients fan-out and patient directory lookup."""

from __future__ import annotations

import io
import os
import signal
import sys
import unittest
import uuid
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import MagicMock, patch

from ai import demo
from ai.demo import list_patient_ids

TEST_DSN = "postgresql://user:password@localhost:5432/test"
PATIENT_A = "00000000-0000-0000-0000-00000000000a"
PATIENT_B = "00000000-0000-0000-0000-00000000000b"
PATIENT_C = "00000000-0000-0000-0000-00000000000c"


def _base_payload() -> dict:
    return {
        "demoScenario": "healthy",
        "band": "monitor",
        "p_positive": 0.5,
        "patientId": None,
        "nightly": {"session_id": "sid-1", "patient_id": None},
        "synthetic": True,
    }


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


class AllPatientsOneShotTestCase(unittest.TestCase):
    def test_publishes_one_message_per_patient_with_consistent_payload(self):
        """One-shot --all-patients publishes per patient in sorted order, with matching patientId and topic."""
        base = _base_payload()
        with (
            patch.object(sys, "argv", [
                "ai.demo", "--scenario", "healthy", "--all-patients",
                "--publish", "--retain",
            ]),
            patch("ai.demo.load_dotenv"),
            patch("ai.demo.signal.signal"),
            patch("ai.demo.list_patient_ids",
                  return_value=[PATIENT_B, PATIENT_A]) as list_mock,
            patch("ai.demo.analyse", return_value=base) as analyse_mock,
            patch("ai.demo.publish") as publish_mock,
            redirect_stdout(io.StringIO()) as out,
            redirect_stderr(io.StringIO()),
        ):
            rc = demo.main()

        self.assertEqual(rc, 0)
        list_mock.assert_called_once()
        analyse_mock.assert_called_once()
        self.assertEqual(publish_mock.call_count, 2)
        expected = [
            (f"patient/{PATIENT_A}/recommendation", PATIENT_A),
            (f"patient/{PATIENT_B}/recommendation", PATIENT_B),
        ]
        for call, (topic, pid) in zip(publish_mock.call_args_list, expected):
            args, kwargs = call
            self.assertEqual(args[0], topic)
            payload = args[1]
            self.assertEqual(payload["patientId"], pid)
            self.assertEqual(payload["nightly"]["patient_id"], pid)
            self.assertEqual(payload["demoScenario"], "healthy")
            self.assertTrue(payload["synthetic"])
            self.assertEqual(kwargs["qos"], 1)
            self.assertEqual(kwargs["retain"], True)
            self.assertIn(pid, out.getvalue())

    def test_db_failure_returns_nonzero_and_prints_clear_error(self):
        """A DB lookup failure in one-shot mode is reported on stderr and exits non-zero."""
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
        with (
            patch.object(sys, "argv", [
                "ai.demo", "--scenario", "healthy", "--all-patients", "--publish",
            ]),
            patch("ai.demo.load_dotenv"),
            patch("ai.demo.signal.signal"),
            patch("ai.demo.list_patient_ids", return_value=[]),
            patch("ai.demo.analyse") as analyse_mock,
            patch("ai.demo.publish") as publish_mock,
            redirect_stdout(io.StringIO()),
            redirect_stderr(io.StringIO()) as err,
        ):
            rc = demo.main()

        self.assertEqual(rc, 0)
        analyse_mock.assert_not_called()
        publish_mock.assert_not_called()
        self.assertIn("no patient accounts", err.getvalue())


class AllPatientsLoopTestCase(unittest.TestCase):
    def _run_loop(self, argv, list_side_effect, stop_after):
        handlers = {}
        published = []

        def capture_signal(sig, handler):
            handlers[sig] = handler

        def fake_publish(topic, payload, **kwargs):
            published.append((topic, payload, kwargs))
            if len(published) >= stop_after:
                handlers[signal.SIGTERM](None, None)

        with (
            patch.object(sys, "argv", ["ai.demo", *argv]),
            patch("ai.demo.load_dotenv"),
            patch("ai.demo.signal.signal", side_effect=capture_signal),
            patch("ai.demo.list_patient_ids",
                  side_effect=list_side_effect) as list_mock,
            patch("ai.demo.analyse", return_value=_base_payload()),
            patch("ai.demo.publish", side_effect=fake_publish),
            patch("ai.demo.time.sleep", return_value=None),
            redirect_stdout(io.StringIO()) as out,
            redirect_stderr(io.StringIO()) as err,
        ):
            rc = demo.main()
        return rc, published, list_mock, out.getvalue(), err.getvalue()

    def test_loop_requeries_patients_each_cycle_and_stops_on_signal(self):
        """Loop re-queries patients every interval, picks up new accounts, and exits cleanly on SIGTERM."""
        rc, published, list_mock, out, _ = self._run_loop(
            ["--scenario", "healthy", "--all-patients", "--publish-loop",
             "--interval", "1"],
            [[PATIENT_A], [PATIENT_A, PATIENT_B]],
            stop_after=3,
        )

        self.assertEqual(rc, 0)
        self.assertEqual(list_mock.call_count, 2)
        self.assertEqual(
            [topic for topic, _, _ in published],
            [
                f"patient/{PATIENT_A}/recommendation",
                f"patient/{PATIENT_A}/recommendation",
                f"patient/{PATIENT_B}/recommendation",
            ],
        )
        self.assertEqual(
            [payload["patientId"] for _, payload, _ in published],
            [PATIENT_A, PATIENT_A, PATIENT_B],
        )
        for _, _, kwargs in published:
            self.assertEqual(kwargs["qos"], 1)
        self.assertIn("all patient", out.lower())
        self.assertNotIn("to patient/", out)

    def test_loop_survives_db_error_and_publishes_after_recovery(self):
        """A transient DB failure logs to stderr, skips the cycle, then publishes on recovery."""
        attempts = []

        def flaky_lookup(_dsn):
            attempts.append(1)
            if len(attempts) == 1:
                raise RuntimeError("db unavailable")
            return [PATIENT_A]

        rc, published, list_mock, _, err = self._run_loop(
            ["--scenario", "healthy", "--all-patients", "--publish-loop",
             "--interval", "1"],
            flaky_lookup,
            stop_after=1,
        )

        self.assertEqual(rc, 0)
        self.assertEqual(list_mock.call_count, 2)
        self.assertEqual(len(published), 1)
        self.assertEqual(published[0][0], f"patient/{PATIENT_A}/recommendation")
        self.assertEqual(published[0][1]["patientId"], PATIENT_A)
        self.assertIn("[ai-demo]", err)
        self.assertIn("db unavailable", err)

    def test_loop_warns_on_empty_patient_list_and_continues(self):
        """An empty patient directory warns and keeps looping until accounts appear."""
        rc, published, list_mock, _, err = self._run_loop(
            ["--scenario", "healthy", "--all-patients", "--publish-loop",
             "--interval", "1"],
            [[], [PATIENT_A]],
            stop_after=1,
        )

        self.assertEqual(rc, 0)
        self.assertEqual(list_mock.call_count, 2)
        self.assertEqual(len(published), 1)
        self.assertEqual(published[0][1]["patientId"], PATIENT_A)
        self.assertIn("no patient accounts", err)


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
