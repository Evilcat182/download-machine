"""Organize a finished download into the movie, series or video library.

Jobs run one at a time in a worker thread; submitting a folder that is
already queued returns the same job, so the watcher and a manual "Organize"
can't process it twice. Each job first plans every target name (and stops on
missing fields before touching anything), then transfers the files: moved
(instant rename) when "Delete source" is on and source and target are on the
same filesystem, copied with progress otherwise.
"""
import fnmatch
import os
import re
import shutil
import subprocess
import sys
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

from dm import settings
from dm.library import catalog, mediainfo, names, plex, progress
from dm.notify import notify
from dm.log import Logger

log = Logger("[Organizer]")

# Marker files older jbot versions wrote into release folders; they may still
# come inside archives and never belong in the library
ALWAYS_SKIP = {"organizer-error.txt"}
_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="organizer")
_jobs: dict[str, Future] = {}
_jobs_lock = threading.Lock()
_listeners: list = []  # called when a job starts or ends (the live library list)


def on_change(fn):
    _listeners.append(fn)


def _changed():
    for fn in _listeners:
        fn()


class OrganizeError(Exception):
    """A reason to show in the web UI, nothing was transferred."""


# ── Public API ───────────────────────────────────────────────────────────────
def submit(path: str | Path, override: dict | None = None) -> Future:
    """Queue a folder; the Future's result is a list of errors (empty = done)."""
    key = str(Path(path).resolve())
    with _jobs_lock:
        job = _jobs.get(key)
        if job is not None and not job.done():
            return job
        job = _executor.submit(_run, Path(path), override)
        _jobs[key] = job
    job.add_done_callback(lambda _f, k=key: (_jobs.pop(k, None), _changed()))
    _changed()
    return job


def organize(path: str | Path, override: dict | None = None) -> list[str]:
    """Organize and wait for the result."""
    return submit(path, override).result()


def busy(path: str | Path) -> bool:
    return str(Path(path).resolve()) in _jobs


# ── Job ──────────────────────────────────────────────────────────────────────
def _run(src: Path, override: dict | None) -> list[str]:
    try:
        _organize(src, override)
        return []
    except OrganizeError as exc:
        notify("error", f"Not organized: {src.name}",
               f"{str(exc).capitalize()}. Organize it manually in the Scanner (Sort into library).", "[Organizer]")
        return [str(exc)]
    except Exception as exc:
        notify("error", f"Organizing failed: {src.name}", f"{exc.__class__.__name__}: {exc}", "[Organizer]")
        return [str(exc)]


def _organize(src: Path, override: dict | None):
    if not src.is_dir():
        raise OrganizeError(f"'{src}' is not a folder")
    override = dict(override or {})
    per_file = override.pop("files", None) or {}  # {path relative to src: {"skip": bool, field: value}}
    info = names.with_override(names.guess(src.name), override)

    excluded = _excluded(src)
    root, wrappers = _content_root(src)
    for folder in wrappers:  # e.g. "…-SONS.2011" inside "…-SONS": fill what the top name lacks
        found = names.guess(folder.name)
        info = names.derive({**info, **{k: v for k, v in found.items() if v is not None and not info.get(k)}})
    videos = [f for f in _files(root, excluded) if _is_video(f)]
    if not videos:
        raise OrganizeError("no video files found")
    skipped = [v for v in videos if per_file.get(str(v.relative_to(src)), {}).get("skip")]
    videos = [v for v in videos if v not in skipped]
    if not videos:
        raise OrganizeError("no video file selected")
    for v in skipped:  # extras next to a skipped video stay with it
        if v.parent != root and not any(w.parent == v.parent for w in videos):
            excluded.add(v.parent)

    def fields(video: Path) -> dict:
        """The web form's values for one video file."""
        return {k: v for k, v in per_file.get(str(video.relative_to(src)), {}).items() if k != "skip"}

    chosen = (override or {}).get("type")
    media_type = chosen if chosen in names.TYPES else names.media_type_of(info, [v.name for v in videos])
    # Details from the internet (TMDB); waits while a lookup of this folder runs
    from dm.library import metadata
    meta = metadata.ensure(src, media_type, {"title": info.get("title"), "year": info.get("year")})
    meta_files = {}
    if meta.get("type") == media_type and not meta.get("error"):
        web = {k: meta[k] for k in ("title", "year") if meta.get(k)}
        info = names.with_override(names.derive({**info, **web}), override)  # the form still wins
        meta_files = meta.get("files") or {}
    form_fields = fields

    def fields(video: Path) -> dict:  # noqa: F811 - the looked up episode title, then the form
        return {**meta_files.get(str(video.relative_to(src)), {}), **form_fields(video)}

    # A show matched only by its release title (e.g. the next season's
    # download) keeps the name it has in the library
    kind = {"movie": "movie", "episode": "show", "video": "video"}[media_type]
    item_keys = _item_keys(kind, src, meta if meta.get("type") == media_type and not meta.get("error") else {})
    known = catalog.find_item(item_keys)
    if known and known["key"].startswith("name:") and not override.get("title"):
        info = names.derive({**info, "title": known["title"], "year": known["year"] or info.get("year")})

    dest = Path(settings.get(DESTINATION[media_type]))
    file_keys: dict[Path, str] = {}  # source video -> its key in the catalog
    if media_type == "movie":
        plan = _plan_movie(root, dest, info, videos, excluded, {**override, **fields(videos[0])})
        file_keys[plan[0][0]] = "movie"
    elif media_type == "episode":
        plan = _plan_series(root, dest, info, videos, excluded, fields, file_keys)
    else:
        plan = _plan_video(root, dest, info, videos, excluded, override, fields)
        file_keys.update({s: f"video:{s.relative_to(src)}" for s, _d in plan if _is_video(s)})

    # Every name safe for SMB/Windows/Plex, also names taken over from the download
    plan = [(s, dest / Path(*[names.safe(p) or "_" for p in d.relative_to(dest).parts])) for s, d in plan]

    # Already in the library under another name? Rename it instead of copying again
    folder = dest / plan[0][1].relative_to(dest).parts[0]  # the movie's / show's / video's folder
    renamed = _rename_existing(kind, item_keys, folder, dest, plan, file_keys, src)

    move = settings.toggle("delete_source").is_set()
    total = sum(s.stat().st_size for s, _d in plan)
    log.info(f"{'Moving' if move else 'Copying'} '{src.name}'")
    progress.start(str(src), src.name, total)
    try:
        transferred = False
        for s, d in plan:
            transferred |= _transfer(s, d, move, lambda n: progress.advance(str(src), n))
    finally:
        progress.finish(str(src))
    catalog.save(kind, item_keys, str(folder), info.get("title"), info.get("year"),
                 [(file_keys.get(s) or f"extra:{s.relative_to(src)}", str(d), f"{src.name}/{s.relative_to(src)}",
                   d.stat().st_size if d.exists() else 0) for s, d in plan])

    target = folder.name
    if renamed:
        notify("success", f"Renamed in the library: {target}",
               f"{renamed} folder{'s' if renamed != 1 else ''} or file{'s' if renamed != 1 else ''} renamed "
               f"(from {src.name})", "[Organizer]")
    if not transferred:
        if renamed:
            if settings.toggle("plex").is_set() and plex.ready():
                plex.scan({"movie": "movie", "episode": "show", "video": "video"}[media_type])
        else:
            notify("info", f"Already in the library: {target}", f"Nothing new from {src.name}", "[Organizer]")
        return
    count = sum(1 for s, _d in plan if _is_video(s))
    what = {"movie": f"Movie → {target}",
            "episode": f"Series → {target}, {count} episode{'s' if count != 1 else ''}",
            "video": f"Video → {target}" + (f", {count} files" if count > 1 else "")}[media_type]
    notify("success", f"Organized: {src.name}", f"{what} ({'moved' if move else 'copied'})", "[Organizer]")
    if settings.toggle("plex").is_set() and plex.ready():
        plex.scan({"movie": "movie", "episode": "show", "video": "video"}[media_type])
    if move and skipped:
        log.info(f"Kept '{src.name}' in the downloads: {len(skipped)} video file(s) were not selected")
    elif move:
        try:
            shutil.rmtree(src)
            log.info(f"Removed '{src.name}' from the downloads")
        except OSError as exc:
            notify("warning", f"Download folder not removed: {src.name}", str(exc), "[Organizer]")


DESTINATION = {"movie": "movie_destination", "episode": "series_destination", "video": "video_destination"}


def _item_keys(kind: str, src: Path, meta: dict) -> list[str]:
    """How the catalog finds this movie / show / video again (see catalog)."""
    keys = []
    if meta.get("tmdb"):
        keys.append(f"tmdb:{'movie' if kind == 'movie' else 'tv'}:{meta['tmdb']}")
    keys.append(f"src:{kind}:{src.name}")
    if kind == "show":
        title = names.guess(src.name).get("title")
        if title:
            keys.append(f"name:show:{catalog.norm(title)}")
    return keys


def _rename(old: Path, new: Path) -> bool:
    try:
        new.parent.mkdir(parents=True, exist_ok=True)
        os.rename(old, new)
        return True
    except OSError as exc:
        log.warning(f"Could not rename '{old}' to '{new}': {exc}")
        return False


def _rename_existing(kind: str, keys: list[str], folder: Path, dest: Path, plan: list[tuple[Path, Path]],
                     file_keys: dict[Path, str], src: Path) -> int:
    """Rename what an earlier organize put into the library under other names:
    first its folder, then each file. Returns the number of renames."""
    item = catalog.find_item(keys)
    if not item:
        return 0
    count = 0
    old_folder = Path(item["folder"])
    if old_folder != folder and old_folder.is_dir() and not folder.exists():
        if _rename(old_folder, folder):
            catalog.moved_folder(item["id"], str(old_folder), str(folder))
            log.info(f"Renamed '{old_folder.name}' to '{folder.name}' in the library")
            count += 1
    for s, d in plan:
        rel = s.relative_to(src)
        known = catalog.find_file(item["id"], file_keys.get(s) or f"extra:{rel}", f"{src.name}/{rel}")
        if not known:
            continue
        old = Path(known["path"])  # already follows a folder renamed above
        if old != d and old.is_file() and not d.exists() and _rename(old, d):
            log.info(f"Renamed '{old.name}' to '{d.name}'")
            catalog.prune_empty(old.parent, dest)
            count += 1
    if old_folder != folder and old_folder.is_dir():
        catalog.prune_empty(old_folder, dest)  # emptied by the renames
    return count


def _with_file(info: dict, video: Path, override: dict | None = None) -> dict:
    """Add what the video file says (resolution, codecs), which beats the
    release name; corrections from the web form beat both."""
    return names.with_override(names.derive({**info, **mediainfo.probe(video)}), override)


# ── Files ────────────────────────────────────────────────────────────────────
def _is_video(path: Path) -> bool:
    return path.suffix.lower() in settings.get("video_extensions")


def has_video(root: Path) -> bool:
    """Whether the folder holds a video to sort (an audio download doesn't)."""
    return any(_is_video(f) for f in _files(root, _excluded(root)))


def _excluded(root: Path) -> set[Path]:
    """Files and folders matching the "Skipped files" rules (one walk)."""
    rules = settings.get("organizer_excludes")
    result = set()
    for entry in root.rglob("*"):
        for rule in rules:
            name, pattern = (entry.name, rule["Pattern"]) if rule["CS"] else (entry.name.lower(), rule["Pattern"].lower())
            if entry.is_dir() == rule["Dir"] and fnmatch.fnmatch(name, pattern):
                result.add(entry)
                break
    return result


def _is_excluded(path: Path, excluded: set[Path]) -> bool:
    return path in excluded or any(p in excluded for p in path.parents)


def _files(root: Path, excluded: set[Path]) -> list[Path]:
    return sorted(f for f in root.rglob("*")
                  if f.is_file() and f.name.lower() not in ALWAYS_SKIP and not _is_excluded(f, excluded))


def _content_root(src: Path) -> tuple[Path, list[Path]]:
    """Unwrap folders that only contain one subfolder and no videos (archives
    often nest the release two or three times). Returns the real content
    folder and the unwrapped subfolders, whose names may carry fields the top
    folder's name lacks (e.g. the year)."""
    root, wrappers = src, []
    while True:
        entries = list(root.iterdir())
        subdirs = [e for e in entries if e.is_dir()]
        if len(subdirs) != 1 or any(e.is_file() and _is_video(e) for e in entries):
            return root, wrappers
        root = subdirs[0]
        wrappers.append(root)


def _render(template: str, info: dict, sep: str) -> str:
    """Fill a template; parts whose field is missing are left out."""
    parts = []
    for seg in template.split(sep):
        keys = re.findall(r"\{(\w+)\}", seg)
        if not keys:
            parts.append(seg)
        elif all(info.get(k) for k in keys):
            parts.append(seg.format(**{k: names.safe(info[k]) for k in keys}))
    return sep.join(parts)


def _missing(info: dict, mandatory: list[str]) -> list[str]:
    return [f for f in mandatory if not info.get(f)]


# ── Planning (no file is touched) ────────────────────────────────────────────
def _plan_movie(root: Path, dest: Path, info: dict, videos: list[Path], excluded: set,
                override: dict | None = None) -> list[tuple[Path, Path]]:
    cfg = settings.get("movie_settings")
    if len(videos) > 1:
        raise OrganizeError(f"{len(videos)} video files for one movie ({', '.join(v.name for v in videos)}), "
                            "organize it manually")
    if _missing(info, cfg["mandatory"]):  # the video's own name may have them
        from_video = names.guess(videos[0].name)
        info = names.derive({**info, **{k: v for k, v in from_video.items() if v is not None and not info.get(k)}})
    info = _with_file(info, videos[0], override)
    missing = _missing(info, cfg["mandatory"])
    if missing:
        raise OrganizeError("missing required fields: " + ", ".join(missing))
    out = dest / _render(cfg["folder_template_name"], info, " ")
    plan = [(videos[0], out / (_render(cfg["file_template_name"], info, ".") + videos[0].suffix.lower()))]
    plan += [(f, out / f.relative_to(root)) for f in _files(root, excluded) if not _is_video(f)]
    return plan


def episode_info(info: dict, video: Path, root: Path) -> dict:
    """An episode's fields: the folder's, then its own folder's and file's
    name; the show title always comes from the release folder."""
    return names.derive({**info,
                         **({k: v for k, v in names.guess(video.parent.name).items() if v is not None} if video.parent != root else {}),
                         **{k: v for k, v in names.guess(video.name).items() if v is not None},
                         "title": info.get("title"), "dotted_title": info.get("dotted_title")})


def content_root(src: Path) -> Path:
    return _content_root(src)[0]


def _plan_series(root: Path, dest: Path, info: dict, videos: list[Path], excluded: set,
                 fields=lambda v: {}, keys: dict | None = None) -> list[tuple[Path, Path]]:
    cfg = settings.get("series_settings")
    missing = _missing(info, ["title", "dotted_title"])
    if missing:
        raise OrganizeError("missing required fields: " + ", ".join(missing))
    out = dest / _render(cfg["folder_template_name"], info, " ")
    plan, episode_dirs = [], {}
    for video in videos:
        merged = _with_file(episode_info(info, video, root), video, fields(video))
        missing = _missing(merged, cfg["mandatory"])
        if missing:
            raise OrganizeError(f"'{video.name}': missing required fields: " + ", ".join(missing))
        season = merged.get("season", 1)
        season = season[0] if isinstance(season, list) else season
        episode_dir = out / f"Season {int(season):02d}"
        if cfg.get("episode_folder_template_name"):
            episode_dir /= _render(cfg["episode_folder_template_name"], merged, ".")
        plan.append((video, episode_dir / (_render(cfg["file_template_name"], merged, ".") + video.suffix.lower())))
        episode_dirs[video.parent] = episode_dir
        if keys is not None:
            keys[video] = f"ep:{merged.get('season_and_episode') or video.name}"
    for f in _files(root, excluded):  # extras go next to their episode
        if _is_video(f):
            continue
        owner = next((p for p in [f.parent, *f.parent.parents] if p in episode_dirs and p != root), None)
        plan.append((f, (episode_dirs[owner] / f.relative_to(owner)) if owner else out / f.relative_to(root)))
    return plan


def _plan_video(root: Path, dest: Path, info: dict, videos: list[Path], excluded: set,
                override: dict | None = None, fields=lambda v: {}) -> list[tuple[Path, Path]]:
    """One folder per release; a single video is renamed, several (a course,
    a playlist) keep their own names unless a title is given for the file."""
    cfg = settings.get("video_settings")
    info = _with_file(info, videos[0], {**(override or {}), **(fields(videos[0]) if len(videos) == 1 else {})})
    if not info.get("title"):
        info = names.derive({**info, "title": root.name})
    missing = _missing(info, cfg["mandatory"])
    if missing:
        raise OrganizeError("missing required fields: " + ", ".join(missing))
    out = dest / (_render(cfg["folder_template_name"], info, " ") or root.name)
    if len(videos) == 1:
        name = _render(cfg["file_template_name"], info, ".") or videos[0].stem
        plan = [(videos[0], out / (name + videos[0].suffix.lower()))]
    else:
        plan = []
        for v in videos:
            own = fields(v)
            if own.get("title"):
                file_info = _with_file({**info, "title": own["title"]}, v, own)
                name = _render(cfg["file_template_name"], file_info, ".") or v.stem
                plan.append((v, out / v.relative_to(root).with_name(name + v.suffix.lower())))
            else:
                plan.append((v, out / v.relative_to(root)))
    plan += [(f, out / f.relative_to(root)) for f in _files(root, excluded) if not _is_video(f)]
    return plan


# ── Transfer ─────────────────────────────────────────────────────────────────
def _same_filesystem(a: Path, b: Path) -> bool:
    try:
        return a.stat().st_dev == b.stat().st_dev
    except OSError:
        return False


def _transfer(src: Path, dst: Path, move: bool, advance) -> bool:
    """Move or copy one file. Returns False if an identical file was already there."""
    size = src.stat().st_size
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        d = dst.stat()
        # NAS/SMB file times are coarse: allow 2 seconds
        if d.st_size == size and src.stat().st_mtime <= d.st_mtime + 2:
            log.debug(f"'{dst.name}' already there, skipped")
            advance(size)
            return False
    if move and _same_filesystem(src, dst.parent):
        os.replace(src, dst)
        advance(size)
    else:
        _copy(src, dst, advance)
    log.info(f"'{src.name}' -> '{dst}'")
    return True


_APP_DIR = Path(__file__).resolve().parents[2]  # the folder containing the dm package


def _copy(src: Path, dst: Path, advance):
    """Copy in a separate process (see dm/library/copyfile.py: an rclone share
    would end the upload as soon as a child process of the app closes its
    inherited copy of the open file)."""
    proc = subprocess.Popen([sys.executable, "-m", "dm.library.copyfile", str(src), str(dst)],
                            cwd=_APP_DIR, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    for line in proc.stdout:
        try:
            advance(int(line))
        except ValueError:
            pass
    error = proc.stderr.read().strip()
    if proc.wait() != 0:
        raise OSError(error or f"copying '{src.name}' failed (exit code {proc.returncode})")
