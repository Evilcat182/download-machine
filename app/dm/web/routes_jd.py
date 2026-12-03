"""JDownloader's own data, read and written live: settings, archive
passwords, premium accounts."""
from flask import jsonify, request

from dm.jd import api as jd, options
from dm.web.app import app, fail, jd_route, log


@app.route("/api/jd/options")
@jd_route
def api_jd_options():
    return jsonify({"ok": True, "options": options.list_options()})


@app.route("/api/jd/options", methods=["POST"])
@jd_route
def api_jd_option_set():
    data = request.get_json(silent=True) or {}
    options.set_option(data.get("id", ""), data.get("value"))
    return jsonify({"ok": True, "options": options.list_options()})


@app.route("/api/jd/passwords")
@jd_route
def api_jd_passwords():
    return jsonify({"ok": True, "passwords": jd.passwords()})


@app.route("/api/jd/passwords", methods=["POST"])
@jd_route
def api_jd_password_change():
    """{"action": "add" | "remove", "password": "..."} (in the body, not the URL)."""
    data = request.get_json(silent=True) or {}
    password = data.get("password") or ""
    result = jd.remove_password(password) if data.get("action") == "remove" else jd.add_password(password)
    return jsonify({"ok": True, "passwords": result})


@app.route("/api/jd/accounts")
@jd_route
def api_jd_accounts():
    return jsonify({"ok": True, "ready": True, "accounts": jd.accounts()})


@app.route("/api/jd/hosters")
@jd_route
def api_jd_hosters():
    return jsonify({"ok": True, "hosters": jd.premium_hosters()})


@app.route("/api/jd/accounts", methods=["POST"])
@jd_route
def api_jd_account_add():
    data = request.get_json(silent=True) or {}
    account = jd.add_account(data.get("hoster") or "", data.get("username") or "", data.get("password") or "")
    return jsonify({"ok": True, "account": account})


@app.route("/api/jd/accounts/<int:uuid>/<action>", methods=["POST"])
@jd_route
def api_jd_account_action(uuid: int, action: str):
    if action not in ("remove", "refresh", "enable", "disable"):
        return fail("unknown action", 404)
    jd.account_action(action, uuid)
    log.info(f"Premium account {action}: {uuid}")
    return jsonify({"ok": True})
