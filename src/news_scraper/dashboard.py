"""Load the packaged frontend documents."""

from pathlib import Path

WEB_ROOT = Path(__file__).with_name("web")
DASHBOARD_HTML = (WEB_ROOT / "index.html").read_text(encoding="utf-8")
LOGIN_HTML = (WEB_ROOT / "login.html").read_text(encoding="utf-8")
