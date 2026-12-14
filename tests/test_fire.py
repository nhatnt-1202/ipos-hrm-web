"""Test logic đăng ký của scheduler.fire (Đăng ký ngay / tự động). Giả lập DB và iPOS.

    python -m unittest tests.test_fire -v
"""
import unittest
from unittest import mock

from app import scheduler as S
from app.ipos import IposError

ACC = "acc-1"
ITEMS = [{"weekday": 0, "shift_id": "A", "shift_name": "Ca A"}, {"weekday": 1, "shift_id": "B", "shift_name": "Ca B"}]


def row(**over):
    base = {"account_id": ACC, "hrm_username": "u", "hrm_password_enc": "x", "store_id": "s1", "items": ITEMS,
            "target_week": "next", "retry_window_seconds": 0, "retry_interval_ms": 1, "lead_seconds": 90, "enabled": True}
    return {**base, **over}


class FakeIpos:
    fail: dict = {}            # shift_id -> thông báo lỗi
    calls: list = []

    def login(self, *a): pass
    def store_config(self, sid): return {}

    def register_shift(self, shift_id, date_in, store_id):
        FakeIpos.calls.append(shift_id)
        if shift_id in FakeIpos.fail:
            raise IposError(FakeIpos.fail[shift_id])


class Fire(unittest.TestCase):
    def setUp(self):
        FakeIpos.fail, FakeIpos.calls = {}, []
        self.logs = []
        self.db = mock.patch("app.scheduler.db").start()
        self.db.add_log.side_effect = lambda acc, status, msg, d=None, sid=None: self.logs.append((status, msg))
        mock.patch("app.scheduler.IposClient", FakeIpos).start()
        mock.patch("app.scheduler.decrypt", return_value="pw").start()
        self.plan = mock.patch("app.scheduler._plan_one").start()
        mock.patch("app.scheduler.time.sleep").start()
        self.addCleanup(mock.patch.stopall)

    def use(self, **over):
        self.db.config_row.return_value = row(**over)
        self.db.enabled_configs.return_value = [row(**over)] if over.get("enabled", True) else []

    def msgs(self, status=None):
        return [m for s, m in self.logs if status is None or s == status]

    def test_dang_ky_ngay_chi_thu_mot_luot(self):
        self.use(retry_window_seconds=120)                       # cửa sổ thử lại dài vẫn KHÔNG được dùng cho 'ngay'
        FakeIpos.fail = {"B": "Chi nhánh chưa mở đăng ký"}
        S.fire(ACC, False, True)
        self.assertEqual(FakeIpos.calls, ["A", "B"])             # mỗi ca đúng 1 lần, không lặp lại
        self.assertIn("Xong: 1/2 ca.", self.msgs("info"))

    def test_dang_ky_ngay_chay_ca_khi_tu_dong_tat(self):
        self.use(enabled=False)
        S.fire(ACC, False, True)
        self.assertEqual(FakeIpos.calls, ["A", "B"])
        self.assertIn("Xong: 2/2 ca.", self.msgs("info"))
        self.plan.assert_not_called()                            # tắt tự động -> không đặt lịch lần sau

    def test_tu_dong_tat_thi_khong_chay(self):
        self.use(enabled=False)
        S.fire(ACC, False)                                       # không phải chế độ 'ngay'
        self.assertEqual(FakeIpos.calls, [])

    def test_dang_ky_ngay_khi_dang_bat_thi_van_dat_lich_lan_sau(self):
        self.use(enabled=True)
        S.fire(ACC, False, True)
        self.plan.assert_called_once()

    def test_ly_do_loi_dung_cho_tung_ca(self):
        self.use()
        FakeIpos.fail = {"A": "Trùng giờ", "B": "Hết chỗ"}
        S.fire(ACC, False, True)
        errs = self.msgs("error")
        self.assertEqual(len(errs), 2)
        self.assertTrue(any("Ca A" in m and "Trùng giờ" in m and "Hết chỗ" not in m for m in errs), errs)
        self.assertTrue(any("Ca B" in m and "Hết chỗ" in m and "Trùng giờ" not in m for m in errs), errs)
        self.assertIn("Xong: 0/2 ca.", self.msgs("info"))

    def test_luon_thu_it_nhat_mot_luot_ke_ca_khi_cua_so_thu_lai_bang_0(self):
        self.use(retry_window_seconds=0)
        S.fire(ACC, False)
        self.assertEqual(FakeIpos.calls, ["A", "B"])

    def test_tu_dong_van_thu_lai_trong_cua_so(self):
        self.use(retry_window_seconds=30, retry_interval_ms=1)
        FakeIpos.fail = {"B": "Thời gian đăng kí lịch làm việc là ..."}
        orig = FakeIpos.register_shift

        def flaky(this, shift_id, date_in, store_id):   # B bị từ chối 2 lần rồi được nhận
            if shift_id == "B" and FakeIpos.calls.count("B") >= 2:
                FakeIpos.fail = {}
            return orig(this, shift_id, date_in, store_id)
        with mock.patch.object(FakeIpos, "register_shift", flaky):
            S.fire(ACC, False)
        self.assertEqual(FakeIpos.calls.count("B"), 3)
        self.assertEqual(FakeIpos.calls.count("A"), 1)                                    # ca đã xong không bị gửi lại
        self.assertIn("Xong: 2/2 ca.", self.msgs("info"))

    def test_dang_nhap_loi(self):
        self.use()
        with mock.patch.object(FakeIpos, "login", side_effect=IposError("sai mật khẩu")):
            S.fire(ACC, False, True)
        self.assertEqual(FakeIpos.calls, [])
        self.assertTrue(any(m.startswith("Đăng nhập lỗi") for m in self.msgs("error")))

    def test_khong_co_ca(self):
        self.use(items=[])
        S.fire(ACC, False, True)
        self.assertIn("Không có ca nào trong lịch.", self.msgs("info"))
        self.assertEqual(FakeIpos.calls, [])

    def test_co_chay_duoc_giai_phong_ke_ca_khi_loi(self):
        self.use()
        with mock.patch.object(FakeIpos, "register_shift", side_effect=RuntimeError("boom")):
            S.fire(ACC, False, True)                             # lỗi bất ngờ: ghi nhật ký, không ném ra ngoài
        self.assertNotIn(ACC, S._running)
        self.assertTrue(any(m.startswith("Lỗi hệ thống khi đăng ký: RuntimeError") for m in self.msgs("error")))


if __name__ == "__main__":
    unittest.main()
