"""Chống lỗi 'thêm tab mà quên một chỗ': tab được liệt kê ở nhiều nơi trong template.
Cũng kiểm tra khối cài đặt 'Duyệt ca' hiển thị đúng theo cấu hình.

    python -m unittest tests.test_tabs -v
"""
import re
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from app.main import _dash_cache, app

T = Path("app/templates")
BASE = (T / "base.html").read_text(encoding="utf-8")
DASH = (T / "dashboard.html").read_text(encoding="utf-8")
PARTIAL = (T / "partials/overview.html").read_text(encoding="utf-8")


def tab_list(src):
    m = re.search(r"tabs\s*=\s*\[([^\]]*)\]", src)
    return re.findall(r"'([a-z]+)'", m.group(1))


class TabWiring(unittest.TestCase):
    def test_hai_danh_sach_tab_giong_nhau(self):
        a, b = tab_list(BASE), tab_list(DASH)
        self.assertEqual(a, b, "tab ở base.html và dashboard.html phải khớp (thứ tự cũng khớp)")
        self.assertEqual(a, ["home", "register", "schedule", "notifications", "account"])
        self.assertNotIn("logs", a, "Nhật ký không còn là tab riêng (nằm trong tab Tài khoản)")

    def test_moi_tab_du_cac_manh(self):
        for tab in tab_list(DASH):
            with self.subTest(tab=tab):
                self.assertIn(f'.js[data-tab="{tab}"] [data-tab-panel]:not([data-tab-panel="{tab}"])', BASE, "thiếu luật ẩn panel")
                self.assertGreaterEqual(DASH.count(f'.js[data-tab="{tab}"] [data-nav="{tab}"]'), 2, "thiếu luật tô màu nav (mục + nhãn)")
                self.assertIn(f'nav_item("{tab}"', DASH, "thiếu mục điều hướng")
                self.assertIn(f'<h1 data-tab-panel="{tab}"', DASH, "thiếu tiêu đề header")
                self.assertRegex(DASH, rf'<(?:div|form) data-tab-panel="{tab}"', "thiếu panel nội dung")

    def test_so_cot_dieu_huong_bang_so_muc(self):
        n = len(re.findall(r'\{\{ nav_item\(', DASH))
        self.assertEqual(n, len(tab_list(DASH)))
        self.assertIn(f"grid grid-cols-{n} ", DASH)

    def test_khong_con_dau_vet_cua_tab_nhat_ky(self):
        for needle in ('data-tab-panel="logs"', 'nav_item("logs"', '[data-tab="logs"]', 'href="#logs"'):
            self.assertNotIn(needle, DASH + BASE, needle)

    def test_panel_lich_ca_do_partial_dien(self):
        self.assertIn('id="sched-panel"', DASH)
        self.assertIn("getElementById('sched-panel')", PARTIAL)


class Base(unittest.TestCase):
    def setUp(self):
        _dash_cache.clear()
        self.client = TestClient(app, follow_redirects=False)
        self.db = mock.patch("app.main.db").start()
        mock.patch("app.main.scheduler").start()
        mock.patch("app.main.current_account_id", return_value="acc-1").start()
        mock.patch("app.main._load_from_ipos", return_value=([{"id": "s1", "store_name": "CH"}], {}, "")).start()
        self.db.get_account.return_value = {"full_name": "An", "hrm_username": "an@x.vn"}
        self.db.get_logs.return_value = []
        self.addCleanup(mock.patch.stopall)
        self.addCleanup(_dash_cache.clear)

    def page(self, **cfg):
        self.db.get_config.return_value = {"enabled": False, "store_id": "s1", "items": [], "target_week": "next", **cfg}
        return self.client.get("/dashboard").text


class PageStructure(Base):
    """Cấu trúc trang: chống lỗi 'sót mảnh template' (vd để lại một <ul> hoặc </div> thừa ngoài mọi panel)."""

    def render(self):
        from datetime import datetime
        self.db.get_logs.return_value = [{"run_at": datetime(2026, 11, 30, 16, i), "status": "ok", "message": f"nhật ký {i}"} for i in range(5)]
        return self.page(requires_approval=True)

    def test_moi_con_truc_tiep_cua_main_la_mot_panel_tab(self):
        from html.parser import HTMLParser

        class P(HTMLParser):
            def __init__(self):
                super().__init__(); self.in_main = False; self.depth = 0; self.kids = []

            VOID = {"br", "hr", "img", "input", "meta", "link"}

            def handle_starttag(self, tag, attrs):
                a = dict(attrs)
                if tag == "main":
                    self.in_main, self.depth = True, 0; return
                if not self.in_main or tag in self.VOID:
                    return
                if self.depth == 0:
                    self.kids.append((tag, a.get("data-tab-panel"), a.get("role")))
                self.depth += 1

            def handle_endtag(self, tag):
                if tag == "main":
                    self.in_main = False; return
                if self.in_main and tag not in self.VOID:
                    self.depth -= 1

        p = P(); p.feed(self.render())
        stray = [k for k in p.kids if not k[1] and k[2] != "alert"]
        self.assertEqual(stray, [], f"có phần tử nằm ngoài mọi panel tab: {stray}")
        self.assertEqual([k[1] for k in p.kids if k[1]], ["home", "register", "schedule", "notifications", "account"])

    def test_the_mo_dong_can_bang(self):
        body = re.sub(r"<script.*?</script>|<style.*?</style>|<!--.*?-->", "", self.render(), flags=re.S)
        for tag in ("div", "section", "dialog", "form", "ul", "nav", "header", "main"):
            self.assertEqual(len(re.findall(rf"<{tag}\b", body)), len(re.findall(rf"</{tag}>", body)), f"<{tag}> mở/đóng lệch")

    def test_nhat_ky_chi_xuat_hien_dung_cho(self):
        h = self.render()
        rows = re.findall(r"nhật ký \d", h)
        self.assertEqual(len(rows), 3 + 5, "Tổng quan 3 dòng gần đây + tab Tài khoản đủ 5 dòng, không được nhiều hơn")

    def test_khong_con_thao_tac_nhanh_o_tong_quan(self):
        h = self.render()
        for gone in ('aria-label="Thao tác nhanh"', 'data-open="run-sheet"', 'id="run-sheet"'):
            self.assertNotIn(gone, h, gone)
        home = re.search(r'<div data-tab-panel="home".*?<form data-tab-panel="register"', h, re.S).group(0)
        self.assertNotRegex(home, r">\s*Chọn ca\s*<", "thẻ 'Chọn ca' ở Tổng quan đã bỏ")
        self.assertNotRegex(home, r">\s*Đăng ký ngay\s*<", "thẻ 'Đăng ký ngay' ở Tổng quan đã bỏ")
        self.assertIn(">Chỉnh sửa<", home, "liên kết 'Chỉnh sửa' của khối Ca đã chọn trong tuần vẫn còn")

    def test_mac_dinh_an_dang_ky_ngay_va_tuan_hien_tai(self):
        h = self.render()
        for gone in ('id="now-open"', 'id="now-sheet"', 'formaction="/register-now"', 'value="this"'):
            self.assertNotIn(gone, h, gone)
        self.assertIn('<input type="hidden" name="target_week" value="next">', h)
        self.assertIn('formaction="/auto-register"', h)                            # đăng ký tự động luôn còn

    def test_cong_tac_tinh_nang(self):
        h = self.render()
        self.assertIn('action="/set-features"', h)
        for key in ("allow_register_now", "allow_this_week"):
            self.assertIn(f'<input type="hidden" name="{key}" value="0">', h)
            self.assertRegex(h, rf'<input type="checkbox" name="{key}" value="1" class="sr-only" >')   # tắt = không checked

    def test_bat_tuan_hien_tai_thi_hien_lua_chon_tuan(self):
        h = self.page(allow_this_week=True, target_week="this")
        self.assertRegex(h, r'name="target_week" value="this" class="sr-only" checked')

    def test_tuan_luu_la_this_nhung_tinh_nang_tat_thi_hien_tuan_ke_tiep(self):
        h = self.page(target_week="this")
        self.assertNotIn("Tuần hiện tại", re.sub(r"<script.*?</script>", "", h, flags=re.S).split('id="feat-h"')[0])

    def test_dang_ky_ngay_van_con_o_tab_dang_ky_ca(self):
        h = self.page(allow_register_now=True)
        self.assertIn('id="now-open"', h)
        self.assertIn('formaction="/register-now"', h)
        self.assertIn('formaction="/auto-register"', h)


class LogsInAccount(Base):
    """Nhật ký hoạt động nằm trong tab Tài khoản, các liên kết trỏ tới đó."""

    LOG = {"run_at": __import__("datetime").datetime(2026, 11, 30, 16, 0, 0), "status": "ok", "message": "Đăng ký OK: Ca Sáng"}
    ERR = {"run_at": __import__("datetime").datetime(2026, 11, 30, 16, 1, 0), "status": "error", "message": "Thất bại: Ca Chiều (trùng giờ)"}

    def account_panel(self, html):
        m = re.search(r'<div data-tab-panel="account".*?</main>', html, re.S)
        self.assertIsNotNone(m, "không thấy panel Tài khoản")
        return m.group(0)

    def test_muc_nhat_ky_nam_trong_tab_tai_khoan(self):
        self.db.get_logs.return_value = [self.LOG]
        panel = self.account_panel(self.page())
        self.assertIn('id="logs-section"', panel)
        self.assertIn("Nhật ký hoạt động", panel)
        self.assertIn("Đăng ký OK: Ca Sáng", panel)

    def test_hien_du_cac_dong_nhat_ky_khong_chi_3(self):
        self.db.get_logs.return_value = [{**self.LOG, "message": f"dòng {i}"} for i in range(12)]
        panel = self.account_panel(self.page())
        self.assertEqual(len(re.findall(r"dòng \d+", panel)), 12)

    def test_chua_co_nhat_ky(self):
        self.db.get_logs.return_value = []
        self.assertIn("Chưa có nhật ký", self.account_panel(self.page()))

    def test_lien_ket_xem_tat_ca_tro_ve_tai_khoan_va_cuon_den_muc(self):
        self.db.get_logs.return_value = [self.LOG]
        h = self.page()
        self.assertRegex(h, r'<a href="#account" data-scroll="logs-section"[^>]*>Xem tất cả</a>')

    def test_chuc_do_bao_loi_nam_o_muc_tai_khoan(self):
        self.db.get_logs.return_value = [self.ERR]
        h = self.page()
        nav_account = re.search(r'<a href="#account" data-nav="account".*?</a>', h, re.S).group(0)
        self.assertIn("bg-rose-500", nav_account)

    def test_khong_co_loi_thi_khong_co_cham_do(self):
        self.db.get_logs.return_value = [self.LOG]
        nav_account = re.search(r'<a href="#account" data-nav="account".*?</a>', self.page(), re.S).group(0)
        self.assertNotIn("bg-rose-500", nav_account)

    def test_toast_va_lam_moi_biet_nhat_ky_nam_o_tai_khoan(self):
        toast = (T / "partials/toast.html").read_text(encoding="utf-8")
        refresh = (T / "partials/refresh.html").read_text(encoding="utf-8")
        self.assertIn("logs: ['account', 'logs-section']", toast)            # 'logs' -> tab account + mục logs-section
        self.assertIn("PANELS = ['home', 'account']", refresh)               # vá cả Tài khoản (gồm nhật ký)
        self.assertIn("[data-scroll]", refresh)


class ApprovalSetting(Base):
    def pressed(self, html):
        """-> (aria-pressed của nút 'Cần duyệt', của nút 'Không cần duyệt')"""
        need = re.search(r'name="requires_approval" value="1" aria-pressed="(\w+)"', html).group(1)
        free = re.search(r'name="requires_approval" value="0" aria-pressed="(\w+)"', html).group(1)
        return need, free

    def test_mac_dinh_can_duyet(self):
        for cfg in ({}, {"requires_approval": None}):
            self.assertEqual(self.pressed(self.page(**cfg)), ("true", "false"), cfg)

    def test_can_duyet(self):
        h = self.page(requires_approval=True)
        self.assertEqual(self.pressed(h), ("true", "false"))
        self.assertIn("chỉ ca “Đã duyệt” mới chính thức", h)

    def test_khong_can_duyet(self):
        h = self.page(requires_approval=False)
        self.assertEqual(self.pressed(h), ("false", "true"))
        self.assertIn("hiển thị là “Đã đăng ký”", h)

    def test_form_gui_dung_noi(self):
        h = self.page()
        self.assertIn('action="/set-approval"', h)


if __name__ == "__main__":
    unittest.main()
