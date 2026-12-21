import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import cpv.config as config_module
from cpv.config import ConfigError, Settings


class Stage4ConfigTests(unittest.TestCase):
    def test_json_dotenv_environment_and_overrides_have_expected_precedence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config_path = root / "settings.json"
            config_path.write_text(json.dumps({"VLM_MODEL": "json-model", "CPV_JOB_CONCURRENCY": 2}), encoding="utf-8")
            (root / ".env").write_text("VLM_MODEL=dotenv-model\nCPV_JOB_CONCURRENCY=3\n", encoding="utf-8")
            environment = {"CPV_CONFIG_FILE": str(config_path), "VLM_MODEL": "env-model"}

            with patch.object(config_module, "ROOT", root), patch.dict(os.environ, environment, clear=True):
                settings = Settings(CPV_JOB_CONCURRENCY="4")

        self.assertEqual(settings.VLM_MODEL, "env-model")
        self.assertEqual(settings.CPV_JOB_CONCURRENCY, 4)
        self.assertTrue(settings.is_explicit("VLM_MODEL"))

    def test_boolean_and_numeric_values_are_converted(self):
        with patch.dict(os.environ, {
            "VLM_SUPPORTS_DETAIL": "false",
            "VLM_TIMEOUT": "12.5",
            "VLM_MAX_RETRIES": "9",
        }, clear=True):
            settings = Settings()

        self.assertFalse(settings.VLM_SUPPORTS_DETAIL)
        self.assertEqual(settings.VLM_TIMEOUT, 12.5)
        self.assertEqual(settings.VLM_MAX_RETRIES, 3)

    def test_invalid_values_raise_config_error_with_variable_name(self):
        with patch.dict(os.environ, {"VLM_IMAGE_QUALITY": "19"}, clear=True):
            with self.assertRaisesRegex(ConfigError, "VLM_IMAGE_QUALITY"):
                Settings()

        with patch.dict(os.environ, {"VLM_BASE_URL": "not-a-url"}, clear=True):
            with self.assertRaisesRegex(ConfigError, "VLM_BASE_URL"):
                Settings()


if __name__ == "__main__":
    unittest.main()
