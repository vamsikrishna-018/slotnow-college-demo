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
