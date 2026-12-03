"""Move new link grabber packages to the download list (toggle "linkgrabber").

Event based: runs when the link crawler finishes or the link grabber changes.
A package is started once no crawler is running and JDownloader has checked
its links' availability (or after CHECK_WAIT seconds if it never does).
"""
import threading
import time

from dm import settings
from dm.jd import api, session
from dm.jd.api import JdError
from dm.log import Logger
from dm.notify import notify
from dm.util import Throttle

log = Logger("[Autostart]")

DUMMY_HOSTS = {"linkcrawlerretry"}  # placeholder links, e.g. a crawler blocked by Cloudflare
CHECK_WAIT = 15                     # seconds to wait for JDownloader's availability check

_crawlers: set = set()          # running crawler ids (linkcrawler STARTED/STOPPED/FINISHED)
_first_seen: dict[int, float] = {}
_handled: set[int] = set()       # started or skipped, the link grabber is transient


def _skip_reason(pkg: dict) -> str | None:
    if {h.lower() for h in pkg.get("hosts") or []} & DUMMY_HOSTS:
        return "placeholder link (the crawler could not resolve it)"
    if pkg.get("offlineCount", 0):
        return f"{pkg['offlineCount']} link(s) offline"
    if not pkg.get("bytesTotal") and not pkg.get("onlineCount"):
        return "no online link with a known size"
    return None


def check():
    if not settings.toggle("linkgrabber").is_set() or _crawlers:
        return
    try:
        packages = api.grabber_packages()
    except JdError as exc:
        log.debug(f"Reading the link grabber failed: {exc}")
        return
    now = time.monotonic()
    waiting = started = False
    for pkg in packages:
        uid, name = pkg.get("uuid"), pkg.get("name", "?")
        if uid in _handled:
            continue
        first = _first_seen.setdefault(uid, now)
        unchecked = pkg.get("unknownCount", 0) + pkg.get("tempUnknownCount", 0)
        if unchecked and now - first < CHECK_WAIT:
            waiting = True  # JDownloader is still checking, its events trigger again
            continue
        _handled.add(uid)
        reason = _skip_reason(pkg)
        if reason:
            notify("warning", f"Not started: {name}", reason.capitalize(), "[Autostart]")
            continue
        try:
            api.move_to_downloads([uid])
            log.info(f"Moved to the download list: {name}")
            started = True
        except JdError as exc:
            notify("error", f"Not started: {name}", f"Moving it to the download list failed: {exc}", "[Autostart]")
    # "Start downloads automatically" also starts them, the controller may be stopped
    if started:
        try:
            if api.controller_state() != "RUNNING":
                api.start()
                log.info("Downloads started")
        except JdError as exc:
            log.error(f"Starting the downloads failed: {exc}")
    # Forget packages that left the link grabber
    present = {pkg.get("uuid") for pkg in packages}
    _handled.intersection_update(present)
    for uid in list(_first_seen):
        if uid not in present:
            del _first_seen[uid]
    if waiting:  # in case no further event arrives
        t = threading.Timer(CHECK_WAIT, throttle.trigger)
        t.daemon = True
        t.start()


throttle = Throttle(check, 2, "Autostart")


def _crawler(event: dict):
    crawler = (event.get("eventdata") or {}).get("crawlerId")
    if event.get("eventid") == "STARTED":
        _crawlers.add(crawler)
    else:
        _crawlers.discard(crawler)
        throttle.trigger()


def setup():
    session.on("linkcrawler", "", _crawler)
    session.on("linkcollector", "", lambda e: throttle.trigger())
    session.on_connect(lambda: (_crawlers.clear(), throttle.trigger()))
