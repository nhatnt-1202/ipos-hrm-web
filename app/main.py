from __future__ import annotations

import logging
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import FastAPI, Request, Form
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import db, scheduler
from .auth import make_session, current_account_id
from .config import SESSION_COOKIE, TZ, PORT
from .crypto import encrypt, decrypt
from .ipos import IposClient, IposError

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("web")

BASE = Path(__file__).parent
app = FastAPI(title="IPA")
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
templates = Jinja2Templates(directory=str(BASE / "templates"))

WEEKDAY_LABELS = ["Thứ 2", "Thứ 3", "Thứ 4", "Thứ 5", "Thứ 6", "Thứ 7", "Chủ nhật"]


@app.on_event("startup")
def _startup():
    try:
        db.init_schema()
    except Exception as e:  # noqa: BLE001
        log.warning("init_schema lỗi: %s", e)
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
    acc = db.upsert_account(username.strip(), encrypt(password), cli.employee_id,
                            cli.company_id, cli.full_name)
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
@app.get("/dashboard", response_class=HTMLResponse)
def dashboard(request: Request):
    account_id = current_account_id(request)
    if not account_id:
        return RedirectResponse("/login", status_code=302)
    acc = db.get_account(account_id)
    cfg = db.get_config(account_id) or {}

    stores, grid, err = [], {}, ""
    try:
        cli = _client_for(account_id)
        stores = cli.stores()
        # gom ca theo thứ cho 7 ngày tới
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
        err = f"Không tải được dữ liệu từ iPOS: {e}"

    selected = {(it["weekday"], it["shift_id"]) for it in (cfg.get("items") or [])}
    logs = db.get_logs(account_id, 30)
    job = scheduler.sched().get_job(f"fire-{account_id}") if cfg.get("enabled") else None
    next_run = f"{job.next_run_time:%Y-%m-%d %H:%M:%S}" if job and job.next_run_time else None

    return templates.TemplateResponse("dashboard.html", {
        "request": request, "acc": acc, "cfg": cfg, "stores": stores,
        "grid": grid, "weekday_labels": WEEKDAY_LABELS, "selected": selected,
        "logs": logs, "error": err, "next_run": next_run,
    })


@app.post("/save-config")
async def save_config(request: Request):
    account_id = current_account_id(request)
    if not account_id:
        return RedirectResponse("/login", status_code=302)
    form = await request.form()
    store_id = (form.get("store_id") or "").strip() or None
    store_name = None
    if store_id:
        try:
            for s in _client_for(account_id).stores():
                if s["id"] == store_id:
                    store_name = s.get("store_name")
        except IposError:
            pass
    # items: các checkbox tên "pick" value "weekday|shift_id|shift_name"
    items = []
    for raw in form.getlist("pick"):
        parts = raw.split("|", 2)
        if len(parts) >= 2:
            items.append({"weekday": int(parts[0]), "shift_id": parts[1],
                          "shift_name": parts[2] if len(parts) > 2 else ""})
    db.save_config(
        account_id, store_id, store_name,
        form.get("target_week") or "next", items,
        int(form.get("lead_seconds") or 90),
        int(form.get("retry_window_seconds") or 120),
        int(form.get("retry_interval_ms") or 400),
    )
    # nếu đang bật thì lập lịch lại
    if (db.get_config(account_id) or {}).get("enabled"):
        try:
            scheduler.plan_account(account_id)
        except Exception:  # noqa: BLE001
            pass
    return RedirectResponse("/dashboard", status_code=302)


@app.post("/toggle")
def toggle(request: Request):
    account_id = current_account_id(request)
    if not account_id:
        return RedirectResponse("/login", status_code=302)
    cfg = db.get_config(account_id) or {}
    new_state = not cfg.get("enabled")
    db.set_enabled(account_id, new_state)
    try:
        if new_state:
            scheduler.plan_account(account_id)
        else:
            scheduler.unplan_account(account_id)
    except Exception as e:  # noqa: BLE001
        log.warning("toggle lỗi: %s", e)
    return RedirectResponse("/dashboard", status_code=302)


@app.post("/run-now")
def run_now(request: Request):
    account_id = current_account_id(request)
    if not account_id:
        return JSONResponse({"error": "chưa đăng nhập"}, status_code=401)
    # chạy ngay, không chờ giờ mở (để test)
    try:
        scheduler.sched().add_job(scheduler.fire, "date",
                                  run_date=datetime.now(TZ) + timedelta(seconds=1),
                                  args=[account_id, False], id=f"now-{account_id}",
                                  replace_existing=True, misfire_grace_time=60)
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"error": str(e)}, status_code=500)
    return RedirectResponse("/dashboard", status_code=302)


@app.get("/api/logs")
def api_logs(request: Request):
    account_id = current_account_id(request)
    if not account_id:
        return JSONResponse({"error": "chưa đăng nhập"}, status_code=401)
    return JSONResponse([
        {"run_at": str(r["run_at"]), "status": r["status"], "message": r["message"],
         "target_date": str(r["target_date"]) if r["target_date"] else None}
        for r in db.get_logs(account_id, 50)
    ])


@app.get("/healthz")
def healthz():
    return {"ok": True}
