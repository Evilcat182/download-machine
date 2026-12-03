"""Runtime state that must survive restarts (not settings), DATA_DIR/state.json.

Used to remember which finished JDownloader packages were already handed to
the organizer, so a restart doesn't organize everything in the list again,
and which JDownloader defaults were already applied once.
"""
import json
import os
import threading

from dm import settings

STATE_FILE = settings.DATA_DIR / "state.json"
MAX_PROCESSED = 1000

_lock = threading.Lock()
_state: dict = {"processed": []}


def _load():
    try:
        _state.update(json.loads(STATE_FILE.read_text()))
    except (OSError, ValueError):
        pass


def _save():
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_name(STATE_FILE.name + ".tmp")
    tmp.write_text(json.dumps(_state))
    os.replace(tmp, STATE_FILE)


_load()


def is_processed(key: str) -> bool:
    with _lock:
        return key in _state["processed"]


def mark_processed(key: str):
    with _lock:
        if key in _state["processed"]:
            return
        _state["processed"].append(key)
        del _state["processed"][:-MAX_PROCESSED]
        _save()


def get(key: str, default=None):
    with _lock:
        return json.loads(json.dumps(_state.get(key, default)))


def put(key: str, value):
    with _lock:
        _state[key] = value
        _save()
