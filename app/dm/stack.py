"""The container stack: gluetun (VPN), JDownloader and Firefox.

Download Machine runs natively in the LXC and owns the stack: it generates
the compose file from the settings and runs `docker compose` itself, so
there is no .env to edit. JDownloader and Firefox share gluetun's network and
only start once gluetun is healthy (VPN connected), never without the VPN.
"""
import json
import os
import subprocess
import threading
import time
from pathlib import Path

from dm import bus, settings
from dm.log import Logger
from dm.notify import notify

log = Logger("[Stack]")
PROJECT = "download-machine"
APP_ROOT = Path(os.getenv("DM_APP_ROOT", Path(__file__).resolve().parents[2]))
STACK_DIR = settings.DATA_DIR / "stack"
COMPOSE_FILE = STACK_DIR / "compose.yml"

GLUETUN_IMAGE = "qmcgaw/gluetun:v3.41.3"
FIREFOX_IMAGE = "jlesage/firefox:v26.11.3"
JDOWNLOADER_IMAGE = "jlesage/jdownloader-2:v26.11.2"
STACK_UID = 1000  # jlesage containers run their app as uid/gid 1000

_lock = threading.Lock()          # one compose operation at a time
_state = {"busy": False, "action": "", "error": "", "updated": 0.0}


# ── Compose generation ───────────────────────────────────────────────────────
def vpn_configured(s: dict | None = None) -> bool:
    s = s or settings.snapshot()
    if s["vpn_type"] == "wireguard":
        return bool(s["wireguard_private_key"])
    return bool(s["openvpn_user"] and s["openvpn_password"])


def render(s: dict | None = None) -> dict:
    """The compose project for the current settings."""
    s = s or settings.snapshot()
    data = settings.DATA_DIR
    debug = "1" if s["container_debug"] else "0"

    gluetun_env = {
        "VPN_SERVICE_PROVIDER": "nordvpn",
        "VPN_TYPE": s["vpn_type"],
        "TZ": s["timezone"],
        # Built-in HTTP proxy (mobile devices, tunnel probe of the app)
        "HTTPPROXY": "on",
        "HTTPPROXY_LISTENING_ADDRESS": ":8888",
        # Server list refresh (the app also triggers one after every start)
        "UPDATER_PERIOD": "24h",
        # DNS through the tunnel without DNS-over-TLS and without the malware
        # blocklist: both delay DNS after connecting, gluetun's health check
        # then gives up on the server after 6s and tries the next one, which
        # made connecting take minutes (measured: 22-33s with 3-4 servers
        # thrown away, 2s without). DNS still only goes through the VPN.
        "BLOCK_MALICIOUS": "off",
        "DNS_UPSTREAM_RESOLVER_TYPE": "plain",
        # Control server (port 8000), only answers with the app's key
        "HTTP_CONTROL_SERVER_AUTH_DEFAULT_ROLE": json.dumps({"auth": "apikey", "apikey": s["gluetun_api_key"]}),
    }
    if s["vpn_type"] == "wireguard":
        gluetun_env["WIREGUARD_PRIVATE_KEY"] = s["wireguard_private_key"]
    else:
        gluetun_env["OPENVPN_USER"] = s["openvpn_user"]
        gluetun_env["OPENVPN_PASSWORD"] = s["openvpn_password"]
    # The server choice (country/city/servers) is NOT part of the compose file:
    # it is switched live through the control server and re-applied by the VPN
    # watcher whenever gluetun runs with something else. Putting it here would
    # make every server switch recreate gluetun on the next settings change.

    behind_vpn = {"gluetun": {"condition": "service_healthy"}}
    jlesage_env = {
        "USER_ID": str(STACK_UID), "GROUP_ID": str(STACK_UID), "TZ": s["timezone"],
        "VNC_LISTENING_PORT": "-1", "KEEP_APP_RUNNING": "1", "CONTAINER_DEBUG": debug,
    }
    # Fixed, so switching Firefox off never recreates gluetun (and
    # its VPN connection); a port without its web UI just refuses connections
    ports = [
        "127.0.0.1:5800:5800",   # JDownloader web UI, served by nginx at /jdownloader/
        "127.0.0.1:5801:5801",   # Firefox web UI, served by nginx at /firefox/
        "127.0.0.1:18888:8888",  # the HTTP proxy for the app only (tunnel probe)
        "9666:9666",   # Click'n'Load
        "127.0.0.1:3128:3128",  # JDownloader API, for the app only
        "127.0.0.1:8000:8000",  # gluetun control server, for the app only
    ]
    if s["proxy_enabled"]:  # the same proxy for browsers and devices on the network
        ports.append(f"{s['proxy_port']}:8888")
    jd_env = {**jlesage_env, "WEB_LISTENING_PORT": "5800", "SECURE_CONNECTION": "0",  # nginx serves it
              "WEB_FILE_MANAGER": "1", "WEB_FILE_MANAGER_ALLOWED_PATHS": "/output"}
    project = {
        "name": PROJECT,
        "services": {
            "gluetun": {
                "image": GLUETUN_IMAGE,
                "container_name": "gluetun",
                "cap_add": ["NET_ADMIN", "NET_RAW"],
                "devices": ["/dev/net/tun:/dev/net/tun"],
                "environment": gluetun_env,
                "volumes": [f"{data}/gluetun:/gluetun"],
                # Up to 5 minutes to find a server that answers (many NordVPN
                # servers ignore a key at times and gluetun tries the next one
                # every 6s), checked every 2s meanwhile: `compose up` waits for
                # it instead of giving up after ~40s with "gluetun unhealthy"
                "healthcheck": {"test": "/gluetun-entrypoint healthcheck", "interval": "10s",
                                "timeout": "10s", "start_period": "300s", "start_interval": "2s", "retries": 3},
                "ports": ports,
                "restart": "unless-stopped",
            },
            "firefox": {
                "image": FIREFOX_IMAGE,
                "container_name": "firefox",
                "network_mode": "service:gluetun",
                "depends_on": behind_vpn,
                "environment": {**jlesage_env, "WEB_LISTENING_PORT": "5801", "FF_OPEN_URL": s["firefox_open_url"]},
                "volumes": [f"{data}/firefox:/config",
                            f"{APP_ROOT}/stack/init-firefox.sh:/etc/cont-init.d/99-firefox.sh:ro"],
                "restart": "unless-stopped",
            },
            "jdownloader": {
                "image": JDOWNLOADER_IMAGE,
                "container_name": "jdownloader",
                "network_mode": "service:gluetun",
                "depends_on": behind_vpn,
                "environment": jd_env,
                "healthcheck": {"test": ["CMD-SHELL", "wget -qO- http://localhost:3128/jd/version || exit 1"],
                                "interval": "15s", "timeout": "5s", "start_period": "60s", "retries": 3},
                "volumes": [f"{data}/jdownloader:/config",
                            f"{s['downloads_path']}:/output",
                            f"{APP_ROOT}/stack/init-jdownloader.sh:/etc/cont-init.d/99-init-jdownloader.sh:ro"],
                "restart": "unless-stopped",
            },
        },
    }
    if not s["firefox_enabled"]:
        del project["services"]["firefox"]  # `up --remove-orphans` removes the container
    return project


def web_uis(s: dict | None = None) -> dict:
    """Which web interfaces the dashboard can open."""
    s = s or settings.snapshot()
    return {"jdownloader": True, "firefox": bool(s["firefox_enabled"])}


def _share_setup(s: dict) -> tuple:
    """What the SMB mounts depend on (the login only matters with a share)."""
    used = bool(s["movies_share"] or s["series_share"] or s["videos_share"])
    return (s["movies_share"], s["series_share"], s["videos_share"],
            (s["smb_user"], s["smb_password"], s["smb_domain"]) if used else None)


def restart_needed(new: dict, old: dict | None = None) -> str:
    """What applying `new` needs: "shares" (remount + restart), "stack"
    (containers recreated) or "" (nothing restarts)."""
    old = old or settings.snapshot()
    if _share_setup(new) != _share_setup(old):
        return "shares"
    if vpn_configured(new) and render(new) != render(old):
        return "stack"
    return ""


def write_compose(s: dict | None = None) -> bool:
    """Write the compose file (JSON is valid YAML). Returns True if it changed."""
    content = json.dumps(render(s), indent=2) + "\n"
    STACK_DIR.mkdir(parents=True, exist_ok=True)
    for sub in ("gluetun", "firefox", "jdownloader"):
        (settings.DATA_DIR / sub).mkdir(parents=True, exist_ok=True)
    if COMPOSE_FILE.exists() and COMPOSE_FILE.read_text() == content:
        return False
    tmp = COMPOSE_FILE.with_suffix(".tmp")
    tmp.write_text(content)
    os.chmod(tmp, 0o600)  # contains the VPN key / password
    os.replace(tmp, COMPOSE_FILE)
    return True


# ── docker compose ───────────────────────────────────────────────────────────
def compose_cmd(*args: str) -> list[str]:
    return ["docker", "compose", "-p", PROJECT, "-f", str(COMPOSE_FILE), *args]


def _compose(*args: str, timeout: int = 600) -> subprocess.CompletedProcess:
    cmd = compose_cmd(*args)
    log.debug(f"Running: docker compose {' '.join(args)}")
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def _tail(proc: subprocess.CompletedProcess) -> str:
    out = (proc.stderr or proc.stdout or "").strip().splitlines()
    return out[-1] if out else f"exit code {proc.returncode}"


_containers: dict = {}  # last `docker compose ps` result


def status(refresh: bool = True) -> dict:
    """{"busy", "action", "error", "vpn_configured", "containers": {name: {state, health}}}"""
    global _containers
    if not refresh:
        return {**_state, "vpn_configured": vpn_configured(), "web_uis": web_uis(), "containers": _containers}
    containers = {}
    if COMPOSE_FILE.exists():
        try:
            proc = _compose("ps", "--all", "--format", "json", timeout=20)
            for line in proc.stdout.splitlines():
                line = line.strip()
                if not line:
                    continue
                items = json.loads(line)
                for c in items if isinstance(items, list) else [items]:
                    containers[c.get("Service", c.get("Name", "?"))] = {
                        "state": c.get("State", ""), "health": c.get("Health", ""),
                    }
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            log.debug(f"docker compose ps failed: {exc}")
    _containers = containers
    return {**_state, "vpn_configured": vpn_configured(), "web_uis": web_uis(), "containers": containers}


def _set_state(action: str = "", error: str = "", busy: bool = False):
    _state.update(action=action, error=error, busy=busy, updated=time.time())
    bus.publish("stack", status(refresh=False))


MONITOR_INTERVAL = 15


def monitor():
    """Container health for the dashboard (no events from Docker here):
    checked every MONITOR_INTERVAL seconds while a browser is watching."""
    while True:
        if bus.has_subscribers() and COMPOSE_FILE.exists():
            bus.publish("stack", status())
        time.sleep(MONITOR_INTERVAL)


def _up() -> bool:
    proc = _compose("up", "-d", "--remove-orphans")
    if proc.returncode == 0:
        return True
    msg = _tail(proc)
    if "unhealthy" in msg or "service_healthy" in msg:
        msg = ("The VPN did not connect (gluetun unhealthy), so JDownloader and Firefox were not started. "
               "Check the VPN settings, details: docker logs gluetun")
    notify("error", "JDownloader and Firefox not started", msg, "[Stack]")
    _set_state(error=msg)
    return False


def apply(kind: str = "stack", reason: str = "") -> bool:
    """Bring the containers in line with the settings.
    kind: "stack" = regenerate + `up -d` (recreates what changed),
          "shares" = stop, remount the SMB shares, start again,
          "start" = like stack, used at app start and after updates."""
    with _lock:
        s = settings.snapshot()
        if not vpn_configured(s):
            _set_state(error="Enter the VPN login in the settings to start JDownloader and Firefox.")
            log.warning("VPN not configured yet, the stack is not started")
            return False
        _set_state(action=reason or "Applying settings", busy=True)
        try:
            if kind == "shares":
                from dm import shares
                if COMPOSE_FILE.exists():
                    _set_state(action="Stopping the containers", busy=True)
                    _compose("down")
                _set_state(action="Mounting the shares", busy=True)
                problems = shares.apply(s)
                if problems:
                    notify("error", "SMB share not mounted", "; ".join(problems), "[Shares]")
            write_compose(s)
            _set_state(action="Starting the containers (waiting for the VPN)", busy=True)
            ok = _up()
            if ok:
                _set_state()
                log.success("Stack is up")
                # the new containers run: older image versions can go
                threading.Thread(target=remove_old_images, daemon=True, name="image-cleanup").start()
            return ok
        except (OSError, subprocess.SubprocessError) as exc:
            log.error(f"Applying the stack failed: {exc}")
            _set_state(error=str(exc))
            return False
        finally:
            if _state["busy"]:
                _set_state(error=_state["error"])


START_RETRY = 120
_last_start_try = 0.0


def ensure_started() -> bool:
    """Start JDownloader/Firefox if the VPN is healthy but they don't run,
    e.g. a start that gave up because gluetun took too long to connect.
    Tried at most every START_RETRY seconds. Returns True if a start began."""
    global _last_start_try
    if _state["busy"] or _lock.locked() or not COMPOSE_FILE.exists() or not vpn_configured():
        return False
    if time.monotonic() - _last_start_try < START_RETRY:
        return False
    containers = status()["containers"]
    if containers.get("gluetun", {}).get("health") != "healthy":
        return False  # `up` waits for a healthy gluetun, it would only fail again
    missing = [n for n in render()["services"] if n != "gluetun"
               and containers.get(n, {}).get("state") != "running"]
    if not missing:
        return False
    _last_start_try = time.monotonic()
    log.info(f"VPN connected, starting {', '.join(missing)}")
    apply_async("start", "VPN connected, starting " + " and ".join(missing))
    return True


def apply_async(kind: str = "stack", reason: str = ""):
    threading.Thread(target=apply, args=(kind, reason), daemon=True, name="stack-apply").start()


def stop_all():
    """Stop all containers (for "Restart everything"; the app starts them again)."""
    with _lock:
        _set_state(action="Restarting everything", busy=True)
        if COMPOSE_FILE.exists():
            _compose("down")


IMAGES = (GLUETUN_IMAGE, FIREFOX_IMAGE, JDOWNLOADER_IMAGE)


def remove_old_images() -> list[str]:
    """Remove older versions of the stack's images (an update leaves the
    previous ones behind, about 2 GB each time) and Docker's untagged
    leftovers. `docker image rm` without force: an image a container still
    uses is never removed. Returns the removed images."""
    repos = {image.rsplit(":", 1)[0] for image in IMAGES}
    try:
        listed = subprocess.run(["docker", "images", "--format", "{{.Repository}}:{{.Tag}}"],
                                capture_output=True, text=True, timeout=60).stdout.split()
    except (OSError, subprocess.SubprocessError) as exc:
        log.debug(f"Listing images failed: {exc}")
        return []
    old = [i for i in listed
           if i.rsplit(":", 1)[0] in repos and i not in IMAGES and not i.endswith(":<none>")]
    removed = []
    for image in old:
        proc = subprocess.run(["docker", "image", "rm", image], capture_output=True, text=True, timeout=300)
        if proc.returncode == 0:
            removed.append(image)
        else:
            log.debug(f"Not removed {image}: {_tail(proc)}")
    subprocess.run(["docker", "image", "prune", "-f"], capture_output=True, timeout=300)  # untagged leftovers
    if removed:
        log.info(f"Removed old images: {', '.join(removed)}")
    return removed


def pull_images() -> bool:
    with _lock:
        write_compose()
        proc = _compose("pull", timeout=1800)
        if proc.returncode != 0:
            log.error(f"Pulling images failed: {_tail(proc)}")
            return False
        return True
