"""Hand finished downloads to the organizer (toggle "downloads").

Event based: runs when a package or link finishes or its extraction status
changes. A package counts as finished when it and all its links report
"Finished" or "Extraction OK". Handled packages are remembered on disk
(dm.state), so a restart doesn't organize the whole list again.
"""
from pathlib import Path

from dm import settings, state
from dm.jd import api, session
from dm.jd.api import JdError
from dm.library import organizer
from dm.log import Logger
from dm.notify import notify
from dm.util import Throttle

log = Logger("[Finished]")

_PACKAGE_FIELDS = {"finished": True, "status": True, "saveTo": True}


def status_ok(status: str | None) -> bool:
    return bool(status) and (status == "Finished" or status.startswith("Extraction OK"))


def check():
    if not settings.toggle("downloads").is_set():
        return
    try:
        packages = api.packages(_PACKAGE_FIELDS)
    except JdError as exc:
        log.debug(f"Reading the download list failed: {exc}")
        return
    for pkg in packages:
        uid, name = pkg.get("uuid"), pkg.get("name", "?")
        key = f"{uid}:{pkg.get('saveTo')}"
        if not status_ok(pkg.get("status")) or state.is_processed(key):
            continue
        try:
            links = api.links([uid])
        except JdError:
            continue
        if not links or not all(status_ok(link.get("status")) for link in links):
            continue  # e.g. extraction of another archive still running
        state.mark_processed(key)
        path = api.to_host(pkg.get("saveTo"))
        if not path or not Path(path).is_dir():
            notify("warning", f"Download finished: {name}", f"but its folder '{path}' doesn't exist", "[Finished]")
            continue
        if not organizer.has_video(Path(path)):  # e.g. a YouTube audio download
            notify("success", f"Download finished: {name}", "No video in it, it stays in the downloads folder", "[Finished]")
            continue
        notify("info", f"Download finished: {name}", "Organizing…", "[Finished]")
        organizer.submit(path)


throttle = Throttle(check, 3, "Finished")

_TRIGGERS = ("PACKAGE_UPDATE.finished", "PACKAGE_UPDATE.status", "LINK_UPDATE.finished",
             "LINK_UPDATE.extractionStatus", "LINK_UPDATE.status")


def _on_download_event(event: dict):
    if event.get("eventid", "") in _TRIGGERS:
        throttle.trigger()


def setup():
    session.on("downloads", "", _on_download_event)
    session.on("downloadwatchdog", "STOPPED", lambda e: throttle.trigger())
    session.on_connect(throttle.trigger)
