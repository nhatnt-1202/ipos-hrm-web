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
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, date, time as dtime

import requests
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


def target_dates(items: list[dict], target_week: str, ref: date | None = None) -> list[tuple[str, str, str]]:
    """-> [(shift_id, shift_name, 'YYYY-MM-DD')]. `ref` = ngày tham chiếu (mặc định hôm nay).

    Tự động thì truyền NGÀY MỞ đăng ký: job bắt đầu gửi sớm trước giờ mở, vd 23:59:59 Chủ nhật cho lần
    mở 0h Thứ 2, nếu lấy 'hôm nay' sẽ ra nhầm tuần."""
    monday = target_week_start(target_week, ref or datetime.now(TZ).date())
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
PLAN_RETRY_S = 60   # planner lỗi (DB/iPOS chập chờn) -> thử lại sau ngần này giây, KHÔNG chờ chu kỳ 3 giờ


def plan_all(catchup: bool = False) -> None:
    try:
        rows = db.enabled_configs()
    except Exception as e:  # noqa: BLE001
        log.warning("plan_all: không đọc được DB: %s — thử lại sau %ds.", e, PLAN_RETRY_S)
        _retry_later(plan_all, "planner-retry", catchup=catchup)
        return
    log.info("Planner: %d cấu hình đang bật.", len(rows))
    for row in rows:
        try:
            _plan_one(row, catchup=catchup)
        except Exception as e:  # noqa: BLE001
            log.warning("plan cho %s lỗi: %s — thử lại sau %ds.", row.get("hrm_username"), e, PLAN_RETRY_S)
            _retry_later(_replan, f"plan-retry-{row['account_id']}", account_id=str(row["account_id"]),
                         catchup=catchup)


def _retry_later(func, job_id: str, **kwargs) -> None:
    try:
        sched().add_job(func, "date", run_date=datetime.now(TZ) + timedelta(seconds=PLAN_RETRY_S),
                        kwargs=kwargs, id=job_id, replace_existing=True, misfire_grace_time=PLAN_RETRY_S)
    except Exception:  # noqa: BLE001
        log.exception("Không hẹn được lần thử lại %s", job_id)


def _replan(account_id: str, fallback: dict | None = None, catchup: bool = False) -> None:
    """Lập lịch lại 1 account (đọc cấu hình mới nhất; DB lỗi thì dùng `fallback`). Lỗi -> tự hẹn thử lại."""
    try:
        try:
            row = _row_for(account_id)
        except Exception:  # noqa: BLE001
            if fallback is None:
                raise
            row = fallback
        if row and row.get("enabled"):
            _plan_one(row, catchup=catchup)
    except Exception as e:  # noqa: BLE001
        log.warning("Lập lịch lại %s lỗi: %s — thử lại sau %ds.", account_id, e, PLAN_RETRY_S)
        _retry_later(_replan, f"plan-retry-{account_id}", account_id=account_id, fallback=fallback,
                     catchup=catchup)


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
    # snapshot: bản chụp cấu hình, chỉ dùng khi tới giờ bắn mà không đọc được DB (không để DB chập chờn làm lỡ ca)
    sched().add_job(fire, "date", run_date=run_at, args=[account_id], kwargs={"snapshot": dict(row)},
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
def _log(account_id: str, status: str, message: str, target_date: str | None = None,
         shift_id: str | None = None) -> None:
    """Ghi nhật ký vào DB; DB lỗi thì vẫn để lại dấu vết ở log tiến trình (không làm hỏng lượt đăng ký)."""
    try:
        db.add_log(account_id, status, message, target_date, shift_id)
    except Exception as e:  # noqa: BLE001
        log.warning("Không ghi được nhật ký vào DB (%s): [%s] %s %s %s", e, account_id, status, message,
                    target_date or "")


def fire(account_id: str, wait: bool = True, now_mode: bool = False, snapshot: dict | None = None) -> None:
    """Đăng ký theo cấu hình đã lưu.

    now_mode=True ("Đăng ký ngay"): không chờ giờ mở, không cần đang bật tự động, chỉ thử MỘT lượt
    (iPOS từ chối thì báo ngay, không lặp lại vô ích).
    snapshot: cấu hình chụp lúc lập lịch, dùng khi tới giờ mà không đọc được DB."""
    row = None
    failed = False
    _running.add(account_id)
    try:
        row = _do_fire(account_id, wait, now_mode, snapshot)
    except Exception as e:  # noqa: BLE001  - lỗi bất ngờ không được làm mất lịch các tuần sau
        failed = True
        log.exception("fire %s lỗi", account_id)
        detail = (str(e).splitlines() or [""])[0][:200]
        _log(account_id, "error", f"Lỗi hệ thống khi đăng ký: {type(e).__name__} {detail}".rstrip())
    finally:
        _running.discard(account_id)
    # lập lịch cho lần mở kế tiếp (sau khi bỏ cờ _running) - chỉ khi đang bật tự động
    if failed:
        _replan(account_id, fallback=None if now_mode else snapshot)
    elif row and row.get("enabled"):
        try:
            _plan_one(row)
        except Exception as e:  # noqa: BLE001
            log.warning("Không lập lịch được lần mở kế tiếp (%s) — thử lại sau %ds.", e, PLAN_RETRY_S)
            _retry_later(_replan, f"plan-retry-{account_id}", account_id=account_id, fallback=row)


def _load_row(account_id: str, now_mode: bool, snapshot: dict | None) -> dict | None:
    try:
        return _row_any(account_id) if now_mode else _row_for(account_id)
    except Exception as e:  # noqa: BLE001
        if now_mode or snapshot is None:
            raise
        log.warning("fire %s: không đọc được DB (%s) — dùng cấu hình đã chụp lúc lập lịch.", account_id, e)
        return snapshot


def _do_fire(account_id: str, wait: bool = True, now_mode: bool = False,
             snapshot: dict | None = None) -> dict | None:
    row = _load_row(account_id, now_mode, snapshot)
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
        _log(account_id, "error", f"Đăng nhập lỗi: {e}")
        return row

    store_id = row["store_id"]
    items = row["items"] if isinstance(row["items"], list) else []
    if not items:
        _log(account_id, "info", "Không có ca nào trong lịch.")
        return row

    open_dt = None
    if wait:
        open_dt, _src = compute_open(cli.store_config(store_id), datetime.now(TZ),
                                     grace=int(row["retry_window_seconds"]))

    # Tuần mục tiêu tính theo NGÀY MỞ (không phải lúc job chạy): vd mở 0h Thứ 2 mà job bắt đầu gửi
    # từ 23:59:59 Chủ nhật thì "tuần kế tiếp" vẫn phải tính từ Thứ 2.
    targets = target_dates(items, effective_target_week(row), open_dt.date() if open_dt else None)
    if not targets:
        _log(account_id, "info", "Không có ca nào trong lịch.")
        return row

    def on_start():
        _log(account_id, "info", f"Bắt đầu đăng ký {len(targets)} ca lúc {datetime.now(TZ):%H:%M:%S}.")

    def on_ok(sid, name, d):
        _log(account_id, "ok", f"Đăng ký OK: {name or sid}", d, sid)

    res = grab(cli, store_id, targets, open_at=open_dt,
               window=0 if now_mode else int(row["retry_window_seconds"]),   # ngay: đúng một lượt
               interval=int(row["retry_interval_ms"]) / 1000.0, on_start=on_start, on_ok=on_ok)

    for sid, name, d in targets:
        if (sid, d) not in res.done:
            _log(account_id, "error",
                 f"Thất bại: {name or sid} ({res.errors.get((sid, d), 'hết thời gian')})", d, sid)
    _log(account_id, "info", f"Xong: {len(res.done)}/{len(targets)} ca.")
    return row


# ---------- giành ca (dùng chung cho tự động và "Đăng ký ngay") ----------
# Đã đo trên iPOS thật (12/2026):
#  - Có nhiều máy chủ phía sau, đồng hồ lệch nhau ~1s: KHÔNG thể biết chính xác "giờ mở" theo iPOS.
#    -> bắt đầu gửi sớm BURST_EARLY_S trước giờ mở, nhịp dày trong giai đoạn dồn; gửi sớm chỉ bị từ chối.
#  - Khoá theo (nhân viên, ca, ngày): gửi trùng cùng ca song song -> "Đang xử lý..."; KHÁC ca song song thì
#    đều nhận (3 ca: ~130ms song song so với ~600ms tuần tự). -> mỗi ca một luồng, mỗi ca chỉ 1 request bay.
#  - Đăng ký lại ca đã có -> vẫn OK (an toàn khi thử lại).
#  - Hết chỗ (hoặc ca không mở cho ngày đó): "Ca làm việc đã đủ số lượng đăng ký."
BURST_EARLY_S = 1.0       # bắt đầu gửi trước giờ mở
BURST_AFTER_S = 3.0       # giai đoạn dồn kéo dài tới giờ mở + ngần này giây
BURST_INTERVAL_S = 0.2    # nhịp gửi trong giai đoạn dồn (mỗi ca)
BUSY_RETRY_S = 0.15       # "Đang xử lý" -> thử lại ngay sau chừng này
MAX_WORKERS = 10          # số ca gửi song song tối đa (tránh dồn quá nhiều request cùng lúc)
WARM_BEFORE_S = 3.0       # mở sẵn kết nối TLS ngần này giây trước khi bắt đầu gửi

NOT_OPEN, FULL, BUSY, FATAL, NETWORK, OTHER = "not_open", "full", "busy", "fatal", "network", "other"


def classify(msg: str) -> str:
    """Phân loại lỗi đăng ký của iPOS để quyết định có thử lại không và nhịp bao nhiêu."""
    m = (msg or "").lower()
    if "đang xử lý" in m:
        return BUSY
    if "đủ số lượng" in m:
        return FULL
    if "thời gian đăng kí" in m or "thời gian đăng ký" in m or "muộn nhất" in m or "chưa mở" in m:
        return NOT_OPEN
    if "dữ liệu không hợp lệ" in m or "không cho phép" in m:
        return FATAL          # sai ca/cửa hàng: thử lại không bao giờ thành công
    return OTHER


class GrabResult:
    def __init__(self):
        self.done: set[tuple[str, str]] = set()
        self.errors: dict[tuple[str, str], str] = {}   # lý do lỗi gần nhất CỦA TỪNG CA
        self.attempts = 0
        self.ok_at: dict[tuple[str, str], float] = {}  # time.monotonic() lúc ca được nhận


def grab(cli, store_id: str, targets: list[tuple[str, str, str]], *, open_at: datetime | None = None,
         window: float = 0, interval: float = 0.4, on_start=None, on_ok=None) -> GrabResult:
    """Giành các ca `targets` = [(shift_id, tên, 'YYYY-MM-DD')], mỗi ca một luồng.

    open_at: giờ mở (None = gửi ngay). Có giờ mở thì chờ tới open_at - BURST_EARLY_S rồi gửi dồn.
    window: số giây (tính từ giờ mở) tiếp tục thử lại; 0 = mỗi ca đúng một lượt ("Đăng ký ngay").
    Hết chỗ vẫn thử lại tới hết `window` (người khác có thể huỷ); lỗi sai dữ liệu thì dừng ca đó ngay."""
    res = GrabResult()
    lock = threading.Lock()
    # mỗi ca một client (Session riêng, cùng token): không luồng nào dùng chung kết nối
    clients = [cli.clone() if hasattr(cli, "clone") else cli for _ in targets]

    open_mono = time.monotonic()
    if open_at is not None:
        start_at = open_at - timedelta(seconds=BURST_EARLY_S)
        _precise_sleep_until(start_at - timedelta(seconds=WARM_BEFORE_S))
        for c in clients:                       # mở sẵn kết nối ngay trước giờ gửi (kết nối nhàn rỗi lâu sẽ bị đóng)
            if hasattr(c, "warm"):
                c.warm()
        _precise_sleep_until(start_at)
        open_mono = time.monotonic() + max(0.0, (open_at - datetime.now(TZ)).total_seconds())
    burst_end = open_mono + (BURST_AFTER_S if open_at is not None else 0)
    deadline = open_mono + window
    if on_start:
        on_start()

    def run(target, w):
        sid, name, d = target
        key = (sid, d)
        while True:
            kind = None
            try:
                w.register_shift(sid, d, store_id)
                with lock:
                    res.attempts += 1
                    res.done.add(key); res.errors.pop(key, None); res.ok_at[key] = time.monotonic()
                if on_ok:
                    on_ok(sid, name, d)
                return
            except IposError as e:
                kind = classify(str(e))
                with lock:
                    res.attempts += 1; res.errors[key] = str(e)
            except requests.RequestException as e:   # mất mạng / timeout: thử lại, không làm chết cả lượt
                kind = NETWORK
                with lock:
                    res.attempts += 1; res.errors[key] = f"lỗi mạng: {type(e).__name__}"
            now = time.monotonic()
            if kind == FATAL or now >= deadline:
                return
            if kind == BUSY:
                delay = BUSY_RETRY_S
            elif now < burst_end and kind != FULL:
                delay = BURST_INTERVAL_S
            else:
                delay = interval
            time.sleep(max(0.0, min(delay, deadline - now)))

    if len(targets) == 1:
        run(targets[0], clients[0])
    else:
        with ThreadPoolExecutor(max_workers=min(MAX_WORKERS, len(targets))) as ex:
            # nộp theo thứ tự đã chọn: quá MAX_WORKERS ca thì ca chọn trước được gửi trước
            futs = [ex.submit(run, t, c) for t, c in zip(targets, clients)]
            for f in futs:
                f.result()
    return res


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
