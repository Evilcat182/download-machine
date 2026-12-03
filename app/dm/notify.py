"""Notifications: important events shown as pop-ups and in the bell list of
every page (organized, organizer error, download finished, VPN problems …).

The last MAX_ITEMS are kept in DATA_DIR/notifications.json, so they survive
restarts, and pushed live over /api/events ("notify"; "notifications" when
the list was cleared). Ids keep growing across restarts (based on the time),
so an open page never mistakes a new notification for one it already has.
Each notification is also written to the log."""
import json
import os
import threading
import time
from collections import deque
from datetime import datetime

from dm import bus, settings
from dm.log import log

MAX_ITEMS = 100
LEVELS = ("success", "info", "warning", "error")
FILE = settings.DATA_DIR / "notifications.json"

_lock = threading.Lock()
_items: deque = deque(maxlen=MAX_ITEMS)
_last_id = 0


def _load():
    global _last_id
    try:
        saved = json.loads(FILE.read_text())
        _items.extend(saved.get("items", [])[-MAX_ITEMS:])
        _last_id = int(saved.get("last_id", 0))
    except (OSError, ValueError, TypeError):
        pass


def _save():
    try:
        tmp = FILE.with_name(FILE.name + ".tmp")
        tmp.write_text(json.dumps({"last_id": _last_id, "items": list(_items)}))
        os.replace(tmp, FILE)
    except OSError:
        pass


_load()


def notify(level: str, title: str, message: str = "", prefix: str = "[Notify]"):
    """level: success, info, warning or error."""
    global _last_id
    level = level if level in LEVELS else "info"
    with _lock:
        _last_id = max(_last_id + 1, int(time.time() * 1000))
        item = {"id": _last_id, "time": datetime.now().isoformat(timespec="seconds"),
                "level": level, "title": title, "message": message}
        _items.append(item)
        _save()
    log(f"{title}{': ' + message if message else ''}", prefix, level)
    bus.publish("notify", item)


def items(after: int = 0) -> list[dict]:
    with _lock:
        return [i for i in _items if i["id"] > after]


def clear():
    with _lock:
        _items.clear()
        _save()
    bus.publish("notifications", {"cleared": True})
