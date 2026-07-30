from __future__ import annotations

import json
import time
import zipfile
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from lib.client import BloodHoundClient
from lib.errors import ApiError, ToolkitError

UPLOAD_COMPLETE = 2
UPLOAD_PARTIAL = 8
UPLOAD_FAILED = frozenset({-1, 3, 4, 5})


@dataclass(frozen=True)
class UploadItem:
    path: Path
    content_type: str


class CollectionManager:
    def __init__(self, client: BloodHoundClient):
        self.client = client

    @staticmethod
    def _validate_json(path: Path) -> None:
        try:
            raw = path.read_bytes()
        except OSError as exc:
            raise ToolkitError(f"Invalid JSON collection file {path}: {exc}") from exc
        CollectionManager._validate_json_bytes(raw, str(path))

    @staticmethod
    def _validate_json_bytes(raw: bytes, source: str) -> None:
        try:
            json.loads(raw)
        except (UnicodeDecodeError, ValueError) as exc:
            raise ToolkitError(f"Invalid JSON collection file {source}: {exc}") from exc

    def discover(self, source: str | Path) -> list[UploadItem]:
        path = Path(source).expanduser().resolve()
        if path.is_file() and path.suffix.lower() == ".json":
            self._validate_json(path)
            return [UploadItem(path, "application/json")]
        if path.is_file() and path.suffix.lower() == ".zip":
            try:
                with zipfile.ZipFile(path) as archive:
                    corrupt = archive.testzip()
                    members = [
                        name
                        for name in archive.namelist()
                        if name.lower().endswith(".json") and not name.endswith("/")
                    ]
                    for name in members:
                        self._validate_json_bytes(archive.read(name), f"{path}:{name}")
            except ToolkitError:
                raise
            except (OSError, RuntimeError, zipfile.BadZipFile) as exc:
                raise ToolkitError(f"Invalid ZIP collection {path}: {exc}") from exc
            if corrupt:
                raise ToolkitError(
                    f"ZIP collection contains a corrupt member: {corrupt}"
                )
            if not members:
                raise ToolkitError("ZIP collection contains no JSON files")
            return [UploadItem(path, "application/zip")]
        if path.is_dir():
            files = sorted(
                item
                for item in path.rglob("*")
                if item.is_file() and item.suffix.lower() == ".json"
            )
            if not files:
                raise ToolkitError(f"No JSON collection files found in {path}")
            for file_path in files:
                self._validate_json(file_path)
            return [UploadItem(file_path, "application/json") for file_path in files]
        raise ToolkitError(
            f"Collection input must be a JSON file, ZIP file, or directory: {path}"
        )

    def _job(self, upload_id: int | str) -> dict:
        path = f"/api/v2/file-upload?id=eq:{quote(str(upload_id), safe='')}&limit=1"
        payload = self.client.get_json(path)
        jobs = payload.get("data", [])
        if not jobs:
            raise ToolkitError(f"Upload job {upload_id} was not returned by BloodHound")
        for job in jobs:
            if str(job.get("id")) == str(upload_id):
                return job
        raise ToolkitError(
            f"BloodHound returned a different upload job while polling {upload_id}"
        )

    @staticmethod
    def classify_status(status: int) -> str:
        if status == UPLOAD_COMPLETE:
            return "complete"
        if status == UPLOAD_PARTIAL:
            return "partially_complete"
        if status in UPLOAD_FAILED:
            return "failed"
        if status in {0, 1, 6, 7}:
            return "in_progress"
        return "failed"

    def latest_job(self) -> dict:
        payload = self.client.get_json(
            "/api/v2/file-upload?skip=0&limit=1&sort_by=-id"
        )
        jobs = payload.get("data", [])
        if not jobs:
            raise ToolkitError("BloodHound returned no upload jobs")
        return jobs[0]

    def wait(
        self,
        upload_id: int | str,
        timeout: float = 1800,
        interval: float = 5,
        on_progress: Callable[[str], None] | None = None,
    ) -> dict:
        deadline = time.monotonic() + timeout
        previous_status = object()
        while time.monotonic() < deadline:
            job = self._job(upload_id)
            status = job.get("status")
            if on_progress and status != previous_status:
                on_progress(
                    f"Upload job {upload_id}: {self.classify_status(status)}"
                )
                previous_status = status
            if status == UPLOAD_COMPLETE:
                return job
            if status == UPLOAD_PARTIAL:
                raise ToolkitError(f"Upload job {upload_id} completed only partially")
            if status in UPLOAD_FAILED:
                raise ToolkitError(
                    f"Upload job {upload_id} failed with status {status}"
                )
            time.sleep(interval)
        raise ToolkitError(f"Upload job {upload_id} did not finish within {timeout:g}s")

    def start(self) -> int | str:
        payload = self.client.post_json(
            "/api/v2/file-upload/start", {}, expected=(201,)
        )
        return payload["data"]["id"]

    def end(self, upload_id: int | str) -> None:
        self.client.request(
            "POST",
            f"/api/v2/file-upload/{upload_id}/end",
            json_body={},
            expected=(200,),
        )

    def upload_item(self, upload_id: int | str, item: UploadItem) -> None:
        self.client.request(
            "POST",
            f"/api/v2/file-upload/{upload_id}",
            data=item.path.read_bytes(),
            headers={
                "Content-Type": item.content_type,
                "X-File-Upload-Name": item.path.name,
            },
            expected=(202,),
            timeout=(5, 300),
        )

    def upload_data(self, upload_id: int | str, data) -> None:
        self.client.request(
            "POST",
            f"/api/v2/file-upload/{upload_id}",
            json_body=data,
            expected=(200, 202),
            timeout=(5, 300),
        )

    def upload_to(
        self,
        upload_id: int | str,
        source: str | Path,
        on_progress: Callable[[str], None] | None = None,
    ) -> None:
        items = self.discover(source)
        for index, item in enumerate(items, start=1):
            if on_progress:
                on_progress(f"Uploading {item.path.name} ({index}/{len(items)})")
            self.upload_item(upload_id, item)

    def upload(
        self,
        source: str | Path,
        on_progress: Callable[[str], None] | None = None,
    ) -> dict:
        items = self.discover(source)
        upload_id = self.start()
        try:
            for index, item in enumerate(items, start=1):
                if on_progress:
                    on_progress(
                        f"Uploading {item.path.name} ({index}/{len(items)})"
                    )
                self.upload_item(upload_id, item)
            self.end(upload_id)
        except Exception:
            with suppress(ApiError):
                self.end(upload_id)
            raise
        if on_progress:
            on_progress(f"Waiting for upload job {upload_id}")
        return self.wait(upload_id, on_progress=on_progress)
