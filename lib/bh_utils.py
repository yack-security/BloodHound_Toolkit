"""Compatibility helpers backed by the checked API client."""

from dataclasses import replace

from lib.client import BloodHoundClient
from lib.client import Credentials as Credentials
from lib.config import load_env_variables, load_settings
from lib.errors import ToolkitError

do_proxy = False
proxy_url = "http://127.0.0.1:8181"
env = load_env_variables()


def _client():
    settings = load_settings()
    if do_proxy:
        settings = replace(settings, proxy_url=proxy_url)
    return BloodHoundClient(settings)


def _request(method: str, path: str, full_url: str = None, body: bytes = None):
    del full_url  # The checked client always uses the configured BloodHound origin.
    return _client().request(method, path, data=body, expected=None)


def pass_request(method, endpoint, body=None):
    client = _client()
    if isinstance(body, (bytes, bytearray)):
        return client.request(method, endpoint, data=bytes(body), expected=None)
    if body is not None:
        return client.request(method, endpoint, json_body=body, expected=None)
    return client.request(method, endpoint, expected=None)


def verify_access():
    try:
        pass_request("GET", "/api/v2/self")
        return True
    except ToolkitError:
        return False
