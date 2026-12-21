import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import cpv.config as config_module
from cpv.app.service import app
from cpv.config import ConfigError, Settings, clear_settings_cache
from cpv.structured_logging import JsonFormatter, configure_logging, log_event
from cpv.vlm.client import provider_config


def setUpModule():
    os.environ["CPV_ENV_FILE"] = ""
    try:
        from cpv.config import clear_settings_cache
        clear_settings_cache()
    except Exception:
        pass


class Stage2ConfigTests(unittest.TestCase):
    def setUp(self):
        clear_settings_cache()

    def tearDown(self):
        clear_settings_cache()

    def test_settings_precedence_env_dotenv_json_default(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / ".env").write_text("VLM_MODEL=dotenv-model\nCPV_JOB_CONCURRENCY=3\n", encoding="utf-8")
            config_path = root / "cpv.json"
            config_path.write_text(json.dumps({"VLM_MODEL": "json-model", "CPV_JOB_CONCURRENCY": 4}), encoding="utf-8")
            with patch.object(config_module, "ROOT", root), patch.dict(
                os.environ, {"CPV_CONFIG_FILE": str(config_path), "VLM_MODEL": "env-model"}, clear=True
            ):
                settings = Settings()
            self.assertEqual(settings.VLM_MODEL, "env-model")
            self.assertEqual(settings.CPV_JOB_CONCURRENCY, 3)

            with patch.object(config_module, "ROOT", root), patch.dict(os.environ, {"CPV_CONFIG_FILE": str(config_path)}, clear=True):
                settings = Settings()
            self.assertEqual(settings.VLM_MODEL, "dotenv-model")
            self.assertEqual(settings.CPV_JOB_CONCURRENCY, 3)

            (root / ".env").unlink()
            with patch.object(config_module, "ROOT", root), patch.dict(os.environ, {"CPV_CONFIG_FILE": str(config_path)}, clear=True):
                settings = Settings()
            self.assertEqual(settings.VLM_MODEL, "json-model")
            self.assertEqual(settings.CPV_JOB_CONCURRENCY, 4)

    def test_provider_specific_and_legacy_deepseek_settings(self):
        with patch.dict(os.environ, {
            "CPV_ENV_FILE": "", "VLM_PROVIDER": "openai", "OPENAI_API_KEY": "open-key", "OPENAI_BASE_URL": "https://open.example/v1",
            "OPENAI_MODEL": "open-model",
        }, clear=True):
            settings = provider_config()
        self.assertEqual((settings.api_key, settings.base_url, settings.model), ("open-key", "https://open.example/v1", "open-model"))

        with patch.dict(os.environ, {
            "CPV_ENV_FILE": "", "VLM_PROVIDER": "deepseek", "DEEPSEEK_API_KEY": "legacy-key",
            "DEEPSEEK_BASE_URL": "https://legacy.example/v1", "DEEPSEEK_MODEL": "legacy-model",
        }, clear=True):
            settings = provider_config()
        self.assertEqual((settings.api_key, settings.base_url, settings.model), ("legacy-key", "https://legacy.example/v1", "legacy-model"))

    def test_invalid_configuration_names_are_reported(self):
        with patch.dict(os.environ, {"VLM_BASE_URL": "not-a-url"}, clear=True):
            with self.assertRaisesRegex(ConfigError, "VLM_BASE_URL"):
                Settings()
        with patch.dict(os.environ, {"CPV_JOB_CONCURRENCY": "0"}, clear=True):
            with self.assertRaisesRegex(ConfigError, "CPV_JOB_CONCURRENCY"):
                Settings()

    def test_public_status_and_endpoint_never_include_keys(self):
        with patch.dict(os.environ, {"CPV_ENV_FILE": "", "VLM_PROVIDER": "openai", "OPENAI_API_KEY": "primary-secret",
                                     "OPENAI_BASE_URL": "https://open.example/v1", "OPENAI_MODEL": "open-model",
                                     "VLM_FALLBACK_PROVIDER": "deepseek", "DEEPSEEK_API_KEY": "fallback-secret",
                                     "DEEPSEEK_BASE_URL": "https://legacy.example/v1", "DEEPSEEK_MODEL": "legacy-model"}, clear=True):
            status = Settings().public_status()
            self.assertNotIn("primary-secret", json.dumps(status))
            self.assertNotIn("fallback-secret", json.dumps(status))
            self.assertEqual((status["provider"], status["model"], status["base_url"]),
                             ("openai", "open-model", "https://open.example/v1"))
            self.assertTrue(status["api_key_configured"])
            self.assertEqual((status["fallback_provider"], status["fallback_model"], status["fallback_base_url"]),
                             ("deepseek", "legacy-model", "https://legacy.example/v1"))
            client = TestClient(app)
            response = client.get("/api/config/status")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("primary-secret", response.text)
        self.assertNotIn("fallback-secret", response.text)
        self.assertTrue(response.json()["api_key_configured"])

    def test_configure_logging_does_not_reconfigure_httpx(self):
        import logging
        httpx_logger = logging.getLogger("httpx")
        handlers = list(httpx_logger.handlers)
        propagate = httpx_logger.propagate
        configure_logging(Settings())
        self.assertEqual(httpx_logger.handlers, handlers)
        self.assertEqual(httpx_logger.propagate, propagate)

    def test_legacy_help_and_module_aliases(self):
        for script in ("run_compare.py", "vlm_report.py", "run_all.py", "build_workbench.py", "summarize.py"):
            completed = subprocess.run([str(ROOT / ".venv/bin/python"), str(ROOT / "src" / script), "--help"],
                                       capture_output=True, text=True, check=False)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertIn("usage:", completed.stdout)
        import cpv.vlm.client as canonical
        import vlm_client as legacy
        self.assertIs(legacy, canonical)

    def test_json_logging_has_event_and_error_code(self):
        stream = io.StringIO()
        import logging
        logger = logging.getLogger("stage2-test")
        logger.handlers.clear()
        logger.propagate = False
        handler = logging.StreamHandler(stream)
        handler.setFormatter(JsonFormatter())
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        log_event(logger, "vlm_attempt", "attempt failed", job_id="job-1", error_code="TIMEOUT")
        row = json.loads(stream.getvalue())
        self.assertEqual((row["event"], row["error_code"], row["job_id"]), ("vlm_attempt", "TIMEOUT", "job-1"))


if __name__ == "__main__":
    unittest.main()
