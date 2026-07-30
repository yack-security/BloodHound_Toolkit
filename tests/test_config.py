import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lib.config import load_settings, remove_keys, update_many


class ConfigTests(unittest.TestCase):
    def test_loads_explicit_env_independent_of_cwd(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env = root / ".env"
            env.write_text(
                "BHE_PORT=8181\nBHE_PASSWORD=none\n"
                "NEO4J_DATABASE_NAME=client_a\n"
                "BHTK_PENDING_INIT_DATABASE=client_a\n"
            )
            with (
                patch.dict(os.environ, {}, clear=True),
                patch("os.getcwd", return_value="/unrelated"),
            ):
                loaded = load_settings(env)
            self.assertEqual(loaded.port, 8181)
            self.assertIsNone(loaded.password)
            self.assertEqual(loaded.neo4j_database_name, "client_a")
            self.assertEqual(loaded.pending_init_database, "client_a")

    def test_loads_legacy_path_aliases_and_new_network_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env = root / ".env"
            env.write_text(
                "NEO4J_DATA_DIR=./old-neo4j\n"
                "DOCKER_COMPOSE_DIR=./compose\n"
                "BHE_BIND_ADDRESS=0.0.0.0\n"
                "BHE_PROXY_URL=http://127.0.0.1:8181\n"
            )
            with patch.dict(os.environ, {}, clear=True):
                loaded = load_settings(env)
            self.assertEqual(loaded.neo4j_data_mount, (root / "old-neo4j").resolve())
            self.assertEqual(loaded.compose_dir, (root / "compose").resolve())
            self.assertEqual(loaded.bind_address, "0.0.0.0")
            self.assertEqual(loaded.proxy_url, "http://127.0.0.1:8181")

    def test_updates_related_values_and_removes_obsolete_keys(self):
        with tempfile.TemporaryDirectory() as directory:
            env = Path(directory) / ".env"
            env.write_text("A=old\nOBSOLETE=yes\n")
            update_many({"A": "new value", "B": "two"}, env)
            remove_keys({"OBSOLETE"}, env)
            values = env.read_text()
            self.assertIn("A='new value'", values)
            self.assertIn("B='two'", values)
            self.assertNotIn("OBSOLETE", values)
