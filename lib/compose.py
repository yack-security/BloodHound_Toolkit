from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import requests

from lib.config import Settings, update_many
from lib.errors import CommandError, ConfigError

DATABASE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
INITIAL_PASSWORD = re.compile(r"Initial Password Set To:\s*(\S+)")
READY_HTTP_STATUSES = frozenset({200, 400, 401, 403, 429})
RESET_GRAPH_BATCH_SIZE = 10_000


@dataclass(frozen=True)
class DatabaseSwitchResult:
    previous: str
    selected: str
    changed: bool
    services_recreated: bool
    previous_postgres: str
    selected_postgres: str


@dataclass(frozen=True)
class WorkspaceResetResult:
    workspace: str
    postgres_mount: str
    deleted_nodes: int


class ComposeManager:
    def __init__(self, settings: Settings):
        self.settings = settings

    def _run(
        self, *arguments: str, capture: bool = False, timeout: float | None = None
    ):
        try:
            result = subprocess.run(
                ["docker", "compose", *arguments],
                cwd=self.settings.compose_dir,
                text=True,
                capture_output=capture,
                timeout=timeout,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise CommandError(
                f"docker compose {' '.join(arguments)} failed: {exc}"
            ) from exc
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "unknown error").strip()
            raise CommandError(f"docker compose {' '.join(arguments)} failed: {detail}")
        return result

    def start(self, *, pull: bool = True) -> None:
        self.ensure_profile_configuration()
        if self.settings.pending_init_database:
            self._validate_pending_workspace()
            if not self._has_postgres_cluster(
                self.settings.postgres_data_mount.resolve()
            ):
                self._run("up", "--remove-orphans", "-d", "--pull=never")
            else:
                required = {"app-db", "graph-db", "bloodhound"}
                existing = self.existing_services()
                missing = required - existing
                if missing:
                    raise ConfigError(
                        f"Workspace {self.settings.pending_init_database!r} "
                        "still requires initialization, but its existing "
                        "BloodHound service set is incomplete (missing: "
                        + ", ".join(sorted(missing))
                        + "); refusing to recreate it because the initial-"
                        "password log may have been lost"
                    )
                self._run("start")
            self.wait_ready()
            return
        if pull:
            self._run("pull")
        self._run("up", "--remove-orphans", "-d")
        self.wait_ready()

    def stop(self) -> None:
        self._run("stop")

    def restart(self) -> None:
        if self.settings.pending_init_database:
            raise ConfigError(
                f"Workspace {self.settings.pending_init_database!r} must be "
                "initialized with -init before services can be recreated"
            )
        self.ensure_profile_configuration()
        self._run(
            "up",
            "-d",
            "--no-deps",
            "--force-recreate",
            "--pull=never",
            "app-db",
            "graph-db",
        )
        self.wait_services_healthy({"app-db", "graph-db"})
        self._run(
            "up",
            "-d",
            "--no-deps",
            "--force-recreate",
            "--pull=never",
            "bloodhound",
        )
        self.wait_ready()

    def logs(self) -> None:
        self._run("logs", "-f")

    def running_services(self) -> set[str]:
        result = self._run("ps", "--status", "running", "--services", capture=True)
        return {line.strip() for line in result.stdout.splitlines() if line.strip()}

    def existing_services(self) -> set[str]:
        result = self._run("ps", "--all", "--services", capture=True)
        return {line.strip() for line in result.stdout.splitlines() if line.strip()}

    def is_running(self, service: str) -> bool:
        return service in self.running_services()

    def service_status(self) -> list[dict]:
        result = self._run("ps", "--format", "json", capture=True)
        output = result.stdout.strip()
        if not output:
            return []
        try:
            parsed = json.loads(output)
            return parsed if isinstance(parsed, list) else [parsed]
        except json.JSONDecodeError:
            statuses = []
            for line in output.splitlines():
                try:
                    statuses.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
            return statuses

    def wait_ready(
        self,
        timeout: float = 180,
        interval: float = 2,
        username: str | None = None,
    ) -> None:
        deadline = time.monotonic() + timeout
        last_error = "no response"
        url = f"{self.settings.base_url}/api/v2/sso-providers"
        login_url = f"{self.settings.base_url}/api/v2/login"
        while time.monotonic() < deadline:
            try:
                response = requests.get(url, timeout=(2, 5))
                login_response = requests.post(
                    login_url,
                    json={
                        "login_method": "secret",
                        "username": username or self.settings.username,
                        "secret": "__bhtk_readiness__",
                    },
                    timeout=(2, 5),
                )
                if (
                    response.status_code in READY_HTTP_STATUSES
                    and login_response.status_code in READY_HTTP_STATUSES
                ):
                    return
                last_error = (
                    f"health HTTP {response.status_code}, "
                    f"login HTTP {login_response.status_code}"
                )
            except requests.RequestException as exc:
                last_error = str(exc)
            time.sleep(interval)
        raise CommandError(
            f"BloodHound did not become ready within {timeout:g}s: {last_error}"
        )

    def wait_services_healthy(
        self, services: set[str], timeout: float = 180, interval: float = 2
    ) -> None:
        deadline = time.monotonic() + timeout
        last = {}
        while time.monotonic() < deadline:
            status = {
                item.get("Service"): item
                for item in self.service_status()
                if item.get("Service")
            }
            last = {
                service: {
                    "state": status.get(service, {}).get("State"),
                    "health": status.get(service, {}).get("Health"),
                }
                for service in services
            }
            if all(
                details["state"] == "running" and details["health"] == "healthy"
                for details in last.values()
            ):
                return
            time.sleep(interval)
        raise CommandError(
            f"Services did not become healthy within {timeout:g}s: {last}"
        )

    def retrieve_initial_password(self) -> str:
        result = self._run("logs", "--no-color", "bloodhound", capture=True)
        matches = INITIAL_PASSWORD.findall(result.stdout)
        if not matches:
            raise CommandError(
                "No BloodHound initial password was found in the current service logs"
            )
        return matches[-1]

    def list_databases(self) -> list[str]:
        databases_root = self.settings.neo4j_data_mount / "databases"
        transactions_root = self.settings.neo4j_data_mount / "transactions"
        if not databases_root.is_dir():
            raise ConfigError(
                f"Neo4j database directory does not exist: {databases_root}"
            )
        names = []
        for path in databases_root.iterdir():
            if (
                path.is_dir()
                and path.name != "system"
                and (transactions_root / path.name).is_dir()
            ):
                names.append(path.name)
        return sorted(names)

    def validate_database_name(self, name: str) -> None:
        if not DATABASE_NAME.fullmatch(name) or name in {"system", ".", ".."}:
            raise ConfigError(f"Invalid Neo4j database name: {name!r}")

    def _validate_pending_workspace(self) -> None:
        pending = self.settings.pending_init_database
        current = self.settings.neo4j_database_name
        if pending and pending != current:
            raise ConfigError(
                f"Initialization marker names workspace {pending!r}, but the "
                f"selected workspace is {current!r}"
            )

    @staticmethod
    def _has_postgres_cluster(path) -> bool:
        return (path / "PG_VERSION").is_file()

    def _detect_existing_postgres_mount(self):
        configured = self.settings.postgres_data_mount.resolve()
        nested = configured / "data"
        configured_cluster = self._has_postgres_cluster(configured)
        nested_cluster = self._has_postgres_cluster(nested)
        if configured_cluster and nested_cluster:
            raise ConfigError(
                "Two PostgreSQL clusters were found at "
                f"{configured} and {nested}; refusing to choose automatically"
            )
        if nested_cluster:
            return nested
        return configured

    def ensure_profile_configuration(self):
        """Adopt an existing cluster once and return the active profile mount."""
        current_mount = self._detect_existing_postgres_mount()
        updates = {}
        legacy_name = self.settings.postgres_legacy_database_name
        if legacy_name is None and self._has_postgres_cluster(current_mount):
            legacy_name = self.settings.neo4j_database_name
            updates.update(
                {
                    "POSTGRES_LEGACY_DATABASE_NAME": legacy_name,
                    "POSTGRES_LEGACY_DATA_MOUNT": current_mount,
                    "POSTGRES_DATA_MOUNT": current_mount,
                }
            )
        if current_mount != self.settings.postgres_data_mount.resolve():
            updates["POSTGRES_DATA_MOUNT"] = current_mount
        if updates:
            update_many(updates, self.settings.env_path)
        return current_mount

    def postgres_mount_for(self, name: str):
        self.validate_database_name(name)
        legacy_name = self.settings.postgres_legacy_database_name
        legacy_mount = self.settings.postgres_legacy_data_mount
        if legacy_name is None:
            current_mount = self._detect_existing_postgres_mount()
            if self._has_postgres_cluster(current_mount):
                legacy_name = self.settings.neo4j_database_name
                legacy_mount = current_mount
        if name == legacy_name:
            mount = legacy_mount
        else:
            mount = self.settings.postgres_profile_root / name
        root = self.settings.postgres_profile_root.resolve()
        resolved = mount.resolve()
        if name != legacy_name and root not in resolved.parents:
            raise ConfigError(f"Unsafe PostgreSQL profile path for {name!r}")
        return resolved

    def workspace_reset_target(self) -> Path:
        """Return the active PostgreSQL profile after destructive-path checks."""
        workspace = self.settings.neo4j_database_name
        self.validate_database_name(workspace)
        self._validate_pending_workspace()

        configured = self.settings.postgres_data_mount
        profile_root = self.settings.postgres_profile_root.resolve()
        logical_profile = self.settings.postgres_profile_root / workspace
        legacy_profile = self.settings.postgres_legacy_data_mount
        if (
            configured.is_symlink()
            or logical_profile.is_symlink()
            or (
                workspace == self.settings.postgres_legacy_database_name
                and legacy_profile.is_symlink()
            )
        ):
            raise ConfigError(
                f"Refusing to reset symlinked PostgreSQL profile for {workspace!r}"
            )

        active = self._detect_existing_postgres_mount()
        expected = self.postgres_mount_for(workspace)
        if active != expected:
            raise ConfigError(
                f"Active PostgreSQL mount {active} does not match workspace "
                f"{workspace!r} profile {expected}"
            )

        unsafe_targets = {
            Path("/").resolve(),
            Path.home().resolve(),
            self.settings.compose_dir.resolve(),
            self.settings.env_path.parent.resolve(),
            self.settings.neo4j_data_mount.resolve(),
            profile_root,
        }
        if active in unsafe_targets:
            raise ConfigError(
                f"Refusing to reset unsafe PostgreSQL path for {workspace!r}: {active}"
            )

        explicit_legacy = (
            workspace == self.settings.postgres_legacy_database_name
            and active == self.settings.postgres_legacy_data_mount.resolve()
        )
        inferred_legacy = (
            self.settings.postgres_legacy_database_name is None
            and active == configured.resolve()
        )
        expected_profile = logical_profile.resolve()
        if active != expected_profile and not explicit_legacy and not inferred_legacy:
            raise ConfigError(
                f"PostgreSQL path {active} is not owned by workspace {workspace!r}"
            )
        if active.exists() and not active.is_dir():
            raise ConfigError(
                f"PostgreSQL profile is not a directory for {workspace!r}: {active}"
            )
        return active

    def _prepare_graph_for_reset(self) -> None:
        try:
            self._run("stop", "bloodhound", capture=True)
        except CommandError as exc:
            if "No such container" not in str(exc):
                raise

        if not self.is_running("graph-db"):
            self._run(
                "up",
                "-d",
                "--no-deps",
                "--pull=never",
                "graph-db",
            )
        self.wait_services_healthy({"graph-db"})
        self._wait_database_online(self.settings.neo4j_database_name)

    def _clear_graph_data(
        self,
        *,
        batch_size: int = RESET_GRAPH_BATCH_SIZE,
        on_progress: Callable[[str], None] | None = None,
    ) -> int:
        workspace = self.settings.neo4j_database_name
        query = (
            f"MATCH (n) WITH n LIMIT {batch_size} "
            "DETACH DELETE n RETURN count(*) AS deleted"
        )
        total = 0
        while True:
            result = self._run(
                "exec",
                "-T",
                "graph-db",
                "cypher-shell",
                "--format",
                "plain",
                "-u",
                self.settings.neo4j_user,
                "-p",
                self.settings.neo4j_secret,
                "-d",
                workspace,
                query,
                capture=True,
            )
            counts = [
                int(line.strip())
                for line in result.stdout.splitlines()
                if line.strip().isdigit()
            ]
            if not counts:
                raise CommandError(
                    f"Could not parse deleted-node count for workspace {workspace!r}"
                )
            deleted = counts[-1]
            total += deleted
            if deleted and on_progress:
                on_progress(f"Deleted {total} graph nodes from workspace {workspace!r}")
            if deleted < batch_size:
                return total

    def reset_workspace(
        self, on_progress: Callable[[str], None] | None = None
    ) -> WorkspaceResetResult:
        workspace = self.settings.neo4j_database_name
        postgres_mount = self.workspace_reset_target()
        self._prepare_graph_for_reset()

        update_many(
            {
                "BHTK_PENDING_INIT_DATABASE": workspace,
                "BHE_TOKEN_ID": "",
                "BHE_TOKEN_KEY": "",
                "BHE_NEW_PASSWORD": "",
            },
            self.settings.env_path,
        )
        deleted_nodes = self._clear_graph_data(on_progress=on_progress)

        self._run(
            "rm",
            "-f",
            "-s",
            "bloodhound",
            "app-db",
            "graph-db",
            capture=True,
        )
        try:
            if postgres_mount.exists():
                shutil.rmtree(postgres_mount)
            postgres_mount.mkdir(parents=True)
        except OSError as exc:
            raise CommandError(
                f"Could not replace PostgreSQL profile for {workspace!r}: {exc}"
            ) from exc

        self._recreate_database_services(
            workspace, readiness_username=self.settings.username
        )
        return WorkspaceResetResult(
            workspace=workspace,
            postgres_mount=str(postgres_mount),
            deleted_nodes=deleted_nodes,
        )

    def _wait_database_online(
        self, name: str, timeout: float = 120, interval: float = 3
    ) -> None:
        deadline = time.monotonic() + timeout
        query = (
            "SHOW DATABASES YIELD name, currentStatus "
            f"WHERE name = '{name}' RETURN currentStatus"
        )
        while time.monotonic() < deadline:
            try:
                result = self._run(
                    "exec",
                    "-T",
                    "graph-db",
                    "cypher-shell",
                    "-u",
                    self.settings.neo4j_user,
                    "-p",
                    self.settings.neo4j_secret,
                    query,
                    capture=True,
                    timeout=15,
                )
                if (
                    '"online"' in result.stdout
                    or "online" in result.stdout.splitlines()[1:]
                ):
                    return
            except CommandError:
                pass
            time.sleep(interval)
        raise CommandError(
            f"Neo4j database {name!r} did not become online within {timeout:g}s"
        )

    def _recreate_database_services(
        self, name: str, *, readiness_username: str | None = None
    ) -> None:
        self._run(
            "up",
            "-d",
            "--no-deps",
            "--force-recreate",
            "--pull=never",
            "app-db",
            "graph-db",
        )
        self.wait_services_healthy({"app-db", "graph-db"})
        self._wait_database_online(name)
        self._run(
            "up", "-d", "--no-deps", "--force-recreate", "--pull=never", "bloodhound"
        )
        self.wait_ready(username=readiness_username)

    def _stop_database_services(self) -> None:
        services = {"app-db", "graph-db", "bloodhound"}
        try:
            self._run("stop", "bloodhound", "graph-db", "app-db", capture=True)
            return
        except CommandError as exc:
            if "No such container" not in str(exc):
                raise

        for service in sorted(services & self.running_services()):
            try:
                self._run("stop", service, capture=True)
            except CommandError as exc:
                if "No such container" not in str(exc):
                    raise

        remaining = services & self.running_services()
        if remaining:
            raise CommandError(
                "Could not stop database workspace services: "
                + ", ".join(sorted(remaining))
            )

    def switch_database(self, name: str) -> DatabaseSwitchResult:
        self.validate_database_name(name)
        previous = self.settings.neo4j_database_name
        pending = self.settings.pending_init_database
        if pending and name != previous:
            raise ConfigError(
                f"Workspace {pending!r} must be initialized with -init before "
                "switching databases"
            )
        previous_postgres = self.ensure_profile_configuration()
        selected_postgres = self.postgres_mount_for(name)
        if name == previous:
            return DatabaseSwitchResult(
                previous,
                name,
                changed=False,
                services_recreated=False,
                previous_postgres=str(previous_postgres),
                selected_postgres=str(previous_postgres),
            )

        services = self.running_services()
        was_running = bool({"app-db", "graph-db", "bloodhound"} & services)
        needs_initialization = not self._has_postgres_cluster(selected_postgres)
        selected = {
            "NEO4J_DATABASE_NAME": name,
            "POSTGRES_DATA_MOUNT": selected_postgres,
        }
        if needs_initialization:
            selected["BHTK_PENDING_INIT_DATABASE"] = name
        if not was_running:
            update_many(selected, self.settings.env_path)
            return DatabaseSwitchResult(
                previous,
                name,
                changed=True,
                services_recreated=False,
                previous_postgres=str(previous_postgres),
                selected_postgres=str(selected_postgres),
            )

        self._stop_database_services()
        update_many(selected, self.settings.env_path)
        try:
            self._recreate_database_services(name)
        except Exception as switch_error:
            update_many(
                {
                    "NEO4J_DATABASE_NAME": previous,
                    "POSTGRES_DATA_MOUNT": previous_postgres,
                    "BHTK_PENDING_INIT_DATABASE": pending or "",
                },
                self.settings.env_path,
            )
            try:
                self._recreate_database_services(previous)
            except Exception as rollback_error:
                raise CommandError(
                    f"Failed to switch to {name!r} ({switch_error}); rollback to "
                    f"{previous!r} also failed: {rollback_error}"
                ) from switch_error
            raise CommandError(
                f"Failed to switch to {name!r}; restored {previous!r}: {switch_error}"
            ) from switch_error
        return DatabaseSwitchResult(
            previous,
            name,
            changed=True,
            services_recreated=True,
            previous_postgres=str(previous_postgres),
            selected_postgres=str(selected_postgres),
        )
