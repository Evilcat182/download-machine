"""Download Machine's settings, automation toggles and the container stack."""
from flask import jsonify, request

from dm import bus, settings, stack
from dm.library import metadata, plex
from dm.util import start_thread
from dm.settings import SettingsError
from dm.web.app import app, fail, log

# Turning one of these on catches up with what happened while it was off
_CATCH_UP = {"linkgrabber": "dm.auto.autostart", "downloads": "dm.auto.finished", "dialogs": "dm.auto.dialogs",
             "encode": "dm.auto.finished"}


def _catch_up(name: str):
    if name in _CATCH_UP and settings.toggle(name).is_set():
        import importlib
        importlib.import_module(_CATCH_UP[name]).throttle.trigger()


@app.route("/api/status")
def api_status():
    return jsonify(settings.toggles())


@app.route("/api/toggle/<name>", methods=["POST"])
def api_toggle(name: str):
    if name not in settings.toggles():
        return fail("unknown toggle", 404)
    enabled = not settings.toggle(name).is_set()
    if name == "plex" and enabled and not plex.ready():
        return fail(plex.status()["error"] or "No working Plex login", 409)
    if name == "scrape" and enabled and not metadata.ready():
        return fail(metadata.status()["error"] or "No working TMDB API key", 409)
    settings.patch({name: enabled})
    log.info(f"{name} {'enabled' if enabled else 'disabled'}")
    _catch_up(name)
    if name == "encode":
        from dm.encode import jobs
        jobs.toggled()
    bus.publish("toggles", settings.toggles())
    return jsonify(settings.toggles())


@app.route("/api/plex")
def api_plex():
    return jsonify(plex.status())


@app.route("/api/plex/check", methods=["POST"])
def api_plex_check():
    return jsonify(plex.check())


@app.route("/api/metadata")
def api_metadata():
    return jsonify(metadata.status())


@app.route("/api/metadata/check", methods=["POST"])
def api_metadata_check():
    return jsonify(metadata.check())


@app.route("/api/settings")
def api_settings_get():
    return jsonify(settings.ui_values())


def _check_payload():
    data = request.get_json(silent=True) or {}
    for key in ("movies_share", "series_share"):
        if isinstance(data.get(key), str):
            data[key] = data[key].strip().replace("\\", "/")
    converted, changed = settings.preview(data, ui=True)
    restart = stack.restart_needed({**settings.snapshot(), **converted}) if changed else ""
    return data, changed, restart


_RESTART_TEXT = {"shares": "Remounting the shares and restarting the containers",
                 "stack": "Recreating the containers"}


@app.route("/api/settings/check", methods=["POST"])
def api_settings_check():
    """Validate without saving and tell whether saving restarts something."""
    try:
        _data, changed, restart = _check_payload()
    except SettingsError as exc:
        return jsonify({"ok": False, "errors": exc.errors}), 400
    return jsonify({"ok": True, "changed": sorted(changed), "restart": restart,
                    "restart_text": _RESTART_TEXT.get(restart, "")})


@app.route("/api/settings", methods=["POST"])
def api_settings_post():
    """Save and apply: live, by recreating the containers, or by remounting
    the shares (only when the change really needs it). Nothing is saved if
    any value is invalid."""
    had_tmdb_key = bool(settings.get("tmdb_api_key"))
    try:
        data, _changed, restart = _check_payload()
        changed = settings.patch(data, ui=True)
    except SettingsError as exc:
        return jsonify({"ok": False, "errors": exc.errors}), 400
    applying = _RESTART_TEXT.get(restart, "") if changed else ""
    if applying:
        stack.apply_async(restart, applying)
    if changed & set(settings.toggles()):
        bus.publish("toggles", settings.toggles())
    if changed & {"plex_api_root", "plex_token"}:
        start_thread(plex.check, "plex-check-now")
    if "tmdb_api_key" in changed:
        start_thread(metadata.check, "metadata-check-now")
        if not had_tmdb_key and settings.get("tmdb_api_key") and not settings.toggle("scrape").is_set():
            settings.patch({"scrape": True})  # a first key switches Scrape metadata on
            changed.add("scrape")
            log.info("TMDB API key added: Scrape metadata switched on")
    for name in changed & set(_CATCH_UP):
        _catch_up(name)
    if changed:
        log.info(f"Settings saved: {', '.join(sorted(changed))}")
    return jsonify({"ok": True, "changed": sorted(changed), "applying": applying})


@app.route("/api/stack")
def api_stack():
    return jsonify(stack.status())


@app.route("/api/stack/apply", methods=["POST"])
def api_stack_apply():
    stack.apply_async("stack", "Starting the containers")
    return jsonify({"ok": True})
