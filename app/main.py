from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import FastAPI, Request, Form
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from fastapi.templating import Jinja2Templates

from . import db, diag, flash, formparse, overview, scheduler
from .auth import make_session, current_account_id
from .config import SESSION_COOKIE, TZ, PORT
from .crypto import encrypt, decrypt
from .db import FEATURE_FLAGS
from .ipos import IposClient, IposError

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("web")

BASE = Path(__file__).parent
app = FastAPI(title="IPA")
templates = Jinja2Templates(directory=str(BASE / "templates"))

WEEKDAY_LABELS = ["Thứ 2", "Thứ 3", "Thứ 4", "Thứ 5", "Thứ 6", "Thứ 7", "Chủ nhật"]


@app.on_event("startup")
def _startup():
    # 1) Đợi DB (serverless có thể cần vài giây để thức dậy)
    report = diag.collect()
    for _ in range(2):
        if report["db_connect"]:
            break
        time.sleep(3)
        report = diag.collect()
    # 2) DB sống -> chạy schema.sql: tạo bảng thiếu VÀ thêm cột mới vào DB đã có (file viết để chạy lại an toàn).
    #    Không được bỏ qua khi bảng đã đủ, nếu không DB cũ sẽ không bao giờ được nâng cấp.
    if report["db_connect"]:
        try:
            db.init_schema(retries=3)
        except Exception as e:  # noqa: BLE001
            log.warning("init_schema lỗi: %s", e)
        report = diag.collect()
    # 3) Ghi báo cáo cuối cùng (APP_SECRET / FERNET_KEY / DB / bảng)
    diag.log_report(report)
    if not report["db_connect"]:
        log.error("Chưa kết nối được DB — kiểm tra DATABASE_URL (xem dòng lỗi ở trên).")
    try:
        scheduler.start()
    except Exception as e:  # noqa: BLE001
        log.warning("Không khởi động được scheduler: %s", e)


def _client_for(account_id: str) -> IposClient:
    acc = db.get_account(account_id)
    if not acc:
        raise IposError("Tài khoản không tồn tại.")
    cli = IposClient()
    cli.login(acc["hrm_username"], decrypt(acc["hrm_password_enc"]))
    return cli


# ---------------- auth ----------------
@app.get("/", response_class=HTMLResponse)
def root(request: Request):
    if current_account_id(request):
        return RedirectResponse("/dashboard", status_code=302)
    return RedirectResponse("/login", status_code=302)


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request, error: str = ""):
    if current_account_id(request):
        return RedirectResponse("/dashboard", status_code=302)
    return templates.TemplateResponse("login.html", {"request": request, "error": error})


@app.post("/login")
def login_submit(username: str = Form(...), password: str = Form(...)):
    cli = IposClient()
    try:
        cli.login(username.strip(), password)
    except IposError as e:
        return RedirectResponse(f"/login?error={e}", status_code=302)
    try:
        acc = db.upsert_account(username.strip(), encrypt(password), cli.employee_id,
                                cli.company_id, cli.full_name)
    except Exception:  # noqa: BLE001
        log.exception("Đăng nhập: không lưu được tài khoản (kiểm tra FERNET_KEY / DATABASE_URL / bảng)")
        return RedirectResponse(
            "/login?error=Máy chủ chưa cấu hình đúng (khoá mã hoá hoặc cơ sở dữ liệu). Xem /readyz",
            status_code=302)
    resp = RedirectResponse("/dashboard", status_code=302)
    resp.set_cookie(SESSION_COOKIE, make_session(str(acc["id"])),
                    httponly=True, samesite="lax", max_age=7 * 24 * 3600)
    return resp


@app.post("/logout")
def logout():
    resp = RedirectResponse("/login", status_code=302)
    resp.delete_cookie(SESSION_COOKIE)
    return resp


# ---------------- dashboard ----------------
def _load_from_ipos(account_id: str) -> tuple[list, dict, str]:
    """Danh sách cửa hàng (chỉ nơi đang làm việc) và ca theo thứ cho 7 ngày tới, lấy từ iPOS. Trả (stores, grid, lỗi)."""
    stores, grid = [], {}
    try:
        cli = _client_for(account_id)
        stores = cli.stores(working_only=True)
        today = datetime.now(TZ).date()
        for i in range(7):
            d = today + timedelta(days=i)
            try:
                shifts = cli.shifts_from_config(cli.register_config_by_day(d.isoformat()))
            except IposError:
                shifts = []
            seen = {s["shift_id"] for s in grid.get(d.weekday(), [])}
            grid.setdefault(d.weekday(), [])
            for s in shifts:
                if s["shift_id"] not in seen:
                    grid[d.weekday()].append(s)
                    seen.add(s["shift_id"])
    except IposError as e:
        return stores, grid, f"Không tải được dữ liệu từ iPOS: {e}"
    return stores, grid, ""


_dash_cache: dict[str, tuple[list, dict]] = {}   # account_id -> (stores, grid) của lần dựng ĐẦY ĐỦ gần nhất


@app.get("/dashboard", response_class=HTMLResponse)
def dashboard(request: Request, fast: int = 0):
    """Trang chính. `?fast=1` chỉ làm mới phần phụ thuộc DB (trạng thái, giờ bắn kế tiếp, nhật ký, cài đặt),
    KHÔNG gọi iPOS (danh sách cửa hàng/ca lấy từ lần dựng đầy đủ gần nhất) nên phản hồi rất nhanh.
    Trình duyệt dùng nó để làm mới dữ liệu mỗi khi đổi tab (xem partials/refresh.html)."""
    account_id = current_account_id(request)
    if not account_id:
        return RedirectResponse("/login", status_code=302)
    acc = db.get_account(account_id)
    cfg = db.get_config(account_id) or {}

    stores, grid, err = [], {}, ""
    cached = _dash_cache.get(account_id) if fast else None
    if cached:
        stores, grid = cached
    else:
        stores, grid, err = _load_from_ipos(account_id)
        if not err:
            _dash_cache[account_id] = (stores, grid)

    if not err and cfg.get("store_id") and stores and not any(s["id"] == cfg["store_id"] for s in stores):
        err = "Cửa hàng đã lưu không còn nằm trong nơi bạn đang làm việc. Hãy chọn lại cửa hàng."
    selected = {(it["weekday"], it["shift_id"]) for it in (cfg.get("items") or [])}
    logs = db.get_logs(account_id, 30)
    job = scheduler.sched().get_job(f"fire-{account_id}") if cfg.get("enabled") else None
    next_run = f"{job.next_run_time:%Y-%m-%d %H:%M:%S}" if job and job.next_run_time else None

    raw_flash = None if fast else request.cookies.get(flash.COOKIE)   # bản nhanh không "ăn" mất toast của lần tải trang
    resp = templates.TemplateResponse("dashboard.html", {
        "request": request, "acc": acc, "cfg": cfg, "stores": stores,
        "grid": grid, "weekday_labels": WEEKDAY_LABELS, "selected": selected,
        "logs": logs, "error": err, "next_run": next_run, "flash": flash.decode(raw_flash),
    })
    if raw_flash:
        resp.delete_cookie(flash.COOKIE, path="/")   # chỉ hiện đúng một lần
    if fast:
        resp.headers["Cache-Control"] = "no-store"
    return resp


def _back(kind: str, message: str, **extra) -> RedirectResponse:
    """Quay về dashboard kèm KẾT QUẢ THẬT của thao tác để hiện toast (xem partials/toast.html)."""
    resp = RedirectResponse("/dashboard", status_code=303)
    resp.set_cookie(flash.COOKIE, flash.encode(kind, message, **extra), max_age=60,
                    httponly=True, samesite="lax", path="/")
    return resp


def _fmt_dt(dt: datetime) -> str:
    return f"{dt.astimezone(TZ):%H:%M:%S %d/%m/%Y}"


async def _save_from_form(request: Request, account_id: str):
    """Đọc, kiểm tra và lưu cấu hình từ form.

    Trả (phản hồi_lỗi | None, giá_trị | None, chưa_kiểm_tra_cửa_hàng). Có lỗi thì phản hồi_lỗi là toast lỗi sẵn để trả về."""
    vals, err = formparse.parse_config(await request.form())
    if vals and vals["target_week"] == "this" and not (db.get_config(account_id) or {}).get("allow_this_week"):
        vals["target_week"] = "next"   # tính năng 'tuần hiện tại' đang tắt -> chỉ đăng ký tuần kế tiếp
    if err:
        return _back("err", err), None, False
    if not vals["store_id"]:
        return _back("err", "Hãy chọn cửa hàng trước khi lưu."), None, False

    store_name, unverified = None, False
    try:
        match = [s for s in _client_for(account_id).stores(working_only=True) if s["id"] == vals["store_id"]]
        if not match:
            return _back("err", "Cửa hàng này không thuộc nơi bạn đang làm việc nên chưa được lưu."), None, False
        store_name = match[0].get("store_name")
    except IposError as e:
        log.warning("không kiểm tra được cửa hàng: %s", e)
        unverified = True   # iPOS không trả lời: vẫn lưu theo ý người dùng nhưng báo rõ

    try:
        db.save_config(account_id, vals["store_id"], store_name, vals["target_week"], vals["items"],
                       vals["lead_seconds"], vals["retry_window_seconds"], vals["retry_interval_ms"])
    except Exception:  # noqa: BLE001
        log.exception("lỗi ghi cấu hình vào DB")
        return _back("err", "Không lưu được cấu hình do lỗi máy chủ. Vui lòng thử lại."), None, False
    return None, vals, unverified


NOW_DISABLED = "Tính năng Đăng ký ngay đang tắt. Bật trong Tài khoản → Tính năng."


def _start_now(account_id: str) -> RedirectResponse:
    """Giao việc 'Đăng ký ngay' cho nền; trang sẽ theo dõi nhật ký MỚI hơn mốc `after` để báo kết quả."""
    after = db.last_log_id(account_id)
    try:
        scheduler.sched().add_job(scheduler.fire, "date",
                                  run_date=datetime.now(TZ) + timedelta(seconds=1),
                                  args=[account_id, False, True], id=f"now-{account_id}",
                                  replace_existing=True, misfire_grace_time=60)
    except Exception:  # noqa: BLE001
        log.exception("không giao được việc đăng ký ngay")
        return _back("err", "Không gửi được lệnh đăng ký do lỗi máy chủ. Vui lòng thử lại.")
    return _back("run", "Đang đăng ký trên iPOS…", after=after)


@app.post("/save-config")
async def save_config(request: Request):
    """Chỉ lưu cấu hình (không bật tự động, không đăng ký). Giao diện chính dùng /auto-register và /register-now."""
    account_id = current_account_id(request)
    if not account_id:
        return RedirectResponse("/login", status_code=302)
    err, vals, unverified = await _save_from_form(request, account_id)
    if err:
        return err
    msg = f"Đã lưu cấu hình · {len(vals['items'])} ca"
    if (db.get_config(account_id) or {}).get("enabled"):   # đang bật thì lập lịch lại theo cấu hình mới
        try:
            scheduler.plan_account(account_id)
            t = scheduler.next_fire_time(account_id)
        except Exception:  # noqa: BLE001
            log.exception("save-config: lỗi lập lịch")
            return _back("warn", "Đã lưu cấu hình, nhưng chưa lập lịch được. Hãy lưu lại sau ít phút.")
        if not t:
            return _back("warn", "Đã lưu cấu hình, nhưng chưa xác định được giờ mở của iPOS để lập lịch.")
        msg += f" · bắn lúc {_fmt_dt(t)}"
    if unverified:
        return _back("warn", "Đã lưu cấu hình, nhưng chưa kiểm tra được cửa hàng với iPOS.")
    return _back("ok", msg)


@app.post("/auto-register")
async def auto_register(request: Request):
    """Lưu lựa chọn ca VÀ bật tự động: tool sẽ đăng ký đúng giờ mở đăng ký của iPOS."""
    account_id = current_account_id(request)
    if not account_id:
        return RedirectResponse("/login", status_code=302)
    err, vals, unverified = await _save_from_form(request, account_id)
    if err:
        return err
    if not vals["items"]:
        return _back("err", "Hãy chọn ít nhất một ca để đăng ký tự động.")
    was_on = bool((db.get_config(account_id) or {}).get("enabled"))
    try:
        db.set_enabled(account_id, True)
    except Exception:  # noqa: BLE001
        log.exception("auto-register: lỗi bật tự động")
        return _back("err", "Đã lưu cấu hình nhưng chưa bật được tự động do lỗi máy chủ. Vui lòng thử lại.")
    verb = "Đã cập nhật đăng ký tự động" if was_on else "Đã bật đăng ký tự động"
    try:
        scheduler.plan_account(account_id)
        t = scheduler.next_fire_time(account_id)
    except Exception:  # noqa: BLE001
        log.exception("auto-register: lỗi lập lịch")
        return _back("warn", f"{verb}, nhưng chưa lập lịch được. Hãy thử lại sau ít phút.")
    if not t:
        return _back("warn", f"{verb}, nhưng chưa xác định được giờ mở của iPOS (sẽ thử lại sau).")
    if unverified:
        return _back("warn", f"{verb}, nhưng chưa kiểm tra được cửa hàng với iPOS.")
    return _back("ok", f"{verb} · {len(vals['items'])} ca · lần bắn kế tiếp {_fmt_dt(t)}")


@app.post("/register-now")
async def register_now(request: Request):
    """Lưu lựa chọn ca rồi đăng ký NGAY (không cần bật tự động, không chờ giờ mở)."""
    account_id = current_account_id(request)
    if not account_id:
        return RedirectResponse("/login", status_code=302)
    if not (db.get_config(account_id) or {}).get("allow_register_now"):
        return _back("err", NOW_DISABLED)   # kiểm tra TRƯỚC khi lưu: không lưu âm thầm khi tính năng tắt
    err, vals, _ = await _save_from_form(request, account_id)
    if err:
        return err
    if not vals["items"]:
        return _back("err", "Hãy chọn ít nhất một ca để đăng ký.")
    return _start_now(account_id)


@app.post("/toggle")
def toggle(request: Request):
    account_id = current_account_id(request)
    if not account_id:
        return RedirectResponse("/login", status_code=302)
    cfg = db.get_config(account_id) or {}
    turning_on = not cfg.get("enabled")
    if turning_on:
        if not cfg.get("store_id"):
            return _back("err", "Hãy chọn cửa hàng và lưu cấu hình trước khi bật tự động.")
        if not cfg.get("items"):
            return _back("err", "Hãy chọn ít nhất một ca và lưu cấu hình trước khi bật tự động.")
    try:
        db.set_enabled(account_id, turning_on)
    except Exception:  # noqa: BLE001
        log.exception("toggle: lỗi ghi DB")
        return _back("err", "Không đổi được trạng thái tự động do lỗi máy chủ. Vui lòng thử lại.")
    if not turning_on:
        try:
            scheduler.unplan_account(account_id)
        except Exception:  # noqa: BLE001
            log.exception("toggle: lỗi huỷ lịch")
        return _back("ok", "Đã tắt tự động")
    try:
        scheduler.plan_account(account_id)
        t = scheduler.next_fire_time(account_id)
    except Exception:  # noqa: BLE001
        log.exception("toggle: lỗi lập lịch")
        return _back("warn", "Đã bật tự động, nhưng chưa lập lịch được. Hãy lưu lại cấu hình sau ít phút.")
    if not t:
        return _back("warn", "Đã bật tự động, nhưng chưa xác định được giờ mở của iPOS (sẽ thử lại sau).")
    return _back("ok", f"Đã bật tự động · lần bắn kế tiếp {_fmt_dt(t)}")


@app.post("/run-now")
def run_now(request: Request):
    """Đăng ký ngay các ca ĐÃ LƯU (không cần bật tự động)."""
    account_id = current_account_id(request)
    if not account_id:
        return RedirectResponse("/login", status_code=302)
    cfg = db.get_config(account_id) or {}
    if not cfg.get("allow_register_now"):
        return _back("err", NOW_DISABLED)
    if not cfg.get("store_id") or not cfg.get("items"):
        return _back("err", "Hãy chọn cửa hàng và ít nhất một ca, rồi bấm Đăng ký tự động hoặc Đăng ký ngay.")
    return _start_now(account_id)


_ov_cache: dict[tuple[str, str], tuple[float, dict]] = {}
_OV_TTL = 20.0   # giây: làm mới trang liên tục không dồn request sang iPOS


@app.get("/api/overview")
def api_overview(request: Request, refresh: int = 0):
    """Thông tin bổ sung từ iPOS cho dashboard (hồ sơ, giờ mở, số chỗ từng ca, đăng ký, thông báo)."""
    account_id = current_account_id(request)
    if not account_id:
        return JSONResponse({"error": "chưa đăng nhập"}, status_code=401)
    cfg = db.get_config(account_id) or {}
    key = (account_id, cfg.get("store_id") or "")
    now_ts = time.time()
    hit = _ov_cache.get(key)
    if hit and not refresh and now_ts - hit[0] < _OV_TTL:
        return JSONResponse(hit[1], headers={"Cache-Control": "no-store"})
    try:
        cli = _client_for(account_id)
    except IposError as e:
        return JSONResponse({"error": f"Không đăng nhập được iPOS: {e}"}, status_code=502)
    data = overview.build(cli, cfg, datetime.now(TZ))
    for k in [k for k, (t, _) in _ov_cache.items() if now_ts - t > 300]:   # dọn mục cũ
        _ov_cache.pop(k, None)
    _ov_cache[key] = (now_ts, data)
    return JSONResponse(data, headers={"Cache-Control": "no-store"})


@app.post("/set-features")
async def set_features(request: Request):
    """Bật/tắt tính năng tuỳ chọn: Đăng ký ngay, Đăng ký cho tuần hiện tại (mặc định đều tắt)."""
    account_id = current_account_id(request)
    if not account_id:
        return RedirectResponse("/login", status_code=302)
    form = await request.form()
    vals = {k: form.get(k) for k in FEATURE_FLAGS}
    if any(v not in ("0", "1") for v in vals.values()):
        return _back("err", "Giá trị cài đặt không hợp lệ.")
    now_on, this_on = vals["allow_register_now"] == "1", vals["allow_this_week"] == "1"
    try:
        db.set_features(account_id, now_on, this_on)
    except Exception:  # noqa: BLE001
        log.exception("set-features: lỗi ghi DB")
        return _back("err", "Không lưu được cài đặt do lỗi máy chủ. Vui lòng thử lại.")
    for k in [k for k in _ov_cache if k[0] == account_id]:
        _ov_cache.pop(k, None)
    if (db.get_config(account_id) or {}).get("enabled"):   # tuần có thể đổi -> lập lịch lại
        try:
            scheduler.plan_account(account_id)
        except Exception:  # noqa: BLE001
            log.exception("set-features: lỗi lập lịch lại")
    onoff = lambda b: "bật" if b else "tắt"  # noqa: E731
    return _back("ok", f"Đã lưu: Đăng ký ngay {onoff(now_on)} · Tuần hiện tại {onoff(this_on)}.")


@app.post("/set-approval")
async def set_approval(request: Request):
    """Cài đặt: quán có cần quản lý duyệt ca không (điều khiển cách hiển thị trạng thái và Lịch làm việc)."""
    account_id = current_account_id(request)
    if not account_id:
        return RedirectResponse("/login", status_code=302)
    value = (await request.form()).get("requires_approval")
    if value not in ("0", "1"):
        return _back("err", "Giá trị cài đặt không hợp lệ.")
    needs = value == "1"
    try:
        db.set_requires_approval(account_id, needs)
    except Exception:  # noqa: BLE001
        log.exception("set-approval: lỗi ghi DB")
        return _back("err", "Không lưu được cài đặt do lỗi máy chủ. Vui lòng thử lại.")
    for k in [k for k in _ov_cache if k[0] == account_id]:   # dữ liệu hiển thị phụ thuộc cài đặt -> bỏ bản lưu tạm
        _ov_cache.pop(k, None)
    return _back("ok", "Đã chọn: quán cần quản lý duyệt ca." if needs
                 else "Đã chọn: quán không cần duyệt, đăng ký xong là có ca.")


@app.get("/api/logs")
def api_logs(request: Request):
    account_id = current_account_id(request)
    if not account_id:
        return JSONResponse({"error": "chưa đăng nhập"}, status_code=401)
    return JSONResponse([
        {"id": r["id"], "run_at": str(r["run_at"]), "status": r["status"], "message": r["message"],
         "target_date": str(r["target_date"]) if r["target_date"] else None}
        for r in db.get_logs(account_id, 50)
    ])


@app.get("/healthz")
def healthz():
    return {"ok": True}


@app.get("/readyz")
def readyz():
    """Sẵn sàng phục vụ? Chỉ trả true/false từng thành phần (không lộ chi tiết)."""
    d = diag.collect()
    return JSONResponse(diag.public_view(d), status_code=200 if diag.is_ready(d) else 503)
