"""Test logic tổng hợp thông tin iPOS (app/overview.py). Chạy từ thư mục gốc:

    python -m unittest tests.test_overview -v

Không cần mạng/DB: dùng dữ liệu mẫu có cấu trúc giống phản hồi thật của iPOS.
"""
import json
import unittest
import unittest.mock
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


class RegistrationsOnlyMine(unittest.TestCase):
    """Quản lý/Chủ quán: iPOS trả cả ca của người khác -> chỉ giữ ca của chính mình."""
    ROWS = [
        {"date": "2026-12-07", "status": "PENDING", "employee_id": ME, "shift_data": {"name": "Cua toi"}},
        {"date": "2026-12-07", "status": "PENDING", "employee_id": "nguoi-khac", "shift_data": {"name": "Cua nguoi khac"}},
        {"date": "2026-12-08", "status": "APPROVED", "employee_data": {"id": ME}, "shift_data": {"name": "Cua toi 2"}},
        {"date": "2026-12-08", "status": "APPROVED", "employee_data": {"id": "nguoi-khac"}, "shift_data": {"name": "Khac 2"}},
        {"date": "2026-12-09", "status": "PENDING", "shift_data": {"name": "Khong ghi nguoi"}},
    ]

    def test_chi_giu_ca_cua_minh(self):
        r = ov.registrations(self.ROWS, True, ME)
        self.assertEqual([i["shift"] for i in r["items"]], ["Cua toi", "Cua toi 2", "Khong ghi nguoi"])
        self.assertEqual(r["total"], 3)

    def test_khong_biet_minh_la_ai_thi_giu_het(self):
        self.assertEqual(ov.registrations(self.ROWS, True, None)["total"], 5)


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

        def __init__(self, fail=(), regs=()):
            self.fail = set(fail)
            self.regs = list(regs)

        def _maybe(self, name, value):
            if name in self.fail:
                raise RuntimeError("giả lập lỗi " + name)
            return value

        def me(self): return self._maybe("me", {"account_info": {"first_name": "A"}, "employee_info": {"role_id": "STAFF"}})
        def company(self): return {"name": "Cty"}
        def notifications(self): return self._maybe("notifications", [])
        def registered(self): return self._maybe("registered", self.regs)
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


class WeekPlan(unittest.TestCase):
    """Tuần mà các ca đã chọn sẽ được đăng ký: 'Đăng ký ngay' (từ hôm nay) và tự động (từ ngày MỞ đăng ký)."""

    NOW = at(2026, 11, 30, 15)                      # Thứ 2 30/11
    OPEN = "2026-12-07T00:00:00+07:00"              # lần mở kế tiếp (Thứ 2 07/12)

    def test_tuan_ke_tiep(self):
        p = ov.week_plan({"target_week": "next"}, self.OPEN, self.NOW)
        self.assertEqual(p["now"], {"start": "2026-12-07", "end": "2026-12-13"})      # đăng ký ngay: tuần sau hôm nay
        self.assertEqual((p["auto"]["start"], p["auto"]["end"]), ("2026-12-14", "2026-12-20"))   # tự động: tuần sau tuần mở
        self.assertEqual(p["auto"]["open"], self.OPEN)

    def test_tuan_hien_tai_khi_tinh_nang_tat_thi_la_tuan_ke_tiep(self):
        p = ov.week_plan({"target_week": "this"}, self.OPEN, self.NOW)              # allow_this_week mặc định tắt
        self.assertEqual(p["target_week"], "next")
        self.assertEqual(p["now"]["start"], "2026-12-07")

    def test_tuan_hien_tai(self):
        p = ov.week_plan({"target_week": "this", "allow_this_week": True}, self.OPEN, self.NOW)
        self.assertEqual(p["now"], {"start": "2026-11-30", "end": "2026-12-06"})
        self.assertEqual(p["auto"]["start"], "2026-12-07")                              # tuần chứa ngày mở

    def test_mac_dinh_la_tuan_ke_tiep(self):
        for cfg in ({}, {"target_week": None}, {"target_week": "bậy"}):
            self.assertEqual(ov.week_plan(cfg, self.OPEN, self.NOW)["target_week"], "next")

    def test_chua_co_gio_mo_thi_khong_co_ke_hoach_tu_dong(self):
        p = ov.week_plan({"target_week": "next"}, None, self.NOW)
        self.assertIsNone(p["auto"])
        self.assertEqual(p["now"]["start"], "2026-12-07")

    def test_mo_thu_5_tuan_ke_tiep_la_tuan_sau_tuan_chua_ngay_mo(self):
        p = ov.week_plan({"target_week": "next"}, "2026-12-03T00:00:00+07:00", self.NOW)   # mở Thứ 5 03/12
        self.assertEqual(p["auto"]["start"], "2026-12-07")

    def test_chu_nhat_van_dung_tuan(self):
        p = ov.week_plan({"target_week": "next"}, self.OPEN, at(2026, 12, 6, 23, 59))       # Chủ nhật 06/12
        self.assertEqual(p["now"]["start"], "2026-12-07")

    def test_dung_chung_logic_voi_viec_dang_ky_that(self):
        from datetime import date
        from app import scheduler as S
        for tw in ("this", "next"):
            for ref in (date(2026, 11, 30), date(2026, 12, 6), date(2026, 12, 7), date(2026, 12, 13)):
                start = S.target_week_start(tw, ref)
                self.assertEqual(start.weekday(), 0)                                    # luôn là Thứ 2
        # target_dates (dùng khi đăng ký thật) phải ra đúng các ngày của tuần mà week_plan hiển thị
        with unittest.mock.patch("app.scheduler.datetime") as dt:
            dt.now.return_value = self.NOW
            days = S.target_dates([{"weekday": 0, "shift_id": "a"}, {"weekday": 6, "shift_id": "b"}], "next")
        self.assertEqual([d for _, _, d in days], ["2026-12-07", "2026-12-13"])

    def test_build_co_week_plan(self):
        d = ov.build(Build.FakeClient(), {"store_id": "s1", "target_week": "next"}, self.NOW)
        self.assertEqual(d["week_plan"]["now"]["start"], "2026-12-07")
        self.assertEqual(d["week_plan"]["auto"]["start"], "2026-12-14")


class ApprovalMode(unittest.TestCase):
    """Cài đặt 'quán cần duyệt ca': điều khiển hai trạng thái của lịch làm việc."""

    def test_can_duyet_giu_nguyen_trang_thai_cua_ipos(self):
        for raw, label, tone in (("PENDING", "Chờ duyệt", "info"), ("APPROVED", "Đã duyệt", "ok"),
                                 ("REJECTED", "Từ chối", "err"), ("CANCELLED", "Đã huỷ", "off")):
            st = ov._status(raw, True)
            self.assertEqual((st["label"], st["tone"], st["code"]), (label, tone, raw))

    def test_khong_can_duyet_dang_ky_xong_la_co_ca(self):
        for raw in ("PENDING", "APPROVED"):
            st = ov._status(raw, False)
            self.assertEqual((st["label"], st["tone"]), ("Đã đăng ký", "ok"), raw)
            self.assertEqual(st["code"], raw)                                         # mã gốc giữ nguyên

    def test_khong_can_duyet_van_giu_tu_choi_va_huy(self):
        self.assertEqual(ov._status("REJECTED", False)["label"], "Từ chối")
        self.assertEqual(ov._status("CANCELLED", False)["label"], "Đã huỷ")

    def test_mac_dinh_la_can_duyet(self):
        self.assertEqual(ov._status("PENDING")["label"], "Chờ duyệt")

    def test_trang_thai_la_van_hien_ten_goc_o_ca_hai_che_do(self):
        for needs in (True, False):
            self.assertEqual(ov._status("SOMETHING_NEW", needs)["label"], "Something_New")

    ROWS = [{"date": "2026-12-07", "status": "PENDING", "shift_data": {"name": "Ca A", "time_start": "08:00", "time_end": "12:00"}},
            {"date": "2026-12-08", "status": "APPROVED", "shift_data": {"name": "Ca B", "time_start": "08:00", "time_end": "12:00"}},
            {"date": "2026-12-09", "status": "REJECTED", "shift_data": {"name": "Ca C", "time_start": "08:00", "time_end": "12:00"}}]

    def test_registrations_theo_che_do(self):
        need = [i["status"]["label"] for i in ov.registrations(self.ROWS, True)["items"]]
        free = [i["status"]["label"] for i in ov.registrations(self.ROWS, False)["items"]]
        self.assertEqual(need, ["Chờ duyệt", "Đã duyệt", "Từ chối"])
        self.assertEqual(free, ["Đã đăng ký", "Đã đăng ký", "Từ chối"])

    def test_dem_theo_ma_goc_khong_doi(self):
        self.assertEqual(ov.registrations(self.ROWS, False)["counts"], {"PENDING": 1, "APPROVED": 1, "REJECTED": 1})

    def test_ca_cua_minh_theo_che_do(self):
        day = {"results": [shift_item(regs=[person(ME)])]}
        self.assertEqual(ov.slots_from_day(day, ME, True)[0]["mine_status"]["label"], "Chờ duyệt")
        self.assertEqual(ov.slots_from_day(day, ME, False)[0]["mine_status"]["label"], "Đã đăng ký")

    def test_build_doc_cai_dat_tu_cau_hinh(self):
        cases = ((True, True, "Chờ duyệt"), (False, False, "Đã đăng ký"), (None, True, "Chờ duyệt"))
        for flag, want, label in cases:
            d = ov.build(Build.FakeClient(regs=[self.ROWS[0]]), {"store_id": "s1", "requires_approval": flag}, at(2026, 11, 30, 15))
            self.assertEqual(d["settings"]["requires_approval"], want, flag)
            self.assertEqual(d["registrations"]["items"][0]["status"]["label"], label, flag)
            self.assertEqual(d["slots"]["days"]["0"]["shifts"][0]["mine_status"]["label"], label, flag)

    def test_build_thieu_khoa_la_can_duyet(self):
        d = ov.build(Build.FakeClient(), {"store_id": "s1"}, at(2026, 11, 30, 15))
        self.assertTrue(d["settings"]["requires_approval"])
        self.assertFalse(d["settings"]["allow_register_now"])                         # tính năng tuỳ chọn mặc định tắt
        self.assertFalse(d["settings"]["allow_this_week"])


class Endpoint(unittest.TestCase):
    def test_can_dang_nhap(self):
        from fastapi.testclient import TestClient
        from app.main import app
        r = TestClient(app).get("/api/overview")                                  # không chạy startup -> không cần DB
        self.assertEqual(r.status_code, 401)


if __name__ == "__main__":
    unittest.main()
