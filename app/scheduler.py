"""
Lập lịch tự đăng ký ca, canh tới GIÂY.

Cơ chế:
  - Planner chạy lúc khởi động + định kỳ (và khi user bật/lưu cấu hình): với mỗi cấu hình
    đang bật, đăng nhập đọc cấu hình đăng ký của cửa hàng từ iPOS rồi tính LẦN MỞ KẾ TIẾP
    theo quy tắc lặp hằng tuần của iPOS (type=WEEKLY: open_register = thứ, time_open_register
    = giờ), không phụ thuộc kỳ đăng ký hiện tại. Sau đó đặt job "fire" trước giờ mở
    `lead_seconds` giây. Nếu iPOS không trả quy tắc tuần thì dùng date_open_check làm dự phòng.
  - Job fire: đăng nhập sẵn, chờ chính xác tới giây mở, rồi bắn request đăng ký và thử lại
    liên tục trong `retry_window_seconds` tới khi đủ ca.

Chạy trong CÙNG tiến trình web (Railway/Render 1 instance). Đừng scale >1 instance.
"""
from __future__ import annotations

import time
import logging
from datetime import datetime, timedelta, date, time as dtime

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
    # planner định kỳ: mỗi 3 giờ đọc lại cấu hình iPOS (phòng khi công ty đổi thứ/giờ mở)
    _sched.add_job(plan_all, "interval", hours=3, id="planner",
                   max_instances=1, coalesce=True)
    # lúc khởi động (sau 5s): lập lịch + "bắt kịp" nếu vừa lỡ giờ mở (vd server khởi động lại)
    _sched.add_job(plan_all, "date", run_date=datetime.now(TZ) + timedelta(seconds=5),
                   kwargs={"catchup": True}, id="planner-startup")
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


def _hhmm(t) -> tuple[int, int] | None:
    try:
        hh, mm = (int(x) for x in str(t).split(":")[:2])
    except (ValueError, TypeError):
        return None
    return (hh, mm) if 0 <= hh < 24 and 0 <= mm < 60 else None


def next_open_from_rule(store_cfg: dict, now: datetime, grace: int = 0) -> datetime | None:
    """Lần mở đăng ký kế tiếp theo quy tắc lặp hằng tuần của iPOS (type=WEEKLY).

    open_register = thứ mở (0=T2 ... 6=CN), time_open_register = giờ mở (HH:MM).
    Lấy lần xuất hiện của quy tắc trong tuần hiện tại; nếu đã qua quá `grace` giây thì sang tuần sau.
    (`grace` > 0 để "bắt kịp" khi vừa lỡ giờ mở trong vài chục giây.)"""
    if str(store_cfg.get("type") or "").upper() != "WEEKLY":
        return None
    try:
        wd = int(store_cfg.get("open_register"))
    except (TypeError, ValueError):
        return None
    hm = _hhmm(store_cfg.get("time_open_register") or "00:00")
    if not 0 <= wd <= 6 or hm is None:
        return None
    now = now.astimezone(TZ)
    monday = now.date() - timedelta(days=now.weekday())
    cand = datetime.combine(monday + timedelta(days=wd), dtime(*hm), tzinfo=TZ)
    if cand < now - timedelta(seconds=grace):
        cand += timedelta(days=7)
    return cand


def compute_open(store_cfg: dict, now: datetime, grace: int = 0) -> tuple[datetime | None, str]:
    """(giờ mở kế tiếp, nguồn). Ưu tiên quy tắc tuần; dự phòng date_open_check nếu còn ở tương lai."""
    rule = next_open_from_rule(store_cfg, now, grace)
    if rule:
        return rule, "quy tắc tuần của iPOS"
    dt = parse_open_dt(store_cfg)
    if dt and dt >= now - timedelta(seconds=grace):
        return dt, "date_open_check"
    return None, ""


def effective_target_week(cfg: dict) -> str:
    """'this' chỉ khi đã bật tính năng 'Đăng ký cho tuần hiện tại'; còn lại luôn là tuần kế tiếp."""
    return "this" if cfg.get("target_week") == "this" and cfg.get("allow_this_week") else "next"


def target_week_start(target_week: str, ref: date) -> date:
    """Thứ 2 của tuần sẽ đăng ký, tính từ ngày tham chiếu `ref`.

    'this' = tuần chứa `ref`; 'next' (mặc định) = tuần kế tiếp. `ref` là THỜI ĐIỂM ĐĂNG KÝ: hôm nay với
    'Đăng ký ngay', còn tự động thì là ngày MỞ đăng ký (xem fire(): tuần mục tiêu tính sau khi chờ tới giờ mở)."""
    monday = ref - timedelta(days=ref.weekday())
    return monday + timedelta(days=7) if target_week != "this" else monday


def target_dates(items: list[dict], target_week: str) -> list[tuple[str, str, str]]:
    """-> [(shift_id, shift_name, 'YYYY-MM-DD')]"""
    monday = target_week_start(target_week, datetime.now(TZ).date())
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
def plan_all(catchup: bool = False) -> None:
    try:
        rows = db.enabled_configs()
    except Exception as e:  # noqa: BLE001
        log.warning("plan_all: không đọc được DB: %s", e)
        return
    log.info("Planner: %d cấu hình đang bật.", len(rows))
    for row in rows:
        try:
            _plan_one(row, catchup=catchup)
        except Exception as e:  # noqa: BLE001
            log.warning("plan cho %s lỗi: %s", row.get("hrm_username"), e)


_running: set[str] = set()   # account đang trong job fire (tránh lập lịch chồng)


def _plan_one(row: dict, catchup: bool = False) -> None:
    account_id = str(row["account_id"])
    if account_id in _running:
        return
    cli = IposClient()
    cli.login(row["hrm_username"], decrypt(row["hrm_password_enc"]))
    store_cfg = cli.store_config(row["store_id"])
    if not store_cfg.get("is_register_work_schedule"):
        log.info("%s: chi nhánh chưa bật cho đăng ký — bỏ qua.", row["hrm_username"])
        return
    now = datetime.now(TZ)
    grace = int(row["retry_window_seconds"]) if catchup else 0
    open_dt, src = compute_open(store_cfg, now, grace)
    if not open_dt:
        log.info("%s: chưa xác định được giờ mở (type=%s, open_register=%s, time=%s).",
                 row["hrm_username"], store_cfg.get("type"), store_cfg.get("open_register"),
                 store_cfg.get("time_open_register"))
        return
    fire_at = open_dt - timedelta(seconds=int(row["lead_seconds"]))
    run_at = max(fire_at, now + timedelta(seconds=1))
    sched().add_job(fire, "date", run_date=run_at, args=[account_id],
                    id=f"fire-{account_id}", replace_existing=True,
                    misfire_grace_time=3600, coalesce=True)
    log.info("%s: hẹn bắn lúc %s (mở %s, theo %s).", row["hrm_username"], run_at, open_dt, src)


def plan_account(account_id: str) -> str:
    """Lập lịch ngay cho 1 account (gọi khi user bật/lưu). Trả về mô tả."""
    row = _row_for(account_id)
    if not row:
        return "Chưa đủ điều kiện (chưa chọn cửa hàng hoặc chưa bật)."
    _plan_one(row)
    job = sched().get_job(f"fire-{account_id}")
    return f"Đã hẹn lịch, bắn lúc {job.next_run_time:%Y-%m-%d %H:%M:%S}" if job else \
           "Đã bật nhưng chưa xác định được giờ mở (sẽ thử lại ở chu kỳ planner)."


def next_fire_time(account_id: str) -> datetime | None:
    """Giờ job đăng ký kế tiếp của account (None nếu chưa lập lịch)."""
    job = sched().get_job(f"fire-{account_id}")
    return job.next_run_time if job else None


def unplan_account(account_id: str) -> None:
    job = sched().get_job(f"fire-{account_id}")
    if job:
        job.remove()


def _row_any(account_id: str) -> dict | None:
    """Như _row_for nhưng không cần đang bật tự động (dùng cho 'Đăng ký ngay')."""
    return db.config_row(account_id)


def _row_for(account_id: str) -> dict | None:
    for r in db.enabled_configs():
        if str(r["account_id"]) == str(account_id):
            return r
    return None


# ---------- fire (canh tới giây) ----------
def fire(account_id: str, wait: bool = True, now_mode: bool = False) -> None:
    """Đăng ký theo cấu hình đã lưu.

    now_mode=True ("Đăng ký ngay"): không chờ giờ mở, không cần đang bật tự động, chỉ thử MỘT lượt
    (iPOS từ chối thì báo ngay, không lặp lại vô ích)."""
    _running.add(account_id)
    try:
        row = _do_fire(account_id, wait, now_mode)
    finally:
        _running.discard(account_id)
    # lập lịch cho lần mở kế tiếp (sau khi bỏ cờ _running) - chỉ khi đang bật tự động
    if row and row.get("enabled"):
        try:
            _plan_one(row)
        except Exception:  # noqa: BLE001
            log.exception("Không lập lịch được lần mở kế tiếp")


def _do_fire(account_id: str, wait: bool = True, now_mode: bool = False) -> dict | None:
    row = _row_any(account_id) if now_mode else _row_for(account_id)
    if now_mode:
        wait = False
    if not row:
        log.info("fire %s: cấu hình không còn bật.", account_id)
        return None
    user = row["hrm_username"]
    try:
        cli = IposClient()
        cli.login(user, decrypt(row["hrm_password_enc"]))
    except IposError as e:
        db.add_log(account_id, "error", f"Đăng nhập lỗi: {e}")
        return row

    store_id = row["store_id"]
    items = row["items"] if isinstance(row["items"], list) else []
    if not items:
        db.add_log(account_id, "info", "Không có ca nào trong lịch.")
        return row

    # chờ chính xác tới giây mở
    if wait:
        open_dt, _src = compute_open(cli.store_config(store_id), datetime.now(TZ),
                                     grace=int(row["retry_window_seconds"]))
        if open_dt:
            _precise_sleep_until(open_dt)

    # Tuần mục tiêu phải tính TỪ THỜI ĐIỂM MỞ (sau khi chờ), không phải lúc job bắt đầu chờ:
    # vd mở 0h Thứ 2, job chạy 23:58 Chủ nhật -> "tuần kế tiếp" phải tính từ Thứ 2.
    targets = target_dates(items, effective_target_week(row))
    if not targets:
        db.add_log(account_id, "info", "Không có ca nào trong lịch.")
        return row

    window = 0 if now_mode else int(row["retry_window_seconds"])   # ngay: đúng một lượt
    interval = int(row["retry_interval_ms"]) / 1000.0
    deadline = time.monotonic() + window
    done: set[tuple[str, str]] = set()
    errors: dict[tuple[str, str], str] = {}   # lý do lỗi gần nhất CỦA TỪNG CA
    db.add_log(account_id, "info", f"Bắt đầu đăng ký {len(targets)} ca lúc {datetime.now(TZ):%H:%M:%S}.")

    while True:   # luôn chạy ít nhất một lượt, kể cả khi window = 0
        for sid, name, d in targets:
            if (sid, d) in done:
                continue
            try:
                cli.register_shift(sid, d, store_id)
                done.add((sid, d))
                errors.pop((sid, d), None)
                db.add_log(account_id, "ok", f"Đăng ký OK: {name or sid}", d, sid)
            except IposError as e:
                errors[(sid, d)] = str(e)
        if len(done) >= len(targets) or time.monotonic() >= deadline:
            break
        time.sleep(interval)

    for sid, name, d in targets:
        if (sid, d) not in done:
            db.add_log(account_id, "error", f"Thất bại: {name or sid} ({errors.get((sid, d), 'hết thời gian')})", d, sid)

    db.add_log(account_id, "info", f"Xong: {len(done)}/{len(targets)} ca.")
    return row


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
