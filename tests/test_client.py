import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lib.client import BloodHoundClient
from lib.errors import ApiError
from tests.helpers import FakeResponse, FakeSession, settings


class ClientTests(unittest.TestCase):
    def test_signs_exact_path_query_and_raw_body(self):
        with tempfile.TemporaryDirectory() as directory:
            session = FakeSession([FakeResponse(202)])
            client = BloodHoundClient(settings(Path(directory)), session=session)
            client.request(
                "POST",
                "/api/v2/file-upload/42?x=1",
                data=b"payload",
                headers={"Content-Type": "application/json"},
                expected=(202,),
            )
            call = session.calls[0]
            self.assertEqual(
                call["url"], "http://127.0.0.1:8080/api/v2/file-upload/42?x=1"
            )
            self.assertEqual(call["data"], b"payload")
            self.assertEqual(call["headers"]["Authorization"], "bhesignature token-id")
            self.assertTrue(call["headers"]["Signature"])

    def test_accepts_no_content_without_json_parse(self):
        with tempfile.TemporaryDirectory() as directory:
            client = BloodHoundClient(
                settings(Path(directory)), session=FakeSession([FakeResponse(204)])
            )
            response = client.request("DELETE", "/api/v2/test", expected=(204,))
            self.assertEqual(response.status_code, 204)

    def test_raises_normalized_api_error(self):
        with tempfile.TemporaryDirectory() as directory:
            response = FakeResponse(400, {"errors": [{"message": "bad input"}]})
            client = BloodHoundClient(
                settings(Path(directory)), session=FakeSession([response])
            )
            with self.assertRaisesRegex(ApiError, "bad input"):
                client.request("GET", "/api/v2/test")

    def test_retries_rate_limited_get_only(self):
        with tempfile.TemporaryDirectory() as directory, patch("lib.client.time.sleep"):
            session = FakeSession(
                [
                    FakeResponse(429, {}, headers={"Retry-After": "0"}),
                    FakeResponse(200, {}),
                ]
            )
            client = BloodHoundClient(settings(Path(directory)), session=session)
            client.request("GET", "/api/v2/test")
            self.assertEqual(len(session.calls), 2)

    def test_configured_proxy_is_used_for_both_schemes(self):
        with tempfile.TemporaryDirectory() as directory:
            session = FakeSession([FakeResponse(200, {})])
            client = BloodHoundClient(
                settings(Path(directory), proxy_url="http://127.0.0.1:8181"),
                session=session,
            )
            client.request("GET", "/api/v2/test")
            self.assertEqual(
                session.calls[0]["proxies"],
                {
                    "http": "http://127.0.0.1:8181",
                    "https": "http://127.0.0.1:8181",
                },
            )
