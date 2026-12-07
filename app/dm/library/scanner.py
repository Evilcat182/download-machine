"""The folders waiting to be sorted into the library (live "library" event).

Event based, no polling and no scan button. The list is rebuilt when
- something is created, written, moved or deleted in the downloads folder
  (inotify, all subfolders),
- JDownloader reports a change in its download list (a download finishes,
  an extraction ends, a package is added or removed),
- an organize job starts or ends.

Every folder in the downloads folder is listed, except folders JDownloader is
still downloading or extracting into, and folders with unfinished downloads
(*.part) in case JDownloader can't be asked. JDownloader's finished folders
show up right away. A folder that isn't in JDownloader's download list (copied
in from another computer or the shell) may still be being written: it is
listed greyed out as "settling" until nothing in it changed for QUIET seconds.

A folder whose files are being encoded (dm.encode.jobs) is listed as
"encoding": it can't be organized until the encoder is done or skipped.

A folder without a video file is listed as "no_video": it can't be organized,
only deleted. Each other folder shows what its name says plus what its main
video file says (resolution, codecs; see dm.library.mediainfo).
"""
import os
import threading
import time
from pathlib import Path

from dm import bus, settings
from dm.encode import jobs as encode_jobs
from dm.jd import api as jd, session
from dm.jd.api import JdError
from dm.library import catalog, mediainfo, metadata, names, organizer
from dm.log import Logger
from dm.util import Throttle

log = Logger("[Scanner]")

QUIET = 20  # seconds without a change before a folder counts as complete

_items: list[dict] | None = None
_lock = threading.Lock()
_recheck: threading.Timer | None = None


def _last_change(folder: Path) -> float:
    """The newest modification or status change of anything in the folder.
    The status change time can't be set back by a copy tool that keeps the
    original modification times, so it shows when the copy really ended."""
    newest = 0.0
    for dirpath, dirnames, filenames in os.walk(folder):
        for name in [*dirnames, *filenames, "."]:
            try:
                st = os.lstat(os.path.join(dirpath, name))
            except OSError:
                continue
            newest = max(newest, st.st_mtime, st.st_ctime)
    return newest


def _status_ok(status: str | None) -> bool:
    return bool(status) and (status == "Finished" or status.startswith("Extraction OK"))


def _jd_folders(root: Path) -> tuple[set[Path], set[Path]]:
    """Top-level folders of JDownloader's download list: (still being worked
    on, all of them). JDownloader's own folders need no quiet period."""
    active, known = set(), set()
    try:
        packages = jd.packages({"status": True, "saveTo": True, "finished": True})
    except JdError:
        return active, known
    for pkg in packages:
        path = jd.to_host(pkg.get("saveTo"))
        if not path:
            continue
        try:
            top = root / Path(path).resolve().relative_to(root).parts[0]
        except (ValueError, IndexError):
            continue
        known.add(top)
        if not _status_ok(pkg.get("status")):
            active.add(top)
    return active, known


def _item(folder: Path, confidence: set) -> dict | None:
    excluded = organizer._excluded(folder)
    files = organizer._files(folder, excluded)
    if any(f.suffix.lower() == ".part" for f in files):
        return None  # still downloading
    videos = [f for f in files if organizer._is_video(f)]
    if not videos:  # nothing the organizer can do, e.g. a YouTube audio download
        return {"path": str(folder), "name": folder.name, "type": None, "no_video": True,
                "files": [], "file_count": len(files), "size": sum(f.stat().st_size for f in files),
                "organizing": organizer.busy(folder)}
    info = names.guess(folder.name)
    tech, main = {}, None
    if videos:
        main = max(videos, key=lambda f: f.stat().st_size)
        tech = mediainfo.probe(main)
        if info.get("type") == "episode" and not info.get("title"):
            info = names.guess(main.name)
    mtype = names.media_type_of(info, [v.name for v in videos])
    meta = metadata.result(folder) or {}
    web, lib = {}, {}
    if meta.get("type") in ("movie", "episode") and meta.get("title"):
        mtype = meta["type"]  # looked up as this type (maybe chosen in the form)
        web = {k: meta[k] for k in ("title", "year") if meta.get(k)}
    if mtype == "episode" and "title" not in web and info.get("title"):
        # a show already in the library (e.g. the next season) keeps its name there
        known = catalog.find_item([f"src:show:{folder.name}", f"name:show:{catalog.norm(info['title'])}"])
        if known and known["key"].startswith("name:") and known.get("title"):
            lib = {"title": known["title"], **({"year": known["year"]} if known.get("year") else {})}
    full = names.derive({**info, **lib, **web, **tech})
    file_items = _files_of(folder, {**info, **lib, **web}, videos, main, mtype)
    for f in file_items:
        title = ((meta.get("files") or {}).get(f["rel"]) or {}).get("episode_title")
        if title and mtype == "episode":
            f["info"]["episode_title"] = title
            f["web"] = ["episode_title"]
    scraping = metadata.busy(folder)
    return {
        "path": str(folder), "name": folder.name,
        "type": mtype,
        "files": file_items,
        "web": sorted(web),
        "lib": sorted(lib),
        "scraping": scraping,
        "scraping_files": metadata.busy_files(folder) if scraping else None,
        "scrape_error": meta.get("error"),
        "scraped_at": meta.get("at"),
        "info": names.serializable(full),
        "from_file": sorted(tech),
        # videos never carry release details in their names
        "has_confidence": mtype == "video" or bool(confidence & set(info)),
        "videos": len(videos),
        "size": sum(f.stat().st_size for f in files),
        "organizing": organizer.busy(folder),
    }


def _settling_item(folder: Path, ready_at: float) -> dict:
    """A folder still being copied in: shown greyed out, nothing to do yet."""
    size = 0
    for dirpath, _dirs, filenames in os.walk(folder):
        for name in filenames:
            try:
                size += os.lstat(os.path.join(dirpath, name)).st_size
            except OSError:
                pass
    return {"path": str(folder), "name": folder.name, "type": None, "settling": True,
            "ready_in": max(1, round(ready_at - time.time())), "files": [], "size": size,
            "organizing": False}


def _encoding_item(folder: Path) -> dict:
    """A folder with files being encoded: progress comes with the "encode" event."""
    st = encode_jobs.folder_status(folder) or {}
    return {"path": str(folder), "name": folder.name, "type": st.get("type"), "encoding": True,
            "files": [], "size": None, "organizing": False}


_FILE_FIELDS = ("title", "season", "episode", "episode_title", "screen_size", "video_codec",
                "audio_codec", "audio_channels")


def _files_of(folder: Path, info: dict, videos: list[Path], main: Path | None, mtype: str) -> list[dict]:
    """Each video file with what its name and content say, for the per-file
    settings. A movie takes one file: only the largest is selected."""
    root = organizer.content_root(folder)
    out = []
    for v in sorted(videos):
        if mtype == "episode":
            base = organizer.episode_info(info, v, root)
        else:
            base = names.guess(v.name)
            base.setdefault("title", v.stem)
        tech = mediainfo.probe(v)
        file_info = names.serializable(names.derive({**base, **tech}))
        out.append({"rel": str(v.relative_to(folder)), "name": v.name, "size": v.stat().st_size,
                    "info": {k: file_info[k] for k in _FILE_FIELDS if file_info.get(k) is not None},
                    "from_file": sorted(tech), "skip": mtype == "movie" and v != main})
    return out


def build() -> list[dict]:
    root = Path(settings.get("downloads_path")).resolve()
    if not root.is_dir():
        return []
    skip, from_jd = _jd_folders(root)
    for key in organizer.DESTINATION.values():  # a library inside the downloads folder
        try:
            skip.add(root / Path(settings.get(key)).resolve().relative_to(root).parts[0])
        except (ValueError, IndexError):
            pass
    confidence = set(settings.get("media_confidence_fields"))
    items, settling = [], []
    now = time.time()
    for entry in sorted(root.iterdir()):
        if not entry.is_dir() or entry in skip:
            continue
        try:
            if encode_jobs.busy(entry):  # waiting for or being encoded on the desktop worker
                items.append(_encoding_item(entry))
                continue
            if entry not in from_jd and not organizer.busy(entry):
                changed = _last_change(entry)
                if now - changed < QUIET:  # appeared from elsewhere and still being written
                    settling.append(changed + QUIET)
                    items.append(_settling_item(entry, changed + QUIET))
                    continue
            item = _item(entry, confidence)
        except OSError:  # removed while looking at it
            continue
        if item:
            items.append(item)
    _recheck_at(min(settling) if settling else None)
    metadata.forget_missing({i["path"] for i in items})
    if settings.toggle("scrape").is_set() and metadata.ready():  # look new folders up on their own
        for item in items:
            if item["type"] in ("movie", "episode") and not item.get("encoding") and item.get("scraped_at") is None \
                    and not item.get("scraping"):
                metadata.lookup(item["path"])
    return items


def _recheck_at(when: float | None):
    """Look again once the folders being written have been quiet long enough
    (a copy onto a network share sends no inotify events at all)."""
    global _recheck
    if _recheck:
        _recheck.cancel()
        _recheck = None
    if when is not None:
        _recheck = threading.Timer(max(1.0, when - time.time() + 1), throttle.trigger)
        _recheck.daemon = True
        _recheck.start()


def refresh():
    global _items
    items = build()
    with _lock:
        changed = items != _items
        _items = items
    if changed:
        bus.publish("library", {"items": items})


def current() -> list[dict]:
    with _lock:
        if _items is not None:
            return _items
    refresh()
    return _items or []


throttle = Throttle(refresh, 2, "Scanner")

# JDownloader events that can change what is finished
_TRIGGERS = ("PACKAGE_UPDATE.finished", "PACKAGE_UPDATE.status", "LINK_UPDATE.finished",
             "LINK_UPDATE.extractionStatus", "LINK_UPDATE.status")


def _on_download_event(event: dict):
    eventid = event.get("eventid", "")
    if eventid in _TRIGGERS or eventid.startswith(("ADD", "REMOVE")):
        throttle.trigger()


def watch():
    """inotify on the downloads folder and all its subfolders."""
    try:
        from inotify_simple import INotify, flags
    except ImportError:
        log.warning("inotify_simple missing, the list only follows JDownloader's events")
        return
    import time
    mask = (flags.CREATE | flags.DELETE | flags.CLOSE_WRITE | flags.MOVED_FROM | flags.MOVED_TO
            | flags.DELETE_SELF | flags.MOVE_SELF)
    while True:
        root = Path(settings.get("downloads_path"))
        try:
            ino, watches = INotify(), {}

            def add(folder: Path):
                try:
                    watches[ino.add_watch(str(folder), mask)] = folder
                except OSError:
                    pass

            add(root)
            for d in root.rglob("*"):
                if d.is_dir():
                    add(d)
        except OSError as exc:
            log.warning(f"Can't watch {root}: {exc}, trying again in a minute")
            time.sleep(60)
            continue
        throttle.trigger()
        alive = True
        while alive:
            for ev in ino.read():
                folder = watches.get(ev.wd)
                if ev.mask & flags.ISDIR and ev.mask & (flags.CREATE | flags.MOVED_TO) and folder:
                    add(folder / ev.name)
                if ev.mask & flags.IGNORED:
                    watches.pop(ev.wd, None)
                if folder == root and ev.mask & (flags.DELETE_SELF | flags.MOVE_SELF):
                    alive = False  # the folder itself went away: start over
            throttle.trigger()
        ino.close()


def setup():
    session.on("downloads", "", _on_download_event)
    session.on_connect(throttle.trigger)
    organizer.on_change(throttle.trigger)
    metadata.on_change(throttle.trigger)
    encode_jobs.on_change(throttle.trigger)
