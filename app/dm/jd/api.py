"""JDownloader's local API (the "deprecated" API on 127.0.0.1:3128).

One request helper for everything: parameters are JSON-encoded positional
values (`?=<json>&=<json>`), errors become JdError. Callers decide whether an
error is worth logging.
"""
import json
import time

import requests

from dm import settings
from dm.log import Logger

log = Logger("[JDownloader]")

# JDownloader runs in a container and sees the downloads folder as /output
JD_DOWNLOADS_DIR = "/output"
LISTEN_TIMEOUT = 35  # events/listen long-polls up to 25 s


class JdError(Exception):
    """JDownloader unreachable or refused a request. The message is shown as is."""


_session = requests.Session()


# Note: JDownloader leaves boolean fields out of its answers when they are false
def call(path: str, *params, timeout: float | None = None):
    """GET /<path>?=<json>&=<json>… and return the "data" field."""
    try:
        res = _session.get(f"{settings.JD_API}/{path}",
                           params=[("", json.dumps(p)) for p in params],
                           timeout=timeout or settings.TIMEOUT)
    except requests.RequestException as exc:
        raise JdError(f"JDownloader not reachable: {exc.__class__.__name__}") from exc
    try:
        body = res.json()
    except ValueError:
        raise JdError(f"JDownloader sent an invalid answer to {path} (HTTP {res.status_code})") from None
    if res.status_code != 200 or not isinstance(body, dict) or "data" not in body or body.get("type"):
        kind = body.get("type") if isinstance(body, dict) else None
        raise JdError(f"JDownloader refused {path}: {kind or res.status_code}")
    return body["data"]


def is_ready() -> bool:
    try:
        call("jd/version", timeout=3)
        return True
    except JdError:
        return False


def to_host(path: str | None) -> str | None:
    """Path as reported by JDownloader (/output/...) -> path in the LXC."""
    if path and (path == JD_DOWNLOADS_DIR or path.startswith(JD_DOWNLOADS_DIR + "/")):
        return settings.get("downloads_path").rstrip("/") + path[len(JD_DOWNLOADS_DIR):]
    return path


# ── Download controller ──────────────────────────────────────────────────────
ACTIVE_STATES = {"RUNNING", "PAUSE"}


def controller_state() -> str | None:
    """RUNNING, PAUSE, STOPPED_STATE, STOPPING …"""
    return call("downloadcontroller/getCurrentState")


def start():
    call("downloadcontroller/start")


def stop():
    call("downloadcontroller/stop")


def pause(value: bool):
    call("downloadcontroller/pause", value)


def suspend(timeout: float = 30) -> str | None:
    """Stop downloads that hold connections (before the VPN reconnects).
    Returns the state for resume(), None if nothing was running."""
    state = controller_state()
    if state not in ACTIVE_STATES:
        return None
    log(f"Stopping downloads (state {state})")
    stop()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and controller_state() in ACTIVE_STATES | {"STOPPING"}:
        time.sleep(1)
    return state


def resume(state: str | None):
    """Restore a state returned by suspend()."""
    if state not in ACTIVE_STATES:
        return
    start()
    if state == "PAUSE":
        pause(True)
    log(f"Restored downloads state {state}")


# ── Download list ────────────────────────────────────────────────────────────
PACKAGE_FIELDS = {"bytesLoaded": True, "bytesTotal": True, "childCount": True, "enabled": True, "eta": True,
                  "finished": True, "running": True, "saveTo": True, "speed": True, "status": True}
LINK_FIELDS = {"status": True, "finished": True, "extractionStatus": True, "enabled": True}
LINK_LIST_FIELDS = {**LINK_FIELDS, "bytesLoaded": True, "bytesTotal": True, "host": True, "running": True,
                    "speed": True, "url": True}


def packages(fields: dict | None = None) -> list[dict]:
    return call("downloadsV2/queryPackages", fields or PACKAGE_FIELDS) or []


def links(package_ids: list[int], fields: dict | None = None) -> list[dict]:
    query = {**(fields or LINK_FIELDS), "packageUUIDs": package_ids, "maxResults": -1, "startAt": 0}
    return call("downloadsV2/queryLinks", query) or []


def set_enabled(enabled: bool, package_ids: list[int], link_ids: list[int] | None = None):
    call("downloadsV2/setEnabled", enabled, link_ids or [], package_ids)


def force_start(package_ids: list[int]):
    set_enabled(True, package_ids)
    call("downloadsV2/forceDownload", [], package_ids)


def stop_package(package_id: int):
    """Abort a package's running downloads without leaving it disabled."""
    set_enabled(False, [package_id])
    set_enabled(True, [package_id])


def remove_packages(package_ids: list[int]):
    call("downloadsV2/removeLinks", [], package_ids)


def remove_links(link_ids: list[int]):
    call("downloadsV2/removeLinks", link_ids, [])


# ── Link grabber ─────────────────────────────────────────────────────────────
# JDownloader answers the available*Count flags as onlineCount, offlineCount …
GRABBER_FIELDS = {"availableOfflineCount": True, "availableOnlineCount": True, "availableTempUnknownCount": True,
                  "availableUnknownCount": True, "bytesTotal": True, "childCount": True, "hosts": True,
                  "enabled": True, "saveTo": True}
GRABBER_LINK_FIELDS = {"availability": True, "bytesTotal": True, "host": True, "url": True, "enabled": True,
                       "status": True}


def grabber_packages() -> list[dict]:
    return call("linkgrabberv2/queryPackages", GRABBER_FIELDS) or []


def grabber_links(package_ids: list[int] | None = None) -> list[dict]:
    query = {**GRABBER_LINK_FIELDS, "maxResults": -1, "startAt": 0}
    if package_ids:
        query["packageUUIDs"] = package_ids
    return call("linkgrabberv2/queryLinks", query) or []


def grabber_add(links: str):
    """Hand links (one or more URLs, any text) to the link crawler."""
    call("linkgrabberv2/addLinks", {"links": links, "autostart": False})


def grabber_remove(link_ids: list[int], package_ids: list[int]):
    call("linkgrabberv2/removeLinks", link_ids, package_ids)


def move_to_downloads(package_ids: list[int]):
    call("linkgrabberv2/moveToDownloadlist", [], package_ids)


def move_links_to_downloads(link_ids: list[int]):
    call("linkgrabberv2/moveToDownloadlist", link_ids, [])


# ── Dialogs ──────────────────────────────────────────────────────────────────
def dialogs() -> list[int]:
    data = call("dialogs/list")
    return data if isinstance(data, list) else []


def dialog(dialog_id: int) -> dict | None:
    return call("dialogs/get", dialog_id, False, True)


def answer_dialog(dialog_id: int, data: dict):
    call("dialogs/answer", dialog_id, data)


# ── Events ───────────────────────────────────────────────────────────────────
def subscribe(subscriptions: list[str], exclusions: list[str] | None = None) -> int:
    return call("events/subscribe", subscriptions, exclusions or [])["subscriptionid"]


def listen(subscription_id: int) -> list[dict]:
    """Long-poll: returns as soon as events arrive, or [] after ~25 s."""
    return call("events/listen", subscription_id, timeout=LISTEN_TIMEOUT) or []


def unsubscribe(subscription_id: int):
    call("events/unsubscribe", subscription_id)


# ── Settings (JDownloader stores them itself, they survive its restarts) ─────
def config_get(interface: str, storage: str | None, key: str):
    return call("config/get", interface, storage, key)


def config_set(interface: str, storage: str | None, key: str, value):
    if not call("config/set", interface, storage, key, value):
        raise JdError(f"JDownloader did not accept the value for {key}")


def config_list(pattern: str) -> list[dict]:
    """Settings matching a regex, with value, default, options and description."""
    return call("config/list", pattern, True, True, True, True) or []


# ── Archive passwords (extraction settings) ──────────────────────────────────
_PASSWORDS = ("org.jdownloader.extensions.extraction.ExtractionConfig",
              "cfg/org.jdownloader.extensions.extraction.ExtractionExtension", "PasswordList")


def passwords() -> list[str]:
    return list(config_get(*_PASSWORDS) or [])


def add_password(password: str) -> list[str]:
    """Add with JDownloader's own call: it appends to its list, so nothing else
    in the list can be overwritten (writing the whole list back would drop
    passwords added meanwhile, e.g. in JDownloader's settings screen)."""
    if not password.strip():
        raise JdError("Enter a password")
    if password in passwords():
        raise JdError("JDownloader already has this password")
    call("extraction/addArchivePassword", password)
    current = passwords()
    if password not in current:
        raise JdError("JDownloader accepted the password but doesn't list it")
    log(f"Added an archive password ({len(password)} characters)")
    return current


def remove_password(password: str) -> list[str]:
    """JDownloader has no call to remove one, so the list is written back;
    it is read right before to keep the window for lost changes small."""
    current = passwords()
    if password not in current:
        raise JdError("JDownloader doesn't have this password (anymore)")
    config_set(*_PASSWORDS, [p for p in current if p != password])
    remaining = passwords()
    log(f"Removed an archive password ({len(password)} characters)")
    return remaining


# ── Premium accounts ─────────────────────────────────────────────────────────
# accountsV2 returns "username" only when asked for "userName"
_ACCOUNT_FIELDS = {"userName": True, "errorType": True, "errorString": True, "enabled": True,
                   "trafficLeft": True, "trafficMax": True, "validUntil": True}
_ACCOUNT_ERRORS = {
    "INVALID": "Login invalid: wrong username or password",
    "EXPIRED": "Account expired",
    "TEMP_DISABLED": "Temporarily disabled by the hoster, JDownloader retries later",
    "PLUGIN_DEFECT": "JDownloader's plugin for this hoster is defect",
}
_hosters: dict = {"at": 0.0, "data": None}
ACCOUNT_CHECK_TIMEOUT = 25


def premium_hosters() -> list[str]:
    """Hosters JDownloader supports accounts for (cached for an hour)."""
    if _hosters["data"] is None or time.monotonic() - _hosters["at"] > 3600:
        _hosters.update(at=time.monotonic(), data=sorted(call("accounts/listPremiumHoster") or []))
    return _hosters["data"]


def accounts() -> list[dict]:
    """[{uuid, hoster, username, enabled, ok, error_type, error, traffic_left,
    traffic_max, valid_until}]; ok is None while JDownloader hasn't checked."""
    raw = call("accountsV2/listAccounts", _ACCOUNT_FIELDS) or []
    try:  # the old API's "valid" stays true until a check fails
        valid = {a.get("uuid"): (a.get("infoMap") or {}).get("valid")
                 for a in call("accounts/queryAccounts", {"valid": True}) or []}
    except JdError:
        valid = {}
    result = []
    for a in raw:
        error_type = a.get("errorType") or ""
        checked = a.get("validUntil", -1) > 0 or a.get("trafficMax", -1) > 0 or a.get("trafficLeft", -1) >= 0
        result.append({
            "uuid": a.get("uuid"), "hoster": a.get("hostname", ""), "username": a.get("username", ""),
            "enabled": bool(a.get("enabled")),
            "ok": False if error_type else (True if valid.get(a.get("uuid")) and checked else None),
            "error_type": error_type,
            "error": a.get("errorString") or _ACCOUNT_ERRORS.get(error_type, error_type),
            "traffic_left": a.get("trafficLeft", -1), "traffic_max": a.get("trafficMax", -1),
            "valid_until": a.get("validUntil", -1),
        })
    return sorted(result, key=lambda a: (a["hoster"], a["username"].casefold()))


def _find_account(hoster: str, username: str) -> dict | None:
    return next((a for a in accounts() if a["hoster"] == hoster and a["username"] == username), None)


def add_account(hoster: str, username: str, password: str) -> dict:
    """Add an account and wait for JDownloader's check. Raises JdError for an
    unknown hoster or a duplicate (JDownloader would refuse or merge them)."""
    hoster, username = hoster.strip().lower(), username.strip()
    if not hoster or not username:
        raise JdError("Enter the hoster and the username")
    if hoster not in premium_hosters():
        raise JdError(f"JDownloader has no plugin for '{hoster}', so it can't use an account there. "
                      "Pick the hoster from the suggestions (e.g. rapidgator.net)")
    if _find_account(hoster, username):
        raise JdError(f"JDownloader already has the account '{username}' for {hoster}. "
                      "Remove it first to enter a new password")
    if not call("accounts/addAccount", hoster, username, password):
        raise JdError(f"JDownloader refused the account for '{hoster}'")
    log(f"Added premium account '{username}' for {hoster}")
    deadline = time.monotonic() + ACCOUNT_CHECK_TIMEOUT
    account = _find_account(hoster, username)
    while account and account["ok"] is None and time.monotonic() < deadline:
        time.sleep(1.5)
        account = _find_account(hoster, username)
    if account is None:
        raise JdError("JDownloader accepted the account but doesn't list it")
    return account


def account_action(action: str, uuid: int):
    """remove, refresh (recheck), enable or disable."""
    path = {"remove": "accountsV2/removeAccounts", "refresh": "accountsV2/refreshAccounts",
            "enable": "accountsV2/enableAccounts", "disable": "accountsV2/disableAccounts"}[action]
    call(path, [uuid])
