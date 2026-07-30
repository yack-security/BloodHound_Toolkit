import io
import json
import unittest
import zipfile
from unittest.mock import Mock, patch

from lib.queries import QueryManager, load_custom_queries, normalize_queries
from tests.helpers import FakeResponse


class FakeQueryClient:
    def __init__(self, existing=None, icons=None):
        self.existing = existing or []
        self.icons = icons or []
        self.requests = []

    def get_json(self, path):
        if path.startswith("/api/v2/saved-queries"):
            return {"data": self.existing, "count": len(self.existing)}
        if path == "/api/v2/custom-nodes":
            return {"data": self.icons}
        raise AssertionError(path)

    def request(self, method, path, **kwargs):
        self.requests.append((method, path, kwargs))
        return FakeResponse(next(iter(kwargs.get("expected", (200,)))))


class QueryTests(unittest.TestCase):
    def test_loads_remote_query_zip(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("one.json", json.dumps({"name": "A", "query": "RETURN 1"}))
            archive.writestr(
                "two.json", json.dumps([{"name": "B", "query": "RETURN 2"}])
            )
        response = Mock(content=buffer.getvalue())
        response.raise_for_status.return_value = None
        with patch("lib.queries.requests.get", return_value=response) as get:
            queries = load_custom_queries("https://example.test/queries.zip")
        self.assertEqual([query["name"] for query in queries], ["A", "B"])
        get.assert_called_once_with("https://example.test/queries.zip", timeout=(5, 30))

    def test_exact_input_duplicates_are_deduplicated(self):
        item = {"name": "A", "query": "MATCH (n) RETURN n"}
        self.assertEqual(len(normalize_queries([item, item])), 1)

    def test_different_queries_with_same_name_are_preserved(self):
        queries = normalize_queries(
            [
                {"name": "A", "query": "RETURN 1"},
                {"name": "A", "query": "RETURN 2"},
            ]
        )
        self.assertEqual([item["query"] for item in queries], ["RETURN 1", "RETURN 2"])

    def test_duplicate_names_are_numbered_for_bloodhound(self):
        client = FakeQueryClient()
        summary = QueryManager(client).import_queries(
            [
                {"name": "A", "query": "RETURN 1"},
                {"name": "A", "query": "RETURN 2"},
            ]
        )
        archive = zipfile.ZipFile(io.BytesIO(client.requests[0][2]["data"]))
        imported = [json.loads(archive.read(name)) for name in archive.namelist()]
        self.assertEqual((summary.created, summary.skipped), (2, 0))
        self.assertEqual([item["name"] for item in imported], ["A", "A (2)"])

    def test_bulk_import_is_one_request_and_skips_existing(self):
        client = FakeQueryClient(
            existing=[{"id": 1, "name": "A", "query": "RETURN 1", "description": ""}]
        )
        summary = QueryManager(client).import_queries(
            [{"name": "A", "query": "RETURN 1"}, {"name": "B", "query": "RETURN 2"}]
        )
        self.assertEqual((summary.created, summary.skipped), (1, 1))
        self.assertEqual(len(client.requests), 1)
        self.assertEqual(client.requests[0][1], "/api/v2/saved-queries/import")

    def test_existing_name_with_changed_query_is_imported(self):
        client = FakeQueryClient(existing=[{"id": 1, "name": "A", "query": "RETURN 1"}])
        summary = QueryManager(client).import_queries(
            [{"name": "A", "query": "RETURN 2"}]
        )
        self.assertEqual((summary.created, summary.skipped), (1, 0))
        self.assertEqual(len(client.requests), 1)
        imported = json.loads(client.requests[0][2]["data"])
        self.assertEqual(imported["name"], "A (2)")

    def test_numbered_name_is_stable_on_reimport(self):
        client = FakeQueryClient(
            existing=[
                {"id": 1, "name": "A", "query": "RETURN 1"},
                {"id": 2, "name": "A (2)", "query": "RETURN 2"},
            ]
        )
        summary = QueryManager(client).import_queries(
            [
                {"name": "A", "query": "RETURN 1"},
                {"name": "A", "query": "RETURN 2"},
            ]
        )
        self.assertEqual((summary.created, summary.skipped), (0, 2))
        self.assertEqual(client.requests, [])

    def test_icon_sync_creates_updates_and_skips(self):
        client = FakeQueryClient(
            icons=[
                {
                    "kindName": "Same",
                    "config": {"icon": {"type": "font-awesome", "name": "user"}},
                },
                {
                    "kindName": "Changed",
                    "config": {"icon": {"type": "font-awesome", "name": "old"}},
                },
            ]
        )
        summary = QueryManager(client).import_icons(
            {
                "custom_types": {
                    "Same": {"icon": {"type": "font-awesome", "name": "user"}},
                    "Changed": {"icon": {"type": "font-awesome", "name": "new"}},
                    "Missing": {
                        "icon": {
                            "type": "font-awesome",
                            "name": "server",
                            "color": "#abc",
                        }
                    },
                }
            }
        )
        self.assertEqual(
            (summary.created, summary.updated, summary.skipped, summary.failed),
            (1, 1, 1, 0),
        )
        self.assertEqual(len(client.requests), 2)

    def test_permissions_support_private_and_shared_queries(self):
        client = FakeQueryClient(existing=[{"id": 7, "name": "A"}])
        summary = QueryManager(client).set_all_permissions(
            public=False, users=["user-a", "user-b"]
        )
        self.assertEqual((summary.updated, summary.failed), (1, 0))
        self.assertEqual(
            client.requests[0],
            (
                "PUT",
                "/api/v2/saved-queries/7/permissions",
                {
                    "json_body": {
                        "public": False,
                        "user_ids": ["user-a", "user-b"],
                    },
                    "expected": (200, 201, 204),
                },
            ),
        )
