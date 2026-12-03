"""Event connection to JDownloader.

Instead of polling, Download Machine subscribes to JDownloader's events and
long-polls them (events/listen returns as soon as something happens).
Handlers register for a publisher and event id prefix; on every (re)connect
the on_connect hooks run once to catch up with what happened while the app or
JDownloader was down. When JDownloader restarts, the subscription is gone,
listen() fails and the session subscribes again.
"""
import threading
import time

from dm import bus
from dm.jd import api
from dm.jd.api import JdError
from dm.log import Logger

log = Logger("[JDownloader]")

SUBSCRIPTIONS = ["downloads.*", "downloadwatchdog.*", "linkcollector.*", "linkcrawler.*", "dialogs.*"]
RETRY_SECONDS = 5

ready = threading.Event()   # set while connected and subscribed
_handlers: list[tuple[str, str, object]] = []
_connect_hooks: list = []


def on(publisher: str, eventid_prefix: str, fn):
    """fn(event) for events of `publisher` whose id starts with the prefix.
    Runs in the session thread: keep it short (trigger a Throttle)."""
    _handlers.append((publisher, eventid_prefix, fn))


def on_connect(fn):
    """fn() after every (re)connect to JDownloader."""
    _connect_hooks.append(fn)


def _dispatch(event: dict):
    publisher, eventid = event.get("publisher", ""), event.get("eventid", "")
    for pub, prefix, fn in _handlers:
        if pub == publisher and eventid.startswith(prefix):
            try:
                fn(event)
            except Exception as exc:
                log.error(f"Event handler for {publisher}.{eventid} failed: {exc}")


def _set_ready(value: bool):
    if value == ready.is_set():
        return
    ready.set() if value else ready.clear()
    bus.publish("jd", {"ready": value})


def run():
    announced_wait = False
    while True:
        if not api.is_ready():
            _set_ready(False)
            if not announced_wait:
                log.info("Waiting for JDownloader (starts once the VPN is connected)")
                announced_wait = True
            time.sleep(RETRY_SECONDS)
            continue
        try:
            sid = api.subscribe(SUBSCRIPTIONS)
        except JdError as exc:
            log.debug(f"Subscribing to events failed: {exc}")
            time.sleep(RETRY_SECONDS)
            continue
        announced_wait = False
        _set_ready(True)
        log.info("Connected, listening to JDownloader's events")
        for hook in _connect_hooks:
            try:
                hook()
            except Exception as exc:
                log.error(f"Catching up after connect failed: {exc}")
        while True:
            try:
                events = api.listen(sid)
            except JdError as exc:
                log.warning(f"Lost the connection to JDownloader ({exc}), reconnecting")
                break
            for event in events:
                _dispatch(event)
        _set_ready(False)
