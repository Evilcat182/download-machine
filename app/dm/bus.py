"""In-app event bus: pushes live updates (log lines, downloads, copy progress,
stack and JDownloader state) to the browsers connected to /api/events."""
import json
import queue
import threading

_lock = threading.Lock()
_subscribers: set[queue.Queue] = set()
_last: dict[str, object] = {}  # last value per topic, replayed to new subscribers
REPLAY = {"downloads", "progress", "stack", "jd", "vpn", "grabber", "toggles", "plex", "library", "metadata", "encode"}


def subscribe() -> queue.Queue:
    q: queue.Queue = queue.Queue(maxsize=500)
    with _lock:
        _subscribers.add(q)
        for topic, data in _last.items():
            q.put_nowait((topic, data))
    return q


def unsubscribe(q: queue.Queue):
    with _lock:
        _subscribers.discard(q)


def has_subscribers() -> bool:
    return bool(_subscribers)


def publish(topic: str, data):
    with _lock:
        if topic in REPLAY:
            _last[topic] = data
        subscribers = list(_subscribers)
    for q in subscribers:
        try:
            q.put_nowait((topic, data))
        except queue.Full:  # a stalled browser tab, drop instead of blocking
            pass


def sse(topic: str, data) -> str:
    return f"event: {topic}\ndata: {json.dumps(data)}\n\n"
