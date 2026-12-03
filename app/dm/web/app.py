"""The Flask app and shared helpers of the web API."""
from functools import wraps
from pathlib import Path

from flask import Flask, jsonify

from dm import settings
from dm.jd import api as jd
from dm.jd.api import JdError
from dm.log import Logger

app = Flask(__name__)
log = Logger("[WebUI]")


def fail(message: str, status: int = 400, **extra):
    return jsonify({"ok": False, "error": message, **extra}), status


def jd_route(fn):
    """For routes that need JDownloader: 503 while it isn't running, JdError
    messages returned as they are."""
    @wraps(fn)
    def wrapper(*args, **kwargs):
        from dm.jd import session
        if not session.ready.is_set() and not jd.is_ready():
            return fail("JDownloader is not running yet (it starts once the VPN is connected)", 503, ready=False)
        try:
            return fn(*args, **kwargs)
        except JdError as exc:
            return fail(str(exc), 502)
    return wrapper


def download_child(path: str) -> Path | None:
    """`path` if it is a direct subfolder of the downloads folder, else None
    (no traversal, never the downloads folder itself)."""
    root = Path(settings.get("downloads_path")).resolve()
    target = Path(path).resolve()
    try:
        rel = target.relative_to(root)
    except ValueError:
        return None
    return target if len(rel.parts) == 1 else None
