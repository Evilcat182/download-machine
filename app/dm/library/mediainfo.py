"""Technical details read from the video file itself (MediaInfo).

Release names often lie or say nothing about resolution and codecs, so these
come from the file: resolution (snapped to the usual sizes, 1280x731 is
720p), video codec, audio codec and channels. The values use the same names
guessit gives (H264, H265, Dolby Digital Plus, 5.1, ...), so the naming
templates work the same with either source. Without libmediainfo everything
falls back to the release name.
"""
import threading
from pathlib import Path

from dm.log import Logger

log = Logger("[MediaInfo]")

try:
    from pymediainfo import MediaInfo
    AVAILABLE = MediaInfo.can_parse()
except ImportError:  # pragma: no cover
    MediaInfo, AVAILABLE = None, False

# (name, width, height) of the usual sizes, largest first
_SIZES = [("4320p", 7680, 4320), ("2160p", 3840, 2160), ("1440p", 2560, 1440), ("1080p", 1920, 1080),
          ("720p", 1280, 720), ("576p", 1024, 576), ("480p", 854, 480), ("360p", 640, 360), ("240p", 426, 240)]

_VIDEO = {"AVC": "H264", "HEVC": "H265", "AV1": "AV1", "VP9": "VP9", "VP8": "VP8", "VC-1": "VC1",
          "MPEG Video": "MPEG2"}
_AUDIO = {"AAC": "AAC", "AC-3": "Dolby Digital", "E-AC-3": "Dolby Digital Plus", "MLP FBA": "Dolby TrueHD",
          "DTS": "DTS", "FLAC": "FLAC", "Opus": "Opus", "Vorbis": "Vorbis", "PCM": "LPCM",
          "MPEG Audio": "MP3"}
_CHANNELS = {1: "1.0", 2: "2.0", 3: "2.1", 6: "5.1", 7: "6.1", 8: "7.1"}

_cache: dict[tuple, dict] = {}
_lock = threading.Lock()


def standard_resolution(width: int | None, height: int | None) -> str | None:
    """The usual name of a frame size. Cropped (1920x800) and slightly odd
    (1280x731) sizes count as the size they come from: the first one whose
    width they reach to 80 percent or whose height to 85 percent (720x404,
    720 pixels wide, is SD: 480p)."""
    width, height = width or 0, height or 0
    if not width and not height:
        return None
    for name, w, h in _SIZES:
        if width >= w * 0.8 or height >= h * 0.85:
            return name
    return f"{height}p" if height else None


def _video_codec(track) -> str | None:
    # x264/x265 encodes are H264/H265 too, as guessit names them
    if track.format == "MPEG-4 Visual":
        codec_id = (track.codec_id or "").upper()
        return "Xvid" if "XVID" in codec_id else "DivX" if "DIV" in codec_id or "DX50" in codec_id else "MPEG4"
    return _VIDEO.get(track.format)


def _audio_codec(track) -> str | None:
    fmt, features = track.format or "", (track.format_additionalfeatures or "")
    commercial = (track.commercial_name or track.format_commercial_ifany or "")
    if fmt == "E-AC-3" and ("JOC" in features or "Atmos" in commercial):
        return "Dolby Atmos"
    if fmt == "MLP FBA" and ("16-ch" in features or "Atmos" in commercial):
        return "Dolby Atmos"
    if fmt == "DTS" and ("XLL" in features or "DTS-HD" in commercial):
        return "DTS-HD"
    return _AUDIO.get(fmt)


def _channels(track) -> str | None:
    try:
        return _CHANNELS.get(int(str(track.channel_s).split()[0]))
    except (TypeError, ValueError):
        return None


def probe(path: str | Path) -> dict:
    """{screen_size, video_codec, audio_codec, audio_channels}, only what was
    found. Cached per file (path, size, modification time)."""
    if not AVAILABLE:
        return {}
    path = Path(path)
    try:
        st = path.stat()
    except OSError:
        return {}
    key = (str(path), st.st_size, st.st_mtime_ns)
    with _lock:
        if key in _cache:
            return dict(_cache[key])
    info = {}
    try:
        tracks = MediaInfo.parse(str(path)).tracks
        video = next((t for t in tracks if t.track_type == "Video"), None)
        audio = next((t for t in tracks if t.track_type == "Audio" and t.default == "Yes"), None) \
            or next((t for t in tracks if t.track_type == "Audio"), None)
        if video is not None:
            info["screen_size"] = standard_resolution(video.width, video.height)
            info["video_codec"] = _video_codec(video)
        if audio is not None:
            info["audio_codec"] = _audio_codec(audio)
            info["audio_channels"] = _channels(audio)
    except Exception as exc:  # a broken file must not stop organizing
        log.debug(f"Could not read '{path.name}': {exc}")
    info = {k: v for k, v in info.items() if v}
    with _lock:
        if len(_cache) > 2000:
            _cache.clear()
        _cache[key] = info
    return dict(info)


def video_details(path: str | Path) -> dict:
    """{width, height, codec (as in probe), duration (seconds), fps} of the first
    video track, for deciding whether a file needs encoding. Not cached."""
    if not AVAILABLE:
        return {}
    try:
        tracks = MediaInfo.parse(str(path)).tracks
    except Exception as exc:
        log.debug(f"Could not read '{Path(path).name}': {exc}")
        return {}
    video = next((t for t in tracks if t.track_type == "Video"), None)
    general = next((t for t in tracks if t.track_type == "General"), None)
    if video is None:
        return {}
    duration = video.duration or (general.duration if general else None)
    try:
        duration = float(duration) / 1000 if duration else None
    except (TypeError, ValueError):
        duration = None
    try:
        fps = float(video.frame_rate) if video.frame_rate else None
    except (TypeError, ValueError):
        fps = None
    return {"width": video.width, "height": video.height, "codec": _video_codec(video), "duration": duration,
            "fps": fps}
