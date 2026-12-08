"""Exceptions the CLI turns into short messages."""


class ConfigError(Exception):
    """Missing key, bad flag, or a file the command cannot use."""


class GrokError(Exception):
    """The xAI API failed or returned something we could not use."""


class GrokParseError(GrokError):
    """The model response was not the JSON object we asked for."""


class SourceError(Exception):
    """One feed or channel failed. The rest of the brief still runs."""


class EditorAbort(Exception):
    """The editor exited without a post we should publish."""


class XApiError(GrokError):
    """An X API call returned an error status."""

    def __init__(self, message: str, status: int = 0, detail: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.detail = detail
