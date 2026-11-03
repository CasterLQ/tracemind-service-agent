"""Public, credential-free application errors."""


class AppError(Exception):
    """Carry a stable public error without exposing dependency exceptions."""

    def __init__(self, code: str, message: str, status: int = 503) -> None:
        """Construct a safe public error."""
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
