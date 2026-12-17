"""Shared Outlook Hx client for Python, CLI and MCP callers."""

__version__ = "1.1.0b2"

# Shared first-use default for interactive setup in the CLI and Mac app.
OUTLOOK_CLIENT_ID = "d3590ed6-52b3-4102-aeff-aad2292ab01c"


class MailError(Exception):
    """An error safe to report without exposing credentials or mail."""

    def __init__(self, message, *, code="mail_error"):
        super().__init__(message)
        self.code = code

    def as_dict(self):
        return {"error": self.code, "message": str(self)}
