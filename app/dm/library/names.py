"""What a release name says: guessit plus the fields jbot's templates use."""
import re
import unicodedata

from guessit import guessit

_UMLAUTS = str.maketrans({"Ä": "Ae", "Ö": "Oe", "Ü": "Ue", "ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})


def safe(value) -> str:
    """Text that is safe in a file or folder name on Linux, SMB/Windows and
    Plex: umlauts spelled out (Ä -> Ae, ß -> ss), "Title: Subtitle" as
    "Title - Subtitle", / \\ | as -, ? * < > and control characters removed,
    " as ', no double spaces and no dot or space at the end."""
    text = unicodedata.normalize("NFC", str(value)).translate(_UMLAUTS)
    text = re.sub(r"[\u2013\u2014]", "-", text)  # en/em dash
    text = re.sub(r"\s*:\s+", " - ", text).replace(":", "-")
    text = re.sub(r"[/\\|]", "-", text).replace('"', "'")
    text = re.sub(r"[?*<>\x00-\x1f\x7f]", "", text)
    return re.sub(r"\s+", " ", text).strip().rstrip(". ")


def dotted(value) -> str:
    """A safe title with dots instead of spaces ("Good Boy - Trust" -> Good.Boy.Trust),
    without commas, quotes and double dots."""
    text = re.sub(r"\s+-\s+", " ", safe(value))
    text = re.sub(r"[,;'!]", "", text).replace(" ", ".")
    return re.sub(r"\.{2,}", ".", text).strip(".")


def derive(info: dict) -> dict:
    """Add/refresh the derived template fields (dotted_title, S01E02, …)."""
    if info.get("title"):
        info["dotted_title"] = dotted(info["title"])
    if info.get("episode_title"):
        info["dotted_episode_title"] = dotted(info["episode_title"])
    if info.get("video_codec"):
        info["video_codec"] = str(info["video_codec"]).replace(".", "")
    if info.get("screen_size"):
        size = str(info["screen_size"])
        info["screen_size"] = size if size.endswith("p") else f"{size}p"
    if info.get("year"):
        info["year_in_brackets"] = f"({info['year']})"
    season, episode = info.get("season"), info.get("episode")
    season = season[0] if isinstance(season, list) else season
    episode = episode[0] if isinstance(episode, list) else episode
    if season and episode:
        try:
            info["season_and_episode"] = f"S{int(season):02}E{int(episode):02}"
        except (TypeError, ValueError):
            pass
    return info


def guess(name: str) -> dict:
    return derive(dict(guessit(name)))


TYPES = ("movie", "episode", "video")


def media_type(info: dict) -> str:
    """Movie (a title with a year), TV show episode, or any other video."""
    if info.get("type") == "episode":  # also season packs (S01 without an episode)
        return "episode"
    if info.get("type") == "movie" and info.get("year"):
        return "movie"
    return "video"


def media_type_of(info: dict, file_names: list[str]) -> str:
    """The folder name's type; when it says nothing (a video), the files
    decide: mostly episodes (S01E02 in their names) is a TV show."""
    kind = media_type(info)
    if kind == "video" and file_names:
        episodes = sum(1 for n in file_names if guess(n).get("type") == "episode")
        if episodes * 2 > len(file_names):
            return "episode"
    return kind


def with_override(info: dict, override: dict | None) -> dict:
    """Merge corrections from the web form (strings) into a guess."""
    if not override:
        return info
    override = dict(override)
    for field in ("year", "season", "episode"):
        if override.get(field) not in (None, ""):
            try:
                override[field] = int(override[field])
            except (TypeError, ValueError):
                override.pop(field)
    info.update({k: v for k, v in override.items() if v is not None and str(v).strip() != ""})
    return derive(info)


def serializable(info: dict) -> dict:
    """guessit values (Language, Country, …) as plain JSON types."""
    out = {}
    for k, v in info.items():
        if isinstance(v, (str, int, float, bool, type(None))):
            out[k] = v
        elif isinstance(v, list):
            out[k] = [i if isinstance(i, (str, int, float, bool, type(None))) else str(i) for i in v]
        else:
            out[k] = str(v)
    return out
