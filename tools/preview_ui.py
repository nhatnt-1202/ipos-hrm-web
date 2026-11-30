"""Xem trước giao diện với dữ liệu mẫu (không cần iPOS/DB).

Chạy:  python3 tools/preview_ui.py   → ghi /tmp/ipa-preview/{dashboard,login}.html
Rồi mở file trong trình duyệt (dùng responsive mode để xem mobile).
"""
from datetime import datetime, timedelta
from pathlib import Path

from jinja2 import Environment, FileSystemLoader

ROOT = Path(__file__).resolve().parent.parent
OUT = Path("/tmp/ipa-preview")
OUT.mkdir(exist_ok=True)

SHIFTS = [
    {"shift_id": "sang", "name": "Ca Sáng", "time_start": "08:00", "time_end": "13:00"},
    {"shift_id": "chieu", "name": "Ca Chiều", "time_start": "13:00", "time_end": "18:00"},
    {"shift_id": "toi", "name": "Ca Tối", "time_start": "18:00", "time_end": "23:00"},
]
now = datetime.now()
LOGS = [
    {"run_at": now - timedelta(minutes=5), "status": "ok", "message": "Đăng ký thành công Ca Sáng, Ca Chiều (Thứ 2)"},
    {"run_at": now - timedelta(hours=1), "status": "info", "message": "Đã lên lịch chạy lúc 09:00 ngày mai"},
    {"run_at": now - timedelta(days=1), "status": "ok", "message": "Đăng ký thành công Ca Tối (Thứ 6)"},
]
ctx = dict(
    acc={"full_name": "Nguyễn Văn An", "hrm_username": "an.nguyen@congty.com"},
    cfg={"enabled": True, "store_id": "s1", "store_name": "Cửa hàng Quận 1", "target_week": "next"},
    stores=[{"id": "s1", "store_name": "Cửa hàng Quận 1"}, {"id": "s2", "store_name": "Cửa hàng Quận 7"}],
    grid={wd: SHIFTS for wd in range(7)},
    weekday_labels=["Thứ 2", "Thứ 3", "Thứ 4", "Thứ 5", "Thứ 6", "Thứ 7", "Chủ nhật"],
    selected={(0, "sang"), (0, "chieu"), (2, "toi"), (4, "sang"), (5, "chieu")},
    logs=LOGS, error="", next_run=(now + timedelta(days=1)).strftime("%Y-%m-%d 09:00:00"),
)
env = Environment(loader=FileSystemLoader(ROOT / "app" / "templates"))
(OUT / "dashboard.html").write_text(env.get_template("dashboard.html").render(**ctx), encoding="utf-8")
(OUT / "login.html").write_text(env.get_template("login.html").render(error=None), encoding="utf-8")
print(f"Đã ghi {OUT}/dashboard.html và login.html")
