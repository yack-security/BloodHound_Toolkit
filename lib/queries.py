from __future__ import annotations

import io
import json
import os
import re
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, urlencode

import requests

from lib.client import BloodHoundClient
from lib.config import load_settings
from lib.errors import ApiError, ToolkitError

SPECTEROPS_QUERY_URL = "https://github.com/SpecterOps/BloodHoundQueryLibrary/releases/latest/download/Queries.json"
HEX_COLOR = re.compile(r"^#(?:[0-9A-Fa-f]{3}|[0-9A-Fa-f]{6})$")


@dataclass
class BatchSummary:
    created: int = 0
    updated: int = 0
    deleted: int = 0
    skipped: int = 0
    failed: int = 0

    @property
    def successful(self) -> bool:
        return self.failed == 0


def _load_json_bytes(raw: bytes, source: str):
    try:
        return json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ToolkitError(f"Failed to parse JSON from {source}: {exc}") from exc


def _read_bytes(file_or_url: str) -> bytes:
    if file_or_url.startswith(("http://", "https://")):
        try:
            response = requests.get(file_or_url, timeout=(5, 30))
            response.raise_for_status()
        except requests.RequestException as exc:
            raise ToolkitError(f"Failed to load {file_or_url}: {exc}") from exc
        return response.content

    path = Path(file_or_url).expanduser().resolve()
    try:
        return path.read_bytes()
    except OSError as exc:
        raise ToolkitError(f"Failed to read {path}: {exc}") from exc


def _load_json_from_file_or_url(file_or_url: str):
    return _load_json_bytes(_read_bytes(file_or_url), file_or_url)


def _load_query_archive(raw: bytes, source: str) -> list:
    queries = []
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            for name in sorted(archive.namelist()):
                if name.lower().endswith(".json") and not name.endswith("/"):
                    payload = _load_json_bytes(archive.read(name), f"{source}:{name}")
                    if isinstance(payload, list):
                        queries.extend(payload)
                    else:
                        queries.append(payload)
    except (OSError, zipfile.BadZipFile) as exc:
        raise ToolkitError(f"Failed to read query archive {source}: {exc}") from exc
    if not queries:
        raise ToolkitError(f"Query archive {source} contains no JSON files")
    return queries


def load_specterops_queries():
    payload = _load_json_from_file_or_url(SPECTEROPS_QUERY_URL)
    if not isinstance(payload, list):
        raise ToolkitError("SpecterOps query library returned an unexpected payload")
    return [
        query
        for query in payload
        if isinstance(query, dict) and not query.get("prebuilt", False)
    ]


def load_custom_queries(file_or_url):
    raw = _read_bytes(file_or_url)
    if zipfile.is_zipfile(io.BytesIO(raw)):
        return _load_query_archive(raw, file_or_url)
    return _load_json_bytes(raw, file_or_url)


def load_custom_icons(file_or_url):
    return _load_json_from_file_or_url(file_or_url)


def convert_legacy_queries(queries):
    if not isinstance(queries, list):
        raise ToolkitError("Legacy query input must be a list")
    converted = []
    for query in queries:
        if not isinstance(query, dict):
            raise ToolkitError("Each legacy query must be a JSON object")
        if "--------------" in str(query.get("name", "")):
            continue
        query_list = query.get("queryList")
        text = (
            query_list[0].get("query", "")
            if isinstance(query_list, list) and query_list
            else query.get("query", "")
        )
        if text:
            category = query.get("category", "Unknown")
            name = query.get("name", "Unnamed Query")
            converted.append(
                {
                    "name": f"{category} - {name}",
                    "query": text,
                    "description": query.get("description", ""),
                }
            )
    return converted


def _query_list(payload, legacy: bool):
    if legacy:
        if isinstance(payload, dict) and isinstance(payload.get("queries"), list):
            payload = payload["queries"]
        return convert_legacy_queries(payload)
    if isinstance(payload, dict) and "name" in payload and "query" in payload:
        return [payload]
    if isinstance(payload, dict) and isinstance(payload.get("queries"), list):
        return payload["queries"]
    return payload


def normalize_queries(payload, *, legacy: bool = False) -> list[dict]:
    payload = _query_list(payload, legacy)

    if not isinstance(payload, list):
        raise ToolkitError(
            "Query input must be one query object or a list of query objects"
        )

    normalized = []
    seen = set()
    for index, query in enumerate(payload, start=1):
        if not isinstance(query, dict):
            raise ToolkitError(f"Query {index} must be a JSON object")
        name = query.get("name")
        text = query.get("query")
        description = query.get("description") or ""
        if not isinstance(name, str) or not name.strip():
            raise ToolkitError(f"Query {index} has no valid name")
        if not isinstance(text, str) or not text.strip():
            raise ToolkitError(f"Query {name!r} has no query text")
        if not isinstance(description, str):
            raise ToolkitError(f"Query {name!r} description must be a string")
        item = {
            "name": name.strip(),
            "query": text.strip(),
            "description": description.strip(),
        }
        identity = (item["name"], item["query"], item["description"])
        if identity in seen:
            continue
        seen.add(identity)
        normalized.append(item)
    if not normalized:
        raise ToolkitError("Query input contains no importable queries")
    return normalized


class QueryManager:
    def __init__(self, client: BloodHoundClient):
        self.client = client

    def list_saved_queries(self, page_size: int = 1000) -> list[dict]:
        queries = []
        skip = 0
        while True:
            payload = self.client.get_json(
                f"/api/v2/saved-queries?skip={skip}&limit={page_size}"
            )
            page = payload.get("data", [])
            if not isinstance(page, list):
                raise ToolkitError("Saved-query API returned an unexpected payload")
            queries.extend(page)
            count = payload.get("count")
            if len(page) < page_size or (
                isinstance(count, int) and len(queries) >= count
            ):
                return queries
            skip += len(page)

    @staticmethod
    def _archive(queries: list[dict]) -> tuple[bytes, str]:
        if len(queries) == 1:
            return json.dumps(
                queries[0], ensure_ascii=False
            ).encode(), "application/json"
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for index, query in enumerate(queries, start=1):
                archive.writestr(
                    f"query-{index:04d}.json",
                    json.dumps(query, ensure_ascii=False, indent=2).encode(),
                )
        return buffer.getvalue(), "application/zip"

    def import_queries(self, payload, *, legacy: bool = False) -> BatchSummary:
        queries = normalize_queries(payload, legacy=legacy)
        existing = {
            str(item.get("name", "")).strip(): {
                "query": str(item.get("query", "")).strip(),
                "description": str(item.get("description") or "").strip(),
            }
            for item in self.list_saved_queries()
        }
        reserved = dict(existing)
        missing = []
        skipped = 0
        for query in queries:
            base_name = query["name"]
            candidate_name = base_name
            suffix = 1
            content = {
                "query": query["query"],
                "description": query["description"],
            }
            while candidate_name in reserved:
                if reserved[candidate_name] == content:
                    skipped += 1
                    break
                suffix += 1
                candidate_name = f"{base_name} ({suffix})"
            else:
                candidate = {**query, "name": candidate_name}
                missing.append(candidate)
                reserved[candidate_name] = content
        if not missing:
            return BatchSummary(skipped=skipped)

        body, content_type = self._archive(missing)
        self.client.request(
            "POST",
            "/api/v2/saved-queries/import",
            data=body,
            headers={"Content-Type": content_type},
            expected=(201,),
        )
        return BatchSummary(created=len(missing), skipped=skipped)

    def export_queries(self, output: str | Path, scope: str = "owned") -> Path:
        if scope not in {"owned", "all", "public", "shared"}:
            raise ToolkitError(f"Unsupported query export scope: {scope}")
        output = Path(output).expanduser().resolve()
        if output.exists():
            raise ToolkitError(f"Refusing to overwrite existing file: {output}")
        output.parent.mkdir(parents=True, exist_ok=True)
        response = self.client.request(
            "GET",
            f"/api/v2/saved-queries/export?{urlencode({'scope': scope})}",
            expected=(200,),
        )
        fd, temporary_name = tempfile.mkstemp(
            prefix=f".{output.name}.", dir=output.parent
        )
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(response.content)
            os.replace(temporary_name, output)
        finally:
            Path(temporary_name).unlink(missing_ok=True)
        return output

    def delete_all(self) -> BatchSummary:
        summary = BatchSummary()
        for query in self.list_saved_queries():
            try:
                self.client.request(
                    "DELETE", f"/api/v2/saved-queries/{query['id']}", expected=(204,)
                )
                summary.deleted += 1
            except ApiError:
                summary.failed += 1
        return summary

    def get_custom_node(self, kind_name: str):
        return self.client.request(
            "GET",
            f"/api/v2/custom-nodes/{quote(kind_name, safe='')}",
            expected=None,
        )

    def set_query_permissions(
        self, query_id: str | int, *, public: bool = True, users=None
    ) -> None:
        self.client.request(
            "PUT",
            f"/api/v2/saved-queries/{quote(str(query_id), safe='')}/permissions",
            json_body={"public": bool(public), "user_ids": list(users or [])},
            expected=(200, 201, 204),
        )

    def set_all_permissions(
        self, *, public: bool = True, users=None
    ) -> BatchSummary:
        summary = BatchSummary()
        for query in self.list_saved_queries():
            try:
                self.set_query_permissions(
                    query["id"], public=public, users=users
                )
                summary.updated += 1
            except ApiError:
                summary.failed += 1
        return summary

    def set_all_public(self) -> BatchSummary:
        return self.set_all_permissions(public=True, users=[])

    @staticmethod
    def validate_icons(payload) -> dict[str, dict]:
        if not isinstance(payload, dict) or not isinstance(
            payload.get("custom_types"), dict
        ):
            raise ToolkitError(
                "Custom icon input requires a non-empty 'custom_types' object"
            )
        custom_types = payload["custom_types"]
        if not custom_types:
            raise ToolkitError(
                "Custom icon input requires a non-empty 'custom_types' object"
            )
        normalized = {}
        for kind, config in custom_types.items():
            if not isinstance(kind, str) or not kind.strip():
                raise ToolkitError("Custom node kind names must be non-empty strings")
            if not isinstance(config, dict) or not isinstance(config.get("icon"), dict):
                raise ToolkitError(f"Custom node {kind!r} has no icon object")
            icon = config["icon"]
            if icon.get("type") != "font-awesome":
                raise ToolkitError(
                    f"Custom node {kind!r} icon.type must be 'font-awesome'"
                )
            if not isinstance(icon.get("name"), str) or not icon["name"].strip():
                raise ToolkitError(
                    f"Custom node {kind!r} icon.name must be a non-empty string"
                )
            color = icon.get("color")
            if color is not None and (
                not isinstance(color, str) or not HEX_COLOR.fullmatch(color)
            ):
                raise ToolkitError(
                    f"Custom node {kind!r} icon.color must be #RGB or #RRGGBB"
                )
            clean_icon = {"type": "font-awesome", "name": icon["name"].strip()}
            if color:
                clean_icon["color"] = color
            normalized[kind.strip()] = {"icon": clean_icon}
        return normalized

    def import_icons(self, payload) -> BatchSummary:
        desired = self.validate_icons(payload)
        existing_payload = self.client.get_json("/api/v2/custom-nodes")
        existing = {
            item.get("kindName"): item.get("config", {}).get("icon", {})
            for item in existing_payload.get("data", [])
            if isinstance(item, dict)
        }
        missing = {
            kind: config for kind, config in desired.items() if kind not in existing
        }
        changed = {
            kind: config
            for kind, config in desired.items()
            if kind in existing
            and any(
                existing[kind].get(key) != value
                for key, value in config["icon"].items()
            )
        }
        summary = BatchSummary(skipped=len(desired) - len(missing) - len(changed))
        if missing:
            try:
                self.client.request(
                    "POST",
                    "/api/v2/custom-nodes",
                    json_body={"custom_types": missing},
                    expected=(201,),
                )
                summary.created += len(missing)
            except ApiError:
                summary.failed += len(missing)
        for kind, config in changed.items():
            try:
                self.client.request(
                    "PUT",
                    f"/api/v2/custom-nodes/{quote(kind, safe='')}",
                    json_body={"config": config},
                    expected=(200,),
                )
                summary.updated += 1
            except ApiError:
                summary.failed += 1
        return summary


# Compatibility wrappers for earlier Python consumers.
def _manager():
    settings = load_settings()
    return QueryManager(BloodHoundClient(settings))


def import_queries(queries):
    _manager().import_queries(queries)


def import_custom_icons(custom_icons):
    return _manager().import_icons(custom_icons).successful


def delete_all_saved_queries():
    return _manager().delete_all()


def get_saved_queries():
    return _manager().list_saved_queries()


def get_custom_node(kind_name):
    return _manager().get_custom_node(kind_name)


def set_query_scope(query_id, public=True, users=None):
    _manager().set_query_permissions(query_id, public=public, users=users)


def set_queries_permissions(public=True, users=None):
    _manager().set_all_permissions(public=public, users=users)
