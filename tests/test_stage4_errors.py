import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from cpv.vlm.client import classify_error


class ErrorWithStatus(Exception):
    def __init__(self, status_code, message):
        super().__init__(message)
        self.status_code = status_code
        self.response = None


class Stage4ErrorClassificationTests(unittest.TestCase):
    def test_classifies_auth_rate_limit_payload_timeout_server_and_bad_request(self):
        cases = [
            (SimpleNamespace(status_code=401, response=None), "AUTH"),
            (SimpleNamespace(status_code=429, response=None), "RATE_LIMIT"),
            (SimpleNamespace(status_code=413, response=None), "IMAGE_TOO_LARGE"),
            (TimeoutError("request timed out"), "TIMEOUT"),
            (SimpleNamespace(status_code=503, response=None), "SERVER_5XX"),
            (SimpleNamespace(status_code=400, response=None), "BAD_REQUEST"),
        ]

        for error, expected in cases:
            with self.subTest(expected=expected):
                self.assertEqual(classify_error(error), expected)

    def test_distinguishes_vision_unsupported_and_image_payload_errors(self):
        vision_error = ErrorWithStatus(400, "image_url is not supported")
        image_error = ErrorWithStatus(400, "request body too large")

        self.assertEqual(classify_error(vision_error), "UNSUPPORTED_VISION")
        self.assertEqual(classify_error(image_error), "IMAGE_TOO_LARGE")

    def test_unknown_exception_has_stable_fallback(self):
        self.assertEqual(classify_error(RuntimeError("unexpected failure")), "UNKNOWN")


if __name__ == "__main__":
    unittest.main()
