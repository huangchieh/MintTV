"""Logging setup and URL/token sanitising helpers."""

from __future__ import annotations

import logging
import re
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

_SENSITIVE_NAMES = (
    "token",
    "access_token",
    "access-token",
    "auth",
    "auth_key",
    "authkey",
    "authorization",
    "key",
    "api_key",
    "apikey",
    "sign",
    "signature",
    "sig",
    "password",
    "passwd",
    "pass",
    "secret",
    "session",
    "user_session_id",
    "wmsauthsign",
    "stb",
    "uid",
    "uuid",
)

_PARAM_PATTERN = re.compile(
    r"(?i)((?:^|[?&;\s\"'])(?:" + "|".join(re.escape(n) for n in _SENSITIVE_NAMES) + r")=)[^&\s\"'<>]+"
)
_BEARER_PATTERN = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/-]+=*")


def sanitize_url(url: str) -> str:
    """Log only the origin because credentials can appear in any URL path."""
    if not isinstance(url, str) or not url:
        return ""
    try:
        parts = urlsplit(url)
    except ValueError:
        return "<invalid-url>"
    host = parts.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    netloc = host
    try:
        port = parts.port
    except ValueError:
        port = None
    if port:
        netloc = f"{host}:{port}"
    return urlunsplit((parts.scheme, netloc, "", "", ""))


def redact_tokens(text: str) -> str:
    """Mask common token patterns in arbitrary log text."""
    if not text:
        return ""
    cleaned = _BEARER_PATTERN.sub(r"\1***", text)
    cleaned = _PARAM_PATTERN.sub(r"\1***", cleaned)
    return cleaned


def safe_text(text: object, limit: int = 300) -> str:
    """Sanitise arbitrary text (possibly containing URLs or errors) for logs."""
    value = redact_tokens(str(text))
    value = re.sub(r"https?://[^\s\"'<>]+", lambda m: sanitize_url(m.group(0)), value)
    if len(value) > limit:
        value = value[:limit] + "…"
    return value


def setup_logger(state_dir: Path, *, verbose: bool = False) -> logging.Logger:
    """Configure the application logger writing to state_dir/minttv.log."""
    state_dir.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("minttv")
    logger.setLevel(logging.DEBUG if verbose else logging.INFO)
    logger.propagate = False
    # Avoid duplicate handlers if setup_logger is called more than once.
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        try:
            handler.close()
        except Exception:
            pass
    formatter = logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    log_path = state_dir / "minttv.log"
    try:
        file_handler = RotatingFileHandler(
            log_path, maxBytes=1_000_000, backupCount=3, encoding="utf-8"
        )
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)
    except OSError:
        # Logging must never prevent the player from starting.
        pass
    if sys.stderr is not None:
        console = logging.StreamHandler(sys.stderr)
        console.setFormatter(formatter)
        console.setLevel(logging.DEBUG if verbose else logging.WARNING)
        logger.addHandler(console)
    logger.info("Logging to %s", log_path)
    return logger


def install_excepthook(logger: logging.Logger) -> None:
    """Write uncaught exceptions to the log and console, never to the UI."""

    def _hook(exc_type, exc_value, exc_tb):  # type: ignore[no-untyped-def]
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_tb)
            return
        logger.critical(
            "Uncaught exception", exc_info=(exc_type, exc_value, exc_tb)
        )

    sys.excepthook = _hook
