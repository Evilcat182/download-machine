"""Link grabber: list, add links, remove packages or links, start a package
or all of them."""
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


def _start(uuids: list[int]):
    """Move packages to the download list and make sure downloads run (a
    YouTube package: only the chosen video or audio file)."""
    problems = grabber.start(uuids)
    from dm.auto import monitor
    monitor.throttle.trigger()
    return problems


def _all_packages() -> list[int]:
    return [p["uuid"] for p in jd.grabber_packages() if p.get("uuid") is not None]


@app.route("/api/grabber/<int:uuid>/start", methods=["POST"])
@jd_route
def api_grabber_start(uuid: int):
    problems = _start([uuid])
    if problems:
        return fail(problems[0])
    log.info(f"Link grabber package {uuid} moved to the download list")
    return _done()


@app.route("/api/grabber/<int:uuid>/youtube", methods=["POST"])
@jd_route
def api_grabber_youtube(uuid: int):
    """Video or audio for a YouTube package."""
    value = (request.get_json(silent=True) or {}).get("mode")
    if value not in grabber.MODES:
        return fail("Choose video or audio")
    grabber.set_mode(uuid, value)
    return _done()


@app.route("/api/grabber/start", methods=["POST"])
@jd_route
def api_grabber_start_all():
    uuids = _all_packages()
    problems = _start(uuids) if uuids else []
    if uuids:
        log.info(f"All {len(uuids)} link grabber packages moved to the download list")
    if problems:
        return fail("Not started: " + "; ".join(problems))
    return _done(count=len(uuids))


@app.route("/api/grabber", methods=["DELETE"])
@jd_route
def api_grabber_remove_all():
    uuids = _all_packages()
    if uuids:
        jd.grabber_remove([], uuids)
        log.info(f"All {len(uuids)} link grabber packages removed")
    return _done(count=len(uuids))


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
