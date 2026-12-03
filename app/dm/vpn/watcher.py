"""Keeps the VPN on the saved server and repairs a stuck tunnel.

gluetun has no event API, so this checks every POLL_INTERVAL seconds:
- gluetun runs with another server choice (e.g. after its restart): re-apply,
  once it is connected somewhere
- no tunnel for STUCK_AFTER seconds: reconnect (gluetun picks another server)
- tunnel up but JDownloader/Firefox not running (a start gave up while
  gluetun was still connecting): start them
- the server list is older than SERVER_LIST_MAX_AGE (or the app just
  started): let gluetun refresh it, outdated lists are the main reason a
  switch fails

Downloads are left alone at startup: JDownloader only runs behind a healthy
gluetun, and gluetun's firewall blocks everything outside the tunnel.
"""
import time

from dm import bus, settings
from dm.jd import api as jd
from dm.jd.api import JdError
from dm.log import Logger
from dm.notify import notify
from dm.vpn import gluetun, switch

log = Logger("[VPN]")

POLL_INTERVAL = 30
STUCK_AFTER = 120
SERVER_LIST_MAX_AGE = 12 * 3600
SERVER_LIST_RETRY = 3600


def _same(current: list[str], wanted: list[str]) -> bool:
    return sorted(v.casefold() for v in current) == sorted(v.casefold() for v in wanted)


class Watcher:
    def __init__(self):
        self.last_error: str | None = None
        self.down_since: float | None = None
        self.list_update_at: float | None = None
        self.lost_notified = False  # a "connection lost" notification is waiting for its "back"

    def enforce_selection(self):
        country, city = settings.get("vpn_country"), settings.get("vpn_city")
        server, hostnames = settings.get("vpn_server"), settings.get("vpn_hostnames")
        current = gluetun.selection()
        if not country or current is None:
            return
        if (_same(current["countries"], [country]) and _same(current["cities"], [city] if city else [])
                and _same(current["hostnames"], hostnames)):
            self.last_error = None
            return
        if not gluetun.connection():
            # Switching while gluetun is still looking for a server that
            # answers makes it restart over and over (it threw away 127
            # servers in 2 minutes): let it connect anywhere first
            log.debug("Waiting for a first VPN connection before applying the saved server")
            return
        target = switch.label(country, city, hostnames)
        log.info(f"Re-applying the saved server '{target}'")
        result = switch.switch(country, city, server)  # "fastest" is resolved again, with current loads
        error = None if result["ok"] else f"Could not apply the saved server '{target}': {result['error']}"
        if error and error != self.last_error:
            notify("error", "VPN server not applied", error, "[VPN]")
        self.last_error = error

    def check_tunnel(self):
        if gluetun.status() != "running":
            self.down_since = None
            return  # stopped on purpose or not reachable
        if gluetun.connection():
            if self.lost_notified:
                notify("success", "VPN connected again", "Downloads continue", "[VPN]")
                self.lost_notified = False
            elif self.down_since is not None:
                log.info("VPN connection is back")
            self.down_since = None
            pending = settings.get("vpn_resume_downloads")
            if pending:
                settings.patch({"vpn_resume_downloads": ""})
                try:
                    jd.resume(pending)
                except JdError as exc:
                    log.warning(f"Could not restart the downloads: {exc}")
            self.update_server_list()
            from dm import stack
            stack.ensure_started()
            return
        now = time.monotonic()
        if self.down_since is None:
            self.down_since = now
        elif now - self.down_since >= STUCK_AFTER:
            text = f"No connection for {int(now - self.down_since)}s, reconnecting to another server"
            if self.lost_notified:  # still down: one notification is enough, the log has the rest
                log.warning(text)
            else:
                notify("warning", "VPN connection lost", text + ". Downloads are paused until it is back", "[VPN]")
                self.lost_notified = True
            try:
                switch.remember_downloads(jd.suspend())
            except JdError:
                pass
            gluetun.restart()
            self.down_since = now

    def update_server_list(self):
        now = time.monotonic()
        if self.list_update_at is not None:
            age = gluetun.server_list_age()
            if (age is not None and age < SERVER_LIST_MAX_AGE) or now - self.list_update_at < SERVER_LIST_RETRY:
                return
        self.list_update_at = now
        if gluetun.start_server_list_update():
            log.info("Updating gluetun's server list")

    def tick(self):
        if not gluetun.switch_lock.acquire(blocking=False):
            self.down_since = None  # a switch from the web UI is waiting for its tunnel
            return
        try:
            self.enforce_selection()
            self.check_tunnel()
        finally:
            gluetun.switch_lock.release()
        if bus.has_subscribers():  # the dashboard's VPN button
            from dm.vpn import status
            bus.publish("vpn", status.summary())


def run():
    watcher = Watcher()
    while True:
        try:
            watcher.tick()
        except Exception as exc:
            log.error(f"Unexpected error: {exc}")
        time.sleep(POLL_INTERVAL)
