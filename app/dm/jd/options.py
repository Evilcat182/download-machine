"""JDownloader settings shown in the web UI.

Read from and written to JDownloader directly; JDownloader stores them in its
own config folder, so they survive its restarts. Labels, options and
descriptions come from JDownloader (config/list).

Download Machine's defaults (extra "default") are written once per option,
the first time JDownloader is reachable; after that the choice in the web UI
wins. Choices in extra "hide" (like "Ask me", which blocks the queue with a
dialog) aren't offered; a value set to one of them is replaced by the default.
"""
from dm import state
from dm.jd import api, session
from dm.jd.api import JdError

_GENERAL = ("org.jdownloader.settings.GeneralSettings", None)
_EXTRACTION = ("org.jdownloader.extensions.extraction.ExtractionConfig",
               "cfg/org.jdownloader.extensions.extraction.ExtractionExtension")

# id: (interface, storage, key, group, label, extra)
OPTIONS = {
    "max_downloads": (*_GENERAL, "MaxSimultaneDownloads", "Downloads", "Simultaneous downloads", {"min": 1, "max": 20}),
    "max_chunks":    (*_GENERAL, "MaxChunksPerFile", "Downloads", "Connections per file", {"min": 1, "max": 20}),
    "autostart":     (*_GENERAL, "AutoStartDownloadOption", "Downloads", "Start downloads when JDownloader starts",
                      {"labels": {"ALWAYS": "Always", "ONLY_IF_EXIT_WITH_RUNNING_DOWNLOADS": "If they were running before",
                                  "NEVER": "Never"},
                       "default": "ONLY_IF_EXIT_WITH_RUNNING_DOWNLOADS"}),
    "file_exists":   (*_GENERAL, "IfFileExistsAction", "Downloads", "If a downloaded file already exists",
                      {"default": "SKIP_FILE", "hide": {"ASK_FOR_EACH_FILE"}}),
    "delete_archives": (*_EXTRACTION, "DeleteArchiveFilesAfterExtractionAction", "Extraction",
                        "Archive files after a successful extraction", {"default": "NULL"}),
    "extract_exists":  (*_EXTRACTION, "IfFileExistsAction", "Extraction", "If an extracted file already exists",
                        {"labels": {"AUTO_RENAME": "Auto-rename the new file"},
                         "default": "AUTO_RENAME", "hide": {"ASK_FOR_EACH_FILE"}}),
}


def _meta() -> dict:
    keys = "|".join(sorted({o[2] for o in OPTIONS.values()}))
    return {(e.get("interfaceName"), e.get("key")): e for e in api.config_list(f".*({keys})")}


def list_options() -> list[dict]:
    """[{id, group, label, value, default, kind: int|enum, choices: [[value, label]], doc, min, max}]"""
    meta = _meta()
    result = []
    for oid, (interface, _storage, key, group, label, extra) in OPTIONS.items():
        e = meta.get((interface, key))
        if e is None:
            continue
        enum = e.get("enumOptions") or []
        item = {"id": oid, "group": group, "label": label, "value": e.get("value"),
                "default": extra.get("default", e.get("defaultValue")), "doc": e.get("docs") or ""}
        if enum:
            labels, hide = extra.get("labels", {}), extra.get("hide", set())
            item["kind"] = "enum"
            item["choices"] = [[o[0], labels.get(o[0]) or (o[1] if len(o) > 1 and o[1] else o[0])]
                               for o in enum if o[0] not in hide]
        else:
            item["kind"] = "int"
            item.update(min=extra.get("min"), max=extra.get("max"))
        result.append(item)
    return result


def set_option(oid: str, value) -> None:
    """Validate against JDownloader's options and write. Raises JdError."""
    if oid not in OPTIONS:
        raise JdError(f"Unknown JDownloader setting '{oid}'")
    interface, storage, key, _group, label, extra = OPTIONS[oid]
    current = next((o for o in list_options() if o["id"] == oid), None)
    if current is None:
        raise JdError(f"JDownloader doesn't offer '{label}'")
    if current["kind"] == "enum":
        if value not in [c[0] for c in current["choices"]]:
            raise JdError(f"'{value}' is not an option for '{label}'")
    else:
        try:
            value = int(value)
        except (TypeError, ValueError):
            raise JdError(f"'{label}' must be a number") from None
        if not extra.get("min", value) <= value <= extra.get("max", value):
            raise JdError(f"'{label}' must be between {extra['min']} and {extra['max']}")
    api.config_set(interface, storage, key, value)
    api.log(f"Setting '{label}' set to {value}")


def apply_defaults():
    """Write Download Machine's defaults once (see the module docstring)."""
    applied = set(state.get("jd_defaults_applied", []))
    try:
        current = {o["id"]: o for o in list_options()}
    except JdError as exc:
        api.log.debug(f"Reading JDownloader's settings for the defaults failed: {exc}")
        return
    changed = False
    for oid, (interface, storage, key, _group, label, extra) in OPTIONS.items():
        default, opt = extra.get("default"), current.get(oid)
        if default is None or opt is None:
            continue
        hidden = opt["value"] in extra.get("hide", set())
        if oid in applied and not hidden:
            continue
        try:
            if opt["value"] != default:
                api.config_set(interface, storage, key, default)
                api.log.info(f"Setting '{label}' set to its default {default}")
            applied.add(oid)
            changed = True
        except JdError as exc:
            api.log.error(f"Setting the default of '{label}' failed: {exc}")
    if changed:
        state.put("jd_defaults_applied", sorted(applied))


def setup():
    session.on_connect(apply_defaults)
