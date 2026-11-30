"""Test toast: mã hoá/giải mã cookie flash và hiển thị an toàn. Chạy: python -m unittest tests.test_flash -v"""
import json
import unittest
from urllib.parse import quote

from jinja2 import Environment, FileSystemLoader, select_autoescape

from app import flash


class Codec(unittest.TestCase):
    def test_khu_hoi(self):
        raw = flash.encode("ok", "Đã lưu cấu hình · 3 ca")
        self.assertEqual(flash.decode(raw), {"t": "ok", "m": "Đã lưu cấu hình · 3 ca"})

    def test_cookie_chi_chua_ky_tu_an_toan(self):
        raw = flash.encode("err", "Lỗi; có dấu phẩy, khoảng trắng và \"nháy\"")
        self.assertRegex(raw, r"^[A-Za-z0-9%._~-]+$")

    def test_ngay_gio_co_dau_gach_cheo_va_hai_cham(self):
        # "/" và ":" từng làm thư viện cookie bọc giá trị trong dấu nháy kép
        raw = flash.encode("ok", "bắn lúc 23:58:30 06/12/2026")
        self.assertNotIn('"', raw)
        self.assertNotIn("/", raw)
        self.assertEqual(flash.decode(raw)["m"], "bắn lúc 23:58:30 06/12/2026")

    def test_run_kem_moc_log(self):
        d = flash.decode(flash.encode("run", "Đang đăng ký…", after=42))
        self.assertEqual(d["after"], 42)

    def test_moc_log_khong_hop_le_bi_bo(self):
        for bad in ("x", -1, None, True, 1.5):
            raw = quote(json.dumps({"t": "run", "m": "m", "after": bad}))
            self.assertNotIn("after", flash.decode(raw), bad)

    def test_cat_do_dai(self):
        self.assertEqual(len(flash.decode(flash.encode("ok", "a" * 1000))["m"]), flash.MAX_LEN)

    def test_loai_khong_hop_le(self):
        with self.assertRaises(ValueError):
            flash.encode("hack", "x")

    def test_du_lieu_hong_hoac_gia_mao_khong_bao_gio_loi(self):
        for raw in (None, "", "không-phải-json", quote("[1,2]"), quote('{"t":"ok"}'), quote('{"t":"hack","m":"x"}'),
                    quote('{"t":"ok","m":"   "}'), quote('{"t":"ok","m":5}'), "%E0%A4%A", "x" * 5000):
            self.assertIsNone(flash.decode(raw), repr(raw)[:40])


class Rendering(unittest.TestCase):
    """partials/toast.html phải escape nội dung (message có thể chứa dữ liệu do người dùng/iPOS cung cấp)."""

    def render(self, flash_value):
        env = Environment(loader=FileSystemLoader("app/templates"), autoescape=select_autoescape(["html"]))
        return env.get_template("partials/toast.html").render(flash=flash_value)

    def test_khong_co_flash_thi_khong_co_phan_tu(self):
        self.assertNotIn('id="ipa-flash"', self.render(None))

    def test_co_flash(self):
        html = self.render({"t": "ok", "m": "Đã lưu", "after": 7})
        self.assertIn('id="ipa-flash"', html)
        self.assertIn('data-type="ok"', html)
        self.assertIn('data-msg="Đã lưu"', html)
        self.assertIn('data-after="7"', html)

    def test_escape_html(self):
        html = self.render({"t": "err", "m": '"><script>alert(1)</script>'})
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertIn("&#34;", html)                                              # dấu " bị escape, không thoát khỏi thuộc tính

    def test_script_chi_dung_textcontent(self):
        html = self.render(None)
        self.assertNotIn("innerHTML", html)


if __name__ == "__main__":
    unittest.main()
