import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from lib.auth import ApiToken, AuthManager, LoginResult
from lib.client import Credentials
from lib.errors import CommandError
from tests.helpers import settings


class AuthTests(unittest.TestCase):
    def test_valid_token_is_idempotent(self):
        with tempfile.TemporaryDirectory() as directory:
            cfg = settings(Path(directory))
            manager = AuthManager(cfg, MagicMock(), MagicMock())
            login = LoginResult("user", "session", False)
            with (
                patch.object(manager, "verify_signed_access", return_value=True),
                patch.object(manager, "_try_login", return_value=login) as attempt,
                patch.object(manager, "_create_token") as create,
            ):
                result = manager.authenticate()
            self.assertEqual(result, Credentials("token-id", "token-key"))
            attempt.assert_called_once_with("current")
            create.assert_not_called()

    def test_valid_token_reconciles_an_applied_pending_password(self):
        with tempfile.TemporaryDirectory() as directory:
            cfg = settings(Path(directory), pending_password="pending")
            manager = AuthManager(cfg, MagicMock(), MagicMock())
            with (
                patch.object(manager, "verify_signed_access", return_value=True),
                patch.object(manager, "_try_login", return_value=MagicMock()),
                patch("lib.auth.update_many") as update,
                patch.object(manager, "_create_token") as create,
            ):
                result = manager.authenticate()
            self.assertEqual(result, Credentials("token-id", "token-key"))
            update.assert_called_once_with(
                {"BHE_PASSWORD": "pending", "BHE_NEW_PASSWORD": ""}, cfg.env_path
            )
            create.assert_not_called()

    def test_valid_token_repairs_rejected_configured_password(self):
        with tempfile.TemporaryDirectory() as directory:
            cfg = settings(Path(directory))
            client = MagicMock()
            compose = MagicMock()
            compose.retrieve_initial_password.return_value = "initial"
            manager = AuthManager(cfg, client, compose)
            initial_login = LoginResult("user", "initial-session", True)
            verified_login = LoginResult("user", "new-session", False)
            with (
                patch.object(manager, "verify_signed_access", return_value=True),
                patch.object(
                    manager, "_try_login", side_effect=[None, initial_login]
                ) as attempt,
                patch.object(manager, "login", return_value=verified_login),
                patch("lib.auth.update_many") as update,
            ):
                result = manager.authenticate()
            self.assertEqual(result, Credentials("token-id", "token-key"))
            self.assertEqual(
                [item.args[0] for item in attempt.call_args_list],
                ["current", "initial"],
            )
            compose.retrieve_initial_password.assert_called_once_with()
            client.put_json.assert_called_once_with(
                "/api/v2/bloodhound-users/user/secret",
                {
                    "needs_password_reset": False,
                    "secret": "current",
                    "current_secret": "initial",
                },
                expected=(200,),
                auth="bearer",
                bearer_token="initial-session",
            )
            self.assertEqual(
                [call.args[0] for call in update.call_args_list],
                [
                    {"BHE_NEW_PASSWORD": "current"},
                    {"BHE_PASSWORD": "current", "BHE_NEW_PASSWORD": ""},
                ],
            )

    def test_valid_token_applies_pending_password_with_current_password(self):
        with tempfile.TemporaryDirectory() as directory:
            cfg = settings(Path(directory), pending_password="pending")
            manager = AuthManager(cfg, MagicMock(), MagicMock())
            current_login = LoginResult("user", "session", False)
            changed_login = LoginResult("user", "changed", False)
            with (
                patch.object(manager, "verify_signed_access", return_value=True),
                patch.object(
                    manager, "_try_login", side_effect=[None, current_login]
                ),
                patch.object(
                    manager, "_change_secret", return_value=changed_login
                ) as change,
            ):
                result = manager.authenticate()
            self.assertEqual(result, Credentials("token-id", "token-key"))
            change.assert_called_once_with(
                current_login, "current", "pending"
            )

    def test_password_change_sends_current_password(self):
        with tempfile.TemporaryDirectory() as directory:
            cfg = settings(Path(directory))
            client = MagicMock()
            manager = AuthManager(cfg, client, MagicMock())
            changed = LoginResult("user", "new-session", False)
            with (
                patch.object(manager, "login", return_value=changed),
                patch("lib.auth.update_many"),
            ):
                result = manager._change_secret(
                    LoginResult("user", "old-session", True), "old", "new"
                )
            self.assertEqual(result, changed)
            client.put_json.assert_called_once_with(
                "/api/v2/bloodhound-users/user/secret",
                {
                    "needs_password_reset": False,
                    "secret": "new",
                    "current_secret": "old",
                },
                expected=(200,),
                auth="bearer",
                bearer_token="old-session",
            )

    def test_failed_new_token_verification_restores_previous_token(self):
        with tempfile.TemporaryDirectory() as directory:
            cfg = settings(Path(directory))
            client = MagicMock()
            manager = AuthManager(cfg, client, MagicMock())
            with (
                patch.object(manager, "verify_signed_access", return_value=False),
                patch("lib.auth.update_many") as update,
                self.assertRaisesRegex(Exception, "could not be verified"),
            ):
                manager.persist_token(
                    ApiToken("new-id", "new-key", "new"), session_token="session"
                )
            self.assertEqual(
                [call.args[0] for call in update.call_args_list],
                [
                    {"BHE_TOKEN_ID": "new-id", "BHE_TOKEN_KEY": "new-key"},
                    {"BHE_TOKEN_ID": "token-id", "BHE_TOKEN_KEY": "token-key"},
                ],
            )
            client.request.assert_called_once_with(
                "DELETE",
                "/api/v2/tokens/new-id",
                expected=(204,),
                auth="bearer",
                bearer_token="session",
            )

    def test_fresh_instance_uses_initial_then_configured_password(self):
        with tempfile.TemporaryDirectory() as directory:
            cfg = settings(
                Path(directory),
                token_id=None,
                token_key=None,
                password="desired",
                pending_password=None,
            )
            compose = MagicMock()
            compose.retrieve_initial_password.return_value = "initial"
            manager = AuthManager(cfg, MagicMock(), compose)
            initial_login = LoginResult("user", "session", True)
            changed_login = LoginResult("user", "session-2", False)
            with (
                patch.object(manager, "_try_login", side_effect=[None, initial_login]),
                patch.object(
                    manager, "_change_secret", return_value=changed_login
                ) as change,
                patch.object(
                    manager, "_create_token", return_value=ApiToken("id", "key", "name")
                ),
                patch.object(
                    manager, "persist_token", return_value=Credentials("id", "key")
                ),
            ):
                result = manager.authenticate()
            change.assert_called_once_with(initial_login, "initial", "desired")
            self.assertEqual(result, Credentials("id", "key"))

    def test_unexpired_initial_password_is_still_replaced_in_one_run(self):
        with tempfile.TemporaryDirectory() as directory:
            cfg = settings(
                Path(directory),
                token_id=None,
                token_key=None,
                password="desired",
                pending_password=None,
            )
            compose = MagicMock()
            compose.retrieve_initial_password.return_value = "initial"
            manager = AuthManager(cfg, MagicMock(), compose)
            initial_login = LoginResult("user", "initial-session", False)
            changed_login = LoginResult("user", "changed-session", False)
            with (
                patch.object(manager, "_try_login", side_effect=[None, initial_login]),
                patch.object(
                    manager, "_change_secret", return_value=changed_login
                ) as change,
                patch.object(
                    manager, "_create_token", return_value=ApiToken("id", "key", "name")
                ) as create,
                patch.object(
                    manager, "persist_token", return_value=Credentials("id", "key")
                ),
            ):
                result = manager.authenticate()
            change.assert_called_once_with(initial_login, "initial", "desired")
            create.assert_called_once_with(changed_login)
            self.assertEqual(result, Credentials("id", "key"))

    def test_password_change_failure_keeps_initialization_pending(self):
        with tempfile.TemporaryDirectory() as directory:
            cfg = settings(
                Path(directory),
                neo4j_database_name="client-a",
                pending_init_database="client-a",
                token_id=None,
                token_key=None,
                password="desired",
            )
            compose = MagicMock()
            compose.retrieve_initial_password.return_value = "initial"
            manager = AuthManager(cfg, MagicMock(), compose)
            initial_login = LoginResult("user", "initial-session", False)
            with (
                patch.object(manager, "_try_login", side_effect=[None, initial_login]),
                patch.object(
                    manager, "_change_secret", side_effect=RuntimeError("failed")
                ),
                patch.object(manager, "_create_token") as create,
                patch("lib.auth.update_many") as update,
                self.assertRaisesRegex(RuntimeError, "failed"),
            ):
                manager.authenticate()
            create.assert_not_called()
            update.assert_not_called()

    def test_successful_initialization_clears_pending_workspace_marker(self):
        with tempfile.TemporaryDirectory() as directory:
            cfg = settings(
                Path(directory),
                neo4j_database_name="client-a",
                pending_init_database="client-a",
                token_id=None,
                token_key=None,
            )
            manager = AuthManager(cfg, MagicMock(), MagicMock())
            login = LoginResult("user", "session", False)
            with (
                patch.object(manager, "_try_login", return_value=login),
                patch.object(
                    manager,
                    "_create_token",
                    return_value=ApiToken("id", "key", "name"),
                ),
                patch.object(
                    manager,
                    "persist_token",
                    return_value=Credentials("id", "key"),
                ),
                patch("lib.auth.update_many") as update,
            ):
                result = manager.authenticate()
            self.assertEqual(result, Credentials("id", "key"))
            update.assert_called_once_with(
                {"BHTK_PENDING_INIT_DATABASE": ""}, cfg.env_path
            )

    def test_lost_initial_password_identifies_pending_workspace(self):
        with tempfile.TemporaryDirectory() as directory:
            cfg = settings(
                Path(directory),
                neo4j_database_name="client-a",
                pending_init_database="client-a",
                token_id=None,
                token_key=None,
                password="wrong",
            )
            compose = MagicMock()
            compose.retrieve_initial_password.side_effect = CommandError("missing")
            manager = AuthManager(cfg, MagicMock(), compose)
            with (
                patch.object(manager, "_try_login", return_value=None),
                self.assertRaisesRegex(
                    Exception,
                    "still requires initialization.*no longer available",
                ),
            ):
                manager.authenticate()

    def test_pending_password_is_tried_before_current(self):
        with tempfile.TemporaryDirectory() as directory:
            cfg = settings(
                Path(directory),
                token_id=None,
                token_key=None,
                pending_password="pending",
            )
            manager = AuthManager(cfg, MagicMock(), MagicMock())
            login = LoginResult("user", "session", False)
            with (
                patch.object(manager, "_try_login", return_value=login) as attempt,
                patch.object(
                    manager, "_create_token", return_value=ApiToken("id", "key", "name")
                ),
                patch.object(
                    manager, "persist_token", return_value=Credentials("id", "key")
                ),
                patch("lib.auth.update_many"),
            ):
                manager.authenticate()
            self.assertEqual(attempt.call_args_list[0].args[0], "pending")
