"""Settings of Download Machine, edited only in the web UI.

All settings live in one JSON file (DATA_DIR/settings.json, root-only).
Each setting declares what a change needs:

    live    used right away
    stack   the containers (gluetun, JDownloader, Firefox) are recreated
    shares  the SMB shares are remounted and the stack is restarted

JDownloader's own settings (accounts, archive passwords, download options)
are not stored here: the web UI reads and writes them in JDownloader.
"""
import json
import os
import re
import secrets
import threading
from pathlib import Path

from dm.log import Logger, set_debug

log = Logger("[Settings]")

DATA_DIR = Path(os.getenv("DM_DATA_DIR", "/var/lib/download-machine"))
SETTINGS_FILE = DATA_DIR / "settings.json"

# Fixed internal values
JD_API = "http://127.0.0.1:3128"          # JDownloader API, published on localhost only
GLUETUN_API = "http://127.0.0.1:8000"     # gluetun control server, localhost only
GLUETUN_PROXY = "http://127.0.0.1:18888"  # gluetun HTTP proxy for the app only (tunnel probe)
# Ports Download Machine uses itself, not available for the browser proxy
RESERVED_PORTS = {80, 3128, 5800, 5801, 8000, 8081, 9666, 18888}
SERVERS_FILE = DATA_DIR / "gluetun" / "servers.json"
TIMEOUT = 10                              # seconds for API requests

# //server/share[/folder]: no spaces in the server name, spaces allowed in share and folder names
_SHARE_RE = re.compile(r"^//[^/\s]+/[^/\s][^/]*(/.*)?$")
_WG_KEY_RE = re.compile(r"^[A-Za-z0-9+/]{43}=$")

_DEFAULT_MOVIES = {
    "folder_template_name": "{title} {year_in_brackets}",
    "file_template_name":   "{dotted_title}.{year}.{video_codec}.{screen_size}",
    "mandatory": ["title", "dotted_title", "year", "video_codec", "screen_size"],
}
_DEFAULT_SERIES = {
    "folder_template_name":         "{title} {year_in_brackets}",
    "file_template_name":           "{dotted_title}.{season_and_episode}.{dotted_episode_title}.{video_codec}.{screen_size}",
    "episode_folder_template_name": "{dotted_title}.{season_and_episode}.{dotted_episode_title}.{video_codec}.{screen_size}",
    "mandatory": ["title", "dotted_title", "season_and_episode", "video_codec", "screen_size"],
}
_DEFAULT_VIDEOS = {
    "folder_template_name": "{title}",
    "file_template_name":   "{title}",
    "mandatory": ["title"],
}
_DEFAULT_EXCLUDES = [
    {"Pattern": p, "Dir": d, "CS": False} for p, d in [
        ("*.nfo", False), ("*.jpg", False), ("*.txt", False), ("*.url", False), ("*.iso", False),
        ("*-sample.*", False), ("sample.*", False), ("proof", True), ("sample", True)]
]

HEIGHTS = ["480", "576", "720", "1080", "1440", "2160"]  # largest video height after encoding

# key: (default, type, apply, extra)
_SCHEMA: dict[str, tuple] = {
    # Automation toggles
    "linkgrabber":   (True,  bool, "live", {"toggle": True}),
    "downloads":     (True,  bool, "live", {"toggle": True}),
    "plex":          (True,  bool, "live", {"toggle": True}),
    "delete_source": (False, bool, "live", {"toggle": True}),
    "dialogs":       (True,  bool, "live", {"toggle": True}),
    "scrape":        (False, bool, "live", {"toggle": True}),
    "encode":        (False, bool, "live", {"toggle": True}),
    # What a YouTube link downloads unless chosen otherwise on the dashboard
    "youtube_mode":  ("video", str, "live", {"choices": ["video", "audio"]}),
    # VPN account (gluetun)
    "vpn_type":              ("wireguard", str, "stack", {"choices": ["wireguard", "openvpn"]}),
    "wireguard_private_key": ("", str, "stack", {}),
    "openvpn_user":          ("", str, "stack", {}),
    "openvpn_password":      ("", str, "stack", {}),
    # HTTP proxy through the VPN for other browsers and devices on the network
    "proxy_enabled":         (True, bool, "stack", {}),
    "proxy_port":            (8888, int, "stack", {"port": True}),
    # VPN server, switched live through gluetun's control server
    "vpn_country":          ("", str, "internal", {}),   # "" = any country, gluetun's choice
    "vpn_city":             ("", str, "internal", {}),
    "vpn_server":           ("", str, "internal", {}),   # "", "fastest" or a hostname
    "vpn_hostnames":        ([], list, "internal", {}),
    "vpn_resume_downloads": ("", str, "internal", {}),
    # Folders: fixed local paths; movies and series can be an SMB share mounted there
    "downloads_path":     ("/data/downloads", str, "shares", {"path": True, "readonly": True}),
    "movie_destination":  ("/data/movies", str, "shares", {"path": True, "readonly": True}),
    "series_destination": ("/data/series", str, "shares", {"path": True, "readonly": True}),
    "movies_share":       ("", str, "shares", {"share": True}),
    "series_share":       ("", str, "shares", {"share": True}),
    "video_destination":  ("/data/videos", str, "shares", {"path": True, "readonly": True}),
    "videos_share":       ("", str, "shares", {"share": True}),
    "smb_user":           ("", str, "shares", {}),
    "smb_password":       ("", str, "shares", {}),
    "smb_domain":         ("", str, "shares", {}),
    # Firefox
    "firefox_open_url": ("", str, "stack", {}),
    "firefox_enabled":  (True, bool, "stack", {}),
    # Plex
    "plex_api_root":       ("", str, "live", {}),
    "plex_token":          ("", str, "live", {}),
    "plex_movie_lib_name": ("", str, "live", {}),
    "plex_show_lib_name":  ("", str, "live", {}),
    "plex_video_lib_name": ("", str, "live", {}),
    # Metadata (TMDB)
    "tmdb_api_key":        ("", str, "live", {}),
    # Organizer
    "movie_settings":          (_DEFAULT_MOVIES, dict, "live", {}),
    "series_settings":         (_DEFAULT_SERIES, dict, "live", {}),
    "video_settings":          (_DEFAULT_VIDEOS, dict, "live", {}),
    "organizer_excludes":      (_DEFAULT_EXCLUDES, list, "live", {}),
    "video_extensions":        ([".mkv", ".mp4", ".avi", ".m4v", ".mov", ".wmv"], list, "live", {}),
    "media_confidence_fields": (["screen_size", "source", "video_codec", "audio_codec"], list, "live", {}),
    # Encoding on a desktop worker (dm.encode) and audio downloads to MP3
    "encode_movie_height":  ("1080", str, "live", {"choices": HEIGHTS}),
    "encode_series_height": ("720", str, "live", {"choices": HEIGHTS}),
    "encode_quality":       (26, int, "live", {"range": (15, 40)}),
    "encode_offline":       ("wait", str, "live", {"choices": ["wait", "skip"]}),
    "audio_mp3":            (True, bool, "live", {}),
    # Advanced
    "debug":           (False, bool, "live", {}),
    "container_debug": (False, bool, "stack", {}),
    "timezone":        ("Europe/Berlin", str, "stack", {}),
    # Internal
    "gluetun_api_key": ("", str, "internal", {}),
    "encode_token":    ("", str, "internal", {}),   # the desktop workers log in with it
}


class SettingsError(ValueError):
    """Invalid values: {key: message}."""

    def __init__(self, errors: dict[str, str]):
        super().__init__("; ".join(f"{k}: {v}" for k, v in errors.items()))
        self.errors = errors


_store: dict = {}
_toggles: dict[str, threading.Event] = {k: threading.Event() for k, s in _SCHEMA.items() if s[3].get("toggle")}
_lock = threading.RLock()


def _convert(key: str, value):
    default, typ, _apply, extra = _SCHEMA[key]
    if typ is bool:
        return value if isinstance(value, bool) else str(value).strip().lower() in ("1", "true", "yes", "on")
    if typ is int:
        try:
            return int(str(value).strip())
        except ValueError:
            raise ValueError("enter a number") from None
    if typ is list:
        if isinstance(value, str):
            value = value.strip()
            value = json.loads(value) if value.startswith("[") else [v.strip() for v in value.split(",") if v.strip()]
        if not isinstance(value, list):
            raise ValueError("expected a list")
        return value
    if typ is dict:
        value = json.loads(value) if isinstance(value, str) else value
        if not isinstance(value, dict):
            raise ValueError("expected an object")
        return value
    value = "" if value is None else str(value).strip()
    if "\n" in value or "\r" in value:
        raise ValueError("line breaks are not allowed")
    if extra.get("choices") and value not in extra["choices"]:
        raise ValueError(f"must be one of {', '.join(extra['choices'])}")
    return value


def _check(key: str, value) -> None:
    """Checks beyond the type. Raises ValueError with a readable message."""
    extra = _SCHEMA[key][3]
    if extra.get("port"):
        if not 1 <= value <= 65535:
            raise ValueError("use a port between 1 and 65535")
        if value in RESERVED_PORTS:
            raise ValueError(f"port {value} is used by Download Machine itself")
    if extra.get("range") and not extra["range"][0] <= value <= extra["range"][1]:
        raise ValueError(f"use a number from {extra['range'][0]} to {extra['range'][1]}")
    if extra.get("path") and not value.startswith("/"):
        raise ValueError("use an absolute path, starting with /")
    if extra.get("share") and value and not _SHARE_RE.match(value):
        raise ValueError("use //server/share or //server/share/folder (no spaces in the server name)")
    if key == "wireguard_private_key" and value and not _WG_KEY_RE.match(value):
        if re.fullmatch(r"[A-Za-z0-9]{40,}", value):
            raise ValueError('this looks like an access token, use "Get key from token"')
        raise ValueError("a WireGuard key has 44 characters and ends in =")
    if key == "timezone" and not re.fullmatch(r"[A-Za-z0-9_+-]+(/[A-Za-z0-9_+-]+)*", value or "-/"):
        raise ValueError("use a time zone like Europe/Berlin")
    if key == "timezone" and Path("/usr/share/zoneinfo").is_dir() and not (Path("/usr/share/zoneinfo") / value).is_file():
        raise ValueError("unknown time zone, use one like Europe/Berlin")
    if key == "plex_api_root" and value and not re.match(r"^https?://", value):
        raise ValueError("start with http:// or https://")


def _save():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = SETTINGS_FILE.with_name(SETTINGS_FILE.name + ".tmp")
    tmp.write_text(json.dumps(_store, indent=2))
    os.chmod(tmp, 0o600)  # VPN key, passwords and tokens
    os.replace(tmp, SETTINGS_FILE)


def _load():
    data = {}
    if SETTINGS_FILE.exists():
        try:
            data = json.loads(SETTINGS_FILE.read_text())
        except (OSError, ValueError) as exc:
            log.error(f"Could not read {SETTINGS_FILE}: {exc}, using defaults")
    first_start = not SETTINGS_FILE.exists()
    for key, (default, *_rest) in _SCHEMA.items():
        value = json.loads(json.dumps(default))
        if key in data:
            try:
                value = _convert(key, data[key])
            except (ValueError, TypeError) as exc:
                log.error(f"Ignoring invalid saved value for '{key}': {exc}")
        if _SCHEMA[key][3].get("readonly") and value != default:
            log.warning(f"'{key}' is fixed to {default}, ignoring the saved {value}")
            value = default
        _store[key] = value
    if not _store["gluetun_api_key"]:
        _store["gluetun_api_key"] = secrets.token_hex(16)
        first_start = True
    if not _store["encode_token"]:
        _store["encode_token"] = new_token()
        first_start = True
    for key, ev in _toggles.items():
        ev.set() if _store[key] else ev.clear()
    set_debug(bool(_store["debug"]))
    # Only written on first start (or by patch()): the share units import this
    # module too, a write here could overwrite a change the app just saved.
    if first_start:
        _save()


def new_token() -> str:
    return secrets.token_urlsafe(24)


_load()


# ── Access ───────────────────────────────────────────────────────────────────
def get(key: str):
    if key == "scan_path":
        return _store["downloads_path"]
    return _store[key]


def snapshot() -> dict:
    with _lock:
        return json.loads(json.dumps(_store))


def ui_values() -> dict:
    return {k: _store[k] for k, s in _SCHEMA.items() if s[2] != "internal"}


def apply_kind(key: str) -> str:
    return _SCHEMA[key][2]


def is_ui_key(key: str) -> bool:
    return key in _SCHEMA and _SCHEMA[key][2] != "internal"


def toggle(name: str) -> threading.Event:
    """The Event of an automation toggle (set = enabled)."""
    return _toggles[name]


def toggles() -> dict[str, bool]:
    return {k: ev.is_set() for k, ev in _toggles.items()}


def preview(updates: dict, ui: bool = False) -> tuple[dict, set]:
    """Validate without saving. Returns (converted values, changed keys).
    ui=True only accepts settings the web UI may change. Raises SettingsError."""
    errors, converted = {}, {}
    for key, value in updates.items():
        if key not in _SCHEMA or (ui and not is_ui_key(key)):
            errors[key] = "unknown setting"
            continue
        try:
            converted[key] = _convert(key, value)
            _check(key, converted[key])
            if _SCHEMA[key][3].get("readonly") and converted[key] != _store[key]:
                raise ValueError("fixed, can't be changed")
        except (ValueError, TypeError) as exc:
            errors[key] = str(exc)
    if errors:
        raise SettingsError(errors)
    with _lock:
        return converted, {k for k, v in converted.items() if _store[k] != v}


def patch(updates: dict, ui: bool = False) -> set:
    """Validate everything, then update and save once. Returns the changed keys.
    ui=True only accepts settings the web UI may change. Raises SettingsError."""
    converted, _changed = preview(updates, ui)
    with _lock:
        changed = {k for k, v in converted.items() if _store[k] != v}
        _store.update(converted)
        for key in converted:
            if key in _toggles:
                _toggles[key].set() if _store[key] else _toggles[key].clear()
        if "debug" in converted:
            set_debug(bool(_store["debug"]))
        if changed:
            _save()
        return changed
