from __future__ import annotations

import os
import secrets
from pathlib import Path

APP_NAME = "renderoute"
BASE_DIR = Path(__file__).resolve().parent.parent


def _resolve_data_dir() -> Path:
    explicit = os.getenv("DATA_DIR") or os.getenv("RENDER_DISK_PATH")
    if explicit:
        return Path(explicit)
    # Use /data automatically on Render when a persistent disk is mounted there.
    render_data = Path("/data")
    if render_data.is_dir() and os.access(render_data, os.W_OK):
        return render_data
    return BASE_DIR / "data"


DATA_DIR = _resolve_data_dir()
DATA_DIR.mkdir(parents=True, exist_ok=True)

DB_PATH = Path(os.getenv("SQLITE_PATH", str(DATA_DIR / "renderoute.db")))
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()

ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "admin").strip() or "admin"
ADMIN_EMAIL = os.getenv("ADMIN_EMAIL", "admin@renderoute.local").strip().lower()
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "renderoute-admin-2026")
ADMIN_PASSWORD_FROM_ENV = "ADMIN_PASSWORD" in os.environ and bool(os.environ["ADMIN_PASSWORD"])

COOKIE_NAME = "renderoute_session"
ADMIN_COOKIE_NAME = "renderoute_admin_session"
SESSION_TTL_SECONDS = int(os.getenv("SESSION_TTL_SECONDS", str(60 * 60 * 24 * 7)))
ADMIN_SESSION_TTL_SECONDS = int(os.getenv("ADMIN_SESSION_TTL_SECONDS", str(60 * 60 * 12)))


def _load_or_create_session_secret() -> str:
    env_secret = os.getenv("SESSION_SECRET", "").strip()
    if env_secret:
        return env_secret
    secret_file = DATA_DIR / ".session_secret"
    if secret_file.exists():
        stored = secret_file.read_text(encoding="utf-8").strip()
        if stored:
            return stored
    generated = secrets.token_urlsafe(48)
    try:
        secret_file.write_text(generated, encoding="utf-8")
        os.chmod(secret_file, 0o600)
    except OSError:
        pass
    return generated


SESSION_SECRET = _load_or_create_session_secret()
COOKIE_SECURE = os.getenv("COOKIE_SECURE", "").lower() in {"1", "true", "yes"}
RENDER_EXTERNAL_URL = os.getenv("RENDER_EXTERNAL_URL", "").rstrip("/")
SITE_URL = os.getenv("SITE_URL", RENDER_EXTERNAL_URL or "https://renderoute.xunez.app").rstrip("/")
SOURCE_REPOSITORY_URL = os.getenv("SOURCE_REPOSITORY_URL", "https://github.com/xunezly/renderoute").rstrip("/")
TELEGRAM_URL = os.getenv("TELEGRAM_URL", "https://t.me/OpenRepos").rstrip("/")
ENFORCE_CANONICAL_HOST = os.getenv("ENFORCE_CANONICAL_HOST", "false").lower() in {"1", "true", "yes"}
SEO_LAST_REVIEWED = "2026-12-27"
MAX_LOG_ROWS = int(os.getenv("MAX_LOG_ROWS", "500"))

# Firebase web identifiers are safe to expose to the browser. The service never
# receives a user's Google password: it verifies Firebase's signed ID token.
FIREBASE_API_KEY = os.getenv("FIREBASE_API_KEY", "AIzaSyABE_Zv0xZMa4li3qK3rYHiafyQFDyNvfM")
FIREBASE_AUTH_DOMAIN = os.getenv("FIREBASE_AUTH_DOMAIN", "renderoute-d973c.firebaseapp.com")
FIREBASE_PROJECT_ID = os.getenv("FIREBASE_PROJECT_ID", "renderoute-d973c")
FIREBASE_STORAGE_BUCKET = os.getenv("FIREBASE_STORAGE_BUCKET", "renderoute-d973c.firebasestorage.app")
FIREBASE_MESSAGING_SENDER_ID = os.getenv("FIREBASE_MESSAGING_SENDER_ID", "859195432032")
FIREBASE_APP_ID = os.getenv("FIREBASE_APP_ID", "1:859195432032:web:31449aceca168500f03705")
FIREBASE_MEASUREMENT_ID = os.getenv("FIREBASE_MEASUREMENT_ID", "G-NB1E2Q541E")
MAX_ROUTERS_PER_USER = int(os.getenv("MAX_ROUTERS_PER_USER", "5"))


def firebase_client_config() -> dict[str, str]:
    return {
        "apiKey": FIREBASE_API_KEY,
        "authDomain": FIREBASE_AUTH_DOMAIN,
        "projectId": FIREBASE_PROJECT_ID,
        "storageBucket": FIREBASE_STORAGE_BUCKET,
        "messagingSenderId": FIREBASE_MESSAGING_SENDER_ID,
        "appId": FIREBASE_APP_ID,
    }
