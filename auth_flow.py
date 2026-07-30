"""Compatibility entry point for earlier Python consumers."""

import os

from lib.auth import AuthManager
from lib.client import BloodHoundClient
from lib.compose import ComposeManager
from lib.config import load_settings
from lib.errors import ToolkitError

rate_limit_sleep = 0.2


def debug_print(message):
    if os.getenv("DEBUG", "").lower() == "true":
        print(message)


def authenticate():
    try:
        settings = load_settings()
        AuthManager(
            settings, BloodHoundClient(settings), ComposeManager(settings)
        ).authenticate()
        return True
    except ToolkitError as exc:
        debug_print(f"Authentication failed: {exc}")
        return False
