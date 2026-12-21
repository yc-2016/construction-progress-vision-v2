import base64
import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import cv2
import numpy as np

from cpv.vlm import client as vlm


def setUpModule():
    os.environ["CPV_ENV_FILE"] = ""
    try:
        from cpv.config import clear_settings_cache
        clear_settings_cache()
    except Exception:
        pass


class FakeAPIError(Exception):
    def __init__(self, status_code, message="api error", headers=None):
        super().__init__(message)
        self.status_code = status_code
        self.response = SimpleNamespace(headers=headers or {})


def response(text='{"ok": true}'):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text))])


class VLMClientTests(unittest.TestCase):
    def test_config_prefers_vlm_and_falls_back_to_deepseek(self):
        with patch.dict(os.environ, {"CPV_ENV_FILE": "", "VLM_PROVIDER": "custom", "VLM_API_KEY": "generic",
                                     "VLM_BASE_URL": "https://generic", "VLM_MODEL": "vision-x",
                                     "DEEPSEEK_API_KEY": "legacy"}, clear=True):
            config = vlm.provider_config()
            self.assertEqual((config.provider, config.api_key, config.base_url, config.model),
                             ("custom", "generic", "https://generic", "vision-x"))
        with patch.dict(os.environ, {"CPV_ENV_FILE": "", "DEEPSEEK_API_KEY": "legacy"}, clear=True):
            config = vlm.provider_config()
            self.assertEqual((config.api_key, config.base_url, config.model),
                             ("legacy", "https://api.deepseek.com/v1", "deepseek-flash"))

    def test_error_classification(self):
        self.assertEqual(vlm.classify_error(FakeAPIError(401)), "AUTH")
        self.assertEqual(vlm.classify_error(FakeAPIError(429)), "RATE_LIMIT")
        self.assertEqual(vlm.classify_error(FakeAPIError(503)), "SERVER_5XX")
        self.assertEqual(vlm.classify_error(TimeoutError("timed out")), "TIMEOUT")
        self.assertEqual(vlm.classify_error(FakeAPIError(400, "model does not support image_url")), "UNSUPPORTED_VISION")

    def test_retries_rate_server_and_timeout_respecting_retry_after(self):
        for error in (FakeAPIError(429, headers={"retry-after": "0"}), FakeAPIError(503), TimeoutError("timeout")):
            create = Mock(side_effect=[error, response()])
            client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
            with patch.dict(os.environ, {"VLM_MAX_RETRIES": "3", "VLM_BACKOFF_BASE": "0"}), patch.object(vlm.time, "sleep") as sleep:
                vlm.call_model(client, "m", [], True)
            self.assertEqual(create.call_count, 2)
            sleep.assert_called_once()

    def test_unsupported_vision_no_retry_then_fallback(self):
        primary_create = Mock(side_effect=FakeAPIError(400, "vision image_url unsupported"))
        fallback_create = Mock(return_value=response())
        primary = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=primary_create)))
        fallback = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=fallback_create)))
        config = vlm.ProviderConfig("p", "k", "url", "primary", fallback_provider="f",
                                    fallback_api_key="fk", fallback_base_url="furl", fallback_model="backup")
        with patch.object(vlm, "provider_config", return_value=config), patch.object(vlm, "create_client", return_value=fallback):
            result, note = vlm.call_model(primary, "primary", [], True)
        self.assertEqual(primary_create.call_count, 1)
        self.assertEqual(fallback_create.call_count, 1)
        self.assertIn("model=backup", note)

    def test_auth_not_retried_and_attempt_chain_in_error(self):
        create = Mock(side_effect=FakeAPIError(401, "invalid api key"))
        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        with patch.dict(os.environ, {"VLM_MAX_RETRIES": "3"}), self.assertRaises(vlm.VLMError) as caught:
            vlm.call_model(client, "m", [], True)
        self.assertEqual(caught.exception.code, "AUTH")
        self.assertEqual(create.call_count, 1)
        self.assertIn("m", str(caught.exception))

    def test_json_repair_is_shared_and_bounded(self):
        create = Mock(side_effect=[response("not-json"), response('{"repaired": true}')])
        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        result, value, _ = vlm.call_json(client, "m", [{"type": "text", "text": "p"}], True)
        self.assertEqual(value, {"repaired": True})
        self.assertEqual(create.call_count, 2)
        self.assertIn("仅重新输出为合法 JSON", create.call_args.kwargs["messages"][0]["content"][-1]["text"])

    def test_json_invalid_error_keeps_api_and_repair_chain(self):
        create = Mock(return_value=response("still not json"))
        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        with self.assertRaises(vlm.VLMError) as caught:
            vlm.call_json(client, "m", [], True, repair_retries=1)
        self.assertEqual(caught.exception.code, "JSON_INVALID")
        self.assertEqual(len(caught.exception.attempts), 4)
        self.assertEqual([item["error_code"] for item in caught.exception.attempts],
                         [None, "JSON_INVALID", None, "JSON_INVALID"])

    def test_detail_unsupported_downgrades_before_vision_classification(self):
        image = {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,AA==", "detail": "high"}}
        create = Mock(side_effect=[FakeAPIError(400, "unsupported detail parameter"), response()])
        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        _, note = vlm.call_model(client, "m", [image], True)
        self.assertIn("detail_auto", note)
        self.assertEqual(create.call_count, 2)
        self.assertEqual(create.call_args.kwargs["messages"][0]["content"][0]["image_url"]["detail"], "auto")

    def test_image_budget_downscales_without_dropping_and_checks_count(self):
        image = np.full((1800, 1800, 3), 90, np.uint8)
        ok, encoded = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 98])
        data_url = "data:image/jpeg;base64," + base64.b64encode(encoded).decode()
        content = [{"type": "image_url", "image_url": {"url": data_url, "detail": "high"}},
                   {"type": "image_url", "image_url": {"url": data_url, "detail": "auto"}}]
        config = vlm.ProviderConfig("p", "k", "url", "m", image_max_edge=1536, request_max_bytes=25000)
        smaller = vlm.prepare_image_content(content, config)
        self.assertEqual(len(vlm.image_items(smaller)), 2)
        self.assertLess(sum(len(item["image_url"]["url"]) for item in vlm.image_items(smaller)), 25000)
        with self.assertRaises(vlm.VLMError) as caught:
            vlm.limit_image_content(content, 1)
        self.assertEqual(caught.exception.code, "IMAGE_TOO_LARGE")
        self.assertEqual(vlm.detail_for_image("panorama"), "auto")
        self.assertEqual(vlm.detail_for_image("crop"), "high")

    def test_attempts_are_structured_and_logged(self):
        create = Mock(side_effect=FakeAPIError(400, "bad request"))
        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        with patch.dict(os.environ, {"VLM_MAX_RETRIES": "0"}), self.assertRaises(vlm.VLMError) as caught:
            vlm.call_model(client, "m", [], True)
        self.assertTrue(caught.exception.attempts)
        self.assertIn("error_code", caught.exception.attempts[0])
        self.assertIn("m", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
