"""Audio downloads to MP3 (setting "audio_mp3"), on Download Machine itself.

A finished download without a video file (e.g. a YouTube audio download:
.m4a or .opus) has its audio files converted to MP3 with ffmpeg: VBR quality
2 (about 190 kbit/s), tags and cover kept. The original is removed once the
MP3 is complete. Runs one file at a time in a worker thread, it is light work.
"""
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from dm.log import Logger
from dm.notify import notify

log = Logger("[MP3]")

AUDIO_EXT = {".m4a", ".opus", ".ogg", ".oga", ".webm", ".aac", ".flac", ".wav", ".wma", ".mka"}
_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mp3")


def available() -> bool:
    return shutil.which("ffmpeg") is not None


def audio_files(folder: Path) -> list[Path]:
    return sorted(f for f in folder.rglob("*") if f.is_file() and f.suffix.lower() in AUDIO_EXT)


def submit(folder: str | Path, name: str):
    _executor.submit(_convert_folder, Path(folder), name)


def _convert_folder(folder: Path, name: str):
    files = audio_files(folder)
    if not files:
        return
    if not available():
        notify("warning", f"Not converted to MP3: {name}", "ffmpeg is not installed on Download Machine", "[MP3]")
        return
    done, errors = 0, []
    for src in files:
        error = convert(src)
        if error:
            errors.append(f"{src.name}: {error}")
        else:
            done += 1
    if errors:
        notify("warning", f"MP3: {name}", f"{done} of {len(files)} converted. " + "; ".join(errors)[:300], "[MP3]")
    else:
        notify("success", f"Converted to MP3: {name}",
               f"{done} file{'s' if done != 1 else ''}, in the downloads folder", "[MP3]")


def _command(src: Path, tmp: Path, cover: bool) -> list[str]:
    cover_args = ["-map", "0:v?", "-c:v", "copy", "-disposition:v", "attached_pic"] if cover else []
    return ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-i", str(src),
            "-map", "0:a:0", *cover_args, "-map_metadata", "0", "-id3v2_version", "3",
            "-c:a", "libmp3lame", "-q:a", "2", "-f", "mp3", str(tmp)]


def convert(src: Path) -> str:
    """Convert one file, returns an error message or ""."""
    dst = src.with_suffix(".mp3")
    tmp = dst.with_name(f".{dst.stem}.mp3.part")
    try:
        result = subprocess.run(_command(src, tmp, True), capture_output=True, text=True, timeout=3600)
        if result.returncode != 0:  # a cover an MP3 can't hold (e.g. a video stream): without it
            result = subprocess.run(_command(src, tmp, False), capture_output=True, text=True, timeout=3600)
        if result.returncode != 0:
            tmp.unlink(missing_ok=True)
            return (result.stderr.strip().splitlines() or ["ffmpeg failed"])[-1][:200]
    except (OSError, subprocess.TimeoutExpired) as exc:
        tmp.unlink(missing_ok=True)
        return str(exc)
    tmp.replace(dst)
    src.unlink(missing_ok=True)
    log.info(f"'{src.name}' → '{dst.name}'")
    return ""
