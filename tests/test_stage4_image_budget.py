import base64
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from cpv.errors import VLMError
from cpv.vlm import client


class Stage4ImageBudgetTests(unittest.TestCase):
    def test_image_count_limit_preserves_evidence_and_classifies_error(self):
        content = [
            {"type": "text", "text": "evidence"},
            {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,AA=="}},
            {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,Ag=="}},
        ]

        with self.assertRaises(VLMError) as caught:
            client.limit_image_content(content, max_images=1)

        self.assertEqual(caught.exception.code, "IMAGE_TOO_LARGE")
        self.assertEqual(len(client.image_items(content)), 2)

    def test_prepare_image_content_downscales_without_dropping_images(self):
        raw_url = "data:image/jpeg;base64," + base64.b64encode(b"large-image" * 80).decode()
        content = [{"type": "text", "text": "prompt"},
                   {"type": "image_url", "image_url": {"url": raw_url, "detail": "high"}},
                   {"type": "image_url", "image_url": {"url": raw_url, "detail": "auto"}}]
        config = client.ProviderConfig("provider", "key", "https://example.test", "model",
                                       image_max_edge=1024, request_max_bytes=250)

        def shrink(url, edge, quality):
            return "data:image/jpeg;base64," + base64.b64encode(f"{edge}:{quality}".encode()).decode()

        with patch.object(client, "_resize_data_url", side_effect=shrink) as resize:
            prepared = client.prepare_image_content(content, config)

        self.assertEqual(len(client.image_items(prepared)), 2)
        self.assertTrue(resize.called)
        self.assertLessEqual(len(str(prepared).encode()), config.request_max_bytes)
        self.assertEqual(prepared[1]["image_url"]["detail"], "high")

    def test_image_details_depend_on_kind_and_provider_support(self):
        self.assertEqual(client.detail_for_image("crop"), "high")
        self.assertEqual(client.detail_for_image("panorama"), "auto")
        self.assertEqual(client.detail_for_image("crop", supports_detail=False), "auto")


if __name__ == "__main__":
    unittest.main()
