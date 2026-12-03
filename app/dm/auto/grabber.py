"""Live link grabber list for the dashboard: refreshed when JDownloader reports
a change in the link grabber or crawler, pushed to the browsers over /api/events."""
from dm import bus
from dm.jd import api, session
from dm.jd.api import JdError
from dm.util import Throttle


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
    for pkg in api.grabber_packages():
        packages.append({
            "uuid": pkg.get("uuid"), "name": pkg.get("name"), "hosts": pkg.get("hosts") or [],
            "bytes_total": pkg.get("bytesTotal") or 0, "child_count": pkg.get("childCount") or 0,
            "online": pkg.get("onlineCount", 0), "offline": pkg.get("offlineCount", 0),
            "unknown": pkg.get("unknownCount", 0) + pkg.get("tempUnknownCount", 0),
            "save_to": api.to_host(pkg.get("saveTo")),
            "links": links_by_pkg.get(pkg.get("uuid"), []),
        })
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
