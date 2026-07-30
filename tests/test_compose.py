import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from lib.compose import ComposeManager
from lib.errors import CommandError, ConfigError
from tests.helpers import settings


class ComposeTests(unittest.TestCase):
    def _store(self, root: Path, *names: str):
        for name in names:
            (root / "databases" / name).mkdir(parents=True)
            (root / "transactions" / name).mkdir(parents=True)

    def test_lists_only_complete_active_store_databases(self):
        with tempfile.TemporaryDirectory() as directory:
            cfg = settings(Path(directory))
            self._store(cfg.neo4j_data_mount, "system", "neo4j", "client_b")
            (cfg.neo4j_data_mount / "databases" / "incomplete").mkdir()
            self.assertEqual(
                ComposeManager(cfg).list_databases(), ["client_b", "neo4j"]
            )

    def test_readiness_requires_login_route(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = ComposeManager(settings(Path(directory)))
            with (
                patch(
                    "lib.compose.requests.get",
                    return_value=SimpleNamespace(status_code=200),
                ),
                patch(
                    "lib.compose.requests.post",
                    return_value=SimpleNamespace(status_code=401),
                ) as post,
            ):
                manager.wait_ready(timeout=1, interval=0)
            post.assert_called_once()

    def test_start_pulls_all_services(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = ComposeManager(settings(Path(directory)))
            with (
                patch.object(manager, "_run") as run,
                patch.object(manager, "wait_ready") as wait_ready,
            ):
                manager.start()
            self.assertEqual(
                run.call_args_list,
                [
                    unittest.mock.call("pull"),
                    unittest.mock.call("up", "--remove-orphans", "-d"),
                ],
            )
            wait_ready.assert_called_once_with()

    def test_pending_workspace_start_never_pulls(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = ComposeManager(
                settings(
                    Path(directory),
                    neo4j_database_name="client-a",
                    pending_init_database="client-a",
                )
            )
            with (
                patch.object(manager, "_run") as run,
                patch.object(manager, "wait_ready") as wait_ready,
            ):
                manager.start()
            run.assert_called_once_with("up", "--remove-orphans", "-d", "--pull=never")
            wait_ready.assert_called_once_with()

    def test_pending_workspace_starts_existing_container_without_recreate(self):
        with tempfile.TemporaryDirectory() as directory:
            cfg = settings(
                Path(directory),
                neo4j_database_name="client-a",
                pending_init_database="client-a",
            )
            cfg.postgres_data_mount.mkdir(parents=True)
            (cfg.postgres_data_mount / "PG_VERSION").write_text("16")
            manager = ComposeManager(cfg)
            with (
                patch.object(
                    manager,
                    "existing_services",
                    return_value={"app-db", "graph-db", "bloodhound"},
                ),
                patch.object(manager, "_run") as run,
                patch.object(manager, "wait_ready") as wait_ready,
            ):
                manager.start()
            run.assert_called_once_with("start")
            wait_ready.assert_called_once_with()

    def test_pending_workspace_refuses_to_replace_lost_container(self):
        with tempfile.TemporaryDirectory() as directory:
            cfg = settings(
                Path(directory),
                neo4j_database_name="client-a",
                pending_init_database="client-a",
            )
            cfg.postgres_data_mount.mkdir(parents=True)
            (cfg.postgres_data_mount / "PG_VERSION").write_text("16")
            manager = ComposeManager(cfg)
            with (
                patch.object(
                    manager,
                    "existing_services",
                    return_value={"app-db", "graph-db"},
                ),
                patch.object(manager, "_run") as run,
                self.assertRaisesRegex(ConfigError, "refusing to recreate"),
            ):
                manager.start()
            run.assert_not_called()

    def test_restart_waits_for_databases_before_bloodhound(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = ComposeManager(settings(Path(directory)))
            with (
                patch.object(manager, "_run") as run,
                patch.object(manager, "wait_services_healthy") as wait_databases,
                patch.object(manager, "wait_ready") as wait_ready,
            ):
                manager.restart()
            self.assertEqual(
                run.call_args_list,
                [
                    unittest.mock.call(
                        "up",
                        "-d",
                        "--no-deps",
                        "--force-recreate",
                        "--pull=never",
                        "app-db",
                        "graph-db",
                    ),
                    unittest.mock.call(
                        "up",
                        "-d",
                        "--no-deps",
                        "--force-recreate",
                        "--pull=never",
                        "bloodhound",
                    ),
                ],
            )
            wait_databases.assert_called_once_with({"app-db", "graph-db"})
            wait_ready.assert_called_once_with()

    def test_pending_workspace_blocks_restart_before_docker_runs(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = ComposeManager(
                settings(Path(directory), pending_init_database="neo4j")
            )
            with (
                patch.object(manager, "_run") as run,
                self.assertRaisesRegex(ConfigError, "initialized with -init"),
            ):
                manager.restart()
            run.assert_not_called()

    def test_same_database_is_noop(self):
        with tempfile.TemporaryDirectory() as directory:
            cfg = settings(Path(directory))
            self._store(cfg.neo4j_data_mount, "neo4j")
            manager = ComposeManager(cfg)
            with patch.object(manager, "running_services") as running:
                result = manager.switch_database("neo4j")
            self.assertFalse(result.changed)
            running.assert_not_called()

    def test_pending_workspace_allows_same_database_noop(self):
        with tempfile.TemporaryDirectory() as directory:
            cfg = settings(Path(directory), pending_init_database="neo4j")
            manager = ComposeManager(cfg)
            with patch.object(manager, "running_services") as running:
                result = manager.switch_database("neo4j")
            self.assertFalse(result.changed)
            running.assert_not_called()

    def test_pending_workspace_blocks_switch_before_service_check(self):
        with tempfile.TemporaryDirectory() as directory:
            cfg = settings(Path(directory), pending_init_database="neo4j")
            manager = ComposeManager(cfg)
            with (
                patch.object(manager, "running_services") as running,
                self.assertRaisesRegex(ConfigError, "initialized with -init"),
            ):
                manager.switch_database("client-a")
            running.assert_not_called()

    def test_invalid_database_name_fails_before_service_check(self):
        with tempfile.TemporaryDirectory() as directory:
            cfg = settings(Path(directory))
            manager = ComposeManager(cfg)
            with (
                patch.object(manager, "running_services") as running,
                self.assertRaises(ConfigError),
            ):
                manager.switch_database("system")
            running.assert_not_called()

    def test_missing_database_is_saved_for_next_start_when_stopped(self):
        with tempfile.TemporaryDirectory() as directory:
            cfg = settings(Path(directory))
            manager = ComposeManager(cfg)
            with (
                patch.object(manager, "running_services", return_value=set()),
                patch("lib.compose.update_many") as update,
            ):
                result = manager.switch_database("fsa-ulaval")
            update.assert_called_once_with(
                {
                    "NEO4J_DATABASE_NAME": "fsa-ulaval",
                    "POSTGRES_DATA_MOUNT": (
                        cfg.postgres_profile_root / "fsa-ulaval"
                    ).resolve(),
                    "BHTK_PENDING_INIT_DATABASE": "fsa-ulaval",
                },
                cfg.env_path,
            )
            self.assertTrue(result.changed)
            self.assertFalse(result.services_recreated)

    def test_missing_database_is_created_by_running_switch(self):
        with tempfile.TemporaryDirectory() as directory:
            cfg = settings(Path(directory))
            manager = ComposeManager(cfg)
            with (
                patch.object(
                    manager,
                    "running_services",
                    return_value={"graph-db", "bloodhound"},
                ),
                patch.object(manager, "_run") as run,
                patch.object(manager, "_recreate_database_services") as recreate,
                patch("lib.compose.update_many") as update,
            ):
                result = manager.switch_database("fsa-ulaval")
            run.assert_called_once_with(
                "stop", "bloodhound", "graph-db", "app-db", capture=True
            )
            update.assert_called_once_with(
                {
                    "NEO4J_DATABASE_NAME": "fsa-ulaval",
                    "POSTGRES_DATA_MOUNT": (
                        cfg.postgres_profile_root / "fsa-ulaval"
                    ).resolve(),
                    "BHTK_PENDING_INIT_DATABASE": "fsa-ulaval",
                },
                cfg.env_path,
            )
            recreate.assert_called_once_with("fsa-ulaval")
            self.assertTrue(result.services_recreated)

    def test_stop_race_is_accepted_when_services_are_already_gone(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = ComposeManager(settings(Path(directory)))
            with (
                patch.object(
                    manager,
                    "_run",
                    side_effect=CommandError("No such container: replaced"),
                ),
                patch.object(manager, "running_services", return_value=set()),
            ):
                manager._stop_database_services()

    def test_existing_profile_switch_does_not_require_initialization(self):
        with tempfile.TemporaryDirectory() as directory:
            cfg = settings(Path(directory))
            profile = cfg.postgres_profile_root / "client-a"
            profile.mkdir(parents=True)
            (profile / "PG_VERSION").write_text("16")
            manager = ComposeManager(cfg)
            with (
                patch.object(manager, "running_services", return_value=set()),
                patch("lib.compose.update_many") as update,
            ):
                manager.switch_database("client-a")
            self.assertNotIn("BHTK_PENDING_INIT_DATABASE", update.call_args.args[0])

    def test_running_switch_rolls_back_on_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            cfg = settings(Path(directory))
            manager = ComposeManager(cfg)
            with (
                patch.object(
                    manager, "running_services", return_value={"graph-db", "bloodhound"}
                ),
                patch.object(manager, "_run"),
                patch.object(
                    manager,
                    "_recreate_database_services",
                    side_effect=[RuntimeError("boom"), None],
                ) as recreate,
                patch("lib.compose.update_many") as update,
                self.assertRaisesRegex(Exception, "restored"),
            ):
                manager.switch_database("fsa-ulaval")
            self.assertEqual(recreate.call_count, 2)
            self.assertEqual(
                recreate.call_args_list[-1],
                unittest.mock.call("neo4j"),
            )
            self.assertEqual(
                update.call_args_list[-1].args[0],
                {
                    "NEO4J_DATABASE_NAME": "neo4j",
                    "POSTGRES_DATA_MOUNT": cfg.postgres_data_mount.resolve(),
                    "BHTK_PENDING_INIT_DATABASE": "",
                },
            )

    def test_existing_cluster_is_adopted_by_current_database(self):
        with tempfile.TemporaryDirectory() as directory:
            cfg = settings(Path(directory), neo4j_database_name="fse-ulaval")
            cfg.postgres_data_mount.mkdir(parents=True)
            (cfg.postgres_data_mount / "PG_VERSION").write_text("16")
            manager = ComposeManager(cfg)
            with patch("lib.compose.update_many") as update:
                mount = manager.ensure_profile_configuration()
            self.assertEqual(mount, cfg.postgres_data_mount.resolve())
            update.assert_called_once_with(
                {
                    "POSTGRES_LEGACY_DATABASE_NAME": "fse-ulaval",
                    "POSTGRES_LEGACY_DATA_MOUNT": cfg.postgres_data_mount.resolve(),
                    "POSTGRES_DATA_MOUNT": cfg.postgres_data_mount.resolve(),
                },
                cfg.env_path,
            )

    def test_existing_profile_is_reused(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cfg = settings(
                root,
                postgres_legacy_database_name="fse-ulaval",
            )
            manager = ComposeManager(cfg)
            self.assertEqual(
                manager.postgres_mount_for("client-a"),
                (cfg.postgres_profile_root / "client-a").resolve(),
            )
            self.assertEqual(
                manager.postgres_mount_for("fse-ulaval"),
                cfg.postgres_legacy_data_mount.resolve(),
            )

    def test_ambiguous_postgres_layout_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            cfg = settings(Path(directory))
            (cfg.postgres_data_mount / "data").mkdir(parents=True)
            (cfg.postgres_data_mount / "PG_VERSION").write_text("16")
            (cfg.postgres_data_mount / "data" / "PG_VERSION").write_text("16")
            with self.assertRaisesRegex(ConfigError, "Two PostgreSQL clusters"):
                ComposeManager(cfg).ensure_profile_configuration()

    def test_path_like_database_names_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = ComposeManager(settings(Path(directory)))
            for name in (".", "..", ".hidden", "a/b"):
                with self.subTest(name=name), self.assertRaises(ConfigError):
                    manager.postgres_mount_for(name)

    def test_workspace_reset_target_rejects_mismatched_mount(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            wrong = root / "wrong-profile"
            wrong.mkdir()
            (wrong / "PG_VERSION").write_text("16")
            manager = ComposeManager(
                settings(
                    root,
                    neo4j_database_name="client-a",
                    postgres_data_mount=wrong,
                    postgres_legacy_database_name="legacy",
                )
            )
            with self.assertRaisesRegex(ConfigError, "does not match workspace"):
                manager.workspace_reset_target()

    def test_workspace_reset_target_rejects_broad_path(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "PG_VERSION").write_text("16")
            manager = ComposeManager(
                settings(
                    root,
                    neo4j_database_name="client-a",
                    postgres_data_mount=root,
                    postgres_legacy_database_name="client-a",
                    postgres_legacy_data_mount=root,
                )
            )
            with self.assertRaisesRegex(ConfigError, "unsafe PostgreSQL path"):
                manager.workspace_reset_target()

    def test_workspace_reset_target_rejects_symlink(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "actual-profile"
            target.mkdir()
            (target / "PG_VERSION").write_text("16")
            profile_root = root / "postgres-profiles"
            profile_root.mkdir()
            linked = profile_root / "client-a"
            linked.symlink_to(target, target_is_directory=True)
            manager = ComposeManager(
                settings(
                    root,
                    neo4j_database_name="client-a",
                    postgres_data_mount=linked,
                    postgres_profile_root=profile_root,
                    postgres_legacy_database_name="legacy",
                )
            )
            with self.assertRaisesRegex(ConfigError, "symlinked PostgreSQL profile"):
                manager.workspace_reset_target()

    def test_workspace_reset_target_accepts_inferred_legacy_profile(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            legacy = root / "postgres-data"
            legacy.mkdir()
            (legacy / "PG_VERSION").write_text("16")
            manager = ComposeManager(
                settings(
                    root,
                    neo4j_database_name="client-a",
                    postgres_data_mount=legacy,
                )
            )
            self.assertEqual(manager.workspace_reset_target(), legacy.resolve())

    def test_workspace_reset_preflight_starts_and_checks_graph(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = ComposeManager(
                settings(Path(directory), neo4j_database_name="client-a")
            )
            with (
                patch.object(manager, "_run") as run,
                patch.object(manager, "is_running", return_value=False),
                patch.object(manager, "wait_services_healthy") as wait_healthy,
                patch.object(manager, "_wait_database_online") as wait_online,
            ):
                manager._prepare_graph_for_reset()

            self.assertEqual(
                run.call_args_list,
                [
                    unittest.mock.call("stop", "bloodhound", capture=True),
                    unittest.mock.call(
                        "up",
                        "-d",
                        "--no-deps",
                        "--pull=never",
                        "graph-db",
                    ),
                ],
            )
            wait_healthy.assert_called_once_with({"graph-db"})
            wait_online.assert_called_once_with("client-a")

    def test_graph_reset_deletes_in_bounded_batches(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = ComposeManager(
                settings(Path(directory), neo4j_database_name="client-a")
            )
            progress = []
            responses = [
                SimpleNamespace(stdout="deleted\n10000\n"),
                SimpleNamespace(stdout="deleted\n5000\n"),
            ]
            with patch.object(manager, "_run", side_effect=responses) as run:
                deleted = manager._clear_graph_data(on_progress=progress.append)

            self.assertEqual(deleted, 15_000)
            self.assertEqual(run.call_count, 2)
            for call in run.call_args_list:
                self.assertIn("client-a", call.args)
                self.assertIn("LIMIT 10000", call.args[-1])
            self.assertEqual(
                progress,
                [
                    "Deleted 10000 graph nodes from workspace 'client-a'",
                    "Deleted 15000 graph nodes from workspace 'client-a'",
                ],
            )

    def test_graph_reset_rejects_unparseable_delete_count(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = ComposeManager(settings(Path(directory)))
            with (
                patch.object(
                    manager,
                    "_run",
                    return_value=SimpleNamespace(stdout="deleted\nnot-a-count\n"),
                ),
                self.assertRaisesRegex(CommandError, "parse deleted-node count"),
            ):
                manager._clear_graph_data()

    def test_reset_replaces_only_current_postgres_profile(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            profile = root / "postgres-profiles" / "client-a"
            profile.mkdir(parents=True)
            (profile / "PG_VERSION").write_text("16")
            (profile / "old-data").write_text("remove")
            other = root / "postgres-profiles" / "client-b"
            other.mkdir()
            (other / "keep-data").write_text("keep")
            cfg = settings(
                root,
                neo4j_database_name="client-a",
                postgres_data_mount=profile,
                postgres_legacy_database_name="legacy",
            )
            manager = ComposeManager(cfg)

            with (
                patch.object(manager, "_prepare_graph_for_reset") as prepare,
                patch.object(manager, "_clear_graph_data", return_value=42) as clear,
                patch.object(manager, "_run") as run,
                patch.object(manager, "_recreate_database_services") as recreate,
                patch("lib.compose.update_many") as update,
            ):
                result = manager.reset_workspace(on_progress=print)

            prepare.assert_called_once_with()
            clear.assert_called_once_with(on_progress=print)
            update.assert_called_once_with(
                {
                    "BHTK_PENDING_INIT_DATABASE": "client-a",
                    "BHE_TOKEN_ID": "",
                    "BHE_TOKEN_KEY": "",
                    "BHE_NEW_PASSWORD": "",
                },
                cfg.env_path,
            )
            run.assert_called_once_with(
                "rm",
                "-f",
                "-s",
                "bloodhound",
                "app-db",
                "graph-db",
                capture=True,
            )
            recreate.assert_called_once_with(
                "client-a", readiness_username=cfg.username
            )
            self.assertEqual(result.workspace, "client-a")
            self.assertEqual(result.deleted_nodes, 42)
            self.assertTrue(profile.is_dir())
            self.assertEqual(list(profile.iterdir()), [])
            self.assertEqual((other / "keep-data").read_text(), "keep")

    def test_interrupted_reset_keeps_profile_and_pending_marker(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            profile = root / "postgres-profiles" / "client-a"
            profile.mkdir(parents=True)
            (profile / "PG_VERSION").write_text("16")
            cfg = settings(
                root,
                neo4j_database_name="client-a",
                postgres_data_mount=profile,
                postgres_legacy_database_name="legacy",
            )
            manager = ComposeManager(cfg)

            with (
                patch.object(manager, "_prepare_graph_for_reset"),
                patch.object(
                    manager,
                    "_clear_graph_data",
                    side_effect=CommandError("graph failure"),
                ),
                patch.object(manager, "_run") as run,
                patch.object(manager, "_recreate_database_services") as recreate,
                patch("lib.compose.update_many") as update,
                self.assertRaisesRegex(CommandError, "graph failure"),
            ):
                manager.reset_workspace()

            self.assertTrue((profile / "PG_VERSION").is_file())
            self.assertEqual(
                update.call_args.args[0]["BHTK_PENDING_INIT_DATABASE"],
                "client-a",
            )
            run.assert_not_called()
            recreate.assert_not_called()
