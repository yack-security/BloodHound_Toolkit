from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime

from lib.client import BloodHoundClient
from lib.compose import ComposeManager
from lib.errors import ToolkitError


class Operations:
    CLEAR_POLL_INTERVAL = 3.0
    CLEAR_PROGRESS_INTERVAL = 15.0
    DATAPIPE_STATES = {
        "idle",
        "ingesting",
        "analyzing",
        "purging",
        "pruning",
        "starting",
    }

    def __init__(self, client: BloodHoundClient, compose: ComposeManager):
        self.client = client
        self.compose = compose

    def verify_access(self) -> bool:
        try:
            self.client.request("GET", "/api/v2/self", expected=(200,))
            return True
        except ToolkitError:
            return False

    def run_analysis(self) -> None:
        self.client.request("PUT", "/api/v2/analysis", json_body={}, expected=(202,))

    def datapipe_status(self) -> dict:
        payload = self.client.get_json("/api/v2/datapipe/status")
        return payload.get("data", payload)

    def wait_datapipe_idle(self, timeout: float = 900, interval: float = 3) -> dict:
        deadline = time.monotonic() + timeout
        last = {}
        while time.monotonic() < deadline:
            last = self.datapipe_status()
            if last.get("status") == "idle":
                return last
            time.sleep(interval)
        raise ToolkitError(
            f"Datapipe did not become idle within {timeout:g}s; "
            f"last status: {last.get('status')}"
        )

    @staticmethod
    def _format_elapsed(seconds: float) -> str:
        elapsed = max(0, int(seconds))
        hours, remainder = divmod(elapsed, 3600)
        minutes, seconds = divmod(remainder, 60)
        if hours:
            return f"{hours:d}:{minutes:02d}:{seconds:02d}"
        return f"{minutes:02d}:{seconds:02d}"

    @staticmethod
    def _timestamp(value) -> datetime | None:
        if not isinstance(value, str) or not value:
            return None
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None

    @classmethod
    def _status_advanced(cls, current: dict, baseline: dict) -> bool:
        current_value = current.get("updated_at")
        baseline_value = baseline.get("updated_at")
        current_time = cls._timestamp(current_value)
        baseline_time = cls._timestamp(baseline_value)
        if current_time is not None and baseline_time is not None:
            return current_time > baseline_time
        return bool(current_value and current_value != baseline_value)

    @classmethod
    def _validate_datapipe_state(cls, status: dict) -> str:
        state = status.get("status")
        if state not in cls.DATAPIPE_STATES:
            raise ToolkitError(f"BloodHound returned unknown datapipe status: {state}")
        return state

    def _wait_until_clear_can_start(
        self, on_progress: Callable[[str], None] | None
    ) -> dict:
        started = time.monotonic()
        last_report: float | None = None

        while True:
            status = self.datapipe_status()
            state = self._validate_datapipe_state(status)
            if state == "purging":
                raise ToolkitError(
                    "BloodHound is already purging data; no clear request was sent. "
                    "Wait until --status reports an idle datapipe, then rerun -cdb"
                )
            if state == "idle":
                return status

            now = time.monotonic()
            if on_progress is not None and (
                last_report is None or now - last_report >= self.CLEAR_PROGRESS_INTERVAL
            ):
                on_progress(
                    "Waiting for the datapipe before clearing "
                    f"(status: {state}, elapsed: {self._format_elapsed(now - started)})"
                )
                last_report = now
            time.sleep(self.CLEAR_POLL_INTERVAL)

    def _wait_for_clear_completion(
        self,
        baseline: dict,
        on_progress: Callable[[str], None] | None,
    ) -> dict:
        started = time.monotonic()
        last_report = started
        saw_purging = False

        while True:
            status = self.datapipe_status()
            state = self._validate_datapipe_state(status)

            if state == "purging":
                saw_purging = True
            elif saw_purging:
                return status
            elif state in {"idle", "ingesting", "analyzing"} and self._status_advanced(
                status, baseline
            ):
                # A small purge may complete between polling intervals. BloodHound
                # updates this timestamp on every datapipe transition.
                return status

            now = time.monotonic()
            if on_progress is not None and (
                now - last_report >= self.CLEAR_PROGRESS_INTERVAL
            ):
                on_progress(
                    "BloodHound data purge is running "
                    f"(status: {state}, elapsed: {self._format_elapsed(now - started)})"
                )
                last_report = now
            time.sleep(self.CLEAR_POLL_INTERVAL)

    def clear_collected_data(
        self, on_progress: Callable[[str], None] | None = None
    ) -> None:
        baseline = self._wait_until_clear_can_start(on_progress)
        self.client.request(
            "POST",
            "/api/v2/clear-database",
            json_body={
                "deleteCollectedGraphData": True,
                "deleteFileIngestHistory": True,
                "deleteDataQualityHistory": True,
            },
            expected=(204,),
        )
        if on_progress is not None:
            on_progress("Clear request accepted; waiting for BloodHound to finish")
        try:
            self._wait_for_clear_completion(baseline, on_progress)
        except KeyboardInterrupt:
            raise KeyboardInterrupt(
                "Stopped waiting; the BloodHound purge continues server-side"
            ) from None

    def clear_ingest_history(self) -> None:
        self.client.request(
            "POST",
            "/api/v2/clear-database",
            json_body={
                "deleteAssetGroupSelectors": [],
                "deleteCollectedGraphData": False,
                "deleteDataQualityHistory": False,
                "deleteFileIngestHistory": True,
                "deleteSourceKinds": [],
            },
            expected=(200, 204),
        )

    def status(self) -> tuple[dict, bool]:
        result = {
            "services": [],
            "api": {},
            "authentication": {},
            "database": {},
            "datapipe": {},
        }
        healthy = True
        try:
            result["services"] = [
                {
                    "service": item.get("Service"),
                    "state": item.get("State"),
                    "health": item.get("Health") or None,
                    "image": item.get("Image"),
                }
                for item in self.compose.service_status()
            ]
            running = self.compose.running_services()
            result["services_running"] = sorted(running)
            healthy = {"app-db", "graph-db", "bloodhound"}.issubset(running)
        except ToolkitError as exc:
            result["services_error"] = str(exc)
            healthy = False

        try:
            version = self.client.get_json("/api/version")
            result["api"] = version.get("data", version)
            spec = self.client.get_json("/api/v2/spec")
            paths = set(spec.get("paths", {}))
            required = {
                "/api/v2/self",
                "/api/v2/clear-database",
                "/api/v2/file-upload/start",
                "/api/v2/saved-queries/import",
                "/api/v2/custom-nodes",
            }
            result["api"]["missing_required_endpoints"] = sorted(required - paths)
            healthy = healthy and not (required - paths)
        except ToolkitError as exc:
            result["api_error"] = str(exc)
            healthy = False

        try:
            identity = self.client.get_json("/api/v2/self").get("data", {})
            result["authentication"] = {
                "valid": True,
                "user_id": identity.get("id"),
                "principal": identity.get("principal_name")
                or identity.get("email_address"),
            }
        except ToolkitError as exc:
            result["authentication"] = {"valid": False, "error": str(exc)}
            healthy = False

        result["database"] = {
            "neo4j": self.compose.settings.neo4j_database_name,
            "postgres_mount": str(self.compose.settings.postgres_data_mount),
        }
        try:
            result["datapipe"] = self.datapipe_status()
        except ToolkitError as exc:
            result["datapipe"] = {"error": str(exc)}
            healthy = False
        return result, healthy
