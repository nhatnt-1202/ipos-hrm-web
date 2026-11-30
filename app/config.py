import os
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv()

DATABASE_URL = os.environ.get("DATABASE_URL", "")
APP_SECRET = os.environ.get("APP_SECRET", "dev-insecure-secret")
FERNET_KEY = os.environ.get("FERNET_KEY", "")
TZ_NAME = os.environ.get("TZ", "Asia/Ho_Chi_Minh")
TZ = ZoneInfo(TZ_NAME)
PORT = int(os.environ.get("PORT", "8000"))

SESSION_COOKIE = "ipos_session"
SESSION_TTL_HOURS = 24 * 7
