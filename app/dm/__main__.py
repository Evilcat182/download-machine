"""Download Machine: `python -m dm` (run by the download-machine systemd service).

- the web UI starts right away; everything is configured there
- the containers are started from the settings (JDownloader and Firefox only
  behind a healthy VPN)
- the JDownloader session subscribes to JDownloader's events; autostart,
  finished downloads, dialogs and the dashboard react to them
- the VPN watcher keeps gluetun on the saved server
"""
import os

from dm import bus, containerlogs, log as logbuf, stack
from dm.encode import jobs as encode_jobs
from dm.auto import autostart, dialogs, finished, grabber, monitor
from dm.jd import options as jd_options, session
from dm.library import metadata, plex, scanner
from dm.log import Logger
from dm.util import start_thread
from dm.vpn import watcher

log = Logger("")


def boot():
    from dm import shares
    shares.cleanup_legacy()
    if not stack.vpn_configured():
        log.warning("No VPN login yet: open the web UI → Settings → VPN")
    stack.apply("start", "Starting the containers")


def main():
    log.info("Download Machine starting")
    logbuf.add_listener(lambda entry: bus.publish("log", entry))
    for part in (jd_options, autostart, finished, dialogs, monitor, grabber, scanner, encode_jobs):
        part.setup()

    start_thread(boot, "boot")
    start_thread(session.run, "jd-session")
    start_thread(watcher.run, "vpn-watcher")
    start_thread(stack.monitor, "stack-monitor")
    start_thread(containerlogs.run, "container-logs")
    start_thread(plex.run, "plex-check")
    start_thread(scanner.watch, "library-watch")
    start_thread(metadata.run, "metadata-check")

    from waitress import serve
    from dm.web import app
    host = os.getenv("DM_HOST", "0.0.0.0")  # the service: 127.0.0.1 behind nginx
    port = int(os.getenv("DM_PORT", "8080"))
    log.info(f"Web UI on {host}:{port}")
    # Every open dashboard holds one thread for its live event stream
    # Each connected encode worker holds one more (its long poll)
    serve(app, host=host, port=port, threads=32, channel_timeout=300)


if __name__ == "__main__":
    main()
