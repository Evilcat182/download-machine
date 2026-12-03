"""Small shared helpers."""
import threading

from dm.log import Logger


class Throttle:
    """Run fn at most once per `delay` seconds, shortly after the first trigger.

    JDownloader sends bursts of events (one per link and field); handlers
    trigger() on every event and the work runs once for the whole burst.
    Runs never overlap; a trigger during a run schedules one more run."""

    def __init__(self, fn, delay: float, name: str):
        self.fn, self.delay, self.name = fn, delay, name
        self._pending = False
        self._lock = threading.Lock()
        self._run_lock = threading.Lock()
        self._log = Logger(f"[{name}]")

    def trigger(self):
        with self._lock:
            if self._pending:
                return
            self._pending = True
        t = threading.Timer(self.delay, self._run)
        t.daemon = True
        t.start()

    def _run(self):
        with self._run_lock:
            with self._lock:
                self._pending = False
            try:
                self.fn()
            except Exception as exc:  # keep the app running, show what went wrong
                self._log.error(f"{exc.__class__.__name__}: {exc}")


def start_thread(target, name: str, *args) -> threading.Thread:
    t = threading.Thread(target=target, args=args, daemon=True, name=name)
    t.start()
    return t
