"""Missing details from the internet (TMDB): German titles, English if there is none.

Looks up a folder waiting in "Sort into library":
- movie: title and year,
- TV show: show title, year and the title of every episode file.
Videos aren't looked up. Titles are German when TMDB has a German
translation, else English, else the original title.

Lookups run one at a time in a worker thread. While one runs for a folder,
the folder is marked in the web UI and the organizer waits for it before it
copies anything (ensure()). With the "scrape" switch on, new folders are
looked up on their own (by the scanner) and the organizer looks a folder up
first if that hasn't happened yet. Results survive restarts (state.json).
"""
import re
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

import requests

from dm import bus, settings, state
from dm.log import Logger

log = Logger("[Metadata]")

API = "https://api.themoviedb.org/3"
RECHECK_S = 600
# What TMDB shows when an episode has no title in a language
_PLACEHOLDER = re.compile(r"^(episode|folge|épisode|episodio)\s*\d+$", re.IGNORECASE)


class LookupError_(Exception):
    """A reason to show on the card (nothing found, no key, ...)."""


# ── API key status (published as "metadata") ─────────────────────────────────
_status = {"ok": False, "error": "Not checked yet"}
_check_lock = threading.Lock()


def status() -> dict:
    return dict(_status)


def ready() -> bool:
    return _status["ok"]


def _set(ok: bool, error: str = ""):
    new = {"ok": ok, "error": error}
    if new != _status:
        _status.update(new)
        bus.publish("metadata", status())


def _get(path: str, **params) -> dict:
    key = settings.get("tmdb_api_key")
    headers = {"Accept": "application/json"}
    if key.startswith("eyJ"):  # "API Read Access Token" (v4)
        headers["Authorization"] = f"Bearer {key}"
    else:                      # "API Key" (v3)
        params["api_key"] = key
    res = requests.get(API + path, params=params, headers=headers, timeout=settings.TIMEOUT)
    res.raise_for_status()
    return res.json()


def check() -> dict:
    with _check_lock:
        if not settings.get("tmdb_api_key"):
            _set(False, "No TMDB API key set")
            return status()
        try:
            _get("/configuration")
            _set(True)
        except requests.HTTPError as exc:
            code = exc.response.status_code
            _set(False, "TMDB rejected the API key" if code in (401, 403) else f"TMDB answered HTTP {code}")
        except requests.RequestException as exc:
            _set(False, f"TMDB not reachable ({exc.__class__.__name__})")
        return status()


def run():
    """Checks the key on start and every RECHECK_S."""
    while True:
        check()
        time.sleep(RECHECK_S)


# ── TMDB lookups ─────────────────────────────────────────────────────────────
def _pick_translation(kind: str, tmdb_id: int, field: str) -> str | None:
    """German (Germany first), else English (US first)."""
    translations = _get(f"/{kind}/{tmdb_id}/translations").get("translations", [])
    for lang, country in (("de", "DE"), ("de", None), ("en", "US"), ("en", None)):
        for t in translations:
            if t.get("iso_639_1") == lang and (country is None or t.get("iso_3166_1") == country):
                value = ((t.get("data") or {}).get(field) or "").strip()
                if value:
                    return value
    return None


def _year(date: str | None) -> int | None:
    return int(date[:4]) if date and date[:4].isdigit() else None


def _search(kind: str, title: str, year) -> dict:
    year_param = "year" if kind == "movie" else "first_air_date_year"
    params = {"query": title, "language": "de-DE", "include_adult": "false"}
    results = _get(f"/search/{kind}", **params, **({year_param: year} if year else {})).get("results", [])
    if not results and year:  # the year in the name may be off
        results = _get(f"/search/{kind}", **params).get("results", [])
    if not results:
        raise LookupError_(f"TMDB knows no {'movie' if kind == 'movie' else 'TV show'} called '{title}'"
                           + (f" ({year})" if year else ""))
    return results[0]


def find_movie(title: str, year=None) -> dict:
    m = _search("movie", title, year)
    return {"tmdb": m["id"], "title": _pick_translation("movie", m["id"], "title") or m.get("title") or m.get("original_title"),
            "year": _year(m.get("release_date"))}


def find_show(title: str, year=None) -> dict:
    s = _search("tv", title, year)
    return {"tmdb": s["id"], "title": _pick_translation("tv", s["id"], "name") or s.get("name") or s.get("original_name"),
            "year": _year(s.get("first_air_date"))}


def season_titles(show_id: int, season: int) -> dict[int, str]:
    """{episode number: title}, German where TMDB has one, else English."""
    def titles(language: str) -> dict[int, str]:
        try:
            episodes = _get(f"/tv/{show_id}/season/{season}", language=language).get("episodes", [])
        except requests.HTTPError as exc:
            if exc.response.status_code == 404:
                return {}
            raise
        out = {}
        for e in episodes:
            name = (e.get("name") or "").strip()
            if name and not _PLACEHOLDER.match(name):
                out[e.get("episode_number")] = name
        return out
    german = titles("de-DE")
    english = titles("en-US")
    return {**english, **german}


# ── Lookup jobs ──────────────────────────────────────────────────────────────
_results: dict[str, dict] = state.get("metadata", {}) or {}
_busy: dict[str, list | None] = {}   # folder -> files being looked up (None = the whole folder)
_cond = threading.Condition()
_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="metadata")
_listeners: list = []


def on_change(fn):
    _listeners.append(fn)


def _changed():
    for fn in _listeners:
        fn()


def busy(path) -> bool:
    with _cond:
        return str(path) in _busy


def busy_files(path) -> list | None:
    with _cond:
        return _busy.get(str(path))


def result(path) -> dict | None:
    with _cond:
        r = _results.get(str(path))
        return dict(r) if r else None


def forget_missing(existing: set[str]):
    """Drop results of folders that are gone (organized or deleted)."""
    with _cond:
        gone = [k for k in _results if k not in existing and k not in _busy]
        for k in gone:
            del _results[k]
        if gone:
            state.put("metadata", _results)


def lookup(path, hint: dict | None = None, rels: list[str] | None = None) -> Future | None:
    """Queue a lookup of a folder (or of some episode files in it). hint: what
    the web form says (type, title, year, files: {rel: {season, episode}}).
    Returns None if one is already running for the folder."""
    key = str(path)
    with _cond:
        if key in _busy:
            return None
        _busy[key] = list(rels) if rels else None
    _changed()
    return _executor.submit(_job, Path(path), hint or {}, rels)


def wait(path):
    with _cond:
        while str(path) in _busy:
            _cond.wait()


def _job(path: Path, hint: dict, rels: list[str] | None):
    key = str(path)
    try:
        res = _scrape(path, hint, rels)
        log.info(f"Looked up '{path.name}': {res.get('title')}"
                 + (f" ({res['year']})" if res.get("year") else "")
                 + (f", {sum(1 for f in res.get('files', {}).values() if f.get('episode_title'))} episode titles"
                    if res.get("type") == "episode" else ""))
    except LookupError_ as exc:
        res = {**(_results.get(key) or {}), "error": str(exc), "at": time.time()}
        log.warning(f"'{path.name}': {exc}")
    except requests.HTTPError as exc:
        code = exc.response.status_code
        res = {**(_results.get(key) or {}), "at": time.time(),
               "error": "TMDB rejected the API key" if code in (401, 403) else f"TMDB answered HTTP {code}"}
        if code in (401, 403):
            _set(False, "TMDB rejected the API key")
    except (requests.RequestException, ValueError) as exc:
        res = {**(_results.get(key) or {}), "error": f"TMDB not reachable ({exc.__class__.__name__})", "at": time.time()}
    except Exception as exc:  # never leave the folder marked as busy
        res = {**(_results.get(key) or {}), "error": f"{exc.__class__.__name__}: {exc}", "at": time.time()}
        log.error(f"Looking up '{path.name}' failed: {res['error']}")
    finally:
        with _cond:
            if path.exists():
                _results[key] = res
                state.put("metadata", _results)
            _busy.pop(key, None)
            _cond.notify_all()
        _changed()
    return res


def _first(value):
    return value[0] if isinstance(value, list) else value


def _scrape(path: Path, hint: dict, rels: list[str] | None) -> dict:
    from dm.library import names, organizer  # organizer imports this module
    if not ready():
        raise LookupError_(status()["error"] or "No working TMDB API key")
    info = names.guess(path.name)
    excluded = organizer._excluded(path)
    root = organizer.content_root(path)
    videos = [f for f in organizer._files(root, excluded) if organizer._is_video(f)]
    kind = hint.get("type") if hint.get("type") in names.TYPES else names.media_type_of(info, [v.name for v in videos])
    title = (hint.get("title") or info.get("title") or "").strip()
    year = hint.get("year") or info.get("year")
    if kind == "video":
        raise LookupError_("Videos aren't looked up, only movies and TV shows")
    if not title:
        raise LookupError_("No title to search for")
    if kind == "movie":
        return {"type": "movie", **find_movie(title, year), "error": None, "at": time.time()}

    show = find_show(title, year)
    previous = (_results.get(str(path)) or {}) if rels else {}
    files = dict(previous.get("files", {})) if previous.get("tmdb") == show["tmdb"] else {}
    seasons: dict[int, dict] = {}
    for video in videos:
        rel = str(video.relative_to(path))
        if rels and rel not in rels:
            continue
        ep = organizer.episode_info(info, video, root)
        own = (hint.get("files") or {}).get(rel) or {}
        try:
            season = int(own.get("season") or _first(ep.get("season")) or 1)
            episode = int(own.get("episode") or _first(ep.get("episode")))
        except (TypeError, ValueError):
            continue  # no episode number to look up
        if season not in seasons:
            seasons[season] = season_titles(show["tmdb"], season)
        name = seasons[season].get(episode)
        files[rel] = {"episode_title": name} if name else {}
    return {"type": "episode", **show, "files": files, "error": None, "at": time.time()}


def ensure(path, kind: str, hint: dict) -> dict:
    """For the organizer: wait for a running lookup of this folder; with the
    "scrape" switch on, look it up first if that hasn't happened. Returns the
    result (empty if none)."""
    while True:
        wait(path)
        if (kind not in ("movie", "episode") or not settings.toggle("scrape").is_set() or not ready()
                or result(path)):
            break
        job = lookup(path, {**hint, "type": kind})
        if job is not None:
            job.result()
            break
    return result(path) or {}
