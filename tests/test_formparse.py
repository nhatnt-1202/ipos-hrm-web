"""Test kiểm tra form cấu hình. Chạy: python -m unittest tests.test_formparse -v"""
import unittest

from app.formparse import parse_config


class F(dict):
    """Giống dữ liệu form của Starlette: get() + getlist()."""

    def __init__(self, picks=(), **kw):
        super().__init__(kw)
        self._picks = list(picks)

    def getlist(self, name):
        return self._picks if name == "pick" else ([self[name]] if name in self else [])


OK = dict(store_id="s1", target_week="next", lead_seconds="90", retry_window_seconds="120", retry_interval_ms="400")


class Parse(unittest.TestCase):
    def test_hop_le(self):
        v, err = parse_config(F(["0|a|Ca Sáng", "2|b|Ca Chiều"], **OK))
        self.assertIsNone(err)
        self.assertEqual((v["store_id"], v["target_week"], v["lead_seconds"]), ("s1", "next", 90))
        self.assertEqual(v["items"], [{"weekday": 0, "shift_id": "a", "shift_name": "Ca Sáng"},
                                      {"weekday": 2, "shift_id": "b", "shift_name": "Ca Chiều"}])

    def test_thieu_gia_tri_thi_dung_mac_dinh(self):
        v, err = parse_config(F())
        self.assertIsNone(err)
        self.assertEqual((v["lead_seconds"], v["retry_window_seconds"], v["retry_interval_ms"]), (90, 120, 400))
        self.assertIsNone(v["store_id"])
        self.assertEqual(v["items"], [])

    def test_so_khong_hop_le(self):
        for field, bad in (("lead_seconds", "abc"), ("retry_window_seconds", "1.5"), ("retry_interval_ms", "x")):
            v, err = parse_config(F(**{**OK, field: bad}))
            self.assertIsNone(v)
            self.assertIn("phải là số nguyên", err)

    def test_ngoai_khoang(self):
        for field, bad in (("lead_seconds", "5"), ("lead_seconds", "601"), ("retry_window_seconds", "4"),
                           ("retry_interval_ms", "99"), ("retry_interval_ms", "5001"), ("lead_seconds", "-1")):
            v, err = parse_config(F(**{**OK, field: bad}))
            self.assertIsNone(v, (field, bad))
            self.assertIn("phải từ", err)

    def test_bien(self):
        for field, val in (("lead_seconds", "10"), ("lead_seconds", "600"), ("retry_interval_ms", "100"), ("retry_interval_ms", "5000")):
            v, err = parse_config(F(**{**OK, field: val}))
            self.assertIsNone(err, (field, val))

    def test_tuan_la_bi_dua_ve_next(self):
        self.assertEqual(parse_config(F(**{**OK, "target_week": "evil"}))[0]["target_week"], "next")
        self.assertEqual(parse_config(F(**{**OK, "target_week": "this"}))[0]["target_week"], "this")

    def test_ca_khong_hop_le_bi_bo_qua_khong_gay_loi(self):
        picks = ["9|a|x", "-1|a|x", "x|a|x", "1||x", "chi-mot-phan", "3|ok|Ca ổn", "3|ok|Ca ổn"]   # sai thứ, thiếu id, trùng
        v, err = parse_config(F(picks, **OK))
        self.assertIsNone(err)
        self.assertEqual(v["items"], [{"weekday": 3, "shift_id": "ok", "shift_name": "Ca ổn"}])

    def test_ten_ca_chua_dau_gach_dung(self):
        v, _ = parse_config(F(["1|id|Ca A | B"], **OK))
        self.assertEqual(v["items"][0]["shift_name"], "Ca A | B")

    def test_khoang_trang_cua_hang(self):
        self.assertIsNone(parse_config(F(**{**OK, "store_id": "   "}))[0]["store_id"])


if __name__ == "__main__":
    unittest.main()
