"""Mã hoá mật khẩu HRM khi lưu DB (Fernet / AES128-CBC + HMAC)."""
from cryptography.fernet import Fernet

from .config import FERNET_KEY

_fernet: Fernet | None = None


def _get() -> Fernet:
    global _fernet
    if _fernet is None:
        if not FERNET_KEY:
            raise RuntimeError("Thiếu FERNET_KEY trong môi trường.")
        _fernet = Fernet(FERNET_KEY.encode())
    return _fernet


def encrypt(plain: str) -> str:
    return _get().encrypt(plain.encode()).decode()


def decrypt(token: str) -> str:
    return _get().decrypt(token.encode()).decode()


def check() -> str | None:
    """None nếu khoá hợp lệ; ngược lại trả mô tả lỗi (không lộ giá trị khoá)."""
    if not FERNET_KEY:
        return "FERNET_KEY đang trống"
    try:
        f = Fernet(FERNET_KEY.encode())
        if f.decrypt(f.encrypt(b"x")) != b"x":
            return "FERNET_KEY mã hoá/giải mã không khớp"
        return None
    except Exception as e:  # noqa: BLE001
        return (f"FERNET_KEY không hợp lệ ({type(e).__name__}): độ dài {len(FERNET_KEY)} ký tự, "
                f"cần 44 ký tự kết thúc bằng '='")
