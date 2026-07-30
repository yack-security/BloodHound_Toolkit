import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import bhtk
from lib.errors import ToolkitError


class CliTests(unittest.TestCase):
    def test_module_import_has_no_execution(self):
        self.assertTrue(callable(bhtk.main))

    def test_current_database_action(self):
        output = io.StringIO()
        context = SimpleNamespace(
            settings=SimpleNamespace(neo4j_database_name="test-database")
        )
        with (
            patch.object(bhtk.CommandContext, "build", return_value=context),
            redirect_stdout(output),
        ):
            code = bhtk.main(["-db", "-nb"])
        self.assertEqual(code, 0)
        self.assertEqual(output.getvalue(), "test-database\n")

    def test_rejects_multiple_actions(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            bhtk.main(["-db", "-ldb", "-nb"])

    def test_rejects_orphan_modifier(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            bhtk.main(["-db", "--old", "-nb"])

    def test_rejects_orphan_query_scope(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            bhtk.main(["-db", "--query-scope", "all", "-nb"])

    def test_reset_workspace_is_primary_action_and_accepts_yes(self):
        parser = bhtk.build_parser()
        args = parser.parse_args(["--reset-workspace", "--yes", "-nb"])
        self.assertEqual(bhtk.validate_args(parser, args), "reset_workspace")

    def test_rejects_orphan_yes(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            bhtk.main(["-db", "--yes", "-nb"])

    def test_init_failure_does_not_print_success(self):
        output = io.StringIO()
        errors = io.StringIO()
        context = SimpleNamespace(auth=SimpleNamespace())
        context.auth.authenticate = lambda: (_ for _ in ()).throw(
            ToolkitError("initialization failed")
        )
        with (
            patch.object(bhtk.CommandContext, "build", return_value=context),
            redirect_stdout(output),
            redirect_stderr(errors),
        ):
            code = bhtk.main(["-init", "-nb"])
        self.assertEqual(code, 1)
        self.assertEqual(output.getvalue(), "")
        self.assertIn("initialization failed", errors.getvalue())

    def test_clear_database_streams_progress(self):
        output = io.StringIO()
        operations = SimpleNamespace(clear_collected_data=MagicMock())
        context = SimpleNamespace(
            args=SimpleNamespace(yes=True),
            operations=operations,
        )
        with (
            patch.object(bhtk.CommandContext, "build", return_value=context),
            redirect_stdout(output),
        ):
            code = bhtk.main(["-cdb", "--yes", "-nb"])

        self.assertEqual(code, 0)
        operations.clear_collected_data.assert_called_once_with(on_progress=print)
        self.assertIn("Collected BloodHound data cleared", output.getvalue())

    def test_clear_database_interrupt_reports_server_continues(self):
        errors = io.StringIO()
        operations = SimpleNamespace(
            clear_collected_data=MagicMock(
                side_effect=KeyboardInterrupt(
                    "Stopped waiting; the BloodHound purge continues server-side"
                )
            )
        )
        context = SimpleNamespace(
            args=SimpleNamespace(yes=True),
            operations=operations,
        )
        with (
            patch.object(bhtk.CommandContext, "build", return_value=context),
            redirect_stderr(errors),
        ):
            code = bhtk.main(["-cdb", "--yes", "-nb"])

        self.assertEqual(code, 130)
        self.assertIn("purge continues server-side", errors.getvalue())

    def test_reset_workspace_non_tty_requires_yes_without_mutation(self):
        errors = io.StringIO()
        compose = SimpleNamespace(
            workspace_reset_target=MagicMock(return_value=Path("/safe/client-a")),
            reset_workspace=MagicMock(),
        )
        context = SimpleNamespace(
            args=SimpleNamespace(yes=False, proxy=None),
            settings=SimpleNamespace(
                neo4j_database_name="client-a",
                env_path=Path("/tmp/test.env"),
            ),
            compose=compose,
        )
        with (
            patch.object(bhtk.CommandContext, "build", return_value=context),
            patch.object(
                bhtk.sys,
                "stdin",
                SimpleNamespace(isatty=lambda: False),
            ),
            redirect_stderr(errors),
        ):
            code = bhtk.main(["--reset-workspace", "-nb"])

        self.assertEqual(code, 1)
        self.assertIn("rerun with --yes", errors.getvalue())
        compose.reset_workspace.assert_not_called()

    def test_reset_workspace_interactive_cancel_causes_no_mutation(self):
        errors = io.StringIO()
        compose = SimpleNamespace(
            workspace_reset_target=MagicMock(return_value=Path("/safe/client-a")),
            reset_workspace=MagicMock(),
        )
        context = SimpleNamespace(
            args=SimpleNamespace(yes=False, proxy=None),
            settings=SimpleNamespace(
                neo4j_database_name="client-a",
                env_path=Path("/tmp/test.env"),
            ),
            compose=compose,
        )
        with (
            patch.object(bhtk.CommandContext, "build", return_value=context),
            patch.object(
                bhtk.sys,
                "stdin",
                SimpleNamespace(isatty=lambda: True),
            ),
            patch("builtins.input", return_value="no"),
            redirect_stderr(errors),
        ):
            code = bhtk.main(["--reset-workspace", "-nb"])

        self.assertEqual(code, 1)
        self.assertIn("Operation cancelled", errors.getvalue())
        compose.reset_workspace.assert_not_called()

    def test_reset_workspace_reinitializes_and_prints_success(self):
        output = io.StringIO()
        compose = SimpleNamespace(
            workspace_reset_target=MagicMock(return_value=Path("/safe/client-a")),
            reset_workspace=MagicMock(
                return_value=SimpleNamespace(
                    workspace="client-a",
                    deleted_nodes=12000,
                )
            ),
        )
        context = SimpleNamespace(
            args=SimpleNamespace(yes=True, proxy=None),
            settings=SimpleNamespace(
                neo4j_database_name="client-a",
                env_path=Path("/tmp/test.env"),
            ),
            compose=compose,
        )
        auth = MagicMock()
        auth.authenticate.return_value = SimpleNamespace(token_id="new-token")
        with (
            patch.object(bhtk.CommandContext, "build", return_value=context),
            patch("bhtk.load_settings", return_value=SimpleNamespace()),
            patch("bhtk.ComposeManager"),
            patch("bhtk.BloodHoundClient"),
            patch("bhtk.AuthManager", return_value=auth),
            redirect_stdout(output),
        ):
            code = bhtk.main(["--reset-workspace", "--yes", "-nb"])

        self.assertEqual(code, 0)
        compose.reset_workspace.assert_called_once_with(on_progress=print)
        auth.authenticate.assert_called_once_with()
        self.assertIn("deleted 12000 graph nodes", output.getvalue())
        self.assertIn("token new-token", output.getvalue())
        self.assertIn("-uc PATH", output.getvalue())

    def test_reset_workspace_init_failure_prints_no_success(self):
        output = io.StringIO()
        errors = io.StringIO()
        compose = SimpleNamespace(
            workspace_reset_target=MagicMock(return_value=Path("/safe/client-a")),
            reset_workspace=MagicMock(
                return_value=SimpleNamespace(
                    workspace="client-a",
                    deleted_nodes=12000,
                )
            ),
        )
        context = SimpleNamespace(
            args=SimpleNamespace(yes=True, proxy=None),
            settings=SimpleNamespace(
                neo4j_database_name="client-a",
                env_path=Path("/tmp/test.env"),
            ),
            compose=compose,
        )
        auth = MagicMock()
        auth.authenticate.side_effect = ToolkitError("initial password missing")
        with (
            patch.object(bhtk.CommandContext, "build", return_value=context),
            patch("bhtk.load_settings", return_value=SimpleNamespace()),
            patch("bhtk.ComposeManager"),
            patch("bhtk.BloodHoundClient"),
            patch("bhtk.AuthManager", return_value=auth),
            redirect_stdout(output),
            redirect_stderr(errors),
        ):
            code = bhtk.main(["--reset-workspace", "--yes", "-nb"])

        self.assertEqual(code, 1)
        self.assertNotIn("reset and initialized", output.getvalue())
        self.assertIn("run -init to resume", errors.getvalue())
