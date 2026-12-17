import logging
import re

# Redact anything that looks like a credential before it is logged.
_REDACT = re.compile(
    r"(?i)(authorization|bearer|access_token|refresh_token|client_secret|password|api[_-]?key|x-webhook-secret)"
    r"([\"'=:\s]+)([^\s\"',&]+)"
)


class RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        redacted = _REDACT.sub(r"\1\2[REDACTED]", msg)
        if redacted != msg:
            record.msg, record.args = redacted, ()
        return True


_QUERY_SECRET = re.compile(r"(?i)([?&](?:code|state)=)[^&\s]+")


class AccessLogQueryFilter(logging.Filter):
    """Hide the OAuth `code` and `state` query values in uvicorn's access log."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) >= 3 and isinstance(args[2], str):
            record.args = args[:2] + (_QUERY_SECRET.sub(r"\1[REDACTED]", args[2]),) + args[3:]
        return True


def configure_logging() -> None:
    logging.getLogger("uvicorn.access").addFilter(AccessLogQueryFilter())
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    handler.addFilter(RedactingFilter())
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(logging.INFO)
    # httpx logs full URLs, which can include OAuth codes.
    logging.getLogger("httpx").setLevel(logging.WARNING)
