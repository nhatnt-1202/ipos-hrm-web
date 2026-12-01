"""Client gọi API iPOS HRM (đã kiểm chứng với tài khoản thật)."""
from __future__ import annotations

import base64
import json
import logging
from typing import Any

import requests

log = logging.getLogger("ipos")
BASE_URL = "https://hrmapi.ipos.vn/api/v2"


class IposError(Exception):
    pass


def decode_jwt(token: str) -> dict:
    try:
        p = token.split(".")[1]
        p += "=" * (-len(p) % 4)
        return json.loads(base64.urlsafe_b64decode(p))
    except Exception:  # noqa: BLE001
        return {}


class IposClient:
    def __init__(self, timeout: float = 15.0):
        self.s = requests.Session()
        self.timeout = timeout
        self.token: str | None = None
        self.employee_id: str | None = None
        self.company_id: str | None = None
        self.full_name: str | None = None

    def _h(self, auth: bool = True) -> dict:
        h = {"accept": "application/json"}
        if auth and self.token:
            h["authorization"] = f"Bearer {self.token}"
        return h

    @staticmethod
    def _parse(r: requests.Response, path: str) -> Any:
        try:
            body = r.json()
        except ValueError:
            raise IposError(f"{path}: HTTP {r.status_code} (phản hồi không phải JSON)")
        if r.status_code >= 400 or (isinstance(body, dict) and body.get("error")):
            err = body.get("error") if isinstance(body, dict) else body
            msg = err.get("message") if isinstance(err, dict) else err
            raise IposError(str(msg or f"HTTP {r.status_code}"))
        return body

    def _get(self, path: str, params: dict | None = None) -> Any:
        return self._parse(self.s.get(f"{BASE_URL}{path}", params=params,
                                      headers=self._h(), timeout=self.timeout), path)

    def _post(self, path: str, payload: dict) -> Any:
        h = self._h(); h["content-type"] = "application/json"
        return self._parse(self.s.post(f"{BASE_URL}{path}", json=payload,
                                       headers=h, timeout=self.timeout), path)

    # -- auth --
    def login(self, username: str, password: str) -> None:
        h = self._h(auth=False)
        h["content-type"] = "application/x-www-form-urlencoded"
        r = self.s.post(f"{BASE_URL}/account/login",
                        data={"username": username, "password": password},
                        headers=h, timeout=self.timeout)
        body = self._parse(r, "/account/login")
        self.token = body.get("access_token")
        if not self.token:
            raise IposError("Sai tài khoản hoặc mật khẩu.")
        claims = decode_jwt(self.token)
        self.employee_id = claims.get("employee_id")
        self.company_id = claims.get("company_id")
        info = body.get("account_info") or {}
        self.full_name = " ".join(x for x in [info.get("first_name"), info.get("last_name")] if x) or username

    def clone(self) -> "IposClient":
        """Bản sao dùng chung token nhưng có Session (kết nối) riêng: để mỗi luồng giành ca gửi song song."""
        c = IposClient(self.timeout)
        c.token, c.employee_id, c.company_id, c.full_name = self.token, self.employee_id, self.company_id, self.full_name
        return c

    def warm(self) -> None:
        """Mở sẵn kết nối TLS tới iPOS (request nhẹ, bỏ qua lỗi) để lúc giờ mở không mất thời gian bắt tay."""
        try:
            self.s.head(f"{BASE_URL}/common/new-city", timeout=5)
        except requests.RequestException:
            pass

    # -- data --
    def working_store_ids(self) -> set[str] | None:
        """Các cửa hàng nhân viên ĐANG LÀM VIỆC (employee_info.store_working_id).

        Chưa có danh sách thì dùng cửa hàng chính (store_id). Trả None nếu iPOS không cho biết gì."""
        ei = self.me().get("employee_info") or {}
        ids = {i for i in (ei.get("store_working_id") or []) if i}
        if not ids and ei.get("store_id"):
            ids = {ei["store_id"]}
        return ids or None

    def stores(self, working_only: bool = False) -> list[dict]:
        """Danh sách cửa hàng. working_only=True chỉ lấy nơi nhân viên đang làm việc
        (store/list trả cả cửa hàng khác của công ty). Không xác định được thì trả đủ, tránh làm trống giao diện."""
        every = self._get("/store/list").get("data", []) or []
        if not working_only:
            return every
        try:
            ids = self.working_store_ids()
        except Exception as e:  # noqa: BLE001
            log.warning("Không lấy được cửa hàng đang làm việc, hiển thị đủ: %s", e)
            return every
        return [s for s in every if s.get("id") in ids] if ids else every

    def register_config_by_day(self, date_in: str) -> dict:
        body = self._get("/work-schedule-config/get-by-employee-v2", {"date_in": date_in})
        return body.get("data", {})

    def store_config(self, store_id: str) -> dict:
        body = self._get("/work-schedule-config/get", {"store_id": store_id})
        return body.get("data", {})

    # -- thông tin bổ sung (CHỈ ĐỌC, chỉ dữ liệu của chính người dùng) --
    def me(self) -> dict:
        return self._get("/account/me").get("data", {}) or {}

    def company(self) -> dict:
        return self._get("/company/info").get("data", {}) or {}

    def notifications(self) -> list:
        return self._get("/notification/list").get("data", []) or []

    def registered(self) -> list:
        return self._get("/work-schedule-register/list").get("data", [])

    def register_shift(self, shift_id: str, date_in: str, store_id: str) -> Any:
        # Body đã kiểm chứng bằng app thật: trường ngày là "date" (KHÔNG phải "date_in").
        return self._post("/work-schedule-register/save",
                          {"shift_id": shift_id, "date": date_in, "store_id": store_id})

    @staticmethod
    def shifts_from_config(cfg: dict) -> list[dict]:
        out = []
        for it in cfg.get("results", []):
            sd = it.get("shift_data") or {}
            if sd.get("id"):
                out.append({"shift_id": sd["id"], "name": sd.get("name"),
                            "time_start": sd.get("time_start"), "time_end": sd.get("time_end")})
        return out
