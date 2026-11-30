"""Kiểm tra cấu hình lúc khởi động và cho /readyz."""
from __future__ import annotations

import logging

from . import crypto, db
from .config import APP_SECRET

log = logging.getLogger("diag")


def collect() -> dict:
    fernet_err = crypto.check()
    dbc = db.check()
    return {
        "secret": APP_SECRET != "dev-insecure-secret" and len(APP_SECRET) >= 16,
        "fernet": fernet_err is None,
        "db_configured": dbc["configured"],
        "db_connect": dbc["connect"],
        "schema": dbc["schema"],
        # chi tiết lỗi chỉ để GHI LOG, không trả ra ngoài
        "_fernet_error": fernet_err,
        "_db_error": dbc["error"],
    }


def log_report(d: dict) -> None:
    ok = lambda b: "OK" if b else "LỖI"  # noqa: E731
    log.info("== KIỂM TRA CẤU HÌNH ==")
    log.info("APP_SECRET : %s", ok(d["secret"]) if d["secret"] else "LỖI (thiếu hoặc quá ngắn/mặc định)")
    log.info("FERNET_KEY : %s", ok(d["fernet"]))
    if d["_fernet_error"]:
        log.error("  -> %s", d["_fernet_error"])
    log.info("DATABASE   : cấu hình=%s, kết nối=%s, bảng=%s",
             ok(d["db_configured"]), ok(d["db_connect"]), ok(d["schema"]))
    if d["_db_error"]:
        log.error("  -> %s", d["_db_error"])


def is_ready(d: dict) -> bool:
    return bool(d["secret"] and d["fernet"] and d["db_connect"] and d["schema"])


def public_view(d: dict) -> dict:
    """Chỉ true/false, không có chi tiết lỗi hay giá trị."""
    return {k: v for k, v in d.items() if isinstance(v, bool)} | {"ok": is_ready(d)}
