from __future__ import annotations

import secrets
import string
from contextlib import suppress
from dataclasses import dataclass

from lib.client import BloodHoundClient, Credentials
from lib.compose import ComposeManager
from lib.config import Settings, update_many
from lib.errors import ApiError, CommandError, ToolkitError


@dataclass(frozen=True)
class LoginResult:
    user_id: str
    session_token: str
    auth_expired: bool


@dataclass(frozen=True)
class ApiToken:
    id: str
    key: str
    name: str


def generate_password(length: int = 20) -> str:
    alphabet = string.ascii_letters + string.digits + "!@#$%^&*()-_=+"
    while True:
        value = "".join(secrets.choice(alphabet) for _ in range(length))
        if (
            any(char.islower() for char in value)
            and any(char.isupper() for char in value)
            and any(char.isdigit() for char in value)
            and any(char in string.punctuation for char in value)
        ):
            return value


class AuthManager:
    def __init__(
        self, settings: Settings, client: BloodHoundClient, compose: ComposeManager
    ):
        self.settings = settings
        self.client = client
        self.compose = compose

    def _initial_password(self) -> str:
        try:
            return self.compose.retrieve_initial_password()
        except CommandError as exc:
            workspace = self.settings.neo4j_database_name
            if self.settings.pending_init_database == workspace:
                raise ToolkitError(
                    f"Workspace {workspace!r} still requires initialization, but "
                    "its generated initial password is no longer available in the "
                    "current BloodHound logs"
                ) from exc
            raise ToolkitError(
                f"No working credentials were found for workspace {workspace!r}, "
                "and its initial password is not available in the current "
                "BloodHound logs"
            ) from exc

    def _complete_initialization(self, credentials: Credentials) -> Credentials:
        if (
            self.settings.pending_init_database
            == self.settings.neo4j_database_name
        ):
            update_many(
                {"BHTK_PENDING_INIT_DATABASE": ""}, self.settings.env_path
            )
        return credentials

    def verify_signed_access(self, client: BloodHoundClient | None = None) -> bool:
        try:
            (client or self.client).request("GET", "/api/v2/self", expected=(200,))
            return True
        except ToolkitError:
            return False

    def login_with(self, username: str, password: str) -> LoginResult:
        payload = self.client.post_json(
            "/api/v2/login",
            {
                "login_method": "secret",
                "username": username,
                "secret": password,
            },
            expected=(200,),
            auth="none",
        )
        data = payload.get("data", {}) if isinstance(payload, dict) else {}
        try:
            return LoginResult(
                user_id=str(data["user_id"]),
                session_token=str(data["session_token"]),
                auth_expired=bool(data.get("auth_expired")),
            )
        except KeyError as exc:
            raise ApiError(
                "POST",
                "/api/v2/login",
                200,
                "Login response is missing required fields",
            ) from exc

    def login(self, password: str) -> LoginResult:
        return self.login_with(self.settings.username, password)

    def _try_login(self, password: str | None) -> LoginResult | None:
        if not password:
            return None
        try:
            return self.login(password)
        except ApiError as exc:
            if exc.status_code in {400, 401, 403}:
                return None
            raise

    def _set_secret(
        self,
        user_id: str,
        new: str,
        *,
        current: str | None = None,
        auth: str = "signed",
        bearer_token: str | None = None,
    ) -> LoginResult:
        update_many({"BHE_NEW_PASSWORD": new}, self.settings.env_path)
        body = {"needs_password_reset": False, "secret": new}
        if current is not None:
            body["current_secret"] = current
        self.client.put_json(
            f"/api/v2/bloodhound-users/{user_id}/secret",
            body,
            expected=(200,),
            auth=auth,
            bearer_token=bearer_token,
        )
        verified = self.login(new)
        update_many(
            {"BHE_PASSWORD": new, "BHE_NEW_PASSWORD": ""}, self.settings.env_path
        )
        return verified

    def _change_secret(
        self, login: LoginResult, current: str, new: str
    ) -> LoginResult:
        return self._set_secret(
            login.user_id,
            new,
            current=current,
            auth="bearer",
            bearer_token=login.session_token,
        )

    def _verify_or_recover_password(self) -> None:
        pending = self.settings.pending_password
        configured = self.settings.password

        if pending:
            if self._try_login(pending):
                update_many(
                    {"BHE_PASSWORD": pending, "BHE_NEW_PASSWORD": ""},
                    self.settings.env_path,
                )
                return
        if configured:
            configured_login = self._try_login(configured)
            if configured_login:
                if pending and pending != configured:
                    self._change_secret(configured_login, configured, pending)
                return

        initial_password = self._initial_password()
        initial_login = self._try_login(initial_password)
        if not initial_login:
            raise ToolkitError(
                "Configured and initial BloodHound passwords were rejected"
            )

        target = pending or configured
        if not target or target == initial_password:
            target = generate_password()
        self._change_secret(initial_login, initial_password, target)

    def _create_token(self, login: LoginResult, name: str = "BHTK Token") -> ApiToken:
        payload = self.client.post_json(
            "/api/v2/tokens",
            {"token_name": name, "user_id": login.user_id},
            expected=(200,),
            auth="bearer",
            bearer_token=login.session_token,
        )
        data = payload.get("data", {}) if isinstance(payload, dict) else {}
        try:
            return ApiToken(
                id=str(data["id"]), key=str(data["key"]), name=str(data["name"])
            )
        except KeyError as exc:
            raise ApiError(
                "POST",
                "/api/v2/tokens",
                200,
                "Token response is missing required fields",
            ) from exc

    def _delete_token_best_effort(self, token_id: str, session_token: str) -> None:
        with suppress(ToolkitError):
            self.client.request(
                "DELETE",
                f"/api/v2/tokens/{token_id}",
                expected=(204,),
                auth="bearer",
                bearer_token=session_token,
            )

    def persist_token(
        self, token: ApiToken, session_token: str | None = None
    ) -> Credentials:
        previous = {
            "BHE_TOKEN_ID": self.settings.token_id or "",
            "BHE_TOKEN_KEY": self.settings.token_key or "",
        }
        saved = False
        try:
            update_many(
                {"BHE_TOKEN_ID": token.id, "BHE_TOKEN_KEY": token.key},
                self.settings.env_path,
            )
            saved = True
            verified_client = self.client.with_credentials(token.id, token.key)
            if not self.verify_signed_access(verified_client):
                raise ToolkitError("The newly created API token could not be verified")
        except Exception:
            if saved:
                with suppress(Exception):
                    update_many(previous, self.settings.env_path)
            if session_token:
                self._delete_token_best_effort(token.id, session_token)
            else:
                with suppress(ToolkitError):
                    self.client.request(
                        "DELETE", f"/api/v2/tokens/{token.id}", expected=(204,)
                    )
            raise
        return Credentials(token.id, token.key)

    def authenticate(self) -> Credentials:
        if (
            self.settings.token_id
            and self.settings.token_key
            and self.verify_signed_access()
        ):
            self._verify_or_recover_password()
            return self._complete_initialization(
                Credentials(self.settings.token_id, self.settings.token_key)
            )

        login = None
        current_password = None
        credential_source = None
        candidates = (
            ("pending", self.settings.pending_password),
            ("configured", self.settings.password),
        )
        attempted = set()
        for source, password in candidates:
            if not password or password in attempted:
                continue
            attempted.add(password)
            login = self._try_login(password)
            if login:
                current_password = password
                credential_source = source
                break

        if not login:
            initial_password = self._initial_password()
            login = self._try_login(initial_password)
            if not login:
                raise ToolkitError(
                    "Configured, pending, and initial BloodHound credentials "
                    "were rejected"
                )
            current_password = initial_password
            credential_source = "initial"

        if credential_source == "initial" or login.auth_expired:
            target = self.settings.pending_password or self.settings.password
            if not target or target == current_password:
                target = generate_password()
            login = self._change_secret(login, current_password, target)
            current_password = target
        elif (
            credential_source == "pending" and self.settings.pending_password
        ):
            update_many(
                {
                    "BHE_PASSWORD": self.settings.pending_password,
                    "BHE_NEW_PASSWORD": "",
                },
                self.settings.env_path,
            )

        token = self._create_token(login)
        return self._complete_initialization(
            self.persist_token(token, login.session_token)
        )

    def create_api_key(self, name: str = "New Token from BHTK") -> ApiToken:
        self_payload = self.client.get_json("/api/v2/self")
        user_id = str(self_payload["data"]["id"])
        payload = self.client.post_json(
            "/api/v2/tokens", {"token_name": name, "user_id": user_id}, expected=(200,)
        )
        data = payload["data"]
        return ApiToken(str(data["id"]), str(data["key"]), str(data["name"]))

    def change_password(self) -> str:
        payload = self.client.get_json("/api/v2/self")
        user_id = str(payload["data"]["id"])
        current = self.settings.password
        target = self.settings.pending_password
        if not target or target == current:
            target = generate_password()
        self._set_secret(user_id, target, current=current)
        return target
