"""Link grabber: list, add links, remove packages or links, start a package."""
from flask import jsonify, request

from dm.auto import grabber
from dm.jd import api as jd
from dm.web.app import app, fail, jd_route, log


def _done(**extra):
    grabber.throttle.trigger()  # JDownloader's events follow too, this is just faster
    return jsonify({"ok": True, **extra})


@app.route("/api/grabber")
@jd_route
def api_grabber():
    return jsonify(grabber.snapshot())


@app.route("/api/grabber/add", methods=["POST"])
@jd_route
def api_grabber_add():
    links = ((request.get_json(silent=True) or {}).get("links") or "").strip()
    if not links:
        return fail("Paste at least one link")
    if len(links) > 200_000:
        return fail("Too much text")
    jd.grabber_add(links)
    log.info(f"Links handed to the link grabber ({len(links.split())} entries)")
    return _done()


@app.route("/api/grabber/<int:uuid>/start", methods=["POST"])
@jd_route
def api_grabber_start(uuid: int):
    """Move the package to the download list and make sure downloads run."""
    jd.move_to_downloads([uuid])
    if jd.controller_state() != "RUNNING":
        jd.start()
    log.info(f"Link grabber package {uuid} moved to the download list")
    from dm.auto import monitor
    monitor.throttle.trigger()
    return _done()


@app.route("/api/grabber/<int:uuid>", methods=["DELETE"])
@jd_route
def api_grabber_remove_package(uuid: int):
    jd.grabber_remove([], [uuid])
    return _done()


@app.route("/api/grabber/links/<int:uuid>", methods=["DELETE"])
@jd_route
def api_grabber_remove_link(uuid: int):
    jd.grabber_remove([uuid], [])
    return _done()
