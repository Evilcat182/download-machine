"""Hand finished downloads on: to the encoder (toggle "encode"), then to the
organizer (toggle "downloads"); audio-only downloads are converted to MP3.

Event based: runs when a package or link finishes or its extraction status
changes. A package counts as finished when it and all its links report
"Finished" or "Extraction OK". Handled packages are remembered on disk
(dm.state), so a restart doesn't organize the whole list again.
"""
from pathlib import Path

from dm import settings, state
from dm.encode import audio, jobs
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
    organize = settings.toggle("downloads").is_set()
    encode = settings.toggle("encode").is_set()
    if not (organize or encode or settings.get("audio_mp3")):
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
        path = api.to_host(pkg.get("saveTo"))
        if not path or not Path(path).is_dir():
            state.mark_processed(key)
            notify("warning", f"Download finished: {name}", f"but its folder '{path}' doesn't exist", "[Finished]")
            continue
        if _handle(Path(path), name, organize, encode):
            state.mark_processed(key)


def _handle(path: Path, name: str, organize: bool, encode: bool) -> bool:
    """Pass a finished download on. False if nothing is switched on for it
    (it is caught up with when the toggle is switched on)."""
    if not organizer.has_video(path):  # e.g. a YouTube audio download
        if settings.get("audio_mp3") and audio.audio_files(path):
            notify("info", f"Download finished: {name}", "Converting to MP3…", "[Finished]")
            audio.submit(path, name)
        elif organize:
            notify("success", f"Download finished: {name}", "No video in it, so it can't be organized", "[Finished]")
        else:
            return False
        return True
    if encode:
        outcome = jobs.submit(path, after="organize")  # organized once encoded, if "downloads" is on then
        if outcome == "queued":
            notify("info", f"Download finished: {name}",
                   "Encoding…" if jobs.any_online() else "Waiting for the encoder (desktop offline)", "[Finished]")
            return True
        if outcome == "offline":
            notify("info", f"Not encoded: {name}", "No encoder online (Settings → Encoding: skip when offline)",
                   "[Finished]")
    if not organize:
        return encode
    notify("info", f"Download finished: {name}", "Organizing…", "[Finished]")
    organizer.submit(path)
    return True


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
