"""Test logic tổng hợp thông tin iPOS (app/overview.py). Chạy từ thư mục gốc:

    python -m unittest tests.test_overview -v

Không cần mạng/DB: dùng dữ liệu mẫu có cấu trúc giống phản hồi thật của iPOS.
"""
import json
import unittest
from datetime import date, datetime

from app import overview as ov
from app.config import TZ

ME = "emp-me"


def at(y, m, d, hh=0, mm=0, ss=0):
    return datetime(y, m, d, hh, mm, ss, tzinfo=TZ)


# Cấu hình cửa hàng: mở Thứ 2 00:00, kỳ hiện tại 30/11 -> 06/12 (đăng ký cho tuần 07/12)
STORE_MON = {"type": "WEEKLY", "open_register": 0, "time_open_register": "00:00", "time_close_register": "23:59",
             "date_open_check": "2026-11-30", "date_close_check": "2026-12-06", "pre_registration_period": 1}
# Mở Thứ 5, kỳ sắp tới 03/12 -> 06/12
STORE_THU = {**STORE_MON, "open_register": 3, "date_open_check": "2026-12-03"}


def shift_item(name="Ca Sang", mx=10, regs=(), viewable=True, sid="s1"):
    return {"shift_data": {"id": sid, "name": name, "time_start": "08:00", "time_end": "12:00"},
            "max_employee_shift": mx, "is_view_number_employee_work_schedule": viewable,
            "register_employee_shift": [dict(r) for r in regs], "my_removed": None}


def person(pid, status="PENDING"):
    # đồng nghiệp có đủ thông tin riêng tư như iPOS trả về thật
    return {"id": pid, "full_name": "Người Khác", "phone": "0900000000", "avatar": "https://x/y.png",
            "updated_name": "Ai Đó", "status": status}


class WindowInfo(unittest.TestCase):
    def test_ky_dang_mo_va_lan_mo_ke_tiep(self):
        w = ov.window_info(STORE_MON, at(2026, 11, 30, 15, 30))
        self.assertTrue(w["window"]["is_open"])
        self.assertEqual(w["next_open"], "2026-12-07T00:00:00+07:00")           # tuần sau, không phải 30/11 đã qua
        self.assertEqual(w["window"]["close"], "2026-12-06T23:59:59+07:00")
        self.assertEqual(w["rule"]["label"], "Mở Thứ 2 lúc 00:00 hằng tuần")
        self.assertEqual(w["slot_week"], {"start": "2026-12-07", "end": "2026-12-13"})

    def test_ky_sap_toi_chua_mo(self):
        w = ov.window_info(STORE_THU, at(2026, 11, 30, 15, 30))
        self.assertFalse(w["window"]["is_open"])
        self.assertFalse(w["registrable"])
        self.assertEqual(w["next_open"], "2026-12-03T00:00:00+07:00")
        self.assertEqual(w["slot_week"]["start"], "2026-12-07")                  # tuần sau tuần chứa ngày mở

    def test_sau_khi_dong_ky(self):
        w = ov.window_info(STORE_MON, at(2026, 12, 7, 0, 0, 30))                 # cấu hình cũ chưa kịp chuyển kỳ
        self.assertFalse(w["window"]["is_open"])
        self.assertEqual(w["next_open"], "2026-12-14T00:00:00+07:00")

    def test_pre_registration_period(self):
        for ahead, want in ((0, "2026-11-30"), (1, "2026-12-07"), (2, "2026-12-14")):
            w = ov.window_info({**STORE_MON, "pre_registration_period": ahead}, at(2026, 11, 30, 10))
            self.assertEqual(w["slot_week"]["start"], want)

    def test_thieu_du_lieu_khong_loi(self):
        self.assertIsNone(ov.window_info({}, at(2026, 11, 30))["next_open"])
        w = ov.window_info({"type": "DAILY"}, at(2026, 11, 30))
        self.assertIsNone(w["rule"])
        self.assertIsNone(w["window"])


class Slots(unittest.TestCase):
    def test_dem_so_cho_va_nhan_ra_ca_cua_minh(self):
        s = ov.slots_from_day({"results": [shift_item(regs=[person(ME), person("a")])]}, ME)[0]
        self.assertEqual((s["max"], s["registered"], s["left"]), (10, 2, 8))
        self.assertTrue(s["mine"])
        self.assertEqual(s["mine_status"]["label"], "Chờ duyệt")

    def test_ca_day(self):
        s = ov.slots_from_day({"results": [shift_item(mx=2, regs=[person("a"), person("b")])]}, ME)[0]
        self.assertEqual(s["left"], 0)
        self.assertFalse(s["mine"])

    def test_vuot_suc_chua_khong_am(self):
        s = ov.slots_from_day({"results": [shift_item(mx=1, regs=[person("a"), person("b")])]}, ME)[0]
        self.assertEqual(s["left"], 0)

    def test_khong_gioi_han(self):
        for mx in (0, None):
            s = ov.slots_from_day({"results": [shift_item(mx=mx, regs=[person("a")])]}, ME)[0]
            self.assertIsNone(s["max"])
            self.assertIsNone(s["left"])
            self.assertEqual(s["registered"], 1)

    def test_khong_co_quyen_xem_so_luong(self):
        s = ov.slots_from_day({"results": [shift_item(regs=[person("a")], viewable=False)]}, ME)[0]
        self.assertIsNone(s["registered"])
        self.assertIsNone(s["left"])

    def test_khong_lo_thong_tin_dong_nghiep(self):
        out = ov.slots_from_day({"results": [shift_item(regs=[person("a"), person(ME)])]}, ME)
        raw = json.dumps(out, ensure_ascii=False)
        for secret in ("Người Khác", "0900000000", "avatar", "full_name", "phone", "Ai Đó"):
            self.assertNotIn(secret, raw)

    def test_bo_qua_muc_khong_co_id(self):
        self.assertEqual(ov.slots_from_day({"results": [{"shift_data": {}}, {}]}, ME), [])
        self.assertEqual(ov.slots_from_day({}, ME), [])


class Registrations(unittest.TestCase):
    ROWS = [
        {"date": "2026-12-08", "status": "PENDING", "shift_data": {"name": "Ca Chieu", "time_start": "13:00", "time_end": "17:00"}},
        {"date": "2026-12-07", "status": "PENDING", "shift_data": {"name": "Ca Sang", "time_start": "08:00", "time_end": "12:00"}},
        {"date": "2026-12-07", "status": "PENDING", "shift_data": {"name": "Ca Som", "time_start": "05:00", "time_end": "08:00"}},
        {"date": "2026-12-09", "status": "APPROVED", "shift_data": {"name": "Ca Toi", "time_start": "18:00", "time_end": "22:00"}},
        {"date": "2026-12-10", "status": "SOMETHING_NEW", "shift_data": {"name": "Ca X", "time_start": "09:00", "time_end": "10:00"}},
        {"date": "khong-phai-ngay", "status": "PENDING", "shift_data": {}},
    ]

    def test_sap_xep_theo_ngay_roi_gio(self):
        r = ov.registrations(self.ROWS)
        self.assertEqual([i["shift"] for i in r["items"]][:3], ["Ca Som", "Ca Sang", "Ca Chieu"])

    def test_dem_theo_trang_thai_va_bo_ngay_hong(self):
        r = ov.registrations(self.ROWS)
        self.assertEqual(r["total"], 5)
        self.assertEqual(r["counts"], {"PENDING": 3, "APPROVED": 1, "SOMETHING_NEW": 1})

    def test_trang_thai_la_hien_ten_goc(self):
        item = [i for i in ov.registrations(self.ROWS)["items"] if i["shift"] == "Ca X"][0]
        self.assertEqual(item["status"]["label"], "Something_New")
        self.assertEqual(item["status"]["tone"], "off")

    def test_thu_trong_tuan(self):
        item = ov.registrations(self.ROWS)["items"][0]
        self.assertEqual(item["weekday"], date(2026, 12, 7).weekday())            # 0 = Thứ 2


class Notifications(unittest.TestCase):
    def test_sap_xep_bo_html(self):
        rows = [{"title": f"T{i}", "content": "<b>Xin</b> chào", "created_at": 1796000000 + i, "is_read": i % 2, "type": "X"} for i in range(12)]
        n = ov.notifications(rows)
        self.assertEqual(len(n["items"]), 12)
        self.assertEqual(n["items"][0]["title"], "T11")                           # mới nhất trước
        self.assertEqual(n["items"][0]["content"], "Xin chào")
        self.assertIsInstance(n["items"][0]["is_read"], bool)

    def test_khong_con_dem_chua_doc(self):
        n = ov.notifications([{"title": "A", "is_read": 0}])
        self.assertNotIn("unread", n)

    def test_gioi_han_so_luong(self):
        rows = [{"title": f"T{i}", "created_at": i} for i in range(ov.NOTIFICATION_LIMIT + 20)]
        n = ov.notifications(rows)
        self.assertEqual(len(n["items"]), ov.NOTIFICATION_LIMIT)
        self.assertEqual(n["items"][0]["title"], f"T{ov.NOTIFICATION_LIMIT + 19}")

    def test_thieu_truong(self):
        n = ov.notifications([{"title": None, "content": None}])
        self.assertEqual(n["items"][0]["title"], "")
        self.assertIsNone(n["items"][0]["created_at"])


class Profile(unittest.TestCase):
    def test_nhan_vien(self):
        me = {"account_info": {"first_name": "Nguyễn", "last_name": "Nhất", "email": "a@b.c", "phone": "0900", "dob": "2000-01-01"},
              "employee_info": {"role_id": "STAFF", "type_id": "FULLTIME", "status": "WORKING", "join_date": "2026-11-30"}}
        p = ov.profile(me, {"name": "CH Test Auto"})
        self.assertEqual((p["name"], p["role"], p["type"], p["company"]), ("Nguyễn Nhất", "Nhân viên", "Toàn thời gian", "CH Test Auto"))
        self.assertNotIn("phone", p)
        self.assertNotIn("dob", p)

    def test_vai_tro_la_hien_gia_tri_goc(self):
        p = ov.profile({"employee_info": {"role_id": "SUPERVISOR"}}, {})
        self.assertEqual(p["role"], "SUPERVISOR")


class Build(unittest.TestCase):
    class FakeClient:
        employee_id = ME

        def __init__(self, fail=()):
            self.fail = set(fail)

        def _maybe(self, name, value):
            if name in self.fail:
                raise RuntimeError("giả lập lỗi " + name)
            return value

        def me(self): return self._maybe("me", {"account_info": {"first_name": "A"}, "employee_info": {"role_id": "STAFF"}})
        def company(self): return {"name": "Cty"}
        def notifications(self): return self._maybe("notifications", [])
        def registered(self): return self._maybe("registered", [])
        def store_config(self, store_id): return STORE_MON
        def register_config_by_day(self, d): return self._maybe("slots", {"results": [shift_item(regs=[person(ME)])]})

    def test_day_du(self):
        d = ov.build(self.FakeClient(), {"store_id": "s1"}, at(2026, 11, 30, 15))
        self.assertEqual(d["errors"], {})
        self.assertEqual(sorted(d["slots"]["days"]), [str(i) for i in range(7)])
        self.assertEqual(d["slots"]["days"]["0"]["date"], "2026-12-07")
        self.assertTrue(d["window"]["window"]["is_open"])

    def test_loi_mot_phan_khong_lam_hong_phan_khac(self):
        d = ov.build(self.FakeClient(fail={"notifications"}), {"store_id": "s1"}, at(2026, 11, 30, 15))
        self.assertIn("notifications", d["errors"])
        self.assertEqual(d["notifications"]["items"], [])
        self.assertTrue(d["window"]["window"]["is_open"])                          # phần khác vẫn đủ
        self.assertEqual(d["profile"]["role"], "Nhân viên")

    def test_chua_chon_cua_hang(self):
        d = ov.build(self.FakeClient(), {}, at(2026, 11, 30, 15))
        self.assertIsNone(d["window"]["next_open"])
        self.assertEqual(d["slots"]["start"], "2026-12-07")                        # dự phòng: tuần sau


class Endpoint(unittest.TestCase):
    def test_can_dang_nhap(self):
        from fastapi.testclient import TestClient
        from app.main import app
        r = TestClient(app).get("/api/overview")                                  # không chạy startup -> không cần DB
        self.assertEqual(r.status_code, 401)


if __name__ == "__main__":
    unittest.main()
