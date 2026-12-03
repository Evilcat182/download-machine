"""Live download list for the dashboard: refreshed when JDownloader reports a
change (event based) and pushed to the browsers over /api/events."""
from dm import bus
from dm.jd import api, session
from dm.jd.api import JdError
from dm.util import Throttle


def snapshot() -> dict:
    """{controller_state, packages: [{..., links: [...]}]} for the dashboard."""
    pkgs = api.packages()
    links_by_pkg: dict[int, list] = {}
    if pkgs:
        for link in api.links([p.get("uuid") for p in pkgs], api.LINK_LIST_FIELDS):
            loaded, total = link.get("bytesLoaded") or 0, link.get("bytesTotal") or 0
            links_by_pkg.setdefault(link.get("packageUUID"), []).append({
                "uuid": link.get("uuid"), "name": link.get("name"), "host": link.get("host"),
                "url": link.get("url"), "enabled": link.get("enabled", False),
                "finished": link.get("finished", False), "running": link.get("running", False),
                "status": link.get("status") or "", "extraction": link.get("extractionStatus") or "",
                "bytes_loaded": loaded, "bytes_total": total,
                "percent": round(loaded / total * 100, 1) if total else 0.0, "speed_bps": link.get("speed") or 0,
            })
    packages = []
    for pkg in pkgs:
        loaded, total = pkg.get("bytesLoaded") or 0, pkg.get("bytesTotal") or 0
        packages.append({
            "uuid": pkg.get("uuid"), "name": pkg.get("name"), "status": pkg.get("status"),
            "running": pkg.get("running", False), "finished": pkg.get("finished", False),
            "percent": round(loaded / total * 100, 1) if total else 0.0,
            "bytes_loaded": loaded, "bytes_total": total,
            "speed_bps": pkg.get("speed") or 0, "eta_seconds": pkg.get("eta") or -1,
            "save_to": api.to_host(pkg.get("saveTo")), "enabled": pkg.get("enabled", False),
            "links": links_by_pkg.get(pkg.get("uuid"), []),
        })
    return {"controller_state": api.controller_state(), "packages": packages}


def refresh():
    if not bus.has_subscribers():
        return  # nobody watching, the next browser triggers a refresh
    try:
        bus.publish("downloads", snapshot())
    except JdError:
        bus.publish("downloads", {"controller_state": None, "packages": []})


throttle = Throttle(refresh, 1, "Monitor")


def setup():
    session.on("downloads", "", lambda e: throttle.trigger())
    session.on("downloadwatchdog", "", lambda e: throttle.trigger())
    session.on_connect(throttle.trigger)
