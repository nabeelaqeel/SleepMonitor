"""CI guard: the shipped demo model artifact and config must be loadable."""

from __future__ import annotations

import unittest
from pathlib import Path

from ai import classifier, config, demo

MODEL_PATH = Path(__file__).resolve().parents[1] / "models" / "rf_phase2.joblib"


class ModelArtifactTestCase(unittest.TestCase):
    def test_model_artifact_exists_and_is_non_empty(self):
        """The demo model must ship in clean checkouts for CI-built images."""
        self.assertTrue(MODEL_PATH.is_file(), f"missing model artifact: {MODEL_PATH}")
        self.assertGreater(MODEL_PATH.stat().st_size, 0)

    def test_classifier_loads_with_feature_names(self):
        """Loading the shipped artifact yields a usable classifier with feature names."""
        clf = classifier.load()
        self.assertTrue(clf.feature_names)

    def test_config_loads(self):
        """The tracked phase2.yaml config parses into a usable config."""
        cfg = config.load_config()
        self.assertTrue(cfg.labels_3class)
        self.assertGreater(cfg.features.epoch_seconds, 0)

    def test_demo_analyse_healthy_produces_band(self):
        """Full synthetic-night path through the real model yields a band."""
        payload = demo.analyse(
            "healthy", epochs=960, base_seed=42, session_id="ci", patient_id=None
        )
        self.assertIsNotNone(payload.get("band"))


if __name__ == "__main__":
    unittest.main()
