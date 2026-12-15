"""Logging setup with a redaction filter so secrets never reach log output."""
import logging
import re

_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # credentials embedded in URLs, e.g. rtsp://user:pass@host
    (re.compile(r"(?P<scheme>[a-zA-Z][a-zA-Z0-9+.-]*://)[^/\s:@]+:[^/\s@]+@"), r"\g<scheme>***:***@"),
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]+"), r"\1***"),
    (re.compile(r"(?i)(password|passwd|pwd|secret|token|api[_-]?key|authorization)(\"?\s*[:=]\s*\"?)(?!\*\*\*)(?!bearer\s)([^\s\",&]+)"), r"\1\2***"),
    # evidence share-link tokens travel in the URL path
    (re.compile(r"(/share/evidence/)[A-Za-z0-9_-]+"), r"\1***"),
    (re.compile(r"\b\d{13,19}\b"), "[REDACTED-PAN]"),  # possible card numbers
]


def redact(text: str) -> str:
    for pattern, repl in _PATTERNS:
        text = pattern.sub(repl, text)
    return text


class RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            full = record.getMessage()
        except Exception:  # pragma: no cover - malformed record, leave it alone
            return True
        cleaned = redact(full)
        if cleaned == full:
            return True
        if record.name.startswith("uvicorn.access") and isinstance(record.args, tuple):
            # uvicorn's access formatter unpacks record.args, so redact per argument
            record.args = tuple(redact(a) if isinstance(a, str) else a for a in record.args)
        else:
            record.msg = cleaned
            record.args = ()
        return True


def configure_logging(level: str = "INFO") -> None:
    root = logging.getLogger()
    root.setLevel(level)
    if not any(isinstance(f, RedactingFilter) for h in root.handlers for f in h.filters):
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        handler.addFilter(RedactingFilter())
        root.handlers = [handler]
    # httpx logs every request URL at INFO (relay calls per HLS segment); keep only warnings and errors.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    for name in ("uvicorn", "uvicorn.access", "uvicorn.error", "celery"):
        lg = logging.getLogger(name)
        lg.addFilter(RedactingFilter())
