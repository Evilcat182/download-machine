"""Refresh a Plex library after organizing, and whether the Plex login works."""
import threading
import time

import requests

from dm import bus, settings
from dm.log import Logger

log = Logger("[Plex]")

_GUESS_NAMES = {"movie": ["filme", "movies"], "show": ["serien", "series", "tv shows"],
                "video": ["videos", "other videos", "home videos", "videos & clips"]}
_LIB_SETTING = {"movie": "plex_movie_lib_name", "show": "plex_show_lib_name", "video": "plex_video_lib_name"}


def _request(path: str):
    res = requests.get(f"{settings.get('plex_api_root').rstrip('/')}{path}",
                       headers={"X-Plex-Token": settings.get("plex_token"), "Accept": "application/json"},
                       timeout=settings.TIMEOUT)
    res.raise_for_status()
    return res


# Last check of the Plex address and token, published as "plex"
_status = {"ok": False, "server": "", "error": "Not checked yet"}
_check_lock = threading.Lock()
RECHECK_S = 600


def status() -> dict:
    return dict(_status)


def ready() -> bool:
    return _status["ok"]


def _set(ok: bool, server: str = "", error: str = ""):
    new = {"ok": ok, "server": server, "error": error}
    if new != _status:
        _status.update(new)
        bus.publish("plex", status())


def check() -> dict:
    """Ask Plex with the saved token whether it accepts it."""
    with _check_lock:
        root, token = settings.get("plex_api_root"), settings.get("plex_token")
        if not (root and token):
            _set(False, error="Plex address or token not set")
            return status()
        try:
            info = _request("/").json()["MediaContainer"]
            _set(True, server=info.get("friendlyName") or root)
        except requests.HTTPError as exc:
            code = exc.response.status_code
            _set(False, error="Plex rejected the token" if code in (401, 403) else f"Plex answered HTTP {code}")
        except (requests.RequestException, ValueError, KeyError) as exc:
            _set(False, error=f"Plex not reachable at {root} ({exc.__class__.__name__})")
        return status()


def run():
    """Checks the login on start and every RECHECK_S (Plex may come and go)."""
    while True:
        check()
        time.sleep(RECHECK_S)


def scan(lib_type: str):
    """lib_type: "movie", "show" or "video" (Plex calls "Other videos" a movie
    library). Logs instead of raising."""
    if not (settings.get("plex_api_root") and settings.get("plex_token")):
        log.warning("Plex address or token not set, skipping the library scan")
        return
    wanted = settings.get(_LIB_SETTING[lib_type])
    plex_type = "show" if lib_type == "show" else "movie"
    names = [wanted.casefold()] if wanted else _GUESS_NAMES[lib_type]
    try:
        sections = _request("/library/sections").json()["MediaContainer"].get("Directory", [])
        section = next((s for s in sections if s.get("type") == plex_type and s.get("title", "").casefold() in names), None)
        if section is None:
            if lib_type == "video" and not wanted:
                log.info("No Plex library for videos, skipping the scan")
            else:
                log.error(f"No {lib_type} library named {', '.join(names)} in Plex")
            return
        _request(f"/library/sections/{section['key']}/refresh")
    except requests.HTTPError as exc:
        log.error(f"Plex answered HTTP {exc.response.status_code}")
        if exc.response.status_code in (401, 403):
            _set(False, error="Plex rejected the token")
        return
    except (requests.RequestException, ValueError, KeyError) as exc:
        log.error(f"Plex not reachable at {settings.get('plex_api_root')}: {exc.__class__.__name__}")
        return
    log.info(f"Scan started for the library '{section['title']}'")
