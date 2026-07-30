from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from lib.config import Settings


def settings(tmp_path: Path, **overrides) -> Settings:
    values = {
        "scheme": "http",
        "domain": "127.0.0.1",
        "bind_address": "0.0.0.0",
        "port": 8080,
        "username": "admin",
        "password": "current",
        "pending_password": None,
        "token_id": "token-id",
        "token_key": "token-key",
        "neo4j_database_name": "neo4j",
        "neo4j_data_mount": tmp_path / "neo4j-data",
        "neo4j_user": "neo4j",
        "neo4j_secret": "secret",
        "postgres_data_mount": tmp_path / "postgres-data",
        "postgres_profile_root": tmp_path / "postgres-profiles",
        "postgres_legacy_database_name": None,
        "postgres_legacy_data_mount": tmp_path / "postgres-data",
        "pending_init_database": None,
        "proxy_url": None,
        "compose_dir": tmp_path,
        "env_path": tmp_path / ".env",
        "debug": False,
    }
    values.update(overrides)
    return Settings(**values)


class FakeResponse:
    def __init__(self, status=200, payload=None, content=None, headers=None, reason=""):
        import json

        self.status_code = status
        self._payload = payload
        self.content = (
            content
            if content is not None
            else (json.dumps(payload).encode() if payload is not None else b"")
        )
        self.headers = headers or {}
        self.reason = reason
        self.text = self.content.decode(errors="replace")
        self.request = SimpleNamespace(method="GET", path_url="/test")

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, **kwargs):
        self.calls.append(kwargs)
        return self.responses.pop(0)
