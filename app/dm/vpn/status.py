"""The VPN state for the web UI (dashboard VPN button, settings page)."""
from dm import settings
from dm.vpn import gluetun


def summary(with_locations: bool = False) -> dict:
    selected = {"country": settings.get("vpn_country"), "city": settings.get("vpn_city"),
                "server": settings.get("vpn_server"), "hostnames": settings.get("vpn_hostnames")}
    s = gluetun.vpn_settings()
    if s is None:
        return {"configured": True, "reachable": False, "selected": selected}
    provider = (s.get("provider") or {}).get("name") or ""
    sel = (s.get("provider") or {}).get("server_selection") or {}
    result = {
        "configured": True, "reachable": True,
        "status": gluetun.status(),
        "public_ip": gluetun.connection() or {"public_ip": ""},
        "provider": provider,
        "current": {k: sel.get(k) or [] for k in ("countries", "cities", "hostnames")},
        "vpn_type": s.get("type") or "",
        "selected": selected,
    }
    if with_locations:
        result["locations"] = gluetun.locations(provider, s.get("type") or "")
    return result
