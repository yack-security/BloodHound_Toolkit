import unittest
from unittest.mock import MagicMock, patch

import auth_flow
from lib import bh_utils, queries, utils
from lib.errors import ToolkitError


class CompatibilityTests(unittest.TestCase):
    def test_all_previous_utility_functions_are_available(self):
        names = {
            "check_is_up",
            "start_containers",
            "stop_containers",
            "restart_containers",
            "show_docker_logs",
            "get_user_info",
            "generate_password",
            "retrieve_initial_password",
            "login_get_token",
            "change_password",
            "change_password_api",
            "change_initial_password",
            "create_initial_api_key",
            "create_api_key",
            "update_env_api_key",
            "list_neo4j_databases",
            "get_current_db",
            "set_current_db",
            "clear_inject_history",
            "delete_all_data",
            "run_analysis",
            "datapipe_status",
            "initialize_upload",
            "end_upload",
            "upload_file",
            "upload_file_process",
            "get_latest_upload_data",
            "check_upload_file_status",
            "wait_for_upload_complete",
        }
        self.assertTrue(all(callable(getattr(utils, name, None)) for name in names))

    def test_legacy_restart_delegates_to_compose_manager(self):
        compose = MagicMock()
        with patch("lib.utils._components", return_value=(None, None, compose)):
            utils.restart_containers()
        compose.restart.assert_called_once_with()

    def test_query_scope_delegates_full_permissions(self):
        manager = MagicMock()
        with patch("lib.queries._manager", return_value=manager):
            queries.set_query_scope(7, public=False, users=["user-a"])
        manager.set_query_permissions.assert_called_once_with(
            7, public=False, users=["user-a"]
        )

    def test_legacy_authenticate_returns_false_on_toolkit_error(self):
        with (
            patch("auth_flow.load_settings"),
            patch("auth_flow.AuthManager") as manager,
        ):
            manager.return_value.authenticate.side_effect = ToolkitError("bad")
            self.assertFalse(auth_flow.authenticate())

    def test_pass_request_preserves_raw_byte_bodies(self):
        client = MagicMock()
        with (
            patch("lib.bh_utils.load_settings"),
            patch("lib.bh_utils.BloodHoundClient", return_value=client),
        ):
            bh_utils.pass_request("POST", "/test", bytearray(b"raw"))
        client.request.assert_called_once_with(
            "POST", "/test", data=b"raw", expected=None
        )

    def test_pass_request_serializes_object_bodies(self):
        client = MagicMock()
        with (
            patch("lib.bh_utils.load_settings"),
            patch("lib.bh_utils.BloodHoundClient", return_value=client),
        ):
            bh_utils.pass_request("POST", "/test", {"value": 1})
        client.request.assert_called_once_with(
            "POST", "/test", json_body={"value": 1}, expected=None
        )
