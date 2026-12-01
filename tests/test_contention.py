"""Kịch bản giành ca: giờ mở, hết slot, lỗi, nhiều người tranh cùng lúc. Chạy với iPOS GIẢ, thời gian thật
(thu nhỏ: mở sau ~0.5s, độ trễ vài chục ms), không cần mạng/DB.

    python -m unittest tests.test_contention -v

iPOS giả mô phỏng đúng hành vi đã đo trên iPOS thật (xem ghi chú trên `grab` trong app/scheduler.py):
  - trước giờ mở: "Thời gian đăng kí lịch làm việc là ..."
  - nhiều máy chủ, đồng hồ lệch nhau (`node_skews`)
  - khoá theo (người, ca, ngày): request trùng đang bay -> "Đang xử lý, vui lòng thử lại sau giây lát"
  - đủ người: "Ca làm việc đã đủ số lượng đăng ký."  ·  đăng ký lại ca đã có: OK
  - ca không tồn tại: "Dữ liệu không hợp lệ, vui lòng kiểm tra lại"
"""
import threading
import time
import unittest
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from unittest import mock

import requests

from app import scheduler as S
from app.config import TZ
from app.ipos import IposError

D = "2026-12-07"
NOT_OPEN = "Thời gian đăng kí lịch làm việc là 10:52 T3 ngày 01/12/2026 -> 23:59 CN ngày 06/12/2026"
FULL = "Ca làm việc đã đủ số lượng đăng ký."
BUSY = "Đang xử lý, vui lòng thử lại sau giây lát"
INVALID = "Dữ liệu không hợp lệ, vui lòng kiểm tra lại"


class FakeServer:
    def __init__(self, open_in=0.5, cap=1, latency=0.02, node_skews=(0.0,)):
        self.open_mono = time.monotonic() + open_in
        self.default_cap, self.cap = cap, {}
        self.latency, self.node_skews = latency, node_skews
        self.regs = defaultdict(list)          # (ca, ngày) -> [người] theo thứ tự được nhận
        self.accepted_at = {}                  # (ca, ngày, người) -> monotonic
        self.calls = Counter()                 # (người, ca) -> số request
        self.results = Counter()               # loại phản hồi -> số lần
        self.inflight = set()
        self.invalid = set()
        self.net_fail = Counter()              # (người, ca) -> còn bao nhiêu lần lỗi mạng
        self.busy_fail = Counter()             # (người, ca) -> còn bao nhiêu lần "Đang xử lý"
        self.lock = threading.Lock()
        self._n = 0

    def open_at(self) -> datetime:
        return datetime.now(TZ) + timedelta(seconds=self.open_mono - time.monotonic())

    def register(self, user, sid, d):
        time.sleep(self.latency / 2)           # đường đi
        k = (user, sid, d)
        with self.lock:
            self.calls[(user, sid)] += 1
            skew = self.node_skews[self._n % len(self.node_skews)]; self._n += 1
            if self.net_fail[(user, sid)] > 0:
                self.net_fail[(user, sid)] -= 1; self.results["network"] += 1
                raise requests.ConnectionError("reset")
            if sid in self.invalid:
                self.results["invalid"] += 1; raise IposError(INVALID)
            if time.monotonic() + skew < self.open_mono:
                self.results["not_open"] += 1; raise IposError(NOT_OPEN)
            if k in self.inflight or self.busy_fail[(user, sid)] > 0:
                if self.busy_fail[(user, sid)] > 0:
                    self.busy_fail[(user, sid)] -= 1
                self.results["busy"] += 1; raise IposError(BUSY)
            self.inflight.add(k)
        try:
            time.sleep(self.latency / 2)       # xử lý + đường về
            with self.lock:
                users = self.regs[(sid, d)]
                if user in users:
                    self.results["ok"] += 1; return {"data": "ok"}
                if len(users) >= self.cap.get(sid, self.default_cap):
                    self.results["full"] += 1; raise IposError(FULL)
                users.append(user); self.accepted_at[(sid, d, user)] = time.monotonic()
                self.results["ok"] += 1
                return {"data": "ok"}
        finally:
            with self.lock:
                self.inflight.discard(k)

    def cancel(self, user, sid, d=D):
        with self.lock:
            if user in self.regs[(sid, d)]:
                self.regs[(sid, d)].remove(user)

    def cancel_later(self, delay, user, sid, d=D):
        t = threading.Timer(delay, self.cancel, args=(user, sid, d)); t.start(); return t

    def occupy(self, user, sid, d=D):
        with self.lock:
            self.regs[(sid, d)].append(user)

    def winner(self, sid, d=D):
        return self.regs[(sid, d)][:1]


class FakeClient:
    def __init__(self, server, user):
        self.server, self.user, self.warmed = server, user, 0

    def register_shift(self, sid, d, store_id):
        return self.server.register(self.user, sid, d)

    def clone(self):
        return FakeClient(self.server, self.user)

    def warm(self):
        self.warmed += 1


def T(*sids, d=D):
    return [(s, f"Ca {s}", d) for s in sids]


# --- các đối thủ khác để so sánh ---
def old_sequential_tool(client, targets, open_mono, window=2.0, interval=0.4):
    """Chiến lược CŨ của tool: đúng giờ mở (đồng hồ máy) mới gửi, gửi lần lượt từng ca."""
    _sleep_until(open_mono)
    deadline, done = time.monotonic() + window, set()
    while True:
        for sid, _, d in targets:
            if (sid, d) in done:
                continue
            try:
                client.register_shift(sid, d, "s"); done.add((sid, d))
            except (IposError, requests.RequestException):
                pass
        if len(done) == len(targets) or time.monotonic() >= deadline:
            return done
        time.sleep(interval)


def human(client, targets, open_mono, react=1.0, tap_gap=0.3):
    """Người bấm tay trong app: mở app sau `react` giây, mỗi ca bấm một lần."""
    _sleep_until(open_mono + react)
    for sid, _, d in targets:
        try:
            client.register_shift(sid, d, "s")
        except (IposError, requests.RequestException):
            pass
        time.sleep(tap_gap)


def _sleep_until(mono):
    while (r := mono - time.monotonic()) > 0:
        time.sleep(min(r, 0.01))


def run_all(*fns):
    """Chạy các đối thủ song song, chờ tất cả xong; trả kết quả theo thứ tự."""
    out = [None] * len(fns)

    def wrap(i, f):
        out[i] = f()
    ths = [threading.Thread(target=wrap, args=(i, f)) for i, f in enumerate(fns)]
    for t in ths:
        t.start()
    for t in ths:
        t.join(30)
    return out


class Base(unittest.TestCase):
    def setUp(self):
        # thu nhỏ thời gian cho test nhanh, giữ nguyên tỉ lệ
        for k, v in {"BURST_EARLY_S": 0.3, "BURST_AFTER_S": 0.5, "BURST_INTERVAL_S": 0.03,
                     "BUSY_RETRY_S": 0.02, "WARM_BEFORE_S": 0.1}.items():
            p = mock.patch.object(S, k, v); p.start(); self.addCleanup(p.stop)

    def grab(self, srv, user, targets, *, window=1.0, interval=0.1, now=False, **kw):
        cli = FakeClient(srv, user)
        return S.grab(cli, "s", targets, open_at=None if now else srv.open_at(), window=window,
                      interval=interval, **kw)


class GioMo(Base):
    """Giờ mở và đồng hồ."""

    def test_gui_som_bi_tu_choi_roi_duoc_nhan_ngay_sau_gio_mo(self):
        srv = FakeServer(open_in=0.5)
        res = self.grab(srv, "toi", T("A"))
        self.assertEqual(res.done, {("A", D)})
        self.assertGreater(srv.results["not_open"], 0)                       # có gửi sớm, bị từ chối vô hại
        lag = srv.accepted_at[("A", D, "toi")] - srv.open_mono
        self.assertLess(lag, 0.03 + 0.03)                                    # nhận trong ~1 nhịp dồn sau giờ mở

    def test_iPOS_nhieu_may_chu_lech_dong_ho_van_lay_duoc_som(self):
        srv = FakeServer(open_in=0.5, node_skews=(0.0, -0.25, 0.1))          # có máy chậm 0.25s, có máy nhanh 0.1s
        res = self.grab(srv, "toi", T("A", "B", "C"))
        self.assertEqual(len(res.done), 3)
        for s in "ABC":
            self.assertLess(srv.accepted_at[(s, D, "toi")] - srv.open_mono, 0.25 + 0.1)

    def test_lam_am_ket_noi_moi_ca_truoc_gio_gui(self):
        srv = FakeServer(open_in=0.5)
        cli = FakeClient(srv, "toi")
        made = []
        with mock.patch.object(FakeClient, "clone", lambda self: made.append(FakeClient(srv, "toi")) or made[-1]):
            S.grab(cli, "s", T("A", "B"), open_at=srv.open_at(), window=0.5, interval=0.1)
        self.assertEqual([c.warmed for c in made], [1, 1])                    # mỗi ca một kết nối riêng, đã làm ấm

    def test_mo_0h_thu_2_job_bat_dau_tu_chu_nhat_van_dang_ky_dung_tuan(self):
        open_dt = datetime(2026, 12, 7, 0, 0, tzinfo=TZ)                    # 0h Thứ 2
        with mock.patch.object(S, "datetime") as dt:                          # lúc job chạy: 23:58 Chủ nhật
            dt.now.return_value = datetime(2026, 12, 6, 23, 58, 30, tzinfo=TZ)
            dt.combine, dt.fromisoformat = datetime.combine, datetime.fromisoformat
            wrong = S.target_dates([{"weekday": 0, "shift_id": "A"}], "next")
        right = S.target_dates([{"weekday": 0, "shift_id": "A"}], "next", open_dt.date())
        self.assertEqual(wrong[0][2], "2026-12-07")                          # lấy 'hôm nay' -> tuần này (SAI)
        self.assertEqual(right[0][2], "2026-12-14")                          # theo ngày mở -> tuần kế tiếp (ĐÚNG)

    def test_fire_tinh_tuan_theo_ngay_mo(self):
        open_dt = datetime(2026, 12, 7, 0, 0, tzinfo=TZ)
        row = {"account_id": "a", "hrm_username": "u", "hrm_password_enc": "x", "store_id": "s",
               "items": [{"weekday": 0, "shift_id": "A", "shift_name": "Ca A"}], "target_week": "next",
               "retry_window_seconds": 120, "retry_interval_ms": 400, "lead_seconds": 90, "enabled": True}
        got = {}

        def fake_grab(cli, store_id, targets, **kw):
            got.update(targets=targets, open_at=kw["open_at"]); return S.GrabResult()
        with mock.patch.object(S, "db") as db, mock.patch.object(S, "IposClient"), \
                mock.patch.object(S, "decrypt", return_value="pw"), \
                mock.patch.object(S, "compute_open", return_value=(open_dt, "rule")), \
                mock.patch.object(S, "grab", fake_grab):
            db.enabled_configs.return_value = [row]
            S._do_fire("a")
        self.assertEqual(got["open_at"], open_dt)
        self.assertEqual(got["targets"], [("A", "Ca A", "2026-12-14")])


class HetSlot(Base):
    """Hết chỗ, còn một phần, có người huỷ."""

    def test_het_slot_tu_dau_bao_ro_va_khong_spam(self):
        srv = FakeServer(open_in=0.4, cap=0)
        res = self.grab(srv, "toi", T("A"), window=0.6, interval=0.1)
        self.assertEqual(res.done, set())
        self.assertEqual(res.errors[("A", D)], FULL)
        full_calls = srv.results["full"]
        self.assertLessEqual(full_calls, 0.6 / 0.1 + 2)                     # hết chỗ: nhịp thường, không dồn dập

    def test_co_nguoi_huy_trong_cua_so_thi_gianh_lai_duoc(self):
        srv = FakeServer(open_in=0.4, cap=1)
        srv.occupy("nguoi_khac", "A")
        srv.cancel_later(0.4 + 0.3, "nguoi_khac", "A")                       # huỷ 0.3s sau giờ mở
        res = self.grab(srv, "toi", T("A"), window=1.0, interval=0.05)
        self.assertEqual(res.done, {("A", D)})
        self.assertEqual(srv.regs[("A", D)], ["toi"])

    def test_huy_sau_khi_het_cua_so_thi_khong_lay_duoc(self):
        srv = FakeServer(open_in=0.4, cap=1)
        srv.occupy("nguoi_khac", "A")
        t = srv.cancel_later(0.4 + 1.0, "nguoi_khac", "A")
        res = self.grab(srv, "toi", T("A"), window=0.3, interval=0.05)
        t.join()
        self.assertEqual(res.done, set())
        self.assertEqual(res.errors[("A", D)], FULL)

    def test_con_mot_phan_ca(self):
        srv = FakeServer(open_in=0.4, cap=1)
        srv.cap["B"] = 0
        res = self.grab(srv, "toi", T("A", "B", "C"), window=0.4)
        self.assertEqual(res.done, {("A", D), ("C", D)})
        self.assertEqual(res.errors, {("B", D): FULL})


class Loi(Base):
    """Lỗi tạm thời và lỗi vĩnh viễn."""

    def test_dang_xu_ly_thi_thu_lai_ngay(self):
        srv = FakeServer(open_in=0.3)
        srv.busy_fail[("toi", "A")] = 2
        res = self.grab(srv, "toi", T("A"), window=1.0, interval=0.5)
        self.assertEqual(res.done, {("A", D)})
        self.assertLess(srv.accepted_at[("A", D, "toi")] - srv.open_mono, 0.3)   # không phải chờ nhịp 0.5s

    def test_loi_mang_khong_lam_chet_ca_luot(self):
        srv = FakeServer(open_in=0.3)
        srv.net_fail[("toi", "A")] = 3
        res = self.grab(srv, "toi", T("A", "B"))
        self.assertEqual(res.done, {("A", D), ("B", D)})
        self.assertEqual(srv.results["network"], 3)

    def test_loi_mang_den_het_cua_so_thi_bao_loi_mang(self):
        srv = FakeServer(open_in=0.0)
        srv.net_fail[("toi", "A")] = 10 ** 6
        res = self.grab(srv, "toi", T("A"), window=0.2, interval=0.05, now=True)
        self.assertIn("lỗi mạng", res.errors[("A", D)])

    def test_sai_ca_thi_dung_ngay_khong_thu_lai(self):
        srv = FakeServer(open_in=0.3)
        srv.invalid.add("X")
        res = self.grab(srv, "toi", T("X", "A"), window=1.0)
        self.assertEqual(srv.calls[("toi", "X")], 1)
        self.assertEqual(res.errors[("X", D)], INVALID)
        self.assertIn(("A", D), res.done)

    def test_dang_ky_lai_ca_da_co_van_tinh_la_xong(self):
        srv = FakeServer(open_in=0.0, cap=1)
        srv.occupy("toi", "A")
        res = self.grab(srv, "toi", T("A"), now=True, window=0)
        self.assertEqual(res.done, {("A", D)})
        self.assertEqual(srv.regs[("A", D)], ["toi"])

    def test_dang_ky_ngay_moi_ca_mot_luot_va_gui_song_song(self):
        srv = FakeServer(open_in=0.0, latency=0.1)
        t0 = time.monotonic()
        res = self.grab(srv, "toi", T("A", "B", "C", "D", "E"), now=True, window=0)
        took = time.monotonic() - t0
        self.assertEqual(len(res.done), 5)
        self.assertEqual(sum(srv.calls.values()), 5)
        self.assertLess(took, 0.1 * 5 / 2)                                   # song song: nhanh hơn hẳn tuần tự (0.5s)


class TranhCho(Base):
    """Nhiều người cùng đăng ký một lúc."""

    def test_hai_nguoi_cung_dung_tool_khong_vuot_suc_chua(self):
        srv = FakeServer(open_in=0.5, cap=1)
        tg = T("A", "B", "C")
        r1, r2 = run_all(lambda: self.grab(srv, "u1", tg, window=0.6), lambda: self.grab(srv, "u2", tg, window=0.6))
        for s in "ABC":
            self.assertEqual(len(srv.regs[(s, D)]), 1)                       # mỗi ca đúng 1 người
        self.assertEqual(len(r1.done) + len(r2.done), 3)
        for r in (r1, r2):                                                   # ca thua báo đúng lý do
            for k, msg in r.errors.items():
                self.assertEqual(msg, FULL)

    def test_bon_nguoi_tranh_ca_suc_chua_2(self):
        srv = FakeServer(open_in=0.5, cap=2)
        tg = T("A", "B")
        rs = run_all(*[lambda u=u: self.grab(srv, u, tg, window=0.6) for u in ("u1", "u2", "u3", "u4")])
        for s in "AB":
            self.assertEqual(len(srv.regs[(s, D)]), 2)
        self.assertEqual(sum(len(r.done) for r in rs), 4)

    def test_tool_moi_thang_tool_cu_gui_tuan_tu(self):
        # độ trễ 0.1s/lần như iPOS thật lúc đông: tool cũ gửi ca thứ 5 trễ ~0.4s
        srv = FakeServer(open_in=0.6, cap=1, latency=0.1)
        tg = T("A", "B", "C", "D", "E")
        run_all(lambda: self.grab(srv, "moi", tg, window=1.0),
                lambda: old_sequential_tool(FakeClient(srv, "cu"), tg, srv.open_mono, window=1.0))
        won = sum(srv.winner(s) == ["moi"] for s in "ABCDE")
        self.assertGreaterEqual(won, 4, dict(srv.regs))                    # ca đầu có thể hoà; các ca sau tool mới thắng

    def test_tool_thang_nguoi_bam_tay(self):
        srv = FakeServer(open_in=0.5, cap=1, latency=0.05)
        tg = T("A", "B", "C")
        run_all(lambda: self.grab(srv, "tool", tg, window=0.8),
                lambda: human(FakeClient(srv, "nguoi"), tg, srv.open_mono, react=0.3, tap_gap=0.1))
        self.assertEqual([srv.winner(s) for s in "ABC"], [["tool"]] * 3)

    def test_qua_nhieu_ca_thi_ca_chon_truoc_duoc_gui_truoc(self):
        srv = FakeServer(open_in=0.4, cap=1, latency=0.06)
        with mock.patch.object(S, "MAX_WORKERS", 2):
            res = self.grab(srv, "toi", T("A", "B", "C", "D"), window=1.0)
        self.assertEqual(len(res.done), 4)
        at = {s: res.ok_at[(s, D)] for s in "ABCD"}
        self.assertLess(max(at["A"], at["B"]), min(at["C"], at["D"]))


if __name__ == "__main__":
    unittest.main()
