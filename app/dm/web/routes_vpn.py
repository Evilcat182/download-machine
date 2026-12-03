"""VPN status, server switching, fastest servers, WireGuard key."""
import requests
from flask import jsonify, request

from dm import settings
from dm import bus
from dm.vpn import gluetun, nordvpn, status as vpn_status, switch
from dm.web.app import app, fail


@app.route("/api/vpn")
def api_vpn():
    return jsonify(vpn_status.summary(with_locations=True))


@app.route("/api/vpn/servers")
def api_vpn_servers():
    """NordVPN's recommended servers for a country/city, lowest load first."""
    country, city = request.args.get("country", "").strip(), request.args.get("city", "").strip()
    if not country:
        return jsonify({"error": "country is required"}), 400
    s = gluetun.vpn_settings() or {}
    provider, vpn_type = (s.get("provider") or {}).get("name") or "nordvpn", s.get("type") or ""
    try:
        servers = nordvpn.recommended_servers(country, city, vpn_type, gluetun.hostnames(provider, vpn_type))
    except (requests.RequestException, ValueError) as exc:
        return jsonify({"servers": [], "error": f"Could not get the server loads from NordVPN: {exc}"})
    return jsonify({"servers": servers, "fastest_pool": nordvpn.FASTEST_POOL})


@app.route("/api/vpn", methods=["POST"])
def api_vpn_switch():
    data = request.get_json(silent=True) or {}
    country, city = (data.get("country") or "").strip(), (data.get("city") or "").strip()
    server = (data.get("server") or "").strip()  # "", "fastest" or a hostname
    if not country:  # any country: gluetun picks, the saved choice is cleared
        city = server = ""
    s = gluetun.vpn_settings() or {}
    provider, vpn_type = (s.get("provider") or {}).get("name") or "", s.get("type") or ""
    locations = gluetun.locations(provider, vpn_type) if provider else None
    if locations is not None and country:
        if country not in locations:
            return fail(f"Unknown country '{country}'")
        if city and city not in locations[country]:
            return fail(f"Unknown city '{city}' in {country}")
        if server and server != "fastest" and server not in (gluetun.hostnames(provider, vpn_type) or set()):
            return fail(f"Unknown server '{server}'")
    if not gluetun.switch_lock.acquire(blocking=False):
        return fail("Another server switch is in progress", 409)
    try:
        sel = (s.get("provider") or {}).get("server_selection") or {}
        previous = ((sel.get("countries") or [""])[0], (sel.get("cities") or [""])[0], sel.get("hostnames") or [])
        result = switch.switch(country, city, server, fallback=previous)
    finally:
        gluetun.switch_lock.release()
    bus.publish("vpn", vpn_status.summary())  # update the dashboard's VPN button right away
    status = result.pop("status")
    return jsonify(result), status


@app.route("/api/vpn/wireguard-key", methods=["POST"])
def api_wireguard_key():
    """The token is used once and not stored; the key goes back to the form."""
    try:
        key = nordvpn.wireguard_key_from_token(((request.get_json(silent=True) or {}).get("token") or "").strip())
    except ValueError as exc:
        return fail(str(exc))
    return jsonify({"ok": True, "key": key})
