"""
Lập lịch tự đăng ký ca, canh tới GIÂY.

Cơ chế:
  - Planner chạy lúc khởi động + định kỳ (và khi user bật/lưu cấu hình): với mỗi cấu hình
    đang bật, đăng nhập đọc giờ mở đăng ký từ server (date_open_check + time_open_register),
    rồi đặt một job "fire" trước giờ mở `lead_seconds` giây.
  - Job fire: đăng nhập sẵn, chờ chính xác tới giây mở, rồi bắn request đăng ký và thử lại
    liên tục trong `retry_window_seconds` tới khi đủ ca.

Chạy trong CÙNG tiến trình web (Railway/Render 1 instance). Đừng scale >1 instance.
"""
from __future__ import annotations

import time
import logging
from datetime import datetime, timedelta, date

from apscheduler.schedulers.background import BackgroundScheduler

from . import db
from .config import TZ
from .crypto import decrypt
from .ipos import IposClient, IposError

log = logging.getLogger("scheduler")
_sched: BackgroundScheduler | None = None


def start() -> None:
    global _sched
    if _sched:
        return
    _sched = BackgroundScheduler(timezone=TZ)
    # planner: lúc khởi động (sau 5s) + mỗi 3 giờ để cập nhật giờ mở theo server
    _sched.add_job(plan_all, "interval", hours=3, id="planner",
                   next_run_time=datetime.now(TZ) + timedelta(seconds=5),
                   max_instances=1, coalesce=True)
    _sched.start()
    log.info("Scheduler đã khởi động.")


def sched() -> BackgroundScheduler:
    assert _sched is not None, "scheduler chưa start"
    return _sched


# ---------- tính giờ mở ----------
def parse_open_dt(store_cfg: dict) -> datetime | None:
    d = store_cfg.get("date_open_check")
    t = store_cfg.get("time_open_register") or "00:00"
    if not d:
        return None
    try:
        hh, mm = (int(x) for x in t.split(":")[:2])
        return datetime.fromisoformat(d).replace(hour=hh, minute=mm, second=0,
                                                 microsecond=0, tzinfo=TZ)
    except (ValueError, TypeError):
        return None


def target_dates(items: list[dict], target_week: str) -> list[tuple[str, str, str]]:
    """-> [(shift_id, shift_name, 'YYYY-MM-DD')]"""
    today = datetime.now(TZ).date()
    monday = today - timedelta(days=today.weekday())
    if target_week == "next":
        monday += timedelta(days=7)
    out = []
    for it in items:
        try:
            wd = int(it["weekday"])
        except (KeyError, ValueError, TypeError):
            continue
        d: date = monday + timedelta(days=wd)
        out.append((str(it["shift_id"]), it.get("shift_name") or "", d.isoformat()))
    return out


# ---------- planner ----------
def plan_all() -> None:
    try:
        rows = db.enabled_configs()
    except Exception as e:  # noqa: BLE001
        log.warning("plan_all: không đọc được DB: %s", e)
        return
    log.info("Planner: %d cấu hình đang bật.", len(rows))
    for row in rows:
        try:
            _plan_one(row)
        except Exception as e:  # noqa: BLE001
            log.warning("plan cho %s lỗi: %s", row.get("hrm_username"), e)


def _plan_one(row: dict) -> None:
    account_id = str(row["account_id"])
    cli = IposClient()
    cli.login(row["hrm_username"], decrypt(row["hrm_password_enc"]))
    store_cfg = cli.store_config(row["store_id"])
    if not store_cfg.get("is_register_work_schedule"):
        log.info("%s: chi nhánh chưa bật cho đăng ký — bỏ qua.", row["hrm_username"])
        return
    open_dt = parse_open_dt(store_cfg)
    if not open_dt:
        log.info("%s: chưa có giờ mở.", row["hrm_username"])
        return
    now = datetime.now(TZ)
    fire_at = open_dt - timedelta(seconds=int(row["lead_seconds"]))
    # nếu giờ mở đã qua trong vòng retry_window thì vẫn thử ngay; nếu qua lâu rồi thì chờ chu kỳ sau
    if open_dt < now - timedelta(seconds=int(row["retry_window_seconds"])):
        log.info("%s: cửa sổ mở (%s) đã qua, chờ chu kỳ sau.", row["hrm_username"], open_dt)
        return
    run_at = max(fire_at, now + timedelta(seconds=1))
    sched().add_job(fire, "date", run_date=run_at, args=[account_id],
                    id=f"fire-{account_id}", replace_existing=True,
                    misfire_grace_time=3600, coalesce=True)
    log.info("%s: hẹn bắn lúc %s (mở %s).", row["hrm_username"], run_at, open_dt)


def plan_account(account_id: str) -> str:
    """Lập lịch ngay cho 1 account (gọi khi user bật/lưu). Trả về mô tả."""
    row = _row_for(account_id)
    if not row:
        return "Chưa đủ điều kiện (chưa chọn cửa hàng hoặc chưa bật)."
    _plan_one(row)
    job = sched().get_job(f"fire-{account_id}")
    return f"Đã hẹn lịch, bắn lúc {job.next_run_time:%Y-%m-%d %H:%M:%S}" if job else \
           "Đã bật nhưng chưa xác định được giờ mở (sẽ thử lại ở chu kỳ planner)."


def unplan_account(account_id: str) -> None:
    job = sched().get_job(f"fire-{account_id}")
    if job:
        job.remove()


def _row_for(account_id: str) -> dict | None:
    for r in db.enabled_configs():
        if str(r["account_id"]) == str(account_id):
            return r
    return None


# ---------- fire (canh tới giây) ----------
def fire(account_id: str, wait: bool = True) -> None:
    row = _row_for(account_id)
    if not row:
        log.info("fire %s: cấu hình không còn bật.", account_id)
        return
    user = row["hrm_username"]
    try:
        cli = IposClient()
        cli.login(user, decrypt(row["hrm_password_enc"]))
    except IposError as e:
        db.add_log(account_id, "error", f"Đăng nhập lỗi: {e}")
        return

    store_id = row["store_id"]
    items = row["items"] if isinstance(row["items"], list) else []
    targets = target_dates(items, row["target_week"])
    if not targets:
        db.add_log(account_id, "info", "Không có ca nào trong lịch.")
        return

    # chờ chính xác tới giây mở
    if wait:
        open_dt = parse_open_dt(cli.store_config(store_id))
        if open_dt:
            _precise_sleep_until(open_dt)

    window = int(row["retry_window_seconds"])
    interval = int(row["retry_interval_ms"]) / 1000.0
    deadline = time.monotonic() + window
    done: set[tuple[str, str]] = set()
    db.add_log(account_id, "info", f"Bắt đầu đăng ký {len(targets)} ca lúc {datetime.now(TZ):%H:%M:%S}.")

    while len(done) < len(targets) and time.monotonic() < deadline:
        for sid, name, d in targets:
            if (sid, d) in done:
                continue
            try:
                cli.register_shift(sid, d, store_id)
                done.add((sid, d))
                db.add_log(account_id, "ok", f"Đăng ký OK: {name or sid}", d, sid)
            except IposError as e:
                last = str(e)
        if len(done) < len(targets):
            time.sleep(interval)

    for sid, name, d in targets:
        if (sid, d) not in done:
            db.add_log(account_id, "error", f"Thất bại: {name or sid} ({locals().get('last','hết thời gian')})", d, sid)

    db.add_log(account_id, "info", f"Xong: {len(done)}/{len(targets)} ca.")
    # lập lịch cho chu kỳ kế tiếp
    try:
        _plan_one(row)
    except Exception:  # noqa: BLE001
        pass


def _precise_sleep_until(target: datetime) -> None:
    """Ngủ thô rồi busy-wait ~2s cuối để bắn đúng giây."""
    while True:
        remaining = (target - datetime.now(TZ)).total_seconds()
        if remaining <= 0:
            return
        if remaining > 2:
            time.sleep(min(remaining - 1.5, 30))
        else:
            time.sleep(0.02)
