"""Test chế độ nhanh của /dashboard (làm mới dữ liệu khi đổi tab) và thứ tự include.

    python -m unittest tests.test_dashboard_fast -v
"""
import unittest
from datetime import datetime, timedelta
from unittest import mock

from fastapi.testclient import TestClient

from app import flash
from app.config import TZ
from app.main import _dash_cache, app

ACC = "acc-1"
STORES = [{"id": "s1", "store_name": "Cửa hàng 1"}]
GRID = {0: [{"shift_id": "a", "name": "Ca Sáng", "time_start": "08:00", "time_end": "12:00"}]}


class Base(unittest.TestCase):
    def setUp(self):
        _dash_cache.clear()
        self.client = TestClient(app, follow_redirects=False)
        self.db = mock.patch("app.main.db").start()
        self.sch = mock.patch("app.main.scheduler").start()
        mock.patch("app.main.current_account_id", return_value=ACC).start()
        self.load = mock.patch("app.main._load_from_ipos", return_value=(STORES, GRID, "")).start()
        self.db.get_account.return_value = {"full_name": "An", "hrm_username": "an@x.vn"}
        self.db.get_config.return_value = {"enabled": False, "store_id": "s1", "items": [{"weekday": 0, "shift_id": "a"}],
                                           "target_week": "next"}
        self.db.get_logs.return_value = []
        self.addCleanup(mock.patch.stopall)
        self.addCleanup(_dash_cache.clear)


class FastMode(Base):
    def test_ban_day_du_goi_ipos_va_luu_tam(self):
        r = self.client.get("/dashboard")
        self.assertEqual(r.status_code, 200)
        self.load.assert_called_once()
        self.assertIn(ACC, _dash_cache)

    def test_ban_nhanh_khong_goi_ipos_khi_da_co_ban_luu_tam(self):
        self.client.get("/dashboard")
        self.load.reset_mock()
        r = self.client.get("/dashboard?fast=1")
        self.assertEqual(r.status_code, 200)
        self.load.assert_not_called()                       # không gọi iPOS
        self.assertIn("Ca Sáng", r.text)                    # vẫn có tên ca từ bản lưu tạm (danh sách tuần ở Tổng quan)

    def test_ban_nhanh_chua_co_ban_luu_tam_thi_dung_day_du(self):
        r = self.client.get("/dashboard?fast=1")
        self.assertEqual(r.status_code, 200)
        self.load.assert_called_once()
        self.assertIn(ACC, _dash_cache)

    def test_khong_cache_trinh_duyet(self):
        self.assertEqual(self.client.get("/dashboard?fast=1").headers.get("cache-control"), "no-store")

    def test_du_lieu_db_luon_moi(self):
        self.client.get("/dashboard")
        self.db.get_config.return_value = {**self.db.get_config.return_value, "enabled": True}
        self.sch.sched.return_value.get_job.return_value = mock.Mock(next_run_time=datetime(2026, 12, 6, 23, 58, 30, tzinfo=TZ))
        self.db.get_logs.return_value = [{"run_at": datetime.now(), "status": "ok", "message": "Đăng ký OK: Ca Sáng"}]
        h = self.client.get("/dashboard?fast=1").text
        self.assertIn("Đang bật", h)
        self.assertIn("06/12/2026", h)                      # giờ bắn kế tiếp từ scheduler
        self.assertIn("Đăng ký OK: Ca Sáng", h)             # nhật ký mới từ DB

    def test_loi_ipos_o_ban_day_du_khong_bi_luu_tam(self):
        self.load.return_value = ([], {}, "Không tải được dữ liệu từ iPOS: x")
        self.client.get("/dashboard")
        self.assertNotIn(ACC, _dash_cache)

    def test_chua_dang_nhap(self):
        with mock.patch("app.main.current_account_id", return_value=None):
            r = self.client.get("/dashboard?fast=1")
        self.assertEqual((r.status_code, r.headers["location"]), (302, "/login"))


class FlashNotConsumed(Base):
    def test_ban_nhanh_khong_an_mat_toast_cua_lan_tai_trang(self):
        ck = {flash.COOKIE: flash.encode("ok", "Đã lưu")}
        r = self.client.get("/dashboard?fast=1", cookies=ck)
        self.assertNotIn('id="ipa-flash"', r.text)
        self.assertNotIn("set-cookie", r.headers)           # không xoá cookie

    def test_ban_day_du_van_hien_va_xoa_toast(self):
        ck = {flash.COOKIE: flash.encode("ok", "Đã lưu")}
        r = self.client.get("/dashboard", cookies=ck)
        self.assertIn('id="ipa-flash"', r.text)
        self.assertIn(flash.COOKIE, r.headers["set-cookie"])


class Wiring(Base):
    def test_trang_nhung_dung_cac_phan_lam_moi(self):
        h = self.client.get("/dashboard").text
        self.assertIn("/dashboard?fast=1", h)               # script làm mới
        self.assertIn("window.ipaOverview", h)               # overview lộ API cho refresh
        self.assertLess(h.index("window.ipaOverview = {"), h.index("function refresh()"))   # overview chạy trước refresh
        self.assertIn('data-injected', h)


if __name__ == "__main__":
    unittest.main()
