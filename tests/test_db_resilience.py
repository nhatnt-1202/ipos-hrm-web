"""Sự cố 12/2026: Neon cắt kết nối nhàn rỗi -> planner và job bắn ca lỗi
"SSL connection has been closed unexpectedly" suốt nhiều ngày, lỡ giờ mở đăng ký mà Nhật ký trống.

    python -m unittest tests.test_db_resilience -v

Phần lớn giả lập DB/iPOS. Test cuối dùng Postgres thật (cắt kết nối bằng pg_terminate_backend), chỉ chạy khi
có biến TEST_DATABASE_URL, ví dụ: TEST_DATABASE_URL=postgresql://postgres:test@127.0.0.1:55432/ipos
"""
import os
import unittest
from datetime import datetime, timedelta
from unittest import mock

import psycopg

from app import db as D
from app import scheduler as S
from app.config import TZ

ACC = "acc-1"
ITEMS = [{"weekday": 0, "shift_id": "A", "shift_name": "Ca A"}]
DEAD = psycopg.OperationalError("consuming input failed: SSL connection has been closed unexpectedly")


def row(**over):
    base = {"account_id": ACC, "hrm_username": "u", "hrm_password_enc": "x", "store_id": "s1", "items": ITEMS,
            "target_week": "next", "retry_window_seconds": 0, "retry_interval_ms": 1, "lead_seconds": 90,
            "enabled": True}
    return {**base, **over}


class Query(unittest.TestCase):
    def test_ket_noi_chet_thi_thu_lai_mot_lan(self):
        with mock.patch.object(D, "_q_once", side_effect=[DEAD, [{"x": 1}]]) as once:
            self.assertEqual(D.q("select 1"), [{"x": 1}])
        self.assertEqual(once.call_count, 2)

    def test_loi_hai_lan_thi_bao_loi(self):
        with mock.patch.object(D, "_q_once", side_effect=[DEAD, DEAD]):
            with self.assertRaises(psycopg.OperationalError):
                D.q("select 1")

    def test_loi_sql_khong_thu_lai(self):
        with mock.patch.object(D, "_q_once", side_effect=psycopg.errors.UndefinedTable("x")) as once:
            with self.assertRaises(psycopg.errors.UndefinedTable):
                D.q("select * from khong_co")
        self.assertEqual(once.call_count, 1)

    def test_pool_kiem_tra_ket_noi_truoc_khi_dua_ra(self):
        with mock.patch.object(D, "_pool", None), mock.patch.object(D, "DATABASE_URL", "postgresql://x"), \
                mock.patch.object(D, "ConnectionPool") as CP:
            D.pool()
        self.assertIs(CP.call_args.kwargs["check"], CP.check_connection)


class Planner(unittest.TestCase):
    def setUp(self):
        self.db = mock.patch("app.scheduler.db").start()
        self.sched = mock.MagicMock()
        mock.patch("app.scheduler._sched", self.sched).start()
        self.addCleanup(mock.patch.stopall)

    def jobs(self):
        return {c.kwargs["id"]: c for c in self.sched.add_job.call_args_list}

    def test_db_loi_thi_thu_lai_sau_mot_phut_khong_cho_3_gio(self):
        self.db.enabled_configs.side_effect = DEAD
        S.plan_all(catchup=True)
        job = self.jobs()["planner-retry"]
        self.assertIs(job.args[0], S.plan_all)
        self.assertEqual(job.kwargs["kwargs"], {"catchup": True})
        delay = (job.kwargs["run_date"] - datetime.now(TZ)).total_seconds()
        self.assertTrue(0 < delay <= S.PLAN_RETRY_S)

    def test_mot_tai_khoan_loi_thi_hen_thu_lai_rieng(self):
        self.db.enabled_configs.return_value = [row()]
        with mock.patch("app.scheduler._plan_one", side_effect=RuntimeError("iPOS lỗi")):
            S.plan_all(catchup=True)
        job = self.jobs()[f"plan-retry-{ACC}"]
        self.assertIs(job.args[0], S._replan)
        self.assertEqual(job.kwargs["kwargs"], {"account_id": ACC, "catchup": True})

    def test_hen_ban_kem_ban_chup_cau_hinh(self):
        store = {"is_register_work_schedule": True, "type": "WEEKLY", "open_register": 1,
                 "time_open_register": "00:00"}
        with mock.patch("app.scheduler.IposClient") as C, mock.patch("app.scheduler.decrypt", return_value="pw"):
            C.return_value.store_config.return_value = store
            S._plan_one(row())
        job = self.jobs()[f"fire-{ACC}"]
        self.assertEqual(job.kwargs["kwargs"]["snapshot"]["store_id"], "s1")


class FireWhenDbDown(unittest.TestCase):
    """Đúng tình huống thật: tới giờ bắn mà DB không đọc được."""

    def setUp(self):
        self.db = mock.patch("app.scheduler.db").start()
        self.db.enabled_configs.side_effect = DEAD
        self.db.config_row.side_effect = DEAD
        self.db.add_log.side_effect = DEAD                     # ghi nhật ký cũng lỗi
        self.sched = mock.MagicMock()
        mock.patch("app.scheduler._sched", self.sched).start()
        self.cli = mock.MagicMock()
        self.cli.clone.return_value = self.cli                 # grab() tách client theo từng ca
        mock.patch("app.scheduler.IposClient", return_value=self.cli).start()
        mock.patch("app.scheduler.decrypt", return_value="pw").start()
        mock.patch("app.scheduler.time.sleep").start()
        self.plan = mock.patch("app.scheduler._plan_one").start()
        self.addCleanup(mock.patch.stopall)

    def test_van_dang_ky_bang_ban_chup_va_hen_tuan_sau(self):
        with self.assertLogs("scheduler", "WARNING") as logs:
            S.fire(ACC, False, snapshot=row())
        self.cli.register_shift.assert_called_once()           # vẫn bắn được ca
        self.plan.assert_called_once()                         # và hẹn lần mở kế tiếp
        self.assertTrue(any("Đăng ký OK" in m for m in logs.output))   # nhật ký rơi xuống log tiến trình
        self.assertNotIn(ACC, S._running)

    def test_khong_co_ban_chup_thi_khong_nem_loi_va_hen_thu_lai(self):
        S.fire(ACC, False)                                     # trước đây: ném OperationalError, mất lịch luôn
        self.cli.register_shift.assert_not_called()
        ids = [c.kwargs["id"] for c in self.sched.add_job.call_args_list]
        self.assertIn(f"plan-retry-{ACC}", ids)

    def test_dang_ky_ngay_khong_dung_ban_chup(self):
        S.fire(ACC, False, True, snapshot=row())               # 'ngay' phải theo cấu hình hiện tại, không đoán
        self.cli.register_shift.assert_not_called()


@unittest.skipUnless(os.environ.get("TEST_DATABASE_URL"), "cần TEST_DATABASE_URL (Postgres thật)")
class RealPostgres(unittest.TestCase):
    def test_server_cat_ket_noi_nhan_roi_van_truy_van_duoc(self):
        url = os.environ["TEST_DATABASE_URL"]
        with mock.patch.object(D, "DATABASE_URL", url), mock.patch.object(D, "_pool", None):
            p = D.pool()
            p.wait(timeout=10)
            self.addCleanup(p.close)
            pid = D.q("select pg_backend_pid() as pid", one=True)["pid"]
            with psycopg.connect(url, autocommit=True) as admin:   # giống Neon tắt compute: cắt kết nối đang rảnh
                admin.execute("select pg_terminate_backend(%s)", (pid,))
            self.assertEqual(D.q("select 1 as ok", one=True)["ok"], 1)
            self.assertNotEqual(D.q("select pg_backend_pid() as pid", one=True)["pid"], pid)


if __name__ == "__main__":
    unittest.main()
