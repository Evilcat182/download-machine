"""Switch the VPN server with downloads stopped in between (running downloads
lose their connections when the tunnel drops)."""
from dm import settings
from dm.jd import api as jd
from dm.jd.api import JdError
from dm.log import Logger
from dm.vpn import gluetun, nordvpn

log = Logger("[VPN]")


def label(country: str, city: str, hostnames: list[str] | None = None) -> str:
    if not country:
        return "any country"
    text = f"{country}/{city}" if city else country
    if hostnames:
        text += f" ({hostnames[0]})" if len(hostnames) == 1 else f" ({len(hostnames)} fastest servers)"
    return text


def resolve(country: str, city: str, server: str) -> list[str]:
    """Hostnames for a server choice: "" any, "fastest" the current lowest-load ones, or one hostname."""
    if not server:
        return []
    if server != "fastest":
        return [server]
    s = gluetun.vpn_settings() or {}
    provider = (s.get("provider") or {}).get("name") or "nordvpn"
    found = nordvpn.fastest_hostnames(country, city, s.get("type") or "", gluetun.hostnames(provider, s.get("type") or ""))
    if not found:
        log.warning("No fastest servers known right now, using any server")
    return found


def _suspend() -> str | None:
    try:
        return jd.suspend()
    except JdError:
        return None  # JDownloader not running, nothing to stop


def _resume(state: str | None):
    try:
        jd.resume(state)
    except JdError as exc:
        log.warning(f"Could not restart the downloads: {exc}")


def remember_downloads(state: str | None):
    """Keep a stopped downloads state until the watcher sees a tunnel again."""
    if state:
        settings.patch({"vpn_resume_downloads": state})
        log.warning("Downloads stay stopped until the VPN is connected")


def wait_for_tunnel(target: str) -> dict | None:
    """Wait for a tunnel, reconnecting between attempts (OpenVPN retries a dead
    server forever, a reconnect makes gluetun pick another one)."""
    for attempt in range(1, gluetun.CONNECT_ATTEMPTS + 1):
        info = gluetun.wait_connected()
        if info or attempt == gluetun.CONNECT_ATTEMPTS:
            return info
        log.info(f"No connection to '{target}' within {gluetun.CONNECT_TIMEOUT}s, trying another server")
        gluetun.restart()
    return None


def switch(country: str, city: str = "", server: str = "", fallback: tuple | None = None) -> dict:
    """Returns {"ok", "status", "message"/"error", "public_ip", "downloads"}.
    fallback: (country, city, hostnames) to go back to if nothing connects.
    The caller holds gluetun.switch_lock."""
    hostnames = resolve(country, city, server)
    target = label(country, city, hostnames)
    downloads = _suspend()

    ok, message = gluetun.set_selection(country, city, hostnames)
    if not ok:
        _resume(downloads)
        return {"ok": False, "status": 502, "error": message}

    info = wait_for_tunnel(target)
    if info:  # saved only once it works; the watcher re-applies it after restarts
        settings.patch({"vpn_country": country, "vpn_city": city, "vpn_server": server, "vpn_hostnames": hostnames})
        log.info(f"Server changed to '{target}' (IP {info.get('public_ip')})")
        _resume(downloads)
        return {"ok": True, "status": 200, "message": message, "public_ip": info, "downloads": downloads}

    error = f"No connection to '{target}' after trying {gluetun.CONNECT_ATTEMPTS} servers"
    if fallback and fallback[0]:
        back = label(*fallback)
        log.warning(f"{error}, switching back to '{back}'")
        gluetun.set_selection(*fallback)
        error += f", switched back to '{back}'"
        if downloads and gluetun.wait_connected():
            _resume(downloads)
            downloads = None
    else:
        log.warning(error)
    if downloads:
        remember_downloads(downloads)
        error += ". Downloads restart once the VPN is connected"
    return {"ok": False, "status": 504, "error": error + ". Check the gluetun logs."}
