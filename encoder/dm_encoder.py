#!/usr/bin/env python3
"""DM Encoder: the desktop worker of Download Machine.

Runs on the gaming desktop (Windows or Linux) and encodes Download Machine's
downloads with the graphics card. It connects to Download Machine, never the
other way around, so no port has to be opened on the desktop:

1. ask for a job (a long poll: Download Machine answers as soon as a job
   comes in, otherwise after ~25 seconds, and the worker asks again; that
   is also how Download Machine knows the desktop is running)
2. download the video (resumes after an interruption)
3. encode it with ffmpeg: H265 on the GPU (NVIDIA NVENC, Intel QSV, AMD AMF,
   VAAPI on Linux, the CPU as the last resort), scaled down to the height
   Download Machine asks for, audio, subtitles and chapters copied
4. report progress every few seconds (the answer can be pause or cancel)
5. upload the result in chunks (resumes too), delete the local copies

Only the Python standard library is needed; the tray icon on Windows uses
pystray and Pillow when they are installed (they are in the .exe).

    dm-encoder                 run (asks for the address and token on first start)
    dm-encoder --setup         enter the address and token again
    dm-encoder --test          check ffmpeg, the encoders and the connection
    dm-encoder --autostart on  start with Windows / with the Linux login (off: no more)
"""
import argparse
import json
import logging
import logging.handlers
import os
import platform
import queue
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

VERSION = "1.0.0"
APP = "DM-Encoder"
API = 1
POLL_WAIT = 25
REPORT_EVERY = 3                 # seconds between progress reports
CHUNK = 64 * 1024 * 1024         # upload chunk size
WINDOWS = os.name == "nt"
NO_WINDOW = 0x08000000 if WINDOWS else 0  # CREATE_NO_WINDOW: no console popping up for ffmpeg

log = logging.getLogger("dm-encoder")


# ── Configuration ────────────────────────────────────────────────────────────
def config_dir() -> Path:
    if WINDOWS:
        return Path(os.environ.get("APPDATA", Path.home())) / APP
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "dm-encoder"


CONFIG_FILE = config_dir() / "config.json"
DEFAULTS = {"server": "", "token": "", "name": socket.gethostname(), "cache": "", "ffmpeg": "", "encoder": "auto"}


def load_config() -> dict:
    cfg = dict(DEFAULTS)
    try:
        cfg.update(json.loads(CONFIG_FILE.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        pass
    return cfg


def save_config(cfg: dict):
    CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    if not WINDOWS:
        os.chmod(CONFIG_FILE, 0o600)  # holds the token


def normalize_server(url: str) -> str:
    url = url.strip().rstrip("/")
    if url and not re.match(r"^https?://", url):
        url = "http://" + url
    return url


def ask_setup(cfg: dict) -> dict:
    """Ask for the address and token: in the console, or in small dialogs
    when there is none (the Windows .exe)."""
    prompts = [("server", "Address of Download Machine (e.g. http://192.168.10.80)"),
               ("token", "Token (Download Machine → Settings → Encoding)"),
               ("name", "Name of this computer in Download Machine")]
    if sys.stdin and sys.stdin.isatty():
        for key, text in prompts:
            value = input(f"{text} [{cfg.get(key) or ''}]: ").strip()
            if value:
                cfg[key] = value
    else:
        import tkinter
        from tkinter import simpledialog
        root = tkinter.Tk()
        root.withdraw()
        for key, text in prompts:
            value = simpledialog.askstring(APP, text, initialvalue=cfg.get(key) or "", parent=root)
            if value is None:
                sys.exit(1)
            if value.strip():
                cfg[key] = value.strip()
        root.destroy()
    cfg["server"] = normalize_server(cfg["server"])
    return cfg


def setup_logging(console: bool):
    config_dir().mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S")
    handler = logging.handlers.RotatingFileHandler(config_dir() / "dm-encoder.log", maxBytes=2_000_000,
                                                   backupCount=2, encoding="utf-8")
    handler.setFormatter(fmt)
    log.addHandler(handler)
    if console and sys.stderr:
        stream = logging.StreamHandler()
        stream.setFormatter(fmt)
        log.addHandler(stream)
    log.setLevel(logging.INFO)


# ── ffmpeg and encoders ──────────────────────────────────────────────────────
def find_ffmpeg(cfg: dict) -> str | None:
    if cfg.get("ffmpeg") and Path(cfg["ffmpeg"]).is_file():
        return cfg["ffmpeg"]
    exe = "ffmpeg.exe" if WINDOWS else "ffmpeg"
    here = Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve().parent
    for candidate in (here / exe, here / "ffmpeg" / exe, here / "bin" / exe):
        if candidate.is_file():
            return str(candidate)
    return shutil.which("ffmpeg")


def run(cmd: list[str], timeout: float = 60) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, creationflags=NO_WINDOW,
                          stdin=subprocess.DEVNULL)


def vaapi_device() -> str | None:
    for dev in sorted(Path("/dev/dri").glob("renderD*")) if Path("/dev/dri").is_dir() else []:
        return str(dev)
    return None


CANDIDATES = ["hevc_nvenc", "hevc_qsv", "hevc_amf", "hevc_vaapi", "libx265"]


def detect_encoder(ffmpeg: str, wanted: str = "auto") -> str | None:
    """The first H265 encoder that really works here (a short test encode:
    an encoder can be built in without the hardware being there)."""
    try:
        listed = run([ffmpeg, "-hide_banner", "-encoders"]).stdout
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.error(f"ffmpeg does not run: {exc}")
        return None
    order = [wanted] if wanted and wanted != "auto" else CANDIDATES
    for enc in order:
        if not re.search(rf"\s{re.escape(enc)}\s", listed):
            continue
        cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin"]
        cmd += hw_input_args(enc)
        cmd += ["-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30", "-t", "1"]
        cmd += video_args(enc, 28, 480)
        cmd += ["-f", "null", "-"]
        try:
            result = run(cmd, timeout=60)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if result.returncode == 0:
            return enc
        log.info(f"{enc} is not usable here: {(result.stderr.strip().splitlines() or ['?'])[-1][:160]}")
    return None


def hw_input_args(enc: str) -> list[str]:
    if enc == "hevc_vaapi":
        return ["-vaapi_device", vaapi_device() or "/dev/dri/renderD128"]
    return []


def video_args(enc: str, quality: int, max_height: int | None) -> list[str]:
    """Encoder settings: about the same quality for the same number on each
    encoder (constant quality, no fixed bitrate)."""
    filters = [f"scale=-2:{max_height}:flags=lanczos"] if max_height else []
    q = str(quality)
    if enc == "hevc_nvenc":
        args = ["-c:v", enc, "-preset", "p5", "-tune", "hq", "-rc", "vbr", "-cq", q, "-b:v", "0",
                "-spatial-aq", "1", "-temporal-aq", "1", "-rc-lookahead", "32"]
    elif enc == "hevc_qsv":
        args = ["-c:v", enc, "-preset", "medium", "-global_quality", q]
    elif enc == "hevc_amf":
        args = ["-c:v", enc, "-quality", "quality", "-rc", "cqp", "-qp_i", q, "-qp_p", q, "-qp_b", q]
    elif enc == "hevc_vaapi":
        filters += ["format=nv12", "hwupload"]
        args = ["-c:v", enc, "-rc_mode", "CQP", "-qp", q]
    else:
        args = ["-c:v", "libx265", "-preset", "medium", "-crf", q, "-x265-params", "log-level=error"]
    return (["-vf", ",".join(filters)] if filters else []) + args


def encode_command(ffmpeg: str, enc: str, job: dict, src: Path, dst: Path, subtitles: bool = True) -> list[str]:
    cmd = [ffmpeg, "-hide_banner", "-nostdin", "-y", "-loglevel", "error", "-progress", "pipe:1", "-nostats"]
    cmd += hw_input_args(enc)
    cmd += ["-i", str(src), "-map", "0:v:0", "-map", "0:a?"]
    if subtitles:
        cmd += ["-map", "0:s?", "-map", "0:t?"]
    cmd += ["-map_metadata", "0", "-map_chapters", "0", "-c", "copy"]
    if subtitles and job.get("source_ext") in (".mp4", ".m4v", ".mov"):
        cmd += ["-c:s", "srt"]  # MP4 text subtitles can't go into MKV as they are
    cmd += video_args(enc, int(job.get("quality") or 26), job.get("max_height"))
    cmd += ["-max_muxing_queue_size", "4096", "-f", "matroska", str(dst)]
    return cmd


def gpu_name() -> str:
    try:
        if shutil.which("nvidia-smi"):
            out = run(["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"], 10).stdout.strip()
            if out:
                return out.splitlines()[0]
        if WINDOWS:
            out = run(["powershell", "-NoProfile", "-Command",
                       "(Get-CimInstance Win32_VideoController | Select-Object -First 1).Name"], 20).stdout.strip()
            if out:
                return out
        elif shutil.which("lspci"):
            for line in run(["lspci"], 10).stdout.splitlines():
                if re.search(r"VGA|3D controller", line):
                    return line.split(": ", 1)[-1][:80]
    except (OSError, subprocess.TimeoutExpired):
        pass
    return platform.processor() or ""


# ── Pausing ffmpeg ───────────────────────────────────────────────────────────
def suspend(proc: subprocess.Popen, pause: bool):
    if proc.poll() is not None:
        return
    if WINDOWS:
        import ctypes
        handle = ctypes.windll.kernel32.OpenProcess(0x0800, False, proc.pid)  # PROCESS_SUSPEND_RESUME
        if handle:
            (ctypes.windll.ntdll.NtSuspendProcess if pause else ctypes.windll.ntdll.NtResumeProcess)(handle)
            ctypes.windll.kernel32.CloseHandle(handle)
    else:
        os.kill(proc.pid, signal.SIGSTOP if pause else signal.SIGCONT)


# ── Talking to Download Machine ──────────────────────────────────────────────
class Cancelled(Exception):
    """Download Machine said to stop this job (skipped, or given to another worker)."""


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(f"{status}: {message}")
        self.status = status


class Client:
    def __init__(self, cfg: dict):
        self.server = normalize_server(cfg["server"])
        self.token = cfg["token"]
        self.name = cfg.get("name") or socket.gethostname()

    def request(self, method: str, path: str, body=None, headers: dict | None = None, timeout: float = 30):
        data = None
        hdrs = {"Authorization": f"Bearer {self.token}", "X-DM-Worker": self.name,
                "User-Agent": f"{APP}/{VERSION}", **(headers or {})}
        if isinstance(body, (dict, list)):
            data = json.dumps(body).encode()
            hdrs["Content-Type"] = "application/json"
        elif body is not None:
            data = body
        req = urllib.request.Request(self.server + path, data=data, method=method, headers=hdrs)
        try:
            return urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError as exc:
            try:
                message = json.loads(exc.read().decode()).get("error") or exc.reason
            except (ValueError, OSError):
                message = exc.reason
            raise ApiError(exc.code, str(message)) from None

    def json(self, method: str, path: str, body=None, timeout: float = 30) -> dict:
        with self.request(method, path, body, timeout=timeout) as resp:
            return json.loads(resp.read().decode() or "{}")


# ── The worker ───────────────────────────────────────────────────────────────
class Worker:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.client = Client(cfg)
        self.ffmpeg = None
        self.encoder = None
        self.gpu = ""
        self.cache = Path(cfg.get("cache") or Path(tempfile.gettempdir()) / "dm-encoder")
        self.local_pause = threading.Event()
        self.server_pause = False
        self.stop = threading.Event()
        self.state = "starting"          # starting, offline, idle, working, error
        self.detail = ""
        self.listeners: list = []
        self._job = None                 # {"stage", "percent", "fps", "eta", "speed"} of the running job
        self._cancel = threading.Event()
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()

    # status for the tray icon
    def set_state(self, state: str, detail: str = ""):
        if (state, detail) != (self.state, self.detail):
            self.state, self.detail = state, detail
            for fn in self.listeners:
                try:
                    fn()
                except Exception:
                    pass

    @property
    def paused(self) -> bool:
        return self.local_pause.is_set() or self.server_pause

    def info(self) -> dict:
        return {"encoder": self.encoder or "", "gpu": self.gpu, "version": VERSION,
                "paused": self.local_pause.is_set(), "platform": platform.system()}

    def prepare(self) -> bool:
        self.ffmpeg = find_ffmpeg(self.cfg)
        if not self.ffmpeg:
            self.set_state("error", "ffmpeg not found")
            log.error("ffmpeg not found: put ffmpeg next to dm-encoder, install it, or set \"ffmpeg\" in "
                      f"{CONFIG_FILE}")
            return False
        self.gpu = gpu_name()
        self.encoder = detect_encoder(self.ffmpeg, self.cfg.get("encoder") or "auto")
        if not self.encoder:
            self.set_state("error", "no H265 encoder works")
            log.error("No H265 encoder works with this ffmpeg")
            return False
        log.info(f"ffmpeg: {self.ffmpeg}, encoder: {self.encoder}, GPU: {self.gpu or '?'}")
        self.cache.mkdir(parents=True, exist_ok=True)
        for leftover in self.cache.glob("*"):
            try:
                leftover.unlink()
            except OSError:
                pass
        return True

    def run(self):
        if not self.prepare():
            return
        backoff = 5
        while not self.stop.is_set():
            try:
                resp = self.client.json("POST", f"/api/encode/worker/poll?wait={POLL_WAIT}", self.info(),
                                        timeout=POLL_WAIT + 20)
                backoff = 5
                if self.paused:
                    self.set_state("idle", "paused")
                else:
                    self.set_state("idle", "" if resp.get("enabled") else "encoding is off in Download Machine")
                job = resp.get("job")
                if job:
                    self.work(job)
            except ApiError as exc:
                log.error(f"Download Machine: {exc}")
                self.set_state("error", str(exc) if exc.status == 401 else f"Download Machine: {exc}")
                self.stop.wait(60 if exc.status == 401 else backoff)
                backoff = min(backoff * 2, 60)
            except (OSError, urllib.error.URLError, ValueError) as exc:
                self.set_state("offline", f"can't reach {self.client.server}")
                log.info(f"Can't reach {self.client.server}: {exc}")
                self.stop.wait(backoff)
                backoff = min(backoff * 2, 60)

    # one job
    def work(self, job: dict):
        jid, name = job["id"], job["name"]
        src = self.cache / f"{jid}.src{job.get('source_ext') or ''}"
        dst = self.cache / f"{jid}.mkv"
        self._cancel.clear()
        self._job = {"stage": "download", "percent": 0}
        self.server_pause = False
        self.set_state("working", f"{name}: downloading")
        log.info(f"Job {name} ({job['size'] / 1e9:.2f} GB, {job.get('height')}p {job.get('codec')}"
                 f"{' → ' + str(job['max_height']) + 'p' if job.get('max_height') else ''})")
        reporter = threading.Thread(target=self._report_loop, args=(jid,), daemon=True)
        reporter.start()
        try:
            self._download(jid, src, job["size"])
            self._encode(job, src, dst)
            src.unlink(missing_ok=True)
            self._upload(jid, dst)
            self._job = {"stage": "check", "percent": 100}  # no more reports: the job ends with this answer
            result = self.client.json("POST", f"/api/encode/worker/jobs/{jid}/done", {"size": dst.stat().st_size},
                                      timeout=300)
            if result.get("kept"):
                log.info(f"{name}: Download Machine kept the original ({result['kept']})")
            else:
                log.info(f"{name}: done, {result.get('saved', 0) / 1e9:.2f} GB smaller")
        except Cancelled:
            log.info(f"{name}: stopped" + (", quitting" if self.stop.is_set() else " by Download Machine"))
        except ApiError as exc:
            if exc.status == 409:
                log.info(f"{name}: no longer this worker's job")
            else:
                log.error(f"{name}: {exc}")
                self._failed(jid, str(exc))
        except (OSError, urllib.error.URLError) as exc:
            log.error(f"{name}: connection lost ({exc}), Download Machine gives the job out again")
        except EncodeError as exc:
            log.error(f"{name}: {exc}")
            self._failed(jid, str(exc))
        finally:
            self._job = None
            self._cancel.set()  # ends the reporter
            reporter.join(timeout=5)
            for f in (src, dst):
                f.unlink(missing_ok=True)

    def _failed(self, jid: str, error: str):
        try:
            self.client.json("POST", f"/api/encode/worker/jobs/{jid}/failed", {"error": error})
        except (ApiError, OSError, urllib.error.URLError):
            pass

    def _report_loop(self, jid: str):
        last_pause = False
        while not self._cancel.wait(REPORT_EVERY):
            job = self._job
            if job is None:
                return
            if job["stage"] == "check":
                continue
            try:
                resp = self.client.json("POST", f"/api/encode/worker/jobs/{jid}/progress",
                                        {**self.info(), **job, "paused": self.paused}, timeout=15)
            except ApiError as exc:
                if exc.status == 409:
                    resp = {"command": "cancel"}
                else:
                    continue
            except (OSError, urllib.error.URLError, ValueError):
                continue
            command = resp.get("command")
            if command == "cancel":
                self._cancel.set()
                self._kill()
                return
            self.server_pause = command == "pause"
            if self.paused != last_pause:
                last_pause = self.paused
                with self._lock:
                    if self._proc:
                        suspend(self._proc, last_pause)
                log.info("Paused" if last_pause else "Resumed")
            name = self.detail.split(":")[0]
            self.set_state("working", f"{name}: {'paused' if self.paused else job['stage']}"
                                      f"{'' if self.paused else ' ' + str(int(job.get('percent') or 0)) + '%'}")

    def _kill(self):
        with self._lock:
            if self._proc and self._proc.poll() is None:
                suspend(self._proc, False)
                self._proc.kill()

    def _download(self, jid: str, dest: Path, size: int):
        have = dest.stat().st_size if dest.exists() else 0
        for attempt in range(5):
            try:
                headers = {"Range": f"bytes={have}-"} if have else {}
                with self.client.request("GET", f"/api/encode/worker/jobs/{jid}/source", headers=headers,
                                         timeout=60) as resp, open(dest, "ab" if have else "wb") as out:
                    if have and resp.status != 206:
                        out.truncate(0)
                        have = 0
                    while True:
                        if self._cancel.is_set():
                            raise Cancelled()
                        while self.paused and not self._cancel.is_set():
                            time.sleep(1)
                        block = resp.read(1024 * 1024)
                        if not block:
                            break
                        out.write(block)
                        have += len(block)
                        self._job = {"stage": "download", "percent": have * 100 / size if size else 0}
                if have >= size:
                    return
            except (OSError, urllib.error.URLError) as exc:
                if attempt == 4:
                    raise
                log.info(f"Download interrupted ({exc}), resuming at {have / 1e6:.0f} MB")
                time.sleep(3)
        raise OSError(f"download incomplete: {have} of {size} bytes")

    def _encode(self, job: dict, src: Path, dst: Path):
        self._job = {"stage": "encode", "percent": 0}
        error = self._run_ffmpeg(encode_command(self.ffmpeg, self.encoder, job, src, dst), job)
        if error and not self._cancel.is_set():
            log.info(f"ffmpeg failed ({error}), trying again without subtitles")
            error = self._run_ffmpeg(encode_command(self.ffmpeg, self.encoder, job, src, dst, subtitles=False), job)
        if self._cancel.is_set():
            raise Cancelled()
        if error:
            raise EncodeError(f"ffmpeg ({self.encoder}): {error}")

    def _run_ffmpeg(self, cmd: list[str], job: dict) -> str:
        duration = job.get("duration") or 0
        fps = job.get("fps") or 0
        errors: queue.Queue = queue.Queue()
        with self._lock:
            self._proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                          stdin=subprocess.DEVNULL, creationflags=NO_WINDOW, bufsize=1)
            if self.paused:
                suspend(self._proc, True)
        proc = self._proc

        def read_errors():
            for line in proc.stderr:
                errors.put(line.rstrip())
        threading.Thread(target=read_errors, daemon=True).start()
        values: dict = {}
        started = time.time()
        for line in proc.stdout:
            key, _, value = line.strip().partition("=")
            values[key] = value
            if key != "progress":
                continue
            try:
                done = int(values.get("out_time_us") or values.get("out_time_ms") or 0) / 1e6
            except ValueError:
                done = 0
            if fps:  # the output time stalls behind a sparse subtitle stream, the frame count doesn't
                done = max(done, (_num(values.get("frame")) or 0) / fps)
            percent = min(99.9, done * 100 / duration) if duration else 0
            elapsed = time.time() - started
            eta = int(elapsed * (100 - percent) / percent) if percent > 0.5 else None
            self._job = {"stage": "encode", "percent": percent, "fps": _num(values.get("fps")),
                         "speed": values.get("speed", "").strip() or None, "eta": eta}
        proc.wait()
        with self._lock:
            self._proc = None
        if proc.returncode == 0:
            return ""
        lines = []
        while not errors.empty():
            lines.append(errors.get())
        return (lines[-1] if lines else f"exit code {proc.returncode}")[:300]

    def _upload(self, jid: str, path: Path):
        size = path.stat().st_size
        self._job = {"stage": "upload", "percent": 0}
        sent = self.client.json("GET", f"/api/encode/worker/jobs/{jid}/result").get("received", 0)
        failures = 0
        with open(path, "rb") as f:
            while sent < size:
                if self._cancel.is_set():
                    raise Cancelled()
                while self.paused and not self._cancel.is_set():
                    time.sleep(1)
                f.seek(sent)
                chunk = f.read(CHUNK)
                try:
                    resp = self.client.json("PUT", f"/api/encode/worker/jobs/{jid}/result?offset={sent}", chunk,
                                            timeout=600)
                    sent = resp["received"]
                    failures = 0
                except ApiError as exc:
                    if exc.status != 416:
                        raise
                    sent = self.client.json("GET", f"/api/encode/worker/jobs/{jid}/result").get("received", 0)
                except (OSError, urllib.error.URLError) as exc:
                    failures += 1
                    if failures > 5:
                        raise
                    log.info(f"Upload interrupted ({exc}), retrying")
                    time.sleep(3)
                    sent = self.client.json("GET", f"/api/encode/worker/jobs/{jid}/result").get("received", 0)
                self._job = {"stage": "upload", "percent": sent * 100 / size if size else 100}


class EncodeError(Exception):
    pass


def _num(value):
    try:
        return round(float(value), 1)
    except (TypeError, ValueError):
        return None


# ── Tray icon (Windows; Linux with a desktop when pystray is installed) ─────
def run_tray(worker: Worker) -> bool:
    try:
        import pystray
        from PIL import Image, ImageDraw
    except ImportError:
        return False
    colors = {"idle": (46, 160, 67), "working": (31, 111, 235), "offline": (140, 140, 140),
              "error": (207, 34, 46), "starting": (140, 140, 140)}

    def image():
        color = (210, 153, 34) if worker.paused else colors.get(worker.state, (140, 140, 140))
        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.ellipse((4, 4, 60, 60), fill=color)
        d.polygon([(24, 18), (24, 46), (46, 32)], fill=(255, 255, 255))
        return img

    def title():
        state = {"idle": "Ready", "working": "Encoding", "offline": "Not connected", "error": "Problem",
                 "starting": "Starting"}.get(worker.state, worker.state)
        if worker.paused and worker.state != "working":
            state = "Paused"
        return f"{APP} · {state}" + (f" · {worker.detail}" if worker.detail else "")

    def toggle_pause(icon, _item):
        worker.local_pause.clear() if worker.local_pause.is_set() else worker.local_pause.set()
        with worker._lock:
            if worker._proc:
                suspend(worker._proc, worker.paused)
        refresh()

    def open_dm(_icon, _item):
        import webbrowser
        webbrowser.open(worker.client.server)

    def open_log(_icon, _item):
        path = config_dir() / "dm-encoder.log"
        if WINDOWS:
            os.startfile(path)  # noqa: S606
        else:
            subprocess.Popen(["xdg-open", str(path)])

    def quit_app(icon, _item):
        worker.stop.set()
        worker._cancel.set()
        worker._kill()
        icon.stop()

    def toggle_autostart(_icon, _item):
        autostart(not autostart_enabled())
        refresh()

    icon = pystray.Icon(APP, image(), title(), menu=pystray.Menu(
        pystray.MenuItem(lambda _i: title()[:120], None, enabled=False),
        pystray.MenuItem("Pause", toggle_pause, checked=lambda _i: worker.local_pause.is_set()),
        pystray.MenuItem("Start with Windows" if WINDOWS else "Start at login", toggle_autostart,
                         checked=lambda _i: autostart_enabled()),
        pystray.MenuItem("Open Download Machine", open_dm),
        pystray.MenuItem("Open log", open_log),
        pystray.MenuItem("Quit", quit_app)))

    def refresh():
        icon.icon = image()
        icon.title = title()[:120]
        icon.update_menu()
    worker.listeners.append(refresh)
    threading.Thread(target=worker.run, daemon=True, name="worker").start()
    icon.run()
    return True


# ── Autostart ────────────────────────────────────────────────────────────────
def launch_command() -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable]
    python = sys.executable
    if WINDOWS and python.lower().endswith("python.exe"):
        python = python[:-10] + "pythonw.exe"
    return [python, str(Path(__file__).resolve())]


def _user_unit() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "systemd/user/dm-encoder.service"


def autostart_enabled() -> bool:
    if WINDOWS:
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run") as key:
                winreg.QueryValueEx(key, APP)
            return True
        except OSError:
            return False
    return _user_unit().exists()


def autostart(enable: bool):
    if WINDOWS:
        import winreg
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0,
                             winreg.KEY_SET_VALUE)
        if enable:
            winreg.SetValueEx(key, APP, 0, winreg.REG_SZ, subprocess.list2cmdline(launch_command()))
        else:
            try:
                winreg.DeleteValue(key, APP)
            except FileNotFoundError:
                pass
        winreg.CloseKey(key)
        print(f"Autostart {'on' if enable else 'off'} (starts with Windows for this user)")
        return
    unit = _user_unit()
    if enable:
        unit.parent.mkdir(parents=True, exist_ok=True)
        cmd = " ".join(f'"{c}"' if " " in c else c for c in launch_command()) + " --no-tray"
        unit.write_text(f"""[Unit]
Description=DM Encoder (Download Machine's desktop worker)
After=network-online.target

[Service]
ExecStart={cmd}
Restart=always
RestartSec=10
Nice=10

[Install]
WantedBy=default.target
""")
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=False)
        subprocess.run(["systemctl", "--user", "enable", "--now", "dm-encoder.service"], check=False)
        print(f"Autostart on: {unit} (runs while you are logged in; "
              "`journalctl --user -u dm-encoder` shows its log)")
    else:
        subprocess.run(["systemctl", "--user", "disable", "--now", "dm-encoder.service"], check=False)
        unit.unlink(missing_ok=True)
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=False)
        print("Autostart off")


# ── Main ─────────────────────────────────────────────────────────────────────
def self_test(cfg: dict) -> int:
    ffmpeg = find_ffmpeg(cfg)
    print(f"ffmpeg:  {ffmpeg or 'NOT FOUND'}")
    if ffmpeg:
        print(f"GPU:     {gpu_name() or '?'}")
        print(f"Encoder: {detect_encoder(ffmpeg, cfg.get('encoder') or 'auto') or 'NONE WORKS'}")
    try:
        resp = Client(cfg).json("GET", "/api/encode/worker/hello")
        print(f"Download Machine: connected ({cfg['server']}), encoding "
              f"{'on' if resp.get('enabled') else 'off (switch it on in the dashboard)'}")
        if resp.get("api") != API:
            print("  The worker and Download Machine versions don't match, update the worker")
        return 0
    except ApiError as exc:
        print(f"Download Machine: {exc}")
    except (OSError, urllib.error.URLError, ValueError) as exc:
        print(f"Download Machine: can't reach {cfg['server']}: {exc}")
    return 1


def main() -> int:
    parser = argparse.ArgumentParser(prog="dm-encoder", description="Download Machine's desktop worker")
    parser.add_argument("--server", help="address of Download Machine, e.g. http://192.168.10.80")
    parser.add_argument("--token", help="token from Download Machine → Settings → Encoding")
    parser.add_argument("--name", help="name of this computer in Download Machine")
    parser.add_argument("--encoder", help=f"force an encoder: {', '.join(CANDIDATES)} (default: auto)")
    parser.add_argument("--setup", action="store_true", help="enter address and token again")
    parser.add_argument("--test", action="store_true", help="check ffmpeg, the encoders and the connection")
    parser.add_argument("--no-tray", action="store_true", help="no tray icon (log to the console)")
    parser.add_argument("--autostart", choices=["on", "off"], help="start with Windows / the Linux login")
    parser.add_argument("--version", action="version", version=f"{APP} {VERSION}")
    args = parser.parse_args()

    cfg = load_config()
    changed = False
    for key in ("server", "token", "name", "encoder"):
        if getattr(args, key):
            cfg[key] = normalize_server(getattr(args, key)) if key == "server" else getattr(args, key)
            changed = True
    if args.setup or not cfg["server"] or not cfg["token"]:
        cfg = ask_setup(cfg)
        changed = True
    if changed:
        save_config(cfg)
    if args.autostart:
        autostart(args.autostart == "on")
        return 0
    if args.test:
        return self_test(cfg)

    setup_logging(console=args.no_tray or not WINDOWS)
    log.info(f"{APP} {VERSION} starting, Download Machine: {cfg['server']}, name: {cfg['name']}")
    worker = Worker(cfg)
    if not args.no_tray and (WINDOWS or os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        if run_tray(worker):
            return 0
    signal.signal(signal.SIGTERM, lambda *_: (worker.stop.set(), worker._cancel.set(), worker._kill()))
    try:
        worker.run()
    except KeyboardInterrupt:
        worker._cancel.set()
        worker._kill()
    return 0


if __name__ == "__main__":
    sys.exit(main())
