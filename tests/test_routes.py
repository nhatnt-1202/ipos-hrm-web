"""Test các thao tác (route) trả KẾT QUẢ THẬT qua toast. Không cần DB/iPOS: các phụ thuộc được giả lập.

    python -m unittest tests.test_routes -v
"""
import unittest
from datetime import datetime, timedelta
from unittest import mock

from fastapi.testclient import TestClient

from app import flash
from app.config import TZ
from app.ipos import IposError
from app.main import app

ACC = "acc-1"
FORM_OK = {"store_id": "s1", "target_week": "next", "lead_seconds": "90", "retry_window_seconds": "120",
           "retry_interval_ms": "400", "pick": ["0|a|Ca Sáng", "2|b|Ca Chiều"]}
WHEN = datetime(2026, 12, 6, 23, 58, 30, tzinfo=TZ)


class FakeClient:
    def __init__(self, stores=None, error=None):
        self.s, self.error = (stores if stores is not None else [{"id": "s1", "store_name": "Cửa hàng 1"}]), error

    def stores(self, working_only=False):
        if self.error:
            raise self.error
        return self.s


class Base(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app, follow_redirects=False)       # không chạy startup -> không cần DB
        self.db = mock.patch("app.main.db").start()
        self.sch = mock.patch("app.main.scheduler").start()
        mock.patch("app.main.current_account_id", return_value=ACC).start()
        self.cli = FakeClient()
        mock.patch("app.main._client_for", side_effect=lambda _id: self.cli).start()
        self.db.get_config.return_value = {"enabled": False, "store_id": "s1", "items": [{"weekday": 0, "shift_id": "a"}]}
        self.db.last_log_id.return_value = 41
        self.sch.next_fire_time.return_value = WHEN
        self.addCleanup(mock.patch.stopall)

    def result(self, path, data=None):
        r = self.client.post(path, data=data if data is not None else FORM_OK)
        self.assertEqual(r.status_code, 303, r.text[:200])
        self.assertEqual(r.headers["location"], "/dashboard")
        raw = r.headers["set-cookie"].split(";")[0].split("=", 1)[1]
        return flash.decode(raw)


class SaveConfig(Base):
    def test_thanh_cong(self):
        f = self.result("/save-config")
        self.assertEqual(f["t"], "ok")
        self.assertIn("2 ca", f["m"])
        self.db.save_config.assert_called_once()
        self.assertEqual(self.db.save_config.call_args.args[2], "Cửa hàng 1")   # lưu cả tên cửa hàng

    def test_chua_chon_cua_hang(self):
        f = self.result("/save-config", {**FORM_OK, "store_id": ""})
        self.assertEqual(f["t"], "err")
        self.assertIn("chọn cửa hàng", f["m"])
        self.db.save_config.assert_not_called()

    def test_cua_hang_khong_thuoc_noi_lam_viec(self):
        f = self.result("/save-config", {**FORM_OK, "store_id": "khac"})
        self.assertEqual(f["t"], "err")
        self.assertIn("không thuộc nơi bạn đang làm việc", f["m"])
        self.db.save_config.assert_not_called()                                   # không lưu âm thầm

    def test_so_khong_hop_le(self):
        f = self.result("/save-config", {**FORM_OK, "lead_seconds": "abc"})
        self.assertEqual(f["t"], "err")
        self.db.save_config.assert_not_called()

    def test_ipos_khong_tra_loi_van_luu_nhung_canh_bao(self):
        self.cli.error = IposError("hết thời gian")
        f = self.result("/save-config")
        self.assertEqual(f["t"], "warn")
        self.db.save_config.assert_called_once()

    def test_loi_db(self):
        self.db.save_config.side_effect = RuntimeError("boom")
        f = self.result("/save-config")
        self.assertEqual(f["t"], "err")
        self.assertNotIn("boom", f["m"])                                          # không lộ chi tiết nội bộ

    def test_dang_bat_thi_bao_gio_ban(self):
        self.db.get_config.return_value = {"enabled": True}
        f = self.result("/save-config")
        self.assertEqual(f["t"], "ok")
        self.assertIn("bắn lúc 23:58:30 06/12/2026", f["m"])
        self.sch.plan_account.assert_called_once_with(ACC)

    def test_dang_bat_nhung_loi_lap_lich(self):
        self.db.get_config.return_value = {"enabled": True}
        self.sch.plan_account.side_effect = RuntimeError("x")
        self.assertEqual(self.result("/save-config")["t"], "warn")

    def test_dang_bat_nhung_chua_co_gio_mo(self):
        self.db.get_config.return_value = {"enabled": True}
        self.sch.next_fire_time.return_value = None
        self.assertEqual(self.result("/save-config")["t"], "warn")


class AutoRegister(Base):
    def test_bat_tu_dong(self):
        f = self.result("/auto-register")
        self.assertEqual(f["t"], "ok")
        self.assertIn("Đã bật đăng ký tự động", f["m"])
        self.assertIn("2 ca", f["m"])
        self.assertIn("23:58:30 06/12/2026", f["m"])
        self.db.save_config.assert_called_once()
        self.db.set_enabled.assert_called_once_with(ACC, True)
        self.sch.plan_account.assert_called_once_with(ACC)

    def test_da_bat_thi_la_cap_nhat(self):
        self.db.get_config.return_value = {"enabled": True}
        self.assertIn("Đã cập nhật đăng ký tự động", self.result("/auto-register")["m"])

    def test_phai_co_it_nhat_mot_ca(self):
        f = self.result("/auto-register", {k: v for k, v in FORM_OK.items() if k != "pick"})
        self.assertEqual(f["t"], "err")
        self.db.set_enabled.assert_not_called()

    def test_chua_chon_cua_hang(self):
        f = self.result("/auto-register", {**FORM_OK, "store_id": ""})
        self.assertEqual(f["t"], "err")
        self.db.set_enabled.assert_not_called()

    def test_chua_co_gio_mo(self):
        self.sch.next_fire_time.return_value = None
        self.assertEqual(self.result("/auto-register")["t"], "warn")

    def test_loi_lap_lich(self):
        self.sch.plan_account.side_effect = RuntimeError("x")
        self.assertEqual(self.result("/auto-register")["t"], "warn")

    def test_loi_bat(self):
        self.db.set_enabled.side_effect = RuntimeError("x")
        self.assertEqual(self.result("/auto-register")["t"], "err")


class RegisterNow(Base):
    def setUp(self):
        super().setUp()
        self.db.get_config.return_value = {**self.db.get_config.return_value, "allow_register_now": True}

    def test_tinh_nang_tat_thi_tu_choi_va_khong_luu(self):
        self.db.get_config.return_value = {"enabled": False, "store_id": "s1", "items": [{"x": 1}]}   # mặc định: tắt
        f = self.result("/register-now")
        self.assertEqual(f["t"], "err")
        self.assertIn("Đăng ký ngay đang tắt", f["m"])
        self.db.save_config.assert_not_called()
        self.sch.sched.return_value.add_job.assert_not_called()

    def test_dang_ky_ngay_khong_can_bat_tu_dong(self):
        f = self.result("/register-now")
        self.assertEqual((f["t"], f["after"]), ("run", 41))                       # mốc nhật ký để trang theo dõi kết quả
        self.db.save_config.assert_called_once()
        self.db.set_enabled.assert_not_called()                                   # KHÔNG bật tự động
        job = self.sch.sched.return_value.add_job
        job.assert_called_once()
        self.assertEqual(job.call_args.kwargs["args"], [ACC, False, True])        # now_mode=True
        self.assertLess(job.call_args.kwargs["run_date"] - datetime.now(TZ), timedelta(seconds=5))

    def test_phai_co_it_nhat_mot_ca(self):
        f = self.result("/register-now", {k: v for k, v in FORM_OK.items() if k != "pick"})
        self.assertEqual(f["t"], "err")
        self.sch.sched.return_value.add_job.assert_not_called()

    def test_cua_hang_khong_hop_le(self):
        self.assertEqual(self.result("/register-now", {**FORM_OK, "store_id": "khac"})["t"], "err")
        self.sch.sched.return_value.add_job.assert_not_called()

    def test_khong_giao_duoc_viec(self):
        self.sch.sched.return_value.add_job.side_effect = RuntimeError("x")
        self.assertEqual(self.result("/register-now")["t"], "err")


class RunNowSaved(Base):
    def setUp(self):
        super().setUp()
        self.db.get_config.return_value = {**self.db.get_config.return_value, "allow_register_now": True}

    def test_tinh_nang_tat_thi_tu_choi(self):
        self.db.get_config.return_value = {"enabled": True, "store_id": "s1", "items": [{"x": 1}]}
        self.assertEqual(self.result("/run-now", {})["t"], "err")
        self.sch.sched.return_value.add_job.assert_not_called()

    def test_dang_ky_ca_da_luu(self):
        f = self.result("/run-now", {})
        self.assertEqual(f["t"], "run")
        self.sch.sched.return_value.add_job.assert_called_once()

    def test_chua_co_ca_da_luu(self):
        self.db.get_config.return_value = {"enabled": True, "store_id": "s1", "items": [], "allow_register_now": True}
        self.assertEqual(self.result("/run-now", {})["t"], "err")

    def test_khong_con_doi_bat_tu_dong(self):
        self.db.get_config.return_value = {"enabled": False, "store_id": "s1", "items": [{"weekday": 0, "shift_id": "a"}],
                                           "allow_register_now": True}
        self.assertEqual(self.result("/run-now", {})["t"], "run")


class Toggle(Base):
    def test_bat_thieu_cua_hang(self):
        self.db.get_config.return_value = {"enabled": False, "store_id": None, "items": [{"x": 1}]}
        f = self.result("/toggle", {})
        self.assertEqual(f["t"], "err")
        self.db.set_enabled.assert_not_called()

    def test_bat_thieu_ca(self):
        self.db.get_config.return_value = {"enabled": False, "store_id": "s1", "items": []}
        self.assertEqual(self.result("/toggle", {})["t"], "err")
        self.db.set_enabled.assert_not_called()

    def test_bat_thanh_cong(self):
        f = self.result("/toggle", {})
        self.assertEqual(f["t"], "ok")
        self.assertIn("23:58:30 06/12/2026", f["m"])
        self.db.set_enabled.assert_called_once_with(ACC, True)

    def test_tat(self):
        self.db.get_config.return_value = {"enabled": True, "store_id": "s1", "items": []}
        f = self.result("/toggle", {})
        self.assertEqual((f["t"], f["m"]), ("ok", "Đã tắt tự động"))
        self.db.set_enabled.assert_called_once_with(ACC, False)
        self.sch.unplan_account.assert_called_once_with(ACC)

    def test_tat_van_ok_du_huy_lich_loi(self):
        self.db.get_config.return_value = {"enabled": True, "store_id": "s1", "items": []}
        self.sch.unplan_account.side_effect = RuntimeError("x")
        self.assertEqual(self.result("/toggle", {})["t"], "ok")

    def test_bat_nhung_chua_co_gio_mo(self):
        self.sch.next_fire_time.return_value = None
        self.assertEqual(self.result("/toggle", {})["t"], "warn")


class ThisWeekGate(Base):
    def saved_week(self):
        return self.db.save_config.call_args.args[3]

    def test_tat_tuan_hien_tai_thi_luon_luu_tuan_ke_tiep(self):
        self.result("/auto-register", {**FORM_OK, "target_week": "this"})
        self.assertEqual(self.saved_week(), "next")

    def test_bat_tuan_hien_tai_thi_luu_dung_lua_chon(self):
        self.db.get_config.return_value = {**self.db.get_config.return_value, "allow_this_week": True}
        self.result("/auto-register", {**FORM_OK, "target_week": "this"})
        self.assertEqual(self.saved_week(), "this")


class SetFeatures(Base):
    def test_bat_ca_hai(self):
        f = self.result("/set-features", {"allow_register_now": ["0", "1"], "allow_this_week": ["0", "1"]})   # ô ẩn 0 + công tắc 1
        self.assertEqual(f["t"], "ok")
        self.db.set_features.assert_called_once_with(ACC, True, True)
        self.assertIn("Đăng ký ngay bật", f["m"])

    def test_tat_ca_hai(self):
        f = self.result("/set-features", {"allow_register_now": "0", "allow_this_week": "0"})
        self.db.set_features.assert_called_once_with(ACC, False, False)
        self.assertIn("Tuần hiện tại tắt", f["m"])

    def test_gia_tri_sai_hoac_thieu(self):
        for data in ({}, {"allow_register_now": "1"}, {"allow_register_now": "x", "allow_this_week": "0"}):
            self.db.set_features.reset_mock()
            self.assertEqual(self.result("/set-features", data)["t"], "err", data)
            self.db.set_features.assert_not_called()

    def test_dang_bat_tu_dong_thi_lap_lich_lai(self):
        self.db.get_config.return_value = {"enabled": True}
        self.result("/set-features", {"allow_register_now": "0", "allow_this_week": "0"})
        self.sch.plan_account.assert_called_once_with(ACC)

    def test_loi_db(self):
        self.db.set_features.side_effect = RuntimeError("boom")
        self.assertEqual(self.result("/set-features", {"allow_register_now": "0", "allow_this_week": "0"})["t"], "err")


class SetApproval(Base):
    def test_can_duyet(self):
        f = self.result("/set-approval", {"requires_approval": "1"})
        self.assertEqual(f["t"], "ok")
        self.assertIn("cần quản lý duyệt", f["m"])
        self.db.set_requires_approval.assert_called_once_with(ACC, True)

    def test_khong_can_duyet(self):
        f = self.result("/set-approval", {"requires_approval": "0"})
        self.assertEqual(f["t"], "ok")
        self.assertIn("không cần duyệt", f["m"])
        self.db.set_requires_approval.assert_called_once_with(ACC, False)

    def test_gia_tri_khong_hop_le(self):
        for bad in ("", "2", "true", "yes", None):
            data = {} if bad is None else {"requires_approval": bad}
            self.db.set_requires_approval.reset_mock()
            self.assertEqual(self.result("/set-approval", data)["t"], "err", bad)
            self.db.set_requires_approval.assert_not_called()

    def test_loi_db(self):
        self.db.set_requires_approval.side_effect = RuntimeError("boom")
        f = self.result("/set-approval", {"requires_approval": "0"})
        self.assertEqual(f["t"], "err")
        self.assertNotIn("boom", f["m"])

    def test_bo_ban_luu_tam_cua_dung_tai_khoan(self):
        from app.main import _ov_cache
        _ov_cache[(ACC, "s1")] = (0, {"x": 1})
        _ov_cache[(ACC, "")] = (0, {"x": 2})
        _ov_cache[("nguoi-khac", "s1")] = (0, {"x": 3})
        self.addCleanup(_ov_cache.clear)
        self.result("/set-approval", {"requires_approval": "0"})
        self.assertNotIn((ACC, "s1"), _ov_cache)
        self.assertNotIn((ACC, ""), _ov_cache)
        self.assertIn(("nguoi-khac", "s1"), _ov_cache)                                  # không đụng tài khoản khác


class Auth(unittest.TestCase):
    def test_chua_dang_nhap_thi_ve_trang_dang_nhap(self):
        c = TestClient(app, follow_redirects=False)
        for path in ("/save-config", "/auto-register", "/register-now", "/run-now", "/toggle", "/set-approval", "/set-features"):
            r = c.post(path, data=FORM_OK)
            self.assertEqual((r.status_code, r.headers["location"]), (302, "/login"), path)


if __name__ == "__main__":
    unittest.main()
