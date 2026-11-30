"""Test lọc cửa hàng "đang làm việc" (IposClient.stores / working_store_ids).

    python -m unittest tests.test_stores -v
"""
import unittest

from app.ipos import IposClient, IposError

STORES = [{"id": "A", "store_name": "Cửa hàng A"}, {"id": "B", "store_name": "Cửa hàng B"},
          {"id": "C", "store_name": "Cửa hàng C"}]


class Fake(IposClient):
    """IposClient không gọi mạng: store/list và account/me trả dữ liệu dựng sẵn."""

    def __init__(self, employee_info=None, me_error=None):
        super().__init__()
        self._ei, self._err = employee_info, me_error

    def _get(self, path, params=None):
        if path == "/store/list":
            return {"data": STORES}
        if path == "/account/me":
            if self._err:
                raise self._err
            return {"data": {"employee_info": self._ei}}
        raise AssertionError("gọi API không mong đợi: " + path)


def names(stores):
    return [s["id"] for s in stores]


class WorkingStores(unittest.TestCase):
    def test_chi_lay_cua_hang_dang_lam_viec(self):
        c = Fake({"store_id": "A", "store_working_id": ["A"]})
        self.assertEqual(names(c.stores(working_only=True)), ["A"])

    def test_nhieu_cua_hang(self):
        c = Fake({"store_id": "A", "store_working_id": ["A", "C"]})
        self.assertEqual(names(c.stores(working_only=True)), ["A", "C"])

    def test_cua_hang_chinh_khong_nam_trong_danh_sach_lam_viec_thi_bo(self):
        c = Fake({"store_id": "A", "store_working_id": ["B"]})
        self.assertEqual(names(c.stores(working_only=True)), ["B"])

    def test_chua_co_danh_sach_thi_dung_cua_hang_chinh(self):
        for wid in (None, []):
            c = Fake({"store_id": "B", "store_working_id": wid})
            self.assertEqual(names(c.stores(working_only=True)), ["B"])

    def test_khong_biet_gi_thi_hien_du(self):
        for ei in ({}, {"store_id": None, "store_working_id": None}, None):
            self.assertEqual(names(Fake(ei).stores(working_only=True)), ["A", "B", "C"])

    def test_id_khong_co_trong_cong_ty_bi_bo_qua(self):
        c = Fake({"store_working_id": ["A", "ZZZ"]})
        self.assertEqual(names(c.stores(working_only=True)), ["A"])

    def test_loi_khi_lay_thong_tin_thi_hien_du(self):
        c = Fake(me_error=IposError("iPOS lỗi"))
        self.assertEqual(names(c.stores(working_only=True)), ["A", "B", "C"])

    def test_mac_dinh_van_tra_du(self):
        c = Fake({"store_id": "A", "store_working_id": ["A"]})
        self.assertEqual(names(c.stores()), ["A", "B", "C"])

    def test_working_store_ids(self):
        self.assertEqual(Fake({"store_working_id": ["A", "B"]}).working_store_ids(), {"A", "B"})
        self.assertIsNone(Fake({}).working_store_ids())


if __name__ == "__main__":
    unittest.main()
