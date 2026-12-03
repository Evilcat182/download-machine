"""SMB shares for the movies and series folders (downloads are always local:
JDownloader writes in pieces, which over rclone would need a full local cache).

The kernel doesn't allow NFS/SMB mounts in an unprivileged LXC, so shares are
mounted in userspace with rclone over FUSE (the LXC needs `fuse=1`). Nothing
is mounted on the Proxmox host. One systemd unit per share
(dm-share@movies|series) runs `python -m dm.shares run <name>` and
is started before Docker, so the containers see the share.

    python -m dm.shares apply    mount/unmount according to the settings
    python -m dm.shares status
"""
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from dm import settings
from dm.log import Logger

log = Logger("[Shares]")
UNIT = "dm-share"
RUN_DIR = Path(os.getenv("DM_RUN_DIR", "/run/download-machine"))
CACHE_DIR = Path(os.getenv("DM_CACHE_DIR", "/var/cache/download-machine/rclone"))
STACK_UID = 1000
SHARE_RE = re.compile(r"^//([^/\s]+)/([^/\s][^/]*)(/.*)?$")  # spaces allowed in share and folder
MOUNT_WAIT = 20  # seconds

# name -> (path setting, share setting)
TARGETS = {
    "movies":    ("movie_destination", "movies_share"),
    "series":    ("series_destination", "series_share"),
    "videos":    ("video_destination", "videos_share"),
}


def _systemctl(*args: str) -> bool:
    return subprocess.run(["systemctl", *args], capture_output=True).returncode == 0


def _rclone_config(name: str, s: dict) -> Path:
    """rclone config for one share, password obscured, root-only."""
    m = SHARE_RE.match(s[TARGETS[name][1]])
    if not m:
        raise ValueError(f"{name}: '{s[TARGETS[name][1]]}' is not //server/share[/folder]")
    lines = [f"[{name}]", "type = smb", f"host = {m.group(1)}"]
    if s["smb_user"]:
        lines.append(f"user = {s['smb_user']}")
    if s["smb_password"]:
        obscured = subprocess.run(["rclone", "obscure", "-"], input=s["smb_password"],
                                  capture_output=True, text=True, check=True).stdout.strip()
        lines.append(f"pass = {obscured}")
    if s["smb_domain"]:
        lines.append(f"domain = {s['smb_domain']}")
    RUN_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(RUN_DIR, 0o700)
    conf = RUN_DIR / f"rclone-{name}.conf"
    fd = os.open(conf, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write("\n".join(lines) + "\n")
    return conf


def _prepare_mountpoint(path: Path):
    """Root-owned and not writable for the stack while nothing is mounted, so
    an unavailable share makes writes fail instead of filling the local disk."""
    path.mkdir(parents=True, exist_ok=True)
    if not os.path.ismount(path):
        os.chown(path, 0, 0)
        os.chmod(path, 0o755)


def mount_args(name: str, s: dict, conf: Path) -> list[str]:
    m = SHARE_RE.match(s[TARGETS[name][1]])
    remote = (m.group(2) + (m.group(3) or "")).rstrip("/")
    path = s[TARGETS[name][0]]
    # minimal: the organizer writes front to back, rclone streams it to the NAS
    # and closing the file waits for the upload. Nothing is stored locally.
    cache = ["--vfs-cache-mode", "minimal", "--vfs-cache-max-age", "1h"]
    return ["rclone", "mount", f"{name}:{remote}", path, "--config", str(conf),
            "--allow-other", "--uid", str(STACK_UID), "--gid", str(STACK_UID), "--umask", "002",
            "--cache-dir", str(CACHE_DIR / name), *cache,
            "--dir-cache-time", "30s", "--poll-interval", "0"]


def run(name: str):
    """Foreground mount for the systemd unit (rclone notifies systemd when ready)."""
    if name not in TARGETS:
        sys.exit(f"unknown share '{name}' (movies, series)")
    s = settings.snapshot()
    if not s[TARGETS[name][1]]:
        sys.exit(f"{name}: no share configured")
    conf = _rclone_config(name, s)
    _prepare_mountpoint(Path(s[TARGETS[name][0]]))
    (CACHE_DIR / name).mkdir(parents=True, exist_ok=True)
    args = mount_args(name, s, conf)
    os.execvp(args[0], args)


def stop(name: str):
    path = settings.get(TARGETS[name][0])
    if path and os.path.ismount(path):
        subprocess.run(["fusermount3", "-uz", path], capture_output=True)


def cleanup_legacy():
    """Older versions could mount the downloads folder from a share; make sure
    such a mount can't cover the local folder anymore."""
    if _systemctl("is-enabled", "--quiet", f"{UNIT}@downloads") or _systemctl("is-active", "--quiet", f"{UNIT}@downloads"):
        _systemctl("disable", "--now", f"{UNIT}@downloads")
        log.info("Removed the old downloads share mount, the downloads folder is local now")


def apply(s: dict | None = None) -> list[str]:
    """Mount configured shares, unmount the rest. Call with the stack stopped.
    Returns a list of problems (empty = all fine)."""
    s = s or settings.snapshot()
    problems = []
    cleanup_legacy()
    downloads = Path(s["downloads_path"])  # always a local folder, JDownloader writes as uid 1000
    downloads.mkdir(parents=True, exist_ok=True)
    if not os.path.ismount(downloads):
        os.chown(downloads, STACK_UID, STACK_UID)
    for name, (path_key, share_key) in TARGETS.items():
        path, share = Path(s[path_key]), s[share_key]
        if share:
            if not Path("/dev/fuse").exists():
                problems.append(f"{name}: /dev/fuse missing, enable FUSE for the LXC "
                                "(pct set <CTID> -features nesting=1,keyctl=1,fuse=1)")
                continue
            _systemctl("enable", f"{UNIT}@{name}")
            _systemctl("restart", f"{UNIT}@{name}")
            deadline = time.monotonic() + MOUNT_WAIT
            while time.monotonic() < deadline and not os.path.ismount(path):
                time.sleep(1)
            if os.path.ismount(path):
                log.info(f"{name}: {share} mounted at {path}")
            else:
                problems.append(f"{name}: mounting {share} failed, see journalctl -u {UNIT}@{name}")
        else:
            _systemctl("disable", "--now", f"{UNIT}@{name}")
            path.mkdir(parents=True, exist_ok=True)
            if not os.path.ismount(path):
                os.chown(path, STACK_UID, STACK_UID)
    for p in problems:
        log.error(p)
    return problems


def status(s: dict | None = None) -> dict:
    s = s or settings.snapshot()
    result = {}
    for name, (path_key, share_key) in TARGETS.items():
        result[name] = {"path": s[path_key], "share": s[share_key],
                        "mounted": os.path.ismount(s[path_key]) if s[share_key] else None}
    return result


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "run" and len(sys.argv) > 2:
        run(sys.argv[2])
    elif cmd == "stop" and len(sys.argv) > 2:
        stop(sys.argv[2])
    elif cmd == "apply":
        sys.exit(1 if apply() else 0)
    elif cmd == "status":
        for n, st in status().items():
            where = "local" if not st["share"] else (st["share"] + (" mounted" if st["mounted"] else " NOT mounted"))
            print(f"{n}: {st['path']} ({where})")
    else:
        print(__doc__)
        sys.exit(2)
