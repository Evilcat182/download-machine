"""gluetun's control server (127.0.0.1:8000, only answers with the app's key)."""
import json
import threading
import time
from pathlib import Path

import requests

from dm import settings
from dm.log import Logger

log = Logger("[Gluetun]")

CONNECT_TIMEOUT = 20   # seconds to wait for a tunnel from one server
CONNECT_ATTEMPTS = 3   # servers to try before a switch counts as failed
PROBE_URL = "https://ipinfo.io/json"

# Held during a server switch, so the VPN watcher doesn't reconnect meanwhile
switch_lock = threading.Lock()

_servers_cache: dict = {"key": None, "data": None}
_locations_cache: dict = {"key": None, "data": None}


def _request(method: str, path: str, body: dict | None = None) -> requests.Response | None:
    try:
        return requests.request(method, f"{settings.GLUETUN_API}{path}", json=body, timeout=settings.TIMEOUT,
                                headers={"X-API-Key": settings.get("gluetun_api_key")})
    except requests.RequestException as exc:
        log.debug(f"{method} {path} failed: {exc.__class__.__name__}")
        return None


def _get(path: str) -> dict | None:
    res = _request("GET", path)
    if res is None or res.status_code != 200:
        return None
    try:
        return res.json()
    except ValueError:
        return None


def _put(path: str, body: dict) -> tuple[bool, str]:
    res = _request("PUT", path, body)
    if res is None:
        return False, "gluetun's control server is not reachable"
    message = res.text.strip()
    if res.status_code != 200:
        log.error(f"PUT {path} failed: HTTP {res.status_code}: {message}")
        return False, message or f"HTTP {res.status_code}"
    return True, message


def vpn_settings() -> dict | None:
    """Active VPN settings (type, provider, server_selection, …)."""
    return _get("/v1/vpn/settings")


def status() -> str | None:
    data = _get("/v1/vpn/status")
    return data.get("status") if data else None


def selection() -> dict | None:
    """{"countries", "cities", "hostnames"} of the active server filter."""
    s = vpn_settings()
    if s is None:
        return None
    sel = (s.get("provider") or {}).get("server_selection") or {}
    return {k: sel.get(k) or [] for k in ("countries", "cities", "hostnames")}


def set_selection(country: str, city: str = "", hostnames: list[str] | None = None) -> tuple[bool, str]:
    """Switch the server filter; gluetun reconnects in place."""
    return _put("/v1/vpn/settings", {"provider": {"server_selection": {
        "countries": [country] if country else [], "cities": [city] if city and country else [],
        "hostnames": list(hostnames or []) if country else []}}})


def restart() -> bool:
    """Reconnect; gluetun picks another server from the filter."""
    return _put("/v1/vpn/status", {"status": "stopped"})[0] and _put("/v1/vpn/status", {"status": "running"})[0]


def connection() -> dict | None:
    """Public IP info of a working tunnel, None without one. gluetun's own
    lookup doesn't retry after a failure, so fall back to a probe through
    gluetun's proxy (its firewall only lets that through the tunnel)."""
    info = _get("/v1/publicip/ip") or {}
    if info.get("public_ip"):
        return info
    try:
        res = requests.get(PROBE_URL, timeout=5, proxies={"http": settings.GLUETUN_PROXY, "https": settings.GLUETUN_PROXY})
        data = res.json() if res.status_code == 200 else {}
    except (requests.RequestException, ValueError):
        return None
    if not data.get("ip"):
        return None
    return {"public_ip": data["ip"], "country": data.get("country", ""), "city": data.get("city", "")}


def wait_connected(timeout: float = CONNECT_TIMEOUT) -> dict | None:
    """Wait for a tunnel after a reconnect (gluetun drops the old one before
    answering the PUT, so any connection seen afterwards is the new one)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        time.sleep(2)
        info = connection()
        if info:
            return info
    return None


def start_server_list_update() -> bool:
    """Refresh servers.json now (downloads through the tunnel)."""
    return _put("/v1/updater/status", {"status": "running"})[0]


def server_list_age() -> float | None:
    try:
        return time.time() - settings.SERVERS_FILE.stat().st_mtime
    except OSError:
        return None


def _servers(provider: str) -> list[dict] | None:
    path: Path = settings.SERVERS_FILE
    try:
        key = (path.stat().st_mtime, provider)
    except OSError:
        return None
    if _servers_cache["key"] != key:  # several MB, parse only when it changed
        try:
            data = json.loads(path.read_text()).get(provider, {}).get("servers", [])
        except (OSError, ValueError) as exc:
            log.error(f"Could not read the server list: {exc}")
            return None
        _servers_cache.update(key=key, data=data)
    return _servers_cache["data"]


def hostnames(provider: str, vpn_type: str) -> set[str] | None:
    servers = _servers(provider)
    if servers is None:
        return None
    return {s["hostname"] for s in servers if s.get("hostname") and (not vpn_type or s.get("vpn") == vpn_type)}


def locations(provider: str, vpn_type: str) -> dict[str, list[str]] | None:
    """{country: [cities]} from the server list."""
    servers = _servers(provider)
    if servers is None:
        return None
    key = (_servers_cache["key"], vpn_type)
    if _locations_cache["key"] != key:
        locs: dict[str, set] = {}
        for s in servers:
            if (vpn_type and s.get("vpn") != vpn_type) or not s.get("country"):
                continue
            cities = locs.setdefault(s["country"], set())
            if s.get("city"):
                cities.add(s["city"])
        _locations_cache.update(key=key, data={c: sorted(v) for c, v in sorted(locs.items())})
    return _locations_cache["data"]
