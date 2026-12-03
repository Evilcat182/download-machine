"""Web UI and API. Importing the route modules registers their routes."""
from dm.web.app import app
from dm.web import routes_main, routes_downloads, routes_library, routes_vpn, routes_jd, routes_settings, routes_grabber  # noqa: F401

__all__ = ["app"]
