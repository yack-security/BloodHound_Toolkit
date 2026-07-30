from __future__ import annotations

import os
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from dotenv import dotenv_values, set_key

from lib.errors import ConfigError

PROJECT_ROOT = Path(__file__).resolve().parents[1]
ENV_PATH = PROJECT_ROOT / ".env"
MAX_TCP_PORT = 65_535


def _unset(value: object) -> str | None:
    if value is None:
        return None
    normalized = str(value).strip()
    if not normalized or normalized.lower() == "none":
        return None
    return normalized


def _value(
    values: Mapping[str, object], key: str, default: str | None = None
) -> str | None:
    return _unset(os.environ.get(key, values.get(key, default)))


@dataclass(frozen=True)
class Settings:
    scheme: str
    domain: str
    bind_address: str
    port: int
    username: str
    password: str | None
    pending_password: str | None
    token_id: str | None
    token_key: str | None
    neo4j_database_name: str
    neo4j_data_mount: Path
    neo4j_user: str
    neo4j_secret: str
    postgres_data_mount: Path
    postgres_profile_root: Path
    postgres_legacy_database_name: str | None
    postgres_legacy_data_mount: Path
    pending_init_database: str | None
    proxy_url: str | None
    compose_dir: Path
    env_path: Path
    debug: bool = False

    @property
    def base_url(self) -> str:
        return f"{self.scheme}://{self.domain}:{self.port}"


def load_settings(env_path: Path | str = ENV_PATH) -> Settings:
    env_path = Path(env_path).resolve()
    values = dotenv_values(env_path) if env_path.exists() else {}

    scheme = _value(values, "BHE_SCHEME", "http") or "http"
    domain = _value(values, "BHE_DOMAIN", "127.0.0.1") or "127.0.0.1"
    port_value = _value(values, "BHE_PORT", "8080") or "8080"
    try:
        port = int(port_value)
    except ValueError as exc:
        raise ConfigError(f"BHE_PORT must be an integer, got {port_value!r}") from exc

    if scheme not in {"http", "https"}:
        raise ConfigError("BHE_SCHEME must be http or https")
    if not 1 <= port <= MAX_TCP_PORT:
        raise ConfigError("BHE_PORT must be between 1 and 65535")

    def path_value(key: str, default: str, *aliases: str) -> Path:
        raw = _value(values, key)
        if raw is None:
            for alias in aliases:
                raw = _value(values, alias)
                if raw is not None:
                    break
        path = Path(raw or default).expanduser()
        if not path.is_absolute():
            path = env_path.parent / path
        return path.resolve()

    neo4j_mount = path_value(
        "NEO4J_DATA_MOUNT", "./data/neo4j-data", "NEO4J_DATA_DIR"
    )
    postgres_mount = path_value(
        "POSTGRES_DATA_MOUNT", "./data/postgres-data"
    )
    postgres_profile_root = path_value(
        "POSTGRES_PROFILE_ROOT", "./data/postgres-profiles"
    )
    postgres_legacy_mount = path_value(
        "POSTGRES_LEGACY_DATA_MOUNT", "./data/postgres-data"
    )
    compose_dir = path_value("DOCKER_COMPOSE_DIR", str(PROJECT_ROOT))

    return Settings(
        scheme=scheme,
        domain=domain,
        bind_address=_value(values, "BHE_BIND_ADDRESS", "0.0.0.0") or "0.0.0.0",
        port=port,
        username=_value(values, "BHE_USERNAME", "admin") or "admin",
        password=_value(values, "BHE_PASSWORD"),
        pending_password=_value(values, "BHE_NEW_PASSWORD"),
        token_id=_value(values, "BHE_TOKEN_ID"),
        token_key=_value(values, "BHE_TOKEN_KEY"),
        neo4j_database_name=_value(values, "NEO4J_DATABASE_NAME", "neo4j") or "neo4j",
        neo4j_data_mount=neo4j_mount,
        neo4j_user=_value(values, "NEO4J_USER", "neo4j") or "neo4j",
        neo4j_secret=_value(values, "NEO4J_SECRET", "bloodhoundcommunityedition")
        or "bloodhoundcommunityedition",
        postgres_data_mount=postgres_mount,
        postgres_profile_root=postgres_profile_root,
        postgres_legacy_database_name=_value(
            values, "POSTGRES_LEGACY_DATABASE_NAME"
        ),
        postgres_legacy_data_mount=postgres_legacy_mount,
        pending_init_database=_value(values, "BHTK_PENDING_INIT_DATABASE"),
        proxy_url=_value(values, "BHE_PROXY_URL"),
        compose_dir=compose_dir,
        env_path=env_path,
        debug=(_value(values, "DEBUG", "false") or "false").lower() == "true",
    )


def update_many(
    updates: Mapping[str, object], env_path: Path | str = ENV_PATH
) -> None:
    """Persist related values together and update the current process environment."""
    env_path = Path(env_path).resolve()
    env_path.parent.mkdir(parents=True, exist_ok=True)
    current = env_path.read_text() if env_path.exists() else ""

    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{env_path.name}.", dir=env_path.parent
    )
    os.close(fd)
    temporary = Path(temporary_name)
    try:
        temporary.write_text(current)
        for key, raw_value in updates.items():
            value = "" if raw_value is None else str(raw_value)
            set_key(str(temporary), key, value, quote_mode="always")
        os.replace(temporary, env_path)
    finally:
        temporary.unlink(missing_ok=True)

    for key, raw_value in updates.items():
        os.environ[key] = "" if raw_value is None else str(raw_value)


def remove_keys(keys: set[str], env_path: Path | str = ENV_PATH) -> None:
    env_path = Path(env_path).resolve()
    if not env_path.exists():
        return
    output = []
    for line in env_path.read_text().splitlines(keepends=True):
        stripped = line.lstrip()
        candidate = stripped.removeprefix("export ").split("=", 1)[0].strip()
        if candidate not in keys:
            output.append(line)

    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{env_path.name}.", dir=env_path.parent
    )
    os.close(fd)
    temporary = Path(temporary_name)
    try:
        temporary.write_text("".join(output))
        os.replace(temporary, env_path)
    finally:
        temporary.unlink(missing_ok=True)
    for key in keys:
        os.environ.pop(key, None)


# Compatibility helpers for documented imports.
def load_env_variables():
    settings = load_settings()
    values = dotenv_values(settings.env_path) if settings.env_path.exists() else {}
    return {
        "base_url": settings.domain,
        "base_port": str(settings.port),
        "base_scheme": settings.scheme,
        "build_url": settings.base_url,
        "token_id": settings.token_id,
        "token_key": settings.token_key,
        "username": settings.username,
        "must_change_password": _value(values, "MUST_CHANGE_PASSWORD"),
        "initial_password": _value(values, "BHE_INITIAL_PASSWORD"),
        "password": settings.password,
        "new_password": settings.pending_password,
        "debug": "true" if settings.debug else "false",
        "neo4j_database_name": settings.neo4j_database_name,
        "neo4j_data_dir": str(settings.neo4j_data_mount),
        "docker_compose_dir": str(settings.compose_dir),
        "postgres_data_mount": str(settings.postgres_data_mount),
        "postgres_profile_root": str(settings.postgres_profile_root),
        "pending_init_database": settings.pending_init_database,
        "proxy_url": settings.proxy_url,
    }


def base_url():
    return load_settings().base_url


def update_env_variables(key: str, value: str):
    update_many({key: value})
