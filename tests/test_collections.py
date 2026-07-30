import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from lib.collections import CollectionManager
from tests.helpers import FakeResponse


class FakeCollectionClient:
    def __init__(self):
        self.calls = []

    def post_json(self, path, body, expected):
        self.calls.append(("POST_JSON", path, body, expected))
        return {"data": {"id": 42}}

    def request(self, method, path, **kwargs):
        self.calls.append((method, path, kwargs))
        return FakeResponse(next(iter(kwargs["expected"])))


class CollectionTests(unittest.TestCase):
    def test_discovers_recursive_json_without_staging(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "nested").mkdir()
            (root / "b.json").write_text("{}")
            (root / "nested" / "a.json").write_text("{}")
            items = CollectionManager(FakeCollectionClient()).discover(root)
            self.assertEqual([item.path.name for item in items], ["b.json", "a.json"])

    def test_accepts_valid_zip_as_one_upload_item(self):
        with tempfile.TemporaryDirectory() as directory:
            archive_path = Path(directory) / "data.zip"
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr("data.json", json.dumps({"data": []}))
            items = CollectionManager(FakeCollectionClient()).discover(archive_path)
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0].content_type, "application/zip")

    def test_rejects_invalid_json_inside_zip_before_upload(self):
        with tempfile.TemporaryDirectory() as directory:
            archive_path = Path(directory) / "data.zip"
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr("broken.json", "{")
            manager = CollectionManager(FakeCollectionClient())
            with self.assertRaisesRegex(Exception, "broken.json"):
                manager.discover(archive_path)

    def test_carries_created_id_through_upload_finalize_and_wait(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "data.json"
            source.write_text("{}")
            client = FakeCollectionClient()
            manager = CollectionManager(client)
            with patch.object(
                manager, "wait", return_value={"id": 42, "status": 2}
            ) as wait:
                result = manager.upload(source)
            wait.assert_called_once_with(42, on_progress=None)
            paths = [call[1] for call in client.calls]
            self.assertIn("/api/v2/file-upload/42", paths)
            self.assertIn("/api/v2/file-upload/42/end", paths)
            self.assertEqual(result["status"], 2)
