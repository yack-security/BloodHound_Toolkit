from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import json
import time
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from email.utils import parsedate_to_datetime

import requests

from lib.config import Settings
from lib.errors import ApiError, ConfigError

HTTP_NO_CONTENT = 204
HTTP_TOO_MANY_REQUESTS = 429
MAX_RATE_LIMIT_RETRIES = 2


@dataclass(frozen=True)
class Credentials:
    token_id: str
    token_key: str


class BloodHoundClient:
    def __init__(
        self,
        settings: Settings,
        session: requests.Session | None = None,
        connect_timeout: float = 5,
        read_timeout: float = 60,
    ):
        self.settings = settings
        self.session = session or requests.Session()
        self.timeout = (connect_timeout, read_timeout)

    def with_credentials(self, token_id: str, token_key: str) -> BloodHoundClient:
        from dataclasses import replace

        return BloodHoundClient(
            replace(self.settings, token_id=token_id, token_key=token_key),
            session=self.session,
            connect_timeout=self.timeout[0],
            read_timeout=self.timeout[1],
        )

    def _signed_headers(self, method: str, path: str, body: bytes) -> dict[str, str]:
        token_id = self.settings.token_id
        token_key = self.settings.token_key
        if not token_id or not token_key:
            raise ConfigError(
                "BHE_TOKEN_ID and BHE_TOKEN_KEY are required for this operation"
            )

        timestamp = (
            dt.datetime.now(dt.timezone.utc)
            .isoformat(timespec="seconds")
            .replace("+00:00", "Z")
        )
        digest = hmac.new(token_key.encode(), digestmod=hashlib.sha256)
        digest.update(f"{method.upper()}{path}".encode())
        digest = hmac.new(digest.digest(), digestmod=hashlib.sha256)
        digest.update(timestamp[:13].encode())
        digest = hmac.new(digest.digest(), digestmod=hashlib.sha256)
        digest.update(body)

        return {
            "Authorization": f"bhesignature {token_id}",
            "RequestDate": timestamp,
            "Signature": base64.b64encode(digest.digest()).decode(),
        }

    @staticmethod
    def _retry_after(response: requests.Response) -> float:
        value = response.headers.get("Retry-After", "1")
        try:
            return max(0, min(float(value), 30))
        except ValueError:
            try:
                retry_at = parsedate_to_datetime(value)
                now = dt.datetime.now(retry_at.tzinfo or dt.timezone.utc)
                return max(0, min((retry_at - now).total_seconds(), 30))
            except (TypeError, ValueError):
                return 1

    @staticmethod
    def _error_message(response: requests.Response) -> str:
        try:
            payload = response.json()
        except ValueError:
            return response.text.strip() or response.reason
        errors = payload.get("errors") if isinstance(payload, dict) else None
        if isinstance(errors, list):
            messages = [
                str(item.get("message", item)) if isinstance(item, dict) else str(item)
                for item in errors
            ]
            return "; ".join(messages)
        return str(payload)

    def request(  # noqa: PLR0913 - mirrors the small subset of requests we expose
        self,
        method: str,
        path: str,
        *,
        json_body=None,
        data: bytes | None = None,
        headers: Mapping[str, str] | None = None,
        expected: Collection[int] | None = (200,),
        auth: str = "signed",
        bearer_token: str | None = None,
        timeout: tuple[float, float] | None = None,
    ) -> requests.Response:
        if json_body is not None and data is not None:
            raise ValueError("Use json_body or data, not both")

        body = data
        request_headers = {"User-Agent": "bloodhound-toolkit/1"}
        if json_body is not None:
            body = json.dumps(
                json_body, separators=(",", ":"), ensure_ascii=False
            ).encode()
            request_headers["Content-Type"] = "application/json"
        body = body or b""

        if auth == "signed":
            request_headers.update(self._signed_headers(method, path, body))
        elif auth == "bearer":
            if not bearer_token:
                raise ConfigError("A bearer token is required for this operation")
            request_headers["Authorization"] = f"Bearer {bearer_token}"
        elif auth != "none":
            raise ValueError(f"Unsupported authentication mode: {auth}")
        if headers:
            request_headers.update(headers)

        attempts = 0
        while True:
            try:
                request_arguments = dict(
                    method=method.upper(),
                    url=f"{self.settings.base_url}{path}",
                    headers=request_headers,
                    data=body if body else None,
                    timeout=timeout or self.timeout,
                )
                if self.settings.proxy_url:
                    request_arguments["proxies"] = {
                        "http": self.settings.proxy_url,
                        "https": self.settings.proxy_url,
                    }
                response = self.session.request(**request_arguments)
            except requests.RequestException as exc:
                raise ApiError(method, path, message=str(exc)) from exc

            if (
                response.status_code == HTTP_TOO_MANY_REQUESTS
                and method.upper() in {"GET", "PUT", "DELETE"}
                and attempts < MAX_RATE_LIMIT_RETRIES
            ):
                attempts += 1
                time.sleep(self._retry_after(response))
                continue
            break

        if expected is not None and response.status_code not in set(expected):
            raise ApiError(
                method, path, response.status_code, self._error_message(response)
            )
        return response

    @staticmethod
    def response_json(response: requests.Response):
        try:
            return response.json()
        except ValueError as exc:
            request = getattr(response, "request", None)
            raise ApiError(
                getattr(request, "method", "UNKNOWN"),
                getattr(request, "path_url", "<response>"),
                response.status_code,
                "Invalid JSON response",
            ) from exc

    def get_json(self, path: str, *, expected=(200,)):
        return self.response_json(self.request("GET", path, expected=expected))

    def post_json(
        self, path: str, body, *, expected=(200,), auth="signed", bearer_token=None
    ):
        response = self.request(
            "POST",
            path,
            json_body=body,
            expected=expected,
            auth=auth,
            bearer_token=bearer_token,
        )
        return (
            None
            if response.status_code == HTTP_NO_CONTENT or not response.content
            else self.response_json(response)
        )

    def put_json(
        self, path: str, body, *, expected=(200,), auth="signed", bearer_token=None
    ):
        response = self.request(
            "PUT",
            path,
            json_body=body,
            expected=expected,
            auth=auth,
            bearer_token=bearer_token,
        )
        return (
            None
            if response.status_code == HTTP_NO_CONTENT or not response.content
            else self.response_json(response)
        )
