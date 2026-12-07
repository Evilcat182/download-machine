"""Encoding on a desktop worker (toggle "encode").

A finished movie or series download is encoded before it is organized when
one of its video files is larger than the target height (Settings →
Encoding: movies 1080p, series 720p) or not H265/AV1. Files that are already
H265 or AV1 at or below the target are left as they are; nothing is scaled up.

The desktop worker (encoder/dm_encoder.py) connects to Download Machine, not
the other way around: it asks for a job with a long poll (held open up to
POLL_WAIT seconds, answered at once when a job comes in), downloads the
file, encodes it with its GPU, reports its progress every few seconds and
uploads the result in chunks. Every poll and progress report counts as a
sign of life: a worker is online while it keeps asking, and a job whose
worker went quiet for LOST seconds goes back to the queue.

The result replaces the original video once it checks out (H265, same
duration); a result that is broken or not smaller keeps the original. When
every file of a folder is done, the folder is organized (with "Organize
finished downloads" on) or waits in Sort into library.

Jobs live in DATA_DIR/encode.json, so they survive restarts.
"""
import json
import os
import secrets
import threading
import time
from pathlib import Path

from dm import bus, settings
from dm.library import mediainfo, names, organizer
from dm.log import Logger
from dm.notify import notify
from dm.util import Throttle

log = Logger("[Encode]")

FILE = settings.DATA_DIR / "encode.json"
POLL_WAIT = 25      # seconds a poll is held open when there is nothing to do
ONLINE = 45         # seconds since the last sign of life a worker counts as online
LOST = 90           # seconds without a report before a running job is given back
MAX_ATTEMPTS = 3    # tries per file (failed or lost) before the original is kept
CHUNK_MAX = 256 * 1024 * 1024  # largest upload chunk accepted
GOOD_CODECS = {"H265", "AV1"}  # not encoded again when small enough

_lock = threading.RLock()
_work = threading.Condition(_lock)
_state: dict = {"folders": {}, "jobs": {}}
_workers: dict[str, dict] = {}
_listeners: list = []


def on_change(fn):
    """fn() runs when folders start or stop encoding (the Sort into library list)."""
    _listeners.append(fn)


# ── State ────────────────────────────────────────────────────────────────────
def _load():
    try:
        saved = json.loads(FILE.read_text())
    except (OSError, ValueError):
        return
    _state["folders"] = saved.get("folders", {})
    _state["jobs"] = saved.get("jobs", {})
    for job in _state["jobs"].values():  # the workers ask again after a restart
        _reset(job)


def _save():
    FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = FILE.with_name(FILE.name + ".tmp")
    tmp.write_text(json.dumps(_state))
    os.replace(tmp, FILE)


def _reset(job: dict):
    """Back to the queue (worker gone, restart): the upload starts over."""
    _drop_part(job)
    job.update(state="queued", stage="", percent=0, fps=None, eta=None, worker=None, paused=False)


def _part(job: dict) -> Path:
    video = Path(job["folder"]) / job["rel"]
    return video.with_name(f".{video.stem}.dm-encode.mkv.part")


def _drop_part(job: dict):
    try:
        _part(job).unlink()
    except OSError:
        pass


def _changed(folders: bool = False):
    publish.trigger()
    if folders:
        for fn in _listeners:
            fn()


def _size(n: int) -> str:
    return f"{n / 1e9:.1f} GB" if n >= 1e9 else f"{n / 1e6:.0f} MB"


# ── Rules ────────────────────────────────────────────────────────────────────
def target_height(media_type: str) -> int | None:
    key = {"movie": "encode_movie_height", "episode": "encode_series_height"}.get(media_type)
    return int(settings.get(key)) if key else None


def _spec(video: Path, media_type: str) -> dict | None:
    """What encoding this file needs, None when it is fine as it is."""
    limit = target_height(media_type)
    details = mediainfo.video_details(video)
    if not limit or not details.get("height"):
        return None  # unknown: rather leave it alone
    too_big = details["height"] > limit * 1.05  # 1920x1088 is still 1080p
    if not too_big and details.get("codec") in GOOD_CODECS:
        return None
    return {"src": {**details, "size": video.stat().st_size},
            "max_height": limit if too_big else None}


def media_type_of(folder: Path) -> str:
    """Movie, episode or video, the way Sort into library guesses it."""
    files = organizer._files(folder, organizer._excluded(folder))
    videos = [f for f in files if organizer._is_video(f)]
    from dm.library import metadata
    meta = metadata.result(folder) or {}
    if meta.get("type") in ("movie", "episode"):
        return meta["type"]
    return names.media_type_of(names.guess(folder.name), [v.name for v in videos])


def plan(folder: Path, media_type: str | None = None) -> tuple[str, list[tuple[Path, dict]]]:
    """(media type, [(video, spec)]) of the files that need encoding. A movie
    only encodes its main (largest) file, the one that is organized."""
    media_type = media_type or media_type_of(folder)
    if media_type not in ("movie", "episode"):
        return media_type, []
    files = organizer._files(folder, organizer._excluded(folder))
    videos = [f for f in files if organizer._is_video(f)]
    if media_type == "movie" and videos:
        videos = [max(videos, key=lambda f: f.stat().st_size)]
    out = []
    for v in sorted(videos):
        spec = _spec(v, media_type)
        if spec:
            out.append((v, spec))
    return media_type, out


# ── Workers ──────────────────────────────────────────────────────────────────
def _online(w: dict) -> bool:
    return time.time() - w["seen"] < ONLINE


def any_online() -> bool:
    with _lock:
        return any(_online(w) and not w.get("paused") and not w.get("held") for w in _workers.values())


def _touch(info: dict) -> dict:
    name = (str(info.get("name") or "worker").strip() or "worker")[:60]
    w = _workers.setdefault(name, {"name": name, "held": False})
    was_online = _online(w) if "seen" in w else False
    w.update(seen=time.time(), encoder=str(info.get("encoder") or "")[:40], gpu=str(info.get("gpu") or "")[:80],
             version=str(info.get("version") or "")[:20], paused=bool(info.get("paused")))
    if not was_online:
        log.info(f"Worker '{name}' online ({w['encoder'] or 'no encoder'})")
        _changed()
    return w


def workers() -> list[dict]:
    with _lock:
        out = []
        for w in _workers.values():
            job = next((j for j in _state["jobs"].values() if j.get("worker") == w["name"]), None)
            out.append({"name": w["name"], "online": _online(w), "encoder": w.get("encoder"), "gpu": w.get("gpu"),
                        "version": w.get("version"), "paused": w.get("paused", False), "held": w.get("held", False),
                        "seen": w.get("seen"), "job": job and job["name"]})
        return sorted(out, key=lambda w: (not w["online"], w["name"]))


def hold(name: str, held: bool) -> bool:
    """Pause a worker from the web UI: its job is suspended, it gets no new ones."""
    with _lock:
        w = _workers.get(name)
        if not w:
            return False
        w["held"] = held
        log.info(f"Worker '{name}' {'paused' if held else 'resumed'} from the web UI")
        _work.notify_all()
    _changed()
    return True


def forget(name: str) -> bool:
    with _lock:
        w = _workers.get(name)
        if not w or _online(w):
            return False
        del _workers[name]
    _changed()
    return True


# ── Folders ──────────────────────────────────────────────────────────────────
def busy(folder: str | Path) -> bool:
    with _lock:
        return str(Path(folder).resolve()) in _state["folders"]


def folder_status(folder: str | Path) -> dict | None:
    key = str(Path(folder).resolve())
    with _lock:
        rec = _state["folders"].get(key)
        if rec is None:
            return None
        jobs = [j for j in _state["jobs"].values() if j["folder"] == key]
        return {"files": rec["total"], "done": rec["total"] - len(jobs), "type": rec["type"]}


def submit(folder: str | Path, after: str = "list", manual: bool = False, media_type: str | None = None) -> str:
    """Queue the files of a folder that need encoding. Returns "queued",
    "nothing" (no file needs it) or "offline" (no worker online and the
    setting says to skip encoding then; a manual Encode always queues).
    after: "organize" (organize once encoded) or "list" (wait in Sort into library)."""
    folder = Path(folder).resolve()
    media_type, files = plan(folder, media_type)
    if not files:
        return "nothing"
    if not manual and settings.get("encode_offline") == "skip" and not any_online():
        return "offline"
    key = str(folder)
    now = time.time()
    with _lock:
        if key in _state["folders"]:
            return "queued"
        _state["folders"][key] = {"name": folder.name, "after": after, "type": media_type, "total": len(files),
                                  "added": now, "saved": 0, "kept": [], "encoded": 0}
        for video, spec in files:
            jid = secrets.token_hex(8)
            job = {"id": jid, "folder": key, "rel": str(video.relative_to(folder)), "name": video.name,
                   "type": media_type, "added": now, "attempts": 0, "updated": now, **spec}
            _reset(job)
            _state["jobs"][jid] = job
        _save()
        _work.notify_all()
    log.info(f"Encoding '{folder.name}': {len(files)} file{'s' if len(files) != 1 else ''} queued")
    _changed(folders=True)
    return "queued"


def cancel(folder: str | Path, organize: bool = True) -> bool:
    """Skip encoding: running jobs are stopped (the worker learns it with its
    next report), the folder continues as if it had been encoded."""
    key = str(Path(folder).resolve())
    with _lock:
        rec = _state["folders"].get(key)
        if rec is None:
            return False
        for jid in [j for j, job in _state["jobs"].items() if job["folder"] == key]:
            _drop_part(_state["jobs"].pop(jid))
        log.info(f"Encoding skipped for '{rec['name']}'")
        rec["skipped"] = True
    _folder_done(key, organize)
    return True


def _folder_done(key: str, organize: bool = True):
    with _lock:
        rec = _state["folders"].pop(key, None)
        _save()
    if rec is None:
        return
    _changed(folders=True)
    if not rec.get("skipped"):
        parts = [f"{rec['encoded']} of {rec['total']} file{'s' if rec['total'] != 1 else ''} encoded"]
        if rec["saved"] > 0:
            parts.append(f"{_size(rec['saved'])} smaller")
        if rec["kept"]:
            parts.append("original kept: " + "; ".join(rec["kept"])[:300])
        notify("warning" if rec["kept"] else "success", f"Encoded: {rec['name']}", ", ".join(parts), "[Encode]")
    if organize and rec["after"] == "organize" and settings.toggle("downloads").is_set() and Path(key).is_dir():
        notify("info", f"Organizing: {rec['name']}", "", "[Encode]")
        organizer.submit(key)


def _job_done(job: dict, encoded: bool, saved: int = 0, kept: str = ""):
    """A file is finished (encoded, or the original kept)."""
    with _lock:
        _state["jobs"].pop(job["id"], None)
        rec = _state["folders"].get(job["folder"])
        if rec is not None:
            rec["encoded"] += 1 if encoded else 0
            rec["saved"] += saved
            if kept:
                rec["kept"].append(f"{job['name']}: {kept}")
        left = any(j["folder"] == job["folder"] for j in _state["jobs"].values())
        _save()
    _changed()
    if not left:
        _folder_done(job["folder"])


# ── Worker API ───────────────────────────────────────────────────────────────
def _job_view(job: dict) -> dict:
    src = job["src"]
    return {"id": job["id"], "name": job["name"], "size": src["size"], "duration": src.get("duration"),
            "fps": src.get("fps"), "width": src.get("width"), "height": src.get("height"), "codec": src.get("codec"),
            "max_height": job.get("max_height"), "quality": settings.get("encode_quality"),
            "source_ext": Path(job["rel"]).suffix.lower()}


def poll(info: dict, wait: float = POLL_WAIT) -> dict | None:
    """A worker asks for work: the oldest queued job, or None after `wait`
    seconds. A job it still holds was lost (it asks again only when idle)."""
    deadline = time.time() + max(0.0, min(wait, POLL_WAIT))
    with _lock:
        w = _touch(info)
        for job in _state["jobs"].values():
            if job.get("worker") == w["name"]:
                log.info(f"'{job['name']}' goes back to the queue: '{w['name']}' asked for new work")
                _reset(job)
        while True:
            if settings.toggle("encode").is_set() and not w.get("held") and not w.get("paused"):
                queued = sorted((j for j in _state["jobs"].values() if j["state"] == "queued"),
                                key=lambda j: (j["added"], j["name"]))
                gone = {j["folder"] for j in queued if not (Path(j["folder"]) / j["rel"]).is_file()}
                for folder in gone:  # deleted or moved meanwhile, e.g. in the shell
                    log.info(f"'{Path(folder).name}' is gone, nothing to encode there anymore")
                    cancel(folder, organize=False)
                queued = [j for j in queued if j["folder"] not in gone]
                if queued:
                    job = queued[0]
                    job.update(state="running", stage="download", worker=w["name"], updated=time.time())
                    job["attempts"] += 1
                    _save()
                    log.info(f"'{job['name']}' → {w['name']} ({w.get('encoder') or '?'})")
                    _changed()
                    return _job_view(job)
            left = deadline - time.time()
            if left <= 0:
                return None
            _work.wait(left)
            w["seen"] = time.time()


def _running(job_id: str, worker: str) -> dict | None:
    job = _state["jobs"].get(job_id)
    return job if job and job["state"] == "running" and job.get("worker") == worker else None


def progress(job_id: str, info: dict) -> str:
    """A progress report. Returns what the worker should do: "continue",
    "pause" (held in the web UI) or "cancel" (skipped, or no longer its job)."""
    with _lock:
        w = _touch(info)
        job = _running(job_id, w["name"])
        if job is None:
            return "cancel"
        stage = info.get("stage") if info.get("stage") in ("download", "encode", "upload", "check") else job["stage"]
        try:
            percent = max(0.0, min(100.0, float(info.get("percent") or 0)))
        except (TypeError, ValueError):
            percent = 0.0
        job.update(stage=stage, percent=round(percent, 1), fps=info.get("fps"), eta=info.get("eta"),
                   speed=info.get("speed"), paused=bool(info.get("paused")) or w.get("held", False),
                   updated=time.time())
        command = "pause" if w.get("held") else "continue"
    _changed()
    return command


def source(job_id: str, worker: str) -> Path | None:
    with _lock:
        job = _running(job_id, worker)
        if job:
            job["updated"] = time.time()
            _workers.get(worker, {})["seen"] = time.time()
        return Path(job["folder"]) / job["rel"] if job else None


def uploaded(job_id: str, worker: str) -> int | None:
    """Bytes of the result received so far (to resume an upload)."""
    with _lock:
        job = _running(job_id, worker)
        if job is None:
            return None
        part = _part(job)
    return part.stat().st_size if part.exists() else 0


def receive(job_id: str, worker: str, offset: int, stream, length: int) -> int:
    """Append one chunk of the result at `offset`. Returns the bytes received
    so far; raises ValueError for a wrong offset, LookupError if it isn't the
    worker's job (anymore)."""
    if length > CHUNK_MAX:
        raise ValueError(f"chunk larger than {CHUNK_MAX // 1024 // 1024} MB")
    with _lock:
        job = _running(job_id, worker)
        if job is None:
            raise LookupError("not your job")
        job.update(stage="upload", updated=time.time())
        _workers.get(worker, {})["seen"] = time.time()
        part = _part(job)
    have = part.stat().st_size if part.exists() else 0
    if offset != have:
        raise ValueError(f"expected offset {have}")
    with open(part, "ab") as out:
        left = length
        while left > 0:
            block = stream.read(min(left, 1024 * 1024))
            if not block:
                break
            out.write(block)
            left -= len(block)
    with _lock:
        if job_id in _state["jobs"]:
            _state["jobs"][job_id]["updated"] = time.time()
    if left:
        raise ValueError("chunk incomplete")
    return have + length


def finish(job_id: str, worker: str, size: int) -> dict:
    """The upload is complete: check the result and replace the original."""
    with _lock:
        job = _running(job_id, worker)
        if job is None:
            raise LookupError("not your job")
        job.update(stage="check", percent=100, updated=time.time())
        part = _part(job)
    _changed()
    video = Path(job["folder"]) / job["rel"]
    have = part.stat().st_size if part.exists() else 0
    if have != size:
        raise ValueError(f"received {have} bytes, not {size}")
    problem = _check(part, job)
    if problem:
        _drop_part(job)
        log.warning(f"'{job['name']}': {problem}, keeping the original")
        _job_done(job, False, kept=problem)
        return {"ok": True, "kept": problem}
    original = job["src"]["size"]
    if size >= original:
        _drop_part(job)
        log.info(f"'{job['name']}': the encoded file is not smaller, keeping the original")
        _job_done(job, False, kept="the encoded file was not smaller")
        return {"ok": True, "kept": "not smaller"}
    target = video.with_suffix(".mkv")
    try:  # keep the owner (JDownloader's files belong to uid 1000)
        st = video.stat()
        os.chown(part, st.st_uid, st.st_gid)
    except OSError:
        pass
    os.replace(part, target)
    if target != video:
        try:
            video.unlink()
        except OSError:
            pass
    log.info(f"'{job['name']}' encoded: {_size(original)} → {_size(size)}")
    _job_done(job, True, saved=original - size)
    return {"ok": True, "saved": original - size}


def _check(path: Path, job: dict) -> str:
    details = mediainfo.video_details(path)
    if not details:
        return "the encoded file can't be read"
    if details.get("codec") != "H265":
        return f"the encoded file is {details.get('codec') or 'not H265'}"
    want, got = job["src"].get("duration"), details.get("duration")
    if want and got and abs(want - got) > max(2.0, want * 0.01):
        return f"the encoded file is {got:.0f}s long, the original {want:.0f}s"
    limit = job.get("max_height")
    if limit and details.get("height") and details["height"] > limit * 1.05:
        return f"the encoded file is {details['height']}p, not {limit}p"
    return ""


def failed(job_id: str, worker: str, error: str):
    """The worker could not encode it: try again (another time or worker),
    after MAX_ATTEMPTS keep the original."""
    with _lock:
        job = _running(job_id, worker)
        if job is None:
            return
        error = (error or "unknown error").strip()[:300]
        log.warning(f"'{job['name']}' failed on {worker} (try {job['attempts']}): {error}")
        if job["attempts"] < MAX_ATTEMPTS:
            _reset(job)
            job["error"] = error
            _save()
            _work.notify_all()
            give_up = False
        else:
            _drop_part(job)
            give_up = True
    if give_up:
        _job_done(job, False, kept=error)
    else:
        _changed()


# ── Watchdog and status ──────────────────────────────────────────────────────
def _watch():
    online: set[str] = set()
    while True:
        time.sleep(10)
        now = time.time()
        with _lock:
            for job in _state["jobs"].values():
                if job["state"] == "running" and now - job["updated"] > LOST:
                    log.warning(f"'{job['name']}': no word from {job['worker']} for {LOST}s, back to the queue")
                    if job["attempts"] >= MAX_ATTEMPTS + 2:  # lost again and again
                        job["error"] = "the worker keeps going away"
                    _reset(job)
                    _work.notify_all()
            now_online = {n for n, w in _workers.items() if _online(w)}
        if now_online != online:
            for name in online - now_online:
                log.info(f"Worker '{name}' offline")
            online = now_online
            _changed()


def status() -> dict:
    with _lock:
        folders = {}
        for key, rec in _state["folders"].items():
            jobs = sorted((j for j in _state["jobs"].values() if j["folder"] == key), key=lambda j: j["name"])
            folders[key] = {
                "name": rec["name"], "type": rec["type"], "files": rec["total"], "done": rec["total"] - len(jobs),
                "jobs": [{k: j.get(k) for k in ("id", "name", "state", "stage", "percent", "fps", "eta", "speed",
                                                 "worker", "paused", "max_height", "error")}
                         | {"size": j["src"]["size"], "height": j["src"].get("height"), "codec": j["src"].get("codec")}
                         for j in jobs],
            }
        return {"enabled": settings.toggle("encode").is_set(), "folders": folders, "workers": workers()}


def toggled():
    """"Encode before organizing" was switched: wake the waiting workers, update the cards."""
    with _lock:
        _work.notify_all()
    publish.trigger()


def _publish():
    bus.publish("encode", status())


publish = Throttle(_publish, 1, "Encode")


def setup():
    with _lock:
        _load()
    threading.Thread(target=_watch, daemon=True, name="encode-watch").start()
    publish.trigger()
