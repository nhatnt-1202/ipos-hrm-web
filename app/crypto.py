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
