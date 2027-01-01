"""Operation failures that are safe for callers to classify."""


class InvalidRequestError(ValueError):
    """A command-level validation failure before any requests are sent."""


class RejectedError(Exception):
    """Explicit API rejection, without echoing arbitrary server text."""


class UnsupportedError(ValueError):
    """A valid intent cannot be expressed by one native exchange operation."""

    def __init__(self, message: str, *, capability: str | None = None):
        super().__init__(message)
        self.capability = capability
