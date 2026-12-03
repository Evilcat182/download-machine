"""Live link grabber list for the dashboard: refreshed when JDownloader reports
a change in the link grabber or crawler, pushed to the browsers over /api/events.

Also starts packages (the Start buttons and "Start downloads automatically").
A YouTube package holds every variant JDownloader found (video, audio,
thumbnail, description, subtitles); only one file is downloaded from it:
the best video or the best audio, chosen per package (default: the
"youtube_mode" setting). The rest is removed from the link grabber."""
import threading
from pathlib import PurePosixPath

from dm import bus, settings
from dm.jd import api, session
from dm.jd.api import JdError
from dm.util import Throttle

VIDEO_EXT = {".mp4", ".webm", ".mkv", ".flv", ".3gp", ".mov"}
AUDIO_EXT = {".m4a", ".ogg", ".opus", ".mp3", ".aac", ".flac", ".wav"}
MODES = ("video", "audio")

_choice: dict[int, str] = {}  # package uuid -> "video"/"audio", chosen on the dashboard
_lock = threading.Lock()


def is_youtube(links: list[dict]) -> bool:
    return bool(links) and all("youtube" in (l.get("host") or "").lower() for l in links)


def mode(uuid: int) -> str:
    with _lock:
        return _choice.get(uuid) or settings.get("youtube_mode")


def set_mode(uuid: int, value: str):
    if value not in MODES:
        raise ValueError(value)
    with _lock:
        _choice[uuid] = value


def pick(links: list[dict], kind: str) -> dict | None:
    """The best file of that kind: the largest one, online ones first."""
    exts = VIDEO_EXT if kind == "video" else AUDIO_EXT
    found = [l for l in links if PurePosixPath(l.get("name") or "").suffix.lower() in exts]
    if not found:
        return None
    return max(found, key=lambda l: (l.get("availability") != "OFFLINE", l.get("bytesTotal") or l.get("bytes_total") or 0))


def start(uuids: list[int]) -> list[str]:
    """Move packages to the download list (a YouTube package: only the chosen
    file) and make sure downloads run. Returns the problems, one per package
    that could not be started."""
    problems, whole, started = [], [], False
    links_by_pkg: dict[int, list] = {}
    for link in api.grabber_links(uuids):
        links_by_pkg.setdefault(link.get("packageUUID"), []).append(link)
    names = {p.get("uuid"): p.get("name", "?") for p in api.grabber_packages()}
    for uuid in uuids:
        links = links_by_pkg.get(uuid, [])
        if not is_youtube(links):
            whole.append(uuid)
            continue
        kind = mode(uuid)
        chosen = pick(links, kind)
        if not chosen:
            problems.append(f"{names.get(uuid, '?')}: no {kind} file found")
            continue
        api.move_links_to_downloads([chosen["uuid"]])
        rest = [l["uuid"] for l in links if l["uuid"] != chosen["uuid"]]
        if rest:
            api.grabber_remove(rest, [])
        started = True
    if whole:
        api.move_to_downloads(whole)
        started = True
    if started and api.controller_state() != "RUNNING":
        api.start()
    return problems


def snapshot() -> dict:
    """{packages: [{uuid, name, ..., links: [...]}]} with every package's links."""
    links_by_pkg: dict[int, list] = {}
    for link in api.grabber_links():
        links_by_pkg.setdefault(link.get("packageUUID"), []).append({
            "uuid": link.get("uuid"), "name": link.get("name"), "host": link.get("host"),
            "url": link.get("url"), "bytes_total": link.get("bytesTotal") or 0,
            "availability": link.get("availability") or "UNKNOWN", "enabled": link.get("enabled", False),
        })
    packages = []
    present = set()
    for pkg in api.grabber_packages():
        present.add(pkg.get("uuid"))
        links = links_by_pkg.get(pkg.get("uuid"), [])
        youtube = None
        if is_youtube(links):
            youtube = {"mode": mode(pkg.get("uuid"))}
            for kind in MODES:
                best = pick(links, kind)
                youtube[kind] = best and {"uuid": best["uuid"], "name": best["name"],
                                          "bytes_total": best["bytes_total"], "availability": best["availability"]}
        packages.append({
            "youtube": youtube,
            "uuid": pkg.get("uuid"), "name": pkg.get("name"), "hosts": pkg.get("hosts") or [],
            "bytes_total": pkg.get("bytesTotal") or 0, "child_count": pkg.get("childCount") or 0,
            "online": pkg.get("onlineCount", 0), "offline": pkg.get("offlineCount", 0),
            "unknown": pkg.get("unknownCount", 0) + pkg.get("tempUnknownCount", 0),
            "save_to": api.to_host(pkg.get("saveTo")),
            "links": links_by_pkg.get(pkg.get("uuid"), []),
        })
    with _lock:  # forget the choices of packages that left the link grabber
        for uuid in list(_choice):
            if uuid not in present:
                del _choice[uuid]
    return {"packages": packages}


def refresh():
    if not bus.has_subscribers():
        return  # nobody watching, the next browser triggers a refresh
    try:
        bus.publish("grabber", snapshot())
    except JdError:
        bus.publish("grabber", {"packages": [], "unavailable": True})


throttle = Throttle(refresh, 1, "Grabber")


def setup():
    session.on("linkcollector", "", lambda e: throttle.trigger())
    session.on("linkcrawler", "", lambda e: throttle.trigger())
    session.on_connect(throttle.trigger)
