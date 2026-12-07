"""Encoding: the desktop workers' API (token protected) and the web UI's.

Worker API, every request with "Authorization: Bearer <token>" and the
worker's name in "X-DM-Worker":
    POST /api/encode/worker/poll                 ask for a job (long poll)
    GET  /api/encode/worker/jobs/<id>/source     download the original (Range)
    POST /api/encode/worker/jobs/<id>/progress   report, answer: continue/pause/cancel
    GET  /api/encode/worker/jobs/<id>/result     bytes of the result received so far
    PUT  /api/encode/worker/jobs/<id>/result?offset=N   one chunk of the result
    POST /api/encode/worker/jobs/<id>/done       upload complete {size}
    POST /api/encode/worker/jobs/<id>/failed     could not encode {error}
"""
import secrets
from functools import wraps

from flask import jsonify, request, send_file

from dm import bus, settings
from dm.encode import audio, jobs
from dm.web.app import app, download_child, fail, log

WORKER_API = 1  # raised when the worker API changes incompatibly


def _worker_route(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        sent = request.headers.get("Authorization", "")
        token = settings.get("encode_token")
        if not sent.startswith("Bearer ") or not secrets.compare_digest(sent[7:].strip(), token):
            return fail("Wrong token: copy it from Settings → Encoding", 401)
        name = (request.headers.get("X-DM-Worker") or "").strip()
        if not name:
            return fail("X-DM-Worker header missing", 400)
        return fn(name[:60], *args, **kwargs)
    return wrapper


def _info(name: str) -> dict:
    return {**(request.get_json(silent=True) or {}), "name": name}


@app.route("/api/encode/worker/hello")
@_worker_route
def api_worker_hello(name):
    """Check address and token (the worker's setup)."""
    return jsonify({"ok": True, "api": WORKER_API, "enabled": settings.toggle("encode").is_set()})


@app.route("/api/encode/worker/poll", methods=["POST"])
@_worker_route
def api_worker_poll(name):
    wait = request.args.get("wait", jobs.POLL_WAIT, type=float)
    job = jobs.poll(_info(name), wait)
    return jsonify({"job": job, "enabled": settings.toggle("encode").is_set()})


@app.route("/api/encode/worker/jobs/<job_id>/source")
@_worker_route
def api_worker_source(name, job_id):
    path = jobs.source(job_id, name)
    if path is None or not path.is_file():
        return fail("Not your job (anymore)", 409)
    return send_file(path, conditional=True, as_attachment=True, download_name=path.name)


@app.route("/api/encode/worker/jobs/<job_id>/progress", methods=["POST"])
@_worker_route
def api_worker_progress(name, job_id):
    return jsonify({"command": jobs.progress(job_id, _info(name))})


@app.route("/api/encode/worker/jobs/<job_id>/result")
@_worker_route
def api_worker_result_offset(name, job_id):
    received = jobs.uploaded(job_id, name)
    if received is None:
        return fail("Not your job (anymore)", 409)
    return jsonify({"received": received})


@app.route("/api/encode/worker/jobs/<job_id>/result", methods=["PUT"])
@_worker_route
def api_worker_result(name, job_id):
    offset = request.args.get("offset", type=int)
    length = request.content_length
    if offset is None or length is None:
        return fail("offset and Content-Length are needed")
    try:
        received = jobs.receive(job_id, name, offset, request.stream, length)
    except LookupError as exc:
        return fail(str(exc), 409)
    except ValueError as exc:
        return fail(str(exc), 416, received=jobs.uploaded(job_id, name))
    return jsonify({"received": received})


@app.route("/api/encode/worker/jobs/<job_id>/done", methods=["POST"])
@_worker_route
def api_worker_done(name, job_id):
    size = (request.get_json(silent=True) or {}).get("size")
    if not isinstance(size, int):
        return fail("size missing")
    try:
        return jsonify(jobs.finish(job_id, name, size))
    except LookupError as exc:
        return fail(str(exc), 409)
    except ValueError as exc:
        return fail(str(exc), 416, received=jobs.uploaded(job_id, name))


@app.route("/api/encode/worker/jobs/<job_id>/failed", methods=["POST"])
@_worker_route
def api_worker_failed(name, job_id):
    jobs.failed(job_id, name, str((request.get_json(silent=True) or {}).get("error") or ""))
    return jsonify({"ok": True})


# ── Web UI ───────────────────────────────────────────────────────────────────
@app.route("/api/encode")
def api_encode():
    return jsonify({**jobs.status(), "ffmpeg": audio.available()})


@app.route("/api/encode/folder", methods=["POST"])
def api_encode_folder():
    """Encode a folder from Sort into library (also one copied in by hand)."""
    data = request.get_json(silent=True) or {}
    target = download_child(data.get("path") or "")
    if target is None or not target.is_dir():
        return fail("Only folders directly in the downloads folder can be encoded", 403)
    media_type = data.get("type") if data.get("type") in ("movie", "episode") else None
    from dm.library import organizer
    if organizer.busy(target):
        return fail("This folder is being organized right now", 409)
    outcome = jobs.submit(target, after="list", manual=True, media_type=media_type)
    if outcome == "nothing":
        return fail("Nothing to encode: every video is already H265 or AV1 and not larger than the target", 409)
    return jsonify({"ok": True, "online": jobs.any_online()})


@app.route("/api/encode/folder", methods=["DELETE"])
def api_encode_skip():
    target = download_child((request.get_json(silent=True) or {}).get("path") or "")
    if target is None or not jobs.cancel(target):
        return fail("This folder isn't being encoded", 404)
    return jsonify({"ok": True})


@app.route("/api/encode/workers/<name>/hold", methods=["POST"])
def api_encode_hold(name):
    held = bool((request.get_json(silent=True) or {}).get("held"))
    if not jobs.hold(name, held):
        return fail("Unknown worker", 404)
    return jsonify({"ok": True})


@app.route("/api/encode/workers/<name>", methods=["DELETE"])
def api_encode_forget(name):
    if not jobs.forget(name):
        return fail("Only offline workers can be removed", 409)
    return jsonify({"ok": True})


@app.route("/api/encode/token")
def api_encode_token():
    return jsonify({"token": settings.get("encode_token")})


@app.route("/api/encode/token", methods=["POST"])
def api_encode_token_new():
    settings.patch({"encode_token": settings.new_token()})
    log.warning("New encode token: the desktop workers need the new one")
    bus.publish("encode", {**jobs.status()})
    return jsonify({"token": settings.get("encode_token")})
