"""Vercel serverless entrypoint for the SlotNow college demo.

Vercel imports this module and serves ``app`` as a WSGI application. The
defaults below are deliberately demo-oriented: dummy data is seeded into a
writable, ephemeral SQLite database under ``/tmp`` on cold start. Explicit
environment variables in Vercel always win over these defaults.

For a real deployment, set ``SLOTNOW_DEMO_MODE=0``, provide a strong
``SECRET_KEY`` and use a persistent database instead of ``/tmp`` SQLite.
"""

import os
import sys

# Make the project root importable when Vercel loads api/index.py.
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

# College-demo defaults. These must be set before importing app/config,
# because importing app initializes and seeds the database.
os.environ.setdefault("SLOTNOW_DEMO_MODE", "1")
os.environ.setdefault("SLOTNOW_DB_PATH", "/tmp/slotnow-college-demo.db")

# Production mode requires a real SECRET_KEY. If the deployer has not set one
# yet, keep the public college demo bootable with an ephemeral development
# secret; DEPLOY.md instructs setting SECRET_KEY in Vercel for stable
# sessions/QR signatures across cold starts.
if os.environ.get("SECRET_KEY", "").strip():
    os.environ.setdefault("FLASK_ENV", "production")
else:
    os.environ.setdefault("FLASK_ENV", "development")

from app import app  # noqa: E402  (environment defaults must come first)

# Some WSGI hosts look for ``application`` instead of ``app``.
application = app

__all__ = ["app", "application"]

# --- Deployment image fallback -------------------------------------------------
# The GitHub push route used for this college deployment can only carry UTF-8
# files, so binary images are also stored as base64 text under
# static/images_b64/. When the real image file is absent (deployed copy),
# serve the decoded image; locally the real file is served by Flask as usual.
import base64 as _base64
import mimetypes as _mimetypes


class _ImageFallback:
    def __init__(self, wsgi_app):
        self.wsgi_app = wsgi_app

    def __call__(self, environ, start_response):
        path = environ.get("PATH_INFO", "")
        prefix = "/static/images/"
        if path.startswith(prefix):
            rel = path[len(prefix):]
            real = os.path.join(PROJECT_ROOT, "static", "images", rel)
            encoded = os.path.join(PROJECT_ROOT, "static", "images_b64", rel + ".b64")
            if not os.path.isfile(real) and os.path.isfile(encoded):
                with open(encoded, "rb") as fh:
                    body = _base64.b64decode(fh.read())
                ctype = _mimetypes.guess_type(rel)[0] or "application/octet-stream"
                start_response("200 OK", [("Content-Type", ctype),
                                          ("Content-Length", str(len(body))),
                                          ("Cache-Control", "public, max-age=86400")])
                return [body]
        return self.wsgi_app(environ, start_response)


app.wsgi_app = _ImageFallback(app.wsgi_app)
