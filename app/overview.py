"""Tổng hợp thông tin từ iPOS để hiển thị trên dashboard.

Chỉ ĐỌC dữ liệu của chính người dùng đang đăng nhập. Không đưa tên, số điện thoại, ảnh của đồng nghiệp
ra ngoài: danh sách người đăng ký cùng ca chỉ được dùng để ĐẾM và để nhận ra ca của chính mình.
"""
from __future__ import annotations

import re
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, time as dtime

from .config import TZ
from .ipos import IposClient, IposError
from .scheduler import compute_open, effective_target_week, parse_open_dt, target_week_start

log = logging.getLogger("overview")

WEEKDAY_LABELS = ["Thứ 2", "Thứ 3", "Thứ 4", "Thứ 5", "Thứ 6", "Thứ 7", "Chủ nhật"]

# Trạng thái đăng ký. Mới KIỂM CHỨNG được PENDING (iPOS chỉ cho duyệt từ đầu tuần được đăng ký);
# các giá trị còn lại là suy đoán, nếu iPOS trả giá trị khác thì hiển thị đúng tên gốc.
STATUS = {
    "PENDING": ("Chờ duyệt", "info"),
    "APPROVED": ("Đã duyệt", "ok"),
    "REJECTED": ("Từ chối", "err"),
    "CANCELLED": ("Đã huỷ", "off"),
}
ROLE_LABEL = {"OWNER": "Chủ doanh nghiệp", "MANAGER": "Quản lý", "STAFF": "Nhân viên"}
TYPE_LABEL = {"FULLTIME": "Toàn thời gian", "PARTTIME": "Bán thời gian"}


def _iso(dt: datetime | None) -> str | None:
    return dt.astimezone(TZ).isoformat(timespec="seconds") if dt else None


def _status(raw: str | None, requires_approval: bool = True) -> dict:
    """Nhãn trạng thái một ca đã đăng ký.

    Quán CẦN duyệt: Chờ duyệt / Đã duyệt / Từ chối theo iPOS.
    Quán KHÔNG cần duyệt: đăng ký xong là có ca, nên Chờ duyệt và Đã duyệt đều hiển thị 'Đã đăng ký'
    (từ chối/huỷ vẫn giữ nguyên vì quản lý vẫn có thể gỡ ca)."""
    raw = (raw or "").upper()
    if not requires_approval and raw in ("PENDING", "APPROVED"):
        return {"code": raw, "label": "Đã đăng ký", "tone": "ok"}
    label, tone = STATUS.get(raw, (raw.title() or "Không rõ", "off"))
    return {"code": raw, "label": label, "tone": tone}


def _strip_tags(text: str | None) -> str:
    return re.sub(r"<[^>]+>", "", text or "").strip()


def _hm(t: str | None, default: str) -> tuple[int, int]:
    try:
        hh, mm = (int(x) for x in str(t or default).split(":")[:2])
        return hh, mm
    except (ValueError, TypeError):
        hh, mm = (int(x) for x in default.split(":"))
        return hh, mm


# ---------------- các khối thông tin ----------------
def window_info(store_cfg: dict, now: datetime) -> dict:
    """Quy tắc mở đăng ký, lần mở kế tiếp, kỳ đang mở, và tuần mà kỳ đó cho đăng ký."""
    out: dict = {"rule": None, "next_open": None, "window": None, "slot_week": None, "registrable": False}
    if not store_cfg:
        return out

    open_wd = store_cfg.get("open_register")
    if str(store_cfg.get("type") or "").upper() == "WEEKLY" and isinstance(open_wd, int) and 0 <= open_wd <= 6:
        t = store_cfg.get("time_open_register") or "00:00"
        out["rule"] = {"weekday": open_wd, "time": t[:5], "label": f"Mở {WEEKDAY_LABELS[open_wd]} lúc {t[:5]} hằng tuần"}

    nxt, _ = compute_open(store_cfg, now, 0)
    out["next_open"] = _iso(nxt)

    open_dt = parse_open_dt(store_cfg)
    close_d = store_cfg.get("date_close_check")
    if open_dt and close_d:
        hh, mm = _hm(store_cfg.get("time_close_register"), "23:59")
        close_dt = datetime.fromisoformat(close_d).replace(hour=hh, minute=mm, second=59, tzinfo=TZ)
        out["window"] = {"open": _iso(open_dt), "close": _iso(close_dt), "is_open": open_dt <= now <= close_dt}
        out["registrable"] = out["window"]["is_open"]

    # Tuần mà kỳ đăng ký này cho đăng ký = tuần của ngày mở + pre_registration_period tuần
    ref = (open_dt.date() if open_dt else now.date())
    ahead = store_cfg.get("pre_registration_period")
    ahead = ahead if isinstance(ahead, int) and ahead >= 0 else 1
    start = ref - timedelta(days=ref.weekday()) + timedelta(weeks=ahead)
    out["slot_week"] = {"start": start.isoformat(), "end": (start + timedelta(days=6)).isoformat()}
    return out


def slots_from_day(day_data: dict, my_employee_id: str | None, requires_approval: bool = True) -> list[dict]:
    """Từ kết quả get-by-employee-v2 của 1 ngày -> danh sách ca kèm số chỗ. Chỉ đếm, không lộ thông tin người khác."""
    shifts = []
    for it in day_data.get("results", []) or []:
        sd = it.get("shift_data") or {}
        if not sd.get("id"):
            continue
        reg = it.get("register_employee_shift") or []
        mx = it.get("max_employee_shift")
        mx = mx if isinstance(mx, int) and mx > 0 else None          # 0 / None = không giới hạn
        viewable = bool(it.get("is_view_number_employee_work_schedule", True))
        mine = [r for r in reg if my_employee_id and r.get("id") == my_employee_id]
        registered = len(reg) if viewable else None
        shifts.append({
            "shift_id": sd["id"], "name": sd.get("name"), "time_start": sd.get("time_start"), "time_end": sd.get("time_end"),
            "max": mx, "registered": registered,
            "left": (max(mx - registered, 0) if (mx is not None and registered is not None) else None),
            "mine": bool(mine), "mine_status": _status(mine[0].get("status"), requires_approval) if mine else None,
        })
    return shifts


def slots_for_week(cli: IposClient, start: date, my_employee_id: str | None, requires_approval: bool = True) -> dict:
    days = [start + timedelta(days=i) for i in range(7)]

    def one(d: date):
        try:
            return d, slots_from_day(cli.register_config_by_day(d.isoformat()), my_employee_id, requires_approval), None
        except IposError as e:
            return d, [], str(e)

    with ThreadPoolExecutor(max_workers=7) as ex:
        res = list(ex.map(one, days))
    return {
        "start": start.isoformat(),
        "days": {str(d.weekday()): {"date": d.isoformat(), "shifts": sh, **({"error": err} if err else {})} for d, sh, err in res},
    }


def _owner_id(r: dict) -> str | None:
    return r.get("employee_id") or (r.get("employee_data") or {}).get("id")


def registrations(rows: list[dict], requires_approval: bool = True, my_employee_id: str | None = None) -> dict:
    """Ca đã đăng ký của CHÍNH người dùng.

    Với tài khoản Quản lý/Chủ quán, /work-schedule-register/list trả cả ca của nhân viên khác trong quán,
    nên phải lọc theo employee_id; dòng không ghi người đăng ký thì coi là của mình (tài khoản nhân viên)."""
    items = []
    for r in rows:
        owner = _owner_id(r)
        if my_employee_id and owner and owner != my_employee_id:
            continue
        try:
            d = date.fromisoformat(str(r.get("date")))
        except ValueError:
            continue
        sd = r.get("shift_data") or {}
        items.append({"date": d.isoformat(), "weekday": d.weekday(), "shift": sd.get("name"),
                      "time_start": sd.get("time_start"), "time_end": sd.get("time_end"), "status": _status(r.get("status"), requires_approval)})
    items.sort(key=lambda x: (x["date"], x["time_start"] or ""))
    counts: dict[str, int] = {}
    for it in items:
        counts[it["status"]["code"]] = counts.get(it["status"]["code"], 0) + 1
    return {"total": len(items), "counts": counts, "items": items}


NOTIFICATION_LIMIT = 50


def notifications(rows: list[dict]) -> dict:
    """Thông báo của chính người dùng, mới nhất trước (tab Thông báo). Không đếm chưa đọc."""
    out = []
    for n in sorted(rows, key=lambda x: x.get("created_at") or 0, reverse=True)[:NOTIFICATION_LIMIT]:
        ts = n.get("created_at")
        out.append({"title": _strip_tags(n.get("title")), "content": _strip_tags(n.get("content")),
                    "created_at": _iso(datetime.fromtimestamp(ts, TZ)) if isinstance(ts, (int, float)) else None,
                    "is_read": bool(n.get("is_read")), "type": n.get("type")})
    return {"items": out}


def profile(me: dict, company: dict) -> dict:
    ai, ei = me.get("account_info") or {}, me.get("employee_info") or {}
    name = " ".join(x for x in [ai.get("first_name"), ai.get("middle_name"), ai.get("last_name")] if x)
    role, typ = ei.get("role_id"), ei.get("type_id")
    return {"name": name or None, "email": ai.get("email"),
            "role": ROLE_LABEL.get(role, role), "type": TYPE_LABEL.get(typ, typ),
            "status": ei.get("status"), "join_date": ei.get("join_date"), "company": company.get("name")}


def week_plan(cfg: dict, next_open_iso: str | None, now: datetime) -> dict:
    """Tuần mà các ca đã chọn sẽ được đăng ký: khi 'Đăng ký ngay' và khi tự động chạy (lúc mở đăng ký kế tiếp)."""
    tw = effective_target_week(cfg)

    def span(ref: date) -> dict:
        start = target_week_start(tw, ref)
        return {"start": start.isoformat(), "end": (start + timedelta(days=6)).isoformat()}

    auto = None
    if next_open_iso:
        auto = {**span(datetime.fromisoformat(next_open_iso).astimezone(TZ).date()), "open": next_open_iso}
    return {"target_week": tw, "now": span(now.date()), "auto": auto}


# ---------------- ghép lại ----------------
def build(cli: IposClient, cfg: dict, now: datetime) -> dict:
    """Gọi iPOS song song; một phần lỗi không làm hỏng các phần khác (lỗi được ghi vào `errors`)."""
    errors: dict[str, str] = {}

    def safe(name, fn, default=None):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001
            log.warning("overview.%s lỗi: %s", name, e)
            errors[name] = str(e)[:160]
            return default

    store_id = cfg.get("store_id")
    ra = cfg.get("requires_approval")
    requires_approval = True if ra is None else bool(ra)          # chưa đặt -> mặc định CẦN duyệt
    with ThreadPoolExecutor(max_workers=6) as ex:
        f_me = ex.submit(safe, "profile", lambda: (cli.me(), cli.company()), ({}, {}))
        f_notif = ex.submit(safe, "notifications", cli.notifications, [])
        f_regs = ex.submit(safe, "registrations", cli.registered, [])
        f_store = ex.submit(safe, "window", (lambda: cli.store_config(store_id)) if store_id else (lambda: {}), {})
        me, company = f_me.result()
        notif_rows = f_notif.result()
        reg_rows = f_regs.result()
        store_cfg = f_store.result()

    win = window_info(store_cfg or {}, now)
    start = date.fromisoformat(win["slot_week"]["start"]) if win["slot_week"] else (
        now.date() - timedelta(days=now.weekday()) + timedelta(weeks=1))
    slots = safe("slots", lambda: slots_for_week(cli, start, cli.employee_id, requires_approval),
                 {"start": start.isoformat(), "days": {}})

    return {"generated_at": _iso(now), "profile": profile(me, company), "window": win, "slots": slots,
            "week_plan": week_plan(cfg, win.get("next_open"), now),
            "registrations": registrations(reg_rows, requires_approval, cli.employee_id), "notifications": notifications(notif_rows),
            "settings": {"requires_approval": requires_approval,
                         "allow_register_now": bool(cfg.get("allow_register_now")),
                         "allow_this_week": bool(cfg.get("allow_this_week"))},
            "errors": errors}
