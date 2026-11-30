import os
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv()


def _env(name: str, default: str = "") -> str:
    """Đọc biến môi trường, bỏ khoảng trắng và dấu nháy thừa (hay dính khi dán vào dashboard)."""
    return os.environ.get(name, default).strip().strip('"').strip("'").strip()


DATABASE_URL = _env("DATABASE_URL")
APP_SECRET = _env("APP_SECRET", "dev-insecure-secret")
FERNET_KEY = _env("FERNET_KEY")
TZ_NAME = os.environ.get("TZ", "Asia/Ho_Chi_Minh")
TZ = ZoneInfo(TZ_NAME)
PORT = int(os.environ.get("PORT", "8000"))

SESSION_COOKIE = "ipos_session"
SESSION_TTL_HOURS = 24 * 7
