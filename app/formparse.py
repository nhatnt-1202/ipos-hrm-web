"""Đọc và kiểm tra form cấu hình. Trả về (giá trị, None) hoặc (None, thông báo lỗi tiếng Việt)."""
from __future__ import annotations

# tên trường: (nhỏ nhất, lớn nhất, mặc định, nhãn hiển thị)
NUMBERS = {
    "lead_seconds": (10, 600, 90, "Đăng nhập trước (giây)"),
    "retry_window_seconds": (5, 600, 120, "Thử lại trong (giây)"),
    "retry_interval_ms": (100, 5000, 400, "Nhịp thử lại (ms)"),
}


def parse_config(form) -> tuple[dict | None, str | None]:
    """`form` có get() và getlist() như dữ liệu form của Starlette."""
    values: dict = {"store_id": (form.get("store_id") or "").strip() or None}
    values["target_week"] = form.get("target_week") if form.get("target_week") in ("this", "next") else "next"

    for name, (lo, hi, default, label) in NUMBERS.items():
        raw = (form.get(name) or "").strip()
        if not raw:
            values[name] = default
            continue
        try:
            n = int(raw)
        except ValueError:
            return None, f"«{label}» phải là số nguyên."
        if not lo <= n <= hi:
            return None, f"«{label}» phải từ {lo} đến {hi}."
        values[name] = n

    items, seen = [], set()
    for raw in form.getlist("pick"):
        parts = str(raw).split("|", 2)
        if len(parts) < 2:
            continue
        try:
            weekday = int(parts[0])
        except ValueError:
            continue
        if not 0 <= weekday <= 6 or not parts[1] or (weekday, parts[1]) in seen:
            continue
        seen.add((weekday, parts[1]))
        items.append({"weekday": weekday, "shift_id": parts[1], "shift_name": parts[2] if len(parts) > 2 else ""})
    values["items"] = items
    return values, None
