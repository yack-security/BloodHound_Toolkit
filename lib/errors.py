class ToolkitError(Exception):
    """Base exception for expected toolkit failures."""


class ConfigError(ToolkitError):
    """Raised when local configuration is missing or invalid."""


class CommandError(ToolkitError):
    """Raised when a Docker Compose or local command fails."""


class ApiError(ToolkitError):
    """Raised when BloodHound returns an unexpected response."""

    def __init__(self, method, path, status_code=None, message=""):
        self.method = method
        self.path = path
        self.status_code = status_code
        self.message = message or "BloodHound API request failed"
        status = f" HTTP {status_code}" if status_code is not None else ""
        super().__init__(f"{method.upper()} {path}:{status} {self.message}".strip())
