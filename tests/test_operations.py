import unittest
from unittest.mock import MagicMock, patch

from lib.errors import ToolkitError
from lib.operations import Operations


def datapipe_status(state: str, second: int) -> dict:
    return {
        "data": {
            "status": state,
            "updated_at": f"2026-07-16T01:00:{second:02d}Z",
        }
    }


class OperationsTests(unittest.TestCase):
    def setUp(self):
        self.client = MagicMock()
        self.operations = Operations(self.client, MagicMock())

    def test_clear_uses_full_collected_data_payload_and_204(self):
        self.client.get_json.side_effect = [
            datapipe_status("idle", 0),
            datapipe_status("purging", 1),
            datapipe_status("idle", 2),
        ]
        with patch("lib.operations.time.sleep"):
            self.operations.clear_collected_data()

        self.client.request.assert_called_once_with(
            "POST",
            "/api/v2/clear-database",
            json_body={
                "deleteCollectedGraphData": True,
                "deleteFileIngestHistory": True,
                "deleteDataQualityHistory": True,
            },
            expected=(204,),
        )

    def test_active_purge_refuses_duplicate_without_posting(self):
        self.client.get_json.return_value = datapipe_status("purging", 0)

        with self.assertRaisesRegex(ToolkitError, "already purging"):
            self.operations.clear_collected_data()

        self.client.request.assert_not_called()

    def test_other_datapipe_work_waits_for_idle_before_posting(self):
        self.client.get_json.side_effect = [
            datapipe_status("analyzing", 0),
            datapipe_status("idle", 1),
            datapipe_status("purging", 2),
            datapipe_status("idle", 3),
        ]
        messages = []

        with patch("lib.operations.time.sleep"):
            self.operations.clear_collected_data(on_progress=messages.append)

        self.assertIn("status: analyzing", messages[0])
        self.client.request.assert_called_once()

    def test_old_idle_status_after_post_is_not_completion(self):
        self.client.get_json.side_effect = [
            datapipe_status("idle", 0),
            datapipe_status("idle", 0),
            datapipe_status("purging", 1),
            datapipe_status("idle", 2),
        ]

        with patch("lib.operations.time.sleep") as sleep:
            self.operations.clear_collected_data()

        self.assertEqual(self.client.get_json.call_count, 4)
        self.assertEqual(sleep.call_count, 2)

    def test_fast_purge_is_detected_by_updated_timestamp(self):
        self.client.get_json.side_effect = [
            datapipe_status("idle", 0),
            datapipe_status("idle", 1),
        ]

        with patch("lib.operations.time.sleep") as sleep:
            self.operations.clear_collected_data()

        sleep.assert_not_called()

    def test_follow_up_analysis_counts_as_purge_completion(self):
        self.client.get_json.side_effect = [
            datapipe_status("idle", 0),
            datapipe_status("purging", 1),
            datapipe_status("analyzing", 2),
        ]

        with patch("lib.operations.time.sleep"):
            self.operations.clear_collected_data()

        self.assertEqual(self.client.get_json.call_count, 3)

    def test_long_purge_has_no_fixed_timeout_and_reports_progress(self):
        self.client.get_json.side_effect = [
            datapipe_status("idle", 0),
            *[datapipe_status("purging", 1) for _ in range(25)],
            datapipe_status("idle", 2),
        ]
        messages = []

        with (
            patch.object(self.operations, "CLEAR_PROGRESS_INTERVAL", 0),
            patch("lib.operations.time.sleep"),
        ):
            self.operations.clear_collected_data(on_progress=messages.append)

        progress = [message for message in messages if "purge is running" in message]
        self.assertEqual(len(progress), 25)

    def test_interrupt_after_post_explains_purge_continues(self):
        self.client.get_json.return_value = datapipe_status("idle", 0)

        with patch.object(
            self.operations,
            "_wait_for_clear_completion",
            side_effect=KeyboardInterrupt,
        ):
            with self.assertRaises(KeyboardInterrupt) as raised:
                self.operations.clear_collected_data()

        self.assertIn("continues server-side", str(raised.exception))
        self.client.request.assert_called_once()
