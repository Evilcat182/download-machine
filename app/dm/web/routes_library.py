"""Sort into library: the waiting folders, organize, delete."""
import shutil
from pathlib import Path

from flask import jsonify, request

from dm.encode import jobs as encode_jobs
from dm.library import metadata, organizer, progress, scanner
from dm.web.app import app, download_child, fail, log


@app.route("/api/library")
def api_library():
    """Folders waiting to be sorted (also pushed live as the "library" event)."""
    return jsonify({"items": scanner.current()})


@app.route("/api/library/lookup", methods=["POST"])
def api_library_lookup():
    """Look a folder (or some of its episode files) up on TMDB now."""
    data = request.get_json(silent=True) or {}
    target = download_child(data.get("path") or "")
    if target is None or not target.is_dir():
        return fail("Only folders directly in the downloads folder can be looked up", 403)
    if not metadata.ready():
        return fail(metadata.status()["error"] or "No working TMDB API key", 409)
    if organizer.busy(target):
        return fail("This folder is being organized right now", 409)
    rels = [r for r in (data.get("files") or []) if isinstance(r, str)] or None
    if metadata.lookup(target, data.get("info") or {}, rels) is None:
        return fail("A lookup of this folder is already running", 409)
    return jsonify({"ok": True})


@app.route("/api/scan/folder", methods=["DELETE"])
def api_scan_delete():
    target = download_child((request.get_json(silent=True) or {}).get("path", ""))
    if target is None:
        return fail("Only folders directly in the downloads folder can be removed", 403)
    if not target.is_dir():
        return fail("That folder doesn't exist anymore")
    if organizer.busy(target):
        return fail("This folder is being organized right now", 409)
    encode_jobs.cancel(target, organize=False)
    shutil.rmtree(target)
    log.info(f"Deleted '{target.name}'")
    scanner.throttle.trigger()
    return jsonify({"ok": True})


@app.route("/api/organize", methods=["POST"])
def api_organize():
    data = request.get_json(silent=True) or {}
    target = download_child(data.get("path") or "")
    if target is None:
        return jsonify({"errors": ["Only folders directly in the downloads folder can be organized"]}), 403
    if encode_jobs.busy(target):
        return jsonify({"errors": ["This folder is being encoded, skip encoding first"]}), 409
    return jsonify({"errors": organizer.organize(target, data.get("info") or None)})


@app.route("/api/organize/progress")
def api_organize_progress():
    jobs = progress.jobs()
    return jsonify({"active": bool(jobs), "jobs": jobs})
