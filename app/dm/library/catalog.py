"""What was organized where (SQLite, DATA_DIR/library.db).

Remembers every movie, show and video folder in the library and every file
in it, so organizing the same thing again under another name (a corrected
title, a looked up German title, a fixed episode number) renames what is
already there instead of creating a second copy.

An item (movie, show, video folder) is found again by any of its keys:
  tmdb:movie:<id> / tmdb:tv:<id>   the TMDB match, if it was looked up
  src:<kind>:<download folder>     the folder it came from
  name:show:<title>                a show's title in the release name (the
                                   next season's download finds the show)
A file is found by its key (ep:S01E02, movie, video:<path>, extra:<path>)
or by the source file it came from (<download folder>/<path>).
"""
import re
import sqlite3
import threading
import time
from pathlib import Path

from dm import settings

DB_FILE = settings.DATA_DIR / "library.db"

_lock = threading.Lock()
_db: sqlite3.Connection | None = None


def _conn() -> sqlite3.Connection:
    global _db
    if _db is None:
        DB_FILE.parent.mkdir(parents=True, exist_ok=True)
        _db = sqlite3.connect(DB_FILE, check_same_thread=False)
        _db.execute("PRAGMA foreign_keys = ON")
        _db.executescript("""
            CREATE TABLE IF NOT EXISTS items (
                id      INTEGER PRIMARY KEY,
                kind    TEXT NOT NULL,           -- movie, show, video
                folder  TEXT NOT NULL,           -- its folder in the library
                title   TEXT, year INTEGER, updated REAL);
            CREATE TABLE IF NOT EXISTS item_keys (
                key     TEXT PRIMARY KEY,
                item_id INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE);
            CREATE TABLE IF NOT EXISTS files (
                item_id INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
                key     TEXT NOT NULL,           -- ep:S01E02, movie, video:<path>, extra:<path>
                path    TEXT NOT NULL,           -- where it is in the library
                source  TEXT,                    -- <download folder>/<path> it came from
                size    INTEGER, updated REAL,
                PRIMARY KEY (item_id, key));
            CREATE INDEX IF NOT EXISTS files_source ON files(source);
        """)
    return _db


def norm(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(title).casefold()).strip()


def find_item(keys: list[str]) -> dict | None:
    """The item any of the keys belongs to: {id, kind, folder, title, year,
    key (the key that matched)}."""
    with _lock:
        db = _conn()
        for key in keys:
            row = db.execute("SELECT i.id, i.kind, i.folder, i.title, i.year FROM item_keys k "
                             "JOIN items i ON i.id = k.item_id WHERE k.key = ?", (key,)).fetchone()
            if row:
                return {**dict(zip(("id", "kind", "folder", "title", "year"), row)), "key": key}
    return None


def find_file(item_id: int, key: str, source: str) -> dict | None:
    """A file of the item by its key, else by the source file it came from."""
    with _lock:
        db = _conn()
        row = db.execute("SELECT key, path FROM files WHERE item_id = ? AND key = ?", (item_id, key)).fetchone() \
            or db.execute("SELECT key, path FROM files WHERE item_id = ? AND source = ?", (item_id, source)).fetchone()
        return {"key": row[0], "path": row[1]} if row else None


def moved_folder(item_id: int, old: str, new: str):
    """The item's folder was renamed: follow with its files."""
    with _lock:
        db = _conn()
        db.execute("UPDATE items SET folder = ? WHERE id = ?", (new, item_id))
        db.execute("UPDATE files SET path = ? || substr(path, ?) WHERE item_id = ? AND substr(path, 1, ?) = ?",
                   (new, len(old) + 1, item_id, len(old) + 1, old + "/"))
        db.commit()


def save(kind: str, keys: list[str], folder: str, title, year, files: list[tuple[str, str, str, int]]):
    """Record an organized item. files: (key, library path, source, size)."""
    now = time.time()
    with _lock:
        db = _conn()
        item_id = None
        for key in keys:
            row = db.execute("SELECT item_id FROM item_keys WHERE key = ?", (key,)).fetchone()
            if row:
                item_id = row[0]
                break
        if item_id is None:
            item_id = db.execute("INSERT INTO items (kind, folder, title, year, updated) VALUES (?, ?, ?, ?, ?)",
                                 (kind, folder, title, year, now)).lastrowid
        else:
            db.execute("UPDATE items SET kind = ?, folder = ?, title = ?, year = ?, updated = ? WHERE id = ?",
                       (kind, folder, title, year, now, item_id))
        for key in keys:  # all keys lead to this item from now on
            db.execute("INSERT INTO item_keys (key, item_id) VALUES (?, ?) "
                       "ON CONFLICT(key) DO UPDATE SET item_id = excluded.item_id", (key, item_id))
        for key, path, source, size in files:
            # the same source file under another key (e.g. a corrected episode number)
            db.execute("DELETE FROM files WHERE item_id = ? AND source = ? AND key != ?", (item_id, source, key))
            db.execute("INSERT INTO files (item_id, key, path, source, size, updated) VALUES (?, ?, ?, ?, ?, ?) "
                       "ON CONFLICT(item_id, key) DO UPDATE SET path = excluded.path, source = excluded.source, "
                       "size = excluded.size, updated = excluded.updated",
                       (item_id, key, path, source, size, now))
        db.commit()


def prune_empty(path: Path, stop: Path):
    """Remove empty folders from path up to (not including) stop."""
    path, stop = Path(path), Path(stop)
    while path != stop and stop in path.parents:
        try:
            path.rmdir()
        except OSError:
            return
        path = path.parent
