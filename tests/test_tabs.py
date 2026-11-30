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
        self.assertGreaterEqual(len(a), 6)
        self.assertIn("schedule", a)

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
