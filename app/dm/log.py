"""Logging: stdout (journald) plus a ring buffer the web UI reads live.

The buffer holds the app's own lines (source "app") and the containers' lines
(source = service name, collected by dm.containerlogs and not printed again,
Docker keeps them anyway)."""
import threading
from collections import deque
from datetime import datetime

_COLORS = {"debug": "\033[90m", "warning": "\033[33m", "error": "\033[31m", "success": "\033[32m"}
_RESET = "\033[0m"

_lock = threading.Lock()
_buffer: deque = deque(maxlen=3000)
_counter = 0
_debug = False
_listeners: list = []  # callables(entry), e.g. the live event bus


def set_debug(enabled: bool):
    global _debug
    _debug = enabled


def is_debug() -> bool:
    return _debug


def add_listener(fn):
    _listeners.append(fn)


def log(message: str, prefix: str = "", level: str = "info"):
    """level: debug, info, success, warning, error. Debug lines are only
    printed and shown with the debug setting on."""
    entry = _add("app", prefix, message, level)
    if level == "debug" and not _debug:
        return
    p = f"{prefix} " if prefix else ""
    text = f"{p}ERROR: {message}" if level == "error" else f"{p}{message}"
    color = _COLORS.get(level)
    print(f"{color}{text}{_RESET}" if color else text, flush=True)
    _notify(entry)


def _add(source: str, prefix: str, message: str, level: str) -> dict:
    global _counter
    with _lock:
        _counter += 1
        entry = {"id": _counter, "ts": datetime.now().strftime("%H:%M:%S"), "source": source,
                 "type": level, "prefix": prefix, "message": message}
        _buffer.append(entry)
    return entry


def _notify(entry: dict):
    for fn in _listeners:
        try:
            fn(entry)
        except Exception:
            pass


def external(source: str, message: str, level: str = "info"):
    """A container's log line: into the live log, not printed again."""
    entry = _add(source, "", message, level)
    if level != "debug" or _debug:
        _notify(entry)


def entries(after: int = 0) -> list[dict]:
    with _lock:
        return [e for e in _buffer if e["id"] > after and (e["type"] != "debug" or _debug)]


class Logger:
    """Bound prefix: `log = Logger("[VPN]"); log.warning("...")`."""

    def __init__(self, prefix: str):
        self.prefix = prefix

    def __call__(self, message: str, level: str = "info"):
        log(message, self.prefix, level)

    def debug(self, message: str):
        log(message, self.prefix, "debug")

    def info(self, message: str):
        log(message, self.prefix, "info")

    def success(self, message: str):
        log(message, self.prefix, "success")

    def warning(self, message: str):
        log(message, self.prefix, "warning")

    def error(self, message: str):
        log(message, self.prefix, "error")
