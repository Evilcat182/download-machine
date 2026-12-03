"""Answer JDownloader dialogs that would block downloads (toggle "dialogs").

Event based: runs when JDownloader opens a dialog.
"""
from dm import settings
from dm.jd import api, session
from dm.jd.api import JdError
from dm.log import Logger
from dm.util import Throttle

log = Logger("[Dialogs]")

# dialog type -> answer
RULES: dict[str, dict] = {
    "org.appwork.uio.ConfirmDialogInterface": {"closereason": "OK", "dontshowagainselected": "false"},
}


def handle():
    if not settings.toggle("dialogs").is_set():
        return
    try:
        ids = api.dialogs()
    except JdError:
        return
    for dialog_id in ids:
        try:
            info = api.dialog(dialog_id) or {}
            rule = RULES.get(info.get("type", ""))
            if rule is None:
                log.debug(f"No rule for dialog type '{info.get('type')}', left open")
                continue
            api.answer_dialog(dialog_id, rule)
            log.info(f"Answered dialog '{(info.get('properties') or {}).get('title', info.get('type'))}'")
        except JdError as exc:
            log.error(f"Answering dialog {dialog_id} failed: {exc}")


throttle = Throttle(handle, 0.5, "Dialogs")


def setup():
    session.on("dialogs", "NEW", lambda e: throttle.trigger())
    session.on_connect(throttle.trigger)
