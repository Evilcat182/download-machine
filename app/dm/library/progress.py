"""Copy progress of running organize jobs, pushed live to the dashboard."""
import threading
import time

from dm import bus

_lock = threading.Lock()
_jobs: dict[str, dict] = {}
_last_publish = 0.0
PUBLISH_EVERY = 0.5  # seconds


def _snapshot() -> list[dict]:
    jobs = []
    for path, job in _jobs.items():
        total = job["total_bytes"]
        percent = round(min(100.0, job["copied_bytes"] / total * 100), 1) if total > 0 else 100.0
        jobs.append({"path": path, "percent": percent, **job})
    return jobs


def _publish(force: bool = False):
    global _last_publish
    now = time.monotonic()
    if not force and now - _last_publish < PUBLISH_EVERY:
        return
    _last_publish = now
    bus.publish("progress", {"jobs": _snapshot()})


def start(path: str, name: str, total_bytes: int):
    with _lock:
        _jobs[path] = {"name": name, "total_bytes": total_bytes, "copied_bytes": 0}
        _publish(force=True)


def advance(path: str, n: int):
    with _lock:
        if path in _jobs:
            _jobs[path]["copied_bytes"] += n
            _publish()


def finish(path: str):
    with _lock:
        _jobs.pop(path, None)
        _publish(force=True)


def jobs() -> list[dict]:
    with _lock:
        return _snapshot()
