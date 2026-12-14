"""Truy cập Postgres (Supabase) qua psycopg pool."""
from __future__ import annotations

import json
import time
import logging
from pathlib import Path
from typing import Any

import psycopg
from psycopg_pool import ConnectionPool
from psycopg.rows import dict_row

from .config import DATABASE_URL, TZ_NAME

log = logging.getLogger("db")
_SCHEMA = Path(__file__).resolve().parent.parent / "schema.sql"

_pool: ConnectionPool | None = None


def _configure(conn):
    conn.execute(f"SET TIME ZONE '{TZ_NAME}'")
    conn.commit()  # pool yêu cầu kết nối trả về trạng thái idle


def pool() -> ConnectionPool:
    global _pool
    if _pool is None:
        if not DATABASE_URL:
            raise RuntimeError("Thiếu DATABASE_URL.")
        # check: kiểm tra kết nối mỗi lần lấy ra. Neon (serverless) tắt compute khi rảnh và cắt kết nối SSL
        # đang nhàn rỗi; không kiểm tra thì job chạy thưa (planner 3 giờ/lần, job bắn ca) luôn nhận đúng kết nối
        # đã chết -> "SSL connection has been closed unexpectedly" (đã xảy ra thật 12/2026, lỡ giờ mở đăng ký).
        _pool = ConnectionPool(DATABASE_URL, min_size=1, max_size=5,
                               kwargs={"row_factory": dict_row}, configure=_configure,
                               check=ConnectionPool.check_connection, open=True)
    return _pool


# cột bổ sung sau này (thêm bằng 'alter table ... add column if not exists' trong schema.sql); thiếu thì DB chưa nâng cấp
REQUIRED_COLUMNS = [("configs", "requires_approval"), ("configs", "allow_register_now"), ("configs", "allow_this_week")]


def check(timeout: int = 8) -> dict:
    """Kiểm tra DB bằng kết nối riêng, có timeout ngắn (không dùng pool)."""
    out = {"configured": bool(DATABASE_URL), "connect": False, "schema": False, "error": None}
    if not DATABASE_URL:
        out["error"] = "DATABASE_URL đang trống"
        return out
    try:
        with psycopg.connect(DATABASE_URL, connect_timeout=timeout) as conn:
            out["connect"] = True
            n = conn.execute(
                "select count(*) from information_schema.tables "
                "where table_schema='public' and table_name in ('accounts','configs','run_logs')"
            ).fetchone()[0]
            out["schema"] = (n == 3)
            if not out["schema"]:
                out["error"] = f"mới có {n}/3 bảng (accounts, configs, run_logs)"
            else:
                missing = [c for c in REQUIRED_COLUMNS if conn.execute(
                    "select 1 from information_schema.columns where table_schema='public' and table_name=%s and column_name=%s",
                    c).fetchone() is None]
                if missing:
                    out["schema"] = False
                    out["error"] = "thiếu cột: " + ", ".join(f"{t}.{c}" for t, c in missing)
    except Exception as e:  # noqa: BLE001
        out["error"] = f"{type(e).__name__}: {str(e).splitlines()[0][:200]}"
    return out


def init_schema(retries: int = 10, delay: float = 2.0) -> None:
    """Tự tạo bảng khi khởi động (schema.sql dùng IF NOT EXISTS nên chạy lại an toàn).
    Thử lại vài lần phòng khi DB chưa sẵn sàng lúc container vừa lên."""
    if not _SCHEMA.exists():
        log.warning("Không thấy schema.sql tại %s — bỏ qua tự tạo bảng.", _SCHEMA)
        return
    sql = _SCHEMA.read_text(encoding="utf-8")
    for attempt in range(1, retries + 1):
        try:
            with pool().connection() as conn:
                conn.execute(sql)
                conn.commit()
            log.info("Schema OK (bảng đã sẵn sàng).")
            return
        except Exception as e:  # noqa: BLE001
            log.warning("init_schema thử %d/%d lỗi: %s", attempt, retries, e)
            time.sleep(delay)
    log.error("Không khởi tạo được schema sau %d lần thử.", retries)


def q(sql: str, params: tuple = (), *, one: bool = False, write: bool = False):
    # Thử lại 1 lần nếu kết nối bị cắt giữa chừng (lọt qua bước check của pool). Kết nối hỏng được pool tự bỏ
    # khi trả về, lần sau lấy kết nối mới. Câu lệnh ghi là upsert/update (chạy lại an toàn) hoặc thêm 1 dòng nhật ký (trùng cũng vô hại).
    for attempt in (1, 2):
        try:
            return _q_once(sql, params, one=one, write=write)
        except psycopg.OperationalError as e:
            if attempt == 2:
                raise
            log.warning("DB: kết nối lỗi (%s) — thử lại với kết nối mới.", str(e).splitlines()[0][:120])


def _q_once(sql: str, params: tuple, *, one: bool, write: bool):
    with pool().connection() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            if write:
                return None
            rows = cur.fetchall()
            return (rows[0] if rows else None) if one else rows


# ---- accounts ----
def upsert_account(username: str, password_enc: str, employee_id: str | None,
                   company_id: str | None, full_name: str | None) -> dict:
    return q(
        """insert into accounts (hrm_username, hrm_password_enc, employee_id, company_id, full_name, last_login_at)
           values (%s,%s,%s,%s,%s, now())
           on conflict (hrm_username) do update set
             hrm_password_enc=excluded.hrm_password_enc,
             employee_id=excluded.employee_id,
             company_id=excluded.company_id,
             full_name=excluded.full_name,
             last_login_at=now(), updated_at=now()
           returning *""",
        (username, password_enc, employee_id, company_id, full_name), one=True)


def get_account(account_id: str) -> dict | None:
    return q("select * from accounts where id=%s", (account_id,), one=True)


# ---- configs ----
def get_config(account_id: str) -> dict | None:
    return q("select * from configs where account_id=%s", (account_id,), one=True)


def save_config(account_id: str, store_id: str | None, store_name: str | None,
                target_week: str, items: list[dict], lead_seconds: int,
                retry_window_seconds: int, retry_interval_ms: int) -> dict:
    return q(
        """insert into configs (account_id, store_id, store_name, target_week, items,
                                lead_seconds, retry_window_seconds, retry_interval_ms, updated_at)
           values (%s,%s,%s,%s,%s,%s,%s,%s, now())
           on conflict (account_id) do update set
             store_id=excluded.store_id, store_name=excluded.store_name,
             target_week=excluded.target_week, items=excluded.items,
             lead_seconds=excluded.lead_seconds, retry_window_seconds=excluded.retry_window_seconds,
             retry_interval_ms=excluded.retry_interval_ms, updated_at=now()
           returning *""",
        (account_id, store_id, store_name, target_week, json.dumps(items),
         lead_seconds, retry_window_seconds, retry_interval_ms), one=True)


def set_requires_approval(account_id: str, value: bool) -> None:
    """Đặt cài đặt 'quán cần duyệt ca'. Tạo dòng cấu hình (mặc định) nếu tài khoản chưa có."""
    q("""insert into configs (account_id, requires_approval) values (%s, %s)
         on conflict (account_id) do update set requires_approval=excluded.requires_approval, updated_at=now()""",
      (account_id, value), write=True)


FEATURE_FLAGS = ("allow_register_now", "allow_this_week")


def set_features(account_id: str, allow_register_now: bool, allow_this_week: bool) -> None:
    """Bật/tắt tính năng tuỳ chọn. Tắt 'tuần hiện tại' thì đưa cấu hình về 'tuần kế tiếp' luôn."""
    q("""insert into configs (account_id, allow_register_now, allow_this_week) values (%s, %s, %s)
         on conflict (account_id) do update set
           allow_register_now=excluded.allow_register_now, allow_this_week=excluded.allow_this_week,
           target_week=case when excluded.allow_this_week then configs.target_week else 'next' end,
           updated_at=now()""",
      (account_id, allow_register_now, allow_this_week), write=True)


def set_enabled(account_id: str, enabled: bool) -> None:
    q("update configs set enabled=%s, updated_at=now() where account_id=%s",
      (enabled, account_id), write=True)


def enabled_configs() -> list[dict]:
    return q("""select c.*, a.hrm_username, a.hrm_password_enc, a.full_name
                from configs c join accounts a on a.id=c.account_id
                where c.enabled=true and c.store_id is not null""")


def config_row(account_id: str) -> dict | None:
    """Cấu hình + tài khoản của 1 account, KHÔNG phụ thuộc đang bật tự động hay không."""
    return q("""select c.*, a.hrm_username, a.hrm_password_enc, a.full_name
                from configs c join accounts a on a.id=c.account_id
                where c.account_id=%s and c.store_id is not null""", (account_id,), one=True)


# ---- logs ----
def add_log(account_id: str, status: str, message: str,
            target_date: str | None = None, shift_id: str | None = None) -> None:
    q("""insert into run_logs (account_id, status, message, target_date, shift_id)
         values (%s,%s,%s,%s,%s)""",
      (account_id, status, message, target_date, shift_id), write=True)


def last_log_id(account_id: str) -> int:
    row = q("select coalesce(max(id), 0) as m from run_logs where account_id=%s", (account_id,), one=True)
    return int(row["m"]) if row else 0


def get_logs(account_id: str, limit: int = 50) -> list[dict]:
    return q("select * from run_logs where account_id=%s order by run_at desc limit %s",
             (account_id, limit))
