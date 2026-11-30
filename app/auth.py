"""Session cookie (JWT ký bằng APP_SECRET). Đăng nhập tool = tài khoản HRM."""
from __future__ import annotations

import time

import jwt
from fastapi import Request

from .config import APP_SECRET, SESSION_COOKIE, SESSION_TTL_HOURS


def make_session(account_id: str) -> str:
    now = int(time.time())
    return jwt.encode(
        {"sub": account_id, "iat": now, "exp": now + SESSION_TTL_HOURS * 3600},
        APP_SECRET, algorithm="HS256")


def read_session(token: str) -> str | None:
    try:
        return jwt.decode(token, APP_SECRET, algorithms=["HS256"]).get("sub")
    except jwt.PyJWTError:
        return None


def current_account_id(request: Request) -> str | None:
    tok = request.cookies.get(SESSION_COOKIE)
    return read_session(tok) if tok else None
