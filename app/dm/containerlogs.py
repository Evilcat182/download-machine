"""Container logs (gluetun, JDownloader, Firefox) in the live log.

Follows `docker compose logs -f` of the stack. The command ends when the
containers stop or are recreated; it is started again and continues where it
left off (--since).
"""
import re
import subprocess
import time
from datetime import datetime, timezone

from dm import log as logbuf, stack
from dm.log import Logger

log = Logger("[Logs]")

LINE = re.compile(r"^(?P<service>[\w.-]+)\s+\|\s?(?P<message>.*)$")
GLUETUN_LEVEL = re.compile(r"^\S+\s+(?P<level>DEBUG|INFO|WARN|ERROR)\b")
RETRY_SECONDS = 5
INITIAL_TAIL = "200"

# Lines that would flood the log (gluetun logs every control server request,
# including the app's own checks): kept as debug, shown with debug logging on
_NOISE = (re.compile(r"\[http server\] 2\d\d "),)


def level_of(service: str, message: str) -> str:
    if any(p.search(message) for p in _NOISE):
        return "debug"
    if service == "gluetun":
        m = GLUETUN_LEVEL.match(message)
        if m:
            return {"DEBUG": "debug", "WARN": "warning", "ERROR": "error"}.get(m.group("level"), "info")
    low = message.lower()
    if re.search(r"\b(error|exception|fatal)\b", low):
        return "error"
    if re.search(r"\bwarn(ing)?\b", low):
        return "warning"
    return "info"


def run():
    since: str | None = None
    while True:
        if not stack.COMPOSE_FILE.exists():
            time.sleep(RETRY_SECONDS)
            continue
        args = ["logs", "-f", "--no-color"] + (["--since", since] if since else ["--tail", INITIAL_TAIL])
        try:
            proc = subprocess.Popen(stack.compose_cmd(*args), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    text=True, bufsize=1, errors="replace")
        except OSError as exc:
            log.debug(f"docker compose logs failed: {exc}")
            time.sleep(RETRY_SECONDS * 6)
            continue
        for line in proc.stdout:
            m = LINE.match(line.rstrip("\n"))
            if not m:
                continue
            service, message = m.group("service"), m.group("message")
            if message.strip():
                logbuf.external(service, message, level_of(service, message))
        proc.wait()
        since = datetime.now(timezone.utc).isoformat(timespec="seconds")
        time.sleep(RETRY_SECONDS)
