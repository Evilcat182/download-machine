"""Pages, live events, logs, restart."""
import os
import queue
import sys
import threading

from flask import Response, jsonify, render_template, request, stream_with_context

from dm import bus, log as logbuf
from dm.web.app import app, log

KEEPALIVE = 20  # seconds; proxies and browsers drop silent connections


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/settings")
def settings_page():
    return render_template("settings.html")


@app.route("/log")
def log_page():
    return render_template("log.html")


@app.route("/api/events")
def api_events():
    """Server-Sent Events: log, downloads, progress, stack, jd."""
    from dm.auto import monitor

    def stream():
        q = bus.subscribe()
        monitor.throttle.trigger()  # fresh download list for this browser
        try:
            yield bus.sse("hello", {})
            while True:
                try:
                    topic, data = q.get(timeout=KEEPALIVE)
                    yield bus.sse(topic, data)
                except queue.Empty:
                    yield ": keepalive\n\n"
        finally:
            bus.unsubscribe(q)

    return Response(stream_with_context(stream()), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.route("/api/notifications")
def api_notifications():
    from dm import notify
    return jsonify(notify.items(request.args.get("after", 0, type=int)))


@app.route("/api/notifications", methods=["DELETE"])
def api_notifications_clear():
    from dm import notify
    notify.clear()
    return jsonify({"ok": True})


@app.route("/api/logs")
def api_logs():
    return jsonify(logbuf.entries(request.args.get("after", 0, type=int)))


@app.route("/api/system/restart", methods=["POST"])
def api_system_restart():
    """Restart everything: stop the containers, restart Download Machine; on
    start it brings the stack up again (JDownloader and Firefox once the VPN
    is connected)."""
    from dm import stack

    def restart():
        log.warning("Restarting everything: stopping the containers")
        stack.stop_all()
        log.warning("Restarting Download Machine")
        os.execv(sys.executable, [sys.executable, "-m", "dm"])

    threading.Thread(target=restart, daemon=True, name="restart-all").start()
    return jsonify({"ok": True})
