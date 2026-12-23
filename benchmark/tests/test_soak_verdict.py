#!/usr/bin/env python3
"""Unit tests for the soak harness verdict/report logic (no MQTT, no subprocess)."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

BENCH_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BENCH_DIR))

import run_soak as soak  # noqa: E402


def good_metrics(**over):
    """A metrics dict describing a completed real-time night; tests punch holes in it."""
    m = dict(
        wall_clock_hours=8.8, readings_expected=526, readings_published=526,
        readings_acked=526, reconnects=0, exceptions=0, fatal_exceptions=0,
        broker_pings_failed=0, pace_s=60.0, interrupted=False,
        session_end_total_readings=526,
    )
    m.update(over)
    return m


class VerdictTests(unittest.TestCase):
    def test_realtime_complete_passes(self):
        """A full night with every gate green passes in real-time mode."""
        verdict, reasons = soak.compute_verdict(good_metrics(), realtime=True)
        self.assertEqual(verdict, "pass")
        self.assertIn("wall_clock ≥ 7.9 h", reasons[0])

    def test_realtime_short_wall_fails(self):
        """Under 7.9 h the real-time duration gate fails the run even with all readings."""
        verdict, reasons = soak.compute_verdict(
            good_metrics(wall_clock_hours=6.0), realtime=True)
        self.assertEqual(verdict, "fail")
        self.assertTrue(any("7.9" in r for r in reasons))

    def test_compressed_ignores_duration_gate(self):
        """Compressed validation passes on gate logic alone; the skipped 7.9 h gate is stated."""
        verdict, reasons = soak.compute_verdict(
            good_metrics(wall_clock_hours=0.15, pace_s=1.0), realtime=False)
        self.assertEqual(verdict, "pass")
        self.assertIn("compressed validation", reasons[0])

    def test_published_mismatch_fails(self):
        verdict, reasons = soak.compute_verdict(
            good_metrics(readings_published=520), realtime=True)
        self.assertEqual(verdict, "fail")
        self.assertTrue(any("520 != expected 526" in r for r in reasons))

    def test_ping_failure_fails(self):
        verdict, _ = soak.compute_verdict(
            good_metrics(broker_pings_failed=1), realtime=True)
        self.assertEqual(verdict, "fail")

    def test_fatal_exception_fails(self):
        """Recorded non-fatal exceptions do not gate; a fatal one does."""
        verdict_nonfatal, _ = soak.compute_verdict(good_metrics(exceptions=2), realtime=True)
        self.assertEqual(verdict_nonfatal, "pass")
        verdict_fatal, reasons = soak.compute_verdict(
            good_metrics(fatal_exceptions=1), realtime=True)
        self.assertEqual(verdict_fatal, "fail")
        self.assertTrue(any("1 fatal" in r for r in reasons))

    def test_reconnects_alone_do_not_fail(self):
        """Reconnects are evidence, not a crash signal: recorded but not gated."""
        verdict, _ = soak.compute_verdict(good_metrics(reconnects=3), realtime=True)
        self.assertEqual(verdict, "pass")

    def test_session_end_mismatch_fails(self):
        """A publisher whose session/end totalReadings disagrees with its log rows is suspect."""
        verdict, reasons = soak.compute_verdict(
            good_metrics(session_end_total_readings=527), realtime=True)
        self.assertEqual(verdict, "fail")
        self.assertTrue(any("totalReadings (527)" in r for r in reasons))

    def test_interrupted_partial_fails_with_partial_evidence_note(self):
        verdict, reasons = soak.compute_verdict(
            good_metrics(readings_published=300, interrupted=True), realtime=True)
        self.assertEqual(verdict, "fail")
        self.assertTrue(any("partial evidence" in r for r in reasons))

    def test_interrupted_after_complete_is_not_gated(self):
        """A signal after every reading was published is informational, not a failure."""
        verdict, _ = soak.compute_verdict(
            good_metrics(interrupted=True), realtime=True)
        self.assertEqual(verdict, "pass")


class RowLogTests(unittest.TestCase):
    def test_row_log_regex_extracts_fields(self):
        """The regex must match the publisher's real log line shape."""
        line = ("2026-11-20T22:15:03 [INFO] publisher — "
                "Row   12 seq=11 → patient/patient-soak-001/sleep/normal     "
                "spo2=97.2 hr=58.0 (QoS 0)")
        m = soak.ROW_LOG_RE.search(line)
        self.assertIsNotNone(m)
        self.assertEqual(m.groups(),
                         ("12", "11", "patient/patient-soak-001/sleep/normal",
                          "97.2", "58.0", "0"))

    def test_parse_topic_extracts_patient_kind_leaf(self):
        self.assertEqual(soak.parse_topic("patient/patient-soak-001/sleep/critical"),
                         ("patient-soak-001", "sleep", "critical"))
        self.assertEqual(soak.parse_topic("patient/p-abc/session/start"),
                         ("p-abc", "session", "start"))
        self.assertIsNone(soak.parse_topic("bench/uniform"))
        self.assertIsNone(soak.parse_topic("sleep/normal"))

    def test_handle_line_parses_namespaced_fields(self):
        h = make_harness()
        with tempfile.TemporaryDirectory() as tmp:
            h.stdout_log = Path(tmp) / "publisher_stdout.log"
            h._handle_line(
                "2026-11-20T22:15:03 [INFO] publisher — "
                "Row   12 seq=11 → patient/patient-soak-001/sleep/critical "
                "spo2=89.0 hr=58.0 (QoS 2)")
        self.assertEqual(h.published_rows[0][3:6],
                         ("patient-soak-001", "critical",
                          "patient/patient-soak-001/sleep/critical"))

    def test_identity_line_sets_own_session(self):
        """The child's identity log line is the authoritative session attribution."""
        harness = make_harness()
        with tempfile.TemporaryDirectory() as tmp:
            harness.stdout_log = Path(tmp) / "publisher_stdout.log"
            harness._handle_line(
                "2026-11-20T22:00:00 [INFO] publisher — Instance identity — "
                "patient=patient-soak-001 device=sleepband-soak-001 "
                "session=0b1e2f3a-4b5c-4d6e-8f90-1a2b3c4d5e6f (client_id "
                "sleep-publisher-patient-soak-001 is the per-instance uniqueness boundary)")
        self.assertEqual(harness.my_session_id,
                         "0b1e2f3a-4b5c-4d6e-8f90-1a2b3c4d5e6f")

    def test_unattributed_start_reconciles_to_child(self):
        """A session/start racing the identity line is parked, then claimed by the child."""
        h = make_harness()
        own = "0b1e2f3a-4b5c-4d6e-8f90-1a2b3c4d5e6f"
        h._on_session_payload(f"patient/{h.patient_id}/session/start",
                              {"sessionId": own, "event": "start"})
        self.assertIsNone(h.session_start)
        self.assertEqual(h.fatal_exceptions, 0)
        with tempfile.TemporaryDirectory() as tmp:
            h.stdout_log = Path(tmp) / "publisher_stdout.log"
            h._handle_line(
                "2026-11-20T22:00:00 [INFO] publisher — Instance identity — "
                f"patient=p device=d session={own} (client_id x)")
        self.assertEqual(h.session_start.get("sessionId"), own)
        self.assertEqual(h.pending_session_starts, [])

    def test_publisher_disconnect_regex_matches_real_warning(self):
        line = ("2026-11-20T22:15:03 [WARNING] publisher — "
                "Unexpected disconnection (reason=Normal disconnection) — will retry")
        self.assertIsNotNone(soak.PUB_DISCONNECT_RE.search(line))

    def test_missing_ranges_compact(self):
        self.assertEqual(soak.missing_ranges(10, set(range(10))), [])
        self.assertEqual(soak.missing_ranges(10, {0, 1, 3, 4, 5, 9}),
                         ["2", "6-8"])


def make_harness():
    """A SoakHarness without MQTT/subprocess side effects (no dotenv load)."""
    ns = SimpleNamespace(broker_host=None, broker_port=None, patient_id=None,
                         device_id=None, pace=None, out_dir=Path(tempfile.gettempdir()))
    return soak.SoakHarness(ns)


def fake_msg(topic, payload):
    return SimpleNamespace(topic=topic,
                           payload=json.dumps(payload).encode())


class SessionAttributionTests(unittest.TestCase):
    def setUp(self):
        self.h = make_harness()
        self.h.my_session_id = "own-session-id"
        self.prefix = f"patient/{self.h.patient_id}"

    def test_subscriber_filters_namespaced_topics(self):
        h = make_harness()

        class FakeClient:
            def __init__(self):
                self.calls = []

            def subscribe(self, topics):
                self.calls.append(topics)

        client = FakeClient()
        h._sub_on_connect(client, None, None, SimpleNamespace(is_failure=False))
        self.assertTrue(h.sub_ready.is_set())
        self.assertEqual(client.calls,
                         [[("patient/+/sleep/#", 1), ("patient/+/session/#", 1)]])

    def test_own_last_will_is_fatal(self):
        self.h._on_session_payload(
            f"{self.prefix}/session/end",
            {"sessionId": "own-session-id",
             "reason": "publisher disconnected unexpectedly"})
        self.assertEqual(self.h.fatal_exceptions, 1)
        self.assertIsNotNone(self.h.session_end)

    def test_own_clean_end_is_not_fatal(self):
        self.h._on_session_payload(
            f"{self.prefix}/session/end",
            {"sessionId": "own-session-id", "reason": "clean shutdown",
             "totalReadings": 526})
        self.assertEqual(self.h.fatal_exceptions, 0)
        self.assertEqual(self.h.session_end.get("totalReadings"), 526)

    def test_namespaced_session_topic_routes_to_session_handler(self):
        self.h._sub_on_message(None, None, fake_msg(
            f"{self.prefix}/session/end",
            {"sessionId": "own-session-id", "reason": "clean shutdown",
             "totalReadings": 526}))
        self.assertIsNotNone(self.h.session_end)
        self.assertEqual(self.h.fatal_exceptions, 0)

    def test_foreign_last_will_is_not_fatal(self):
        """A parallel publisher's eviction Will must not fail this soak run."""
        self.h._on_session_payload(
            f"{self.prefix}/session/end",
            {"sessionId": "foreign-session-id",
             "reason": "publisher disconnected unexpectedly"})
        self.assertEqual(self.h.fatal_exceptions, 0)
        self.assertIsNone(self.h.session_end)
        self.assertIn("foreign-session-id", self.h.foreign_session_ids)

    def test_unattributed_end_is_not_fatal(self):
        """Before the identity line is parsed, a session/end cannot fail the run."""
        self.h.my_session_id = None
        self.h._on_session_payload(
            f"{self.prefix}/session/end",
            {"sessionId": "maybe-own", "reason": "publisher disconnected unexpectedly"})
        self.assertEqual(self.h.fatal_exceptions, 0)

    def test_foreign_row_traffic_recorded_not_fatal(self):
        self.h._sub_on_message(None, None,
                               fake_msg(f"{self.prefix}/sleep/normal",
                                        {"sessionId": "foreign", "seq": 1}))
        self.assertEqual(len(self.h.acked_seqs), 1)
        self.assertEqual(self.h.fatal_exceptions, 0)
        self.assertIn("foreign", self.h.foreign_session_ids)

    def test_received_row_parses_patient_and_tier_from_topic(self):
        self.h._sub_on_message(None, None, fake_msg(
            f"{self.prefix}/sleep/critical",
            {"sessionId": "own-session-id", "seq": 0, "qos": 2}))
        row = self.h.received_rows[0]
        self.assertEqual(row[1], self.h.patient_id)
        self.assertEqual(row[4:7], (f"{self.prefix}/sleep/critical", "critical", 2))

    def test_ack_dedup_keys_on_session_and_seq(self):
        """Two publishers both emit seq 1 — only same-session repeats are duplicates."""
        self.h._sub_on_message(None, None,
                               fake_msg(f"{self.prefix}/sleep/normal",
                                        {"sessionId": "own-session-id", "seq": 1}))
        self.h._sub_on_message(None, None,
                               fake_msg(f"{self.prefix}/sleep/normal",
                                        {"sessionId": "foreign", "seq": 1}))
        self.assertEqual(self.h.duplicate_acked, 0)
        self.h._sub_on_message(None, None,
                               fake_msg(f"{self.prefix}/sleep/normal",
                                        {"sessionId": "own-session-id", "seq": 1}))
        self.assertEqual(self.h.duplicate_acked, 1)


class ArtifactTests(unittest.TestCase):
    def test_real_dataset_row_count_is_526(self):
        self.assertEqual(soak.count_csv_rows(soak.DEFAULT_CSV), 526)

    def test_write_report_roundtrip(self):
        report = {
            "started_at": "2026-11-20T22:00:00+00:00", "ended_at": "2026-11-20T22:09:00+00:00",
            "wall_clock_hours": 0.15, "readings_expected": 526, "readings_published": 526,
            "readings_acked": 526, "reconnects": 0, "exceptions": 0, "fatal_exceptions": 0,
            "broker_pings_failed": 0, "verdict": "pass",
            "verdict_reasons": ["all readings published"],
            "scenario": "clean", "mode": "compressed", "pace_s": 1.0,
            "seq_gaps": [],
        }
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            json_path, md_path = soak.write_report(out, report)
            loaded = json.loads(json_path.read_text())
            self.assertEqual(loaded["verdict"], "pass")
            self.assertEqual(loaded["readings_expected"], 526)
            self.assertIn("PASS", md_path.read_text())


if __name__ == "__main__":
    unittest.main(verbosity=2)
