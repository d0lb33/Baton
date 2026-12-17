"""Shared Outlook Hx client for Python, CLI and MCP callers."""

__version__ = "1.0.0b5"


class MailError(Exception):
    """An error safe to report without exposing credentials or mail."""

    def __init__(self, message, *, code="mail_error"):
        super().__init__(message)
        self.code = code

    def as_dict(self):
        return {"error": self.code, "message": str(self)}
