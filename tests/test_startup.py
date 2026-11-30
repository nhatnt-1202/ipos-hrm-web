"""Khởi động phải LUÔN chạy schema.sql khi đã kết nối được DB (để nâng cấp DB đã có), và cột mới phải được kiểm tra.

    python -m unittest tests.test_startup -v
"""
import unittest
from unittest import mock

from app import db, main


def report(**over):
    base = {"secret": True, "fernet": True, "db_configured": True, "db_connect": True, "schema": True,
            "_fernet_error": None, "_db_error": None}
    return {**base, **over}


class Startup(unittest.TestCase):
    def setUp(self):
        self.diag = mock.patch("app.main.diag").start()
        self.db = mock.patch("app.main.db").start()
        self.sch = mock.patch("app.main.scheduler").start()
        mock.patch("app.main.time.sleep").start()
        self.addCleanup(mock.patch.stopall)

    def test_bang_da_du_van_chay_schema_de_nang_cap(self):
        self.diag.collect.return_value = report(schema=True)
        main._startup()
        self.db.init_schema.assert_called_once()                 # lỗi trước đây: bị bỏ qua khi bảng đã đủ

    def test_thieu_bang_cung_chay_schema(self):
        self.diag.collect.return_value = report(schema=False)
        main._startup()
        self.db.init_schema.assert_called_once()

    def test_khong_ket_noi_duoc_thi_khong_chay_schema(self):
        self.diag.collect.return_value = report(db_connect=False, schema=False)
        main._startup()
        self.db.init_schema.assert_not_called()

    def test_schema_loi_van_khoi_dong_scheduler(self):
        self.diag.collect.return_value = report()
        self.db.init_schema.side_effect = RuntimeError("x")
        main._startup()
        self.sch.start.assert_called_once()

    def test_bao_cao_cuoi_cung_ghi_sau_khi_nang_cap(self):
        calls = []
        self.diag.collect.side_effect = lambda: (calls.append("collect"), report())[1]
        self.db.init_schema.side_effect = lambda *a, **k: calls.append("init")
        main._startup()
        self.assertEqual(calls[:3], ["collect", "init", "collect"])   # kiểm tra lại SAU khi nâng cấp


class SchemaFile(unittest.TestCase):
    def test_cot_moi_nam_trong_schema_va_idempotent(self):
        sql = open("schema.sql", encoding="utf-8").read()
        for table, col in db.REQUIRED_COLUMNS:
            self.assertRegex(sql, rf"alter table {table} add column if not exists {col}\b")   # 'if not exists' -> chạy lại an toàn

    def test_cac_cau_lenh_tao_deu_idempotent(self):
        sql = open("schema.sql", encoding="utf-8").read().lower()
        self.assertNotRegex(sql, r"create table (?!if not exists)")
        self.assertNotRegex(sql, r"create index (?!if not exists)")


if __name__ == "__main__":
    unittest.main()
