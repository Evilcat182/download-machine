"""Download list and controller."""
from flask import jsonify

from dm import settings
from dm.auto import monitor
from dm.jd import api as jd
from dm.web.app import app, jd_route


def _done():
    monitor.throttle.trigger()  # JDownloader's events follow too, this is just faster
    return jsonify({"ok": True})


@app.route("/api/downloads")
@jd_route
def api_downloads():
    return jsonify(monitor.snapshot())


@app.route("/api/downloads/start", methods=["POST"])
@jd_route
def api_downloads_start():
    jd.start()
    return _done()


@app.route("/api/downloads/stop", methods=["POST"])
@jd_route
def api_downloads_stop():
    settings.patch({"vpn_resume_downloads": ""})  # a manual stop wins over a pending VPN restore
    jd.stop()
    return _done()


@app.route("/api/downloads/<int:uuid>/start", methods=["POST"])
@jd_route
def api_package_start(uuid: int):
    jd.force_start([uuid])
    return _done()


@app.route("/api/downloads/<int:uuid>/stop", methods=["POST"])
@jd_route
def api_package_stop(uuid: int):
    jd.stop_package(uuid)
    return _done()


@app.route("/api/downloads/<int:uuid>", methods=["DELETE"])
@jd_route
def api_package_remove(uuid: int):
    jd.remove_packages([uuid])
    return _done()


@app.route("/api/downloads/links/<int:uuid>", methods=["DELETE"])
@jd_route
def api_link_remove(uuid: int):
    jd.remove_links([uuid])
    return _done()


@app.route("/api/downloads/links/<int:uuid>/<action>", methods=["POST"])
@jd_route
def api_link_enable(uuid: int, action: str):
    if action not in ("enable", "disable"):
        return jsonify({"ok": False, "error": "unknown action"}), 404
    jd.set_enabled(action == "enable", [], [uuid])
    return _done()
