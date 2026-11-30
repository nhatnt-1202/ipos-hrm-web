"""Phản hồi kết quả thao tác (toast) giữa hai lần tải trang.

Sau một thao tác (POST), server đặt một cookie ngắn hạn mô tả KẾT QUẢ THẬT; trang kế tiếp đọc, hiển thị rồi xoá.
Loại: ok (thành công), warn (làm được một phần), err (thất bại), run (đã giao việc chạy nền, trang sẽ theo dõi).
"""
from __future__ import annotations

import json
from urllib.parse import quote, unquote

COOKIE = "ipa_flash"
KINDS = ("ok", "warn", "err", "run")
MAX_LEN = 240


def encode(kind: str, message: str, **extra) -> str:
    if kind not in KINDS:
        raise ValueError(f"loại thông báo không hợp lệ: {kind}")
    data = {"t": kind, "m": str(message)[:MAX_LEN]}
    if isinstance(extra.get("after"), int) and not isinstance(extra.get("after"), bool):
        data["after"] = extra["after"]
    return quote(json.dumps(data, ensure_ascii=False, separators=(",", ":")), safe="")   # safe="" -> cookie không còn ký tự cần bọc nháy


def decode(raw: str | None) -> dict | None:
    """Giải mã cookie; dữ liệu hỏng/giả mạo -> None (không bao giờ ném lỗi)."""
    if not raw or len(raw) > 2000:
        return None
    try:
        data = json.loads(unquote(raw))
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict) or data.get("t") not in KINDS or not isinstance(data.get("m"), str) or not data["m"].strip():
        return None
    out = {"t": data["t"], "m": data["m"][:MAX_LEN]}
    after = data.get("after")
    if isinstance(after, int) and not isinstance(after, bool) and after >= 0:
        out["after"] = after
    return out
