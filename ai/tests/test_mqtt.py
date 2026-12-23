"""Unit tests for the AI MQTT publisher and namespaced recommendation topic."""

from __future__ import annotations

import io
import os
import sys
import unittest
from contextlib import redirect_stdout
from unittest.mock import MagicMock, patch

from ai import demo, recommend
from ai.mqtt import (
    build_client,
    publish,
    recommendation_topic,
    resolve_credentials,
)
from api.mqtt_auth import derive_password

PATIENT_UUID = "00000000-0000-0000-0000-000000000002"
RECOMMENDATION_TOPIC = f"patient/{PATIENT_UUID}/recommendation"


class PublishTestCase(unittest.TestCase):
    def test_publishes_one_message_with_expected_qos_and_retain(self):
        """One publish lands with the exact topic, JSON body, qos and retain flags, bracketed by a full connect/loop/disconnect cycle."""
        client = MagicMock()
        with patch("ai.mqtt.build_client", return_value=client):
            publish(RECOMMENDATION_TOPIC, {"band": "monitor"}, qos=1, retain=False)

        client.publish.assert_called_once_with(
            RECOMMENDATION_TOPIC,
            '{"band": "monitor"}',
            qos=1,
            retain=False,
        )
        client.connect.assert_called_once()
        client.disconnect.assert_called_once()
        client.loop_start.assert_called_once()
        client.loop_stop.assert_called_once()

    def test_unpublished_message_raises_and_cleans_up(self):
        """Publish that never receives a broker ack inside the timeout raises RuntimeError AND still tears down loop + connection."""
        client = MagicMock()
        info = MagicMock()
        info.is_published.return_value = False
        client.publish.return_value = info

        with (
            patch("ai.mqtt.build_client", return_value=client),
            self.assertRaises(RuntimeError),
        ):
            publish(RECOMMENDATION_TOPIC, {"band": "monitor"})

        client.disconnect.assert_called_once()
        client.loop_stop.assert_called_once()


class RecommendationTopicTestCase(unittest.TestCase):
    def test_default_topic_is_patient_namespaced(self):
        """Without --topic, recommendations publish under patient/<patient_id>/recommendation."""
        self.assertEqual(
            recommendation_topic(PATIENT_UUID),
            f"patient/{PATIENT_UUID}/recommendation",
        )

    def test_explicit_topic_override_wins(self):
        """An explicit --topic is kept verbatim for ad-hoc publishing."""
        self.assertEqual(
            recommendation_topic(PATIENT_UUID, "custom/topic"), "custom/topic"
        )

    def test_empty_patient_id_raises(self):
        """No patient id and no explicit topic is a clear error, not a patient// topic."""
        with self.assertRaises(ValueError):
            recommendation_topic("   ")


class CredentialsTestCase(unittest.TestCase):
    def test_explicit_env_override_wins(self):
        self.assertEqual(
            resolve_credentials("ad-hoc-user", "ad-hoc-pass", "unit-secret"),
            ("ad-hoc-user", "ad-hoc-pass"),
        )

    def test_service_credential_derived_from_secret(self):
        secret = "unit-secret"
        self.assertEqual(
            resolve_credentials("", "", secret),
            ("svc-ai", derive_password(secret, "svc-ai")),
        )

    def test_anonymous_without_override_or_secret(self):
        self.assertIsNone(resolve_credentials("", "", ""))
        self.assertIsNone(resolve_credentials(None, None, None))

    def test_build_client_uses_resolved_credentials(self):
        with (
            patch("ai.mqtt.mqtt.Client") as client_cls,
            patch.dict(
                os.environ,
                {
                    "MQTT_USER": "ad-hoc-user",
                    "MQTT_PASSWORD": "ad-hoc-pass",
                    "MQTT_AUTH_SECRET": "unit-secret",
                },
            ),
        ):
            client = build_client()
        client_cls.assert_called_once()
        client.username_pw_set.assert_called_once_with("ad-hoc-user", "ad-hoc-pass")

    def test_build_client_derives_svc_ai_when_secret_present(self):
        secret = "unit-secret"
        with (
            patch("ai.mqtt.mqtt.Client"),
            patch.dict(
                os.environ,
                {"MQTT_USER": "", "MQTT_PASSWORD": "", "MQTT_AUTH_SECRET": secret},
            ),
        ):
            client = build_client()
        client.username_pw_set.assert_called_once_with(
            "svc-ai", derive_password(secret, "svc-ai")
        )

    def test_build_client_is_anonymous_without_credentials(self):
        with (
            patch("ai.mqtt.mqtt.Client"),
            patch.dict(
                os.environ,
                {"MQTT_USER": "", "MQTT_PASSWORD": "", "MQTT_AUTH_SECRET": ""},
            ),
        ):
            client = build_client()
        client.username_pw_set.assert_not_called()


class RecommendCliTopicTestCase(unittest.TestCase):
    def _run_publish(self, argv):
        readings = [{"patient_id": PATIENT_UUID, "timestamp": "2026-12-23T01:00:00Z"}]
        result = {
            "session_id": "sid-1",
            "patient_id": PATIENT_UUID,
            "band": "monitor",
        }
        with (
            patch.object(sys, "argv", ["ai.recommend", *argv]),
            patch.object(recommend, "latest_session_for_patient", return_value="sid-1"),
            patch.object(recommend, "session_readings", return_value=readings),
            patch.object(recommend, "get_recommendation", return_value=result),
            patch.object(recommend, "publish") as publish_mock,
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(recommend.main(), 0)
        return publish_mock

    def test_patient_id_publish_defaults_to_namespaced_topic(self):
        publish_mock = self._run_publish(["--patient-id", PATIENT_UUID, "--publish"])
        self.assertEqual(publish_mock.call_args.args[0], RECOMMENDATION_TOPIC)
        self.assertEqual(publish_mock.call_args.kwargs, {"qos": 1, "retain": False})

    def test_session_id_derives_topic_from_payload_patient_id(self):
        publish_mock = self._run_publish(["--session-id", "sid-1", "--publish"])
        self.assertEqual(publish_mock.call_args.args[0], RECOMMENDATION_TOPIC)

    def test_explicit_topic_override_is_kept(self):
        publish_mock = self._run_publish(
            ["--patient-id", PATIENT_UUID, "--publish", "--topic", "custom/topic"]
        )
        self.assertEqual(publish_mock.call_args.args[0], "custom/topic")


class DemoDefaultTopicTestCase(unittest.TestCase):
    def _run_demo(self, argv):
        payload = {
            "demoScenario": "healthy",
            "band": "monitor",
            "p_positive": 0.5,
        }
        with (
            patch.object(sys, "argv", ["ai.demo", *argv]),
            patch("ai.demo.load_dotenv"),
            patch("ai.demo.signal.signal"),
            patch("ai.demo.analyse", return_value=payload),
            patch("ai.demo.publish") as publish_mock,
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(demo.main(), 0)
        return publish_mock

    def test_demo_default_topic_uses_patient_namespace(self):
        publish_mock = self._run_demo(
            ["--scenario", "healthy", "--patient-id", PATIENT_UUID, "--publish"]
        )
        self.assertEqual(publish_mock.call_args.args[0], RECOMMENDATION_TOPIC)
        self.assertEqual(publish_mock.call_args.kwargs["qos"], 1)

    def test_demo_explicit_topic_override_is_kept(self):
        publish_mock = self._run_demo(
            ["--scenario", "healthy", "--patient-id", PATIENT_UUID,
             "--publish", "--topic", "custom/demo"]
        )
        self.assertEqual(publish_mock.call_args.args[0], "custom/demo")


if __name__ == "__main__":
    unittest.main()
