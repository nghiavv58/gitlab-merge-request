"""Biến môi trường. Trên GitHub Actions: secret của repo (workflow truyền vào env). Chạy máy local: file .env
(không commit, xem .env.example). KHÔNG log giá trị: chỉ log tên biến có / thiếu."""
import logs  # noqa: F401  (bật ghi log ra file logs/)
from environs import Env
from loguru import logger

env = Env()
env.read_env()   # có .env thì đọc, không có thì thôi (Actions)


def required(name: str) -> str:
    value = env.str(name, "").strip()
    if not value:
        logger.error(f"Thiếu biến môi trường {name}")
        raise SystemExit(f"thiếu biến môi trường {name}")
    return value


def optional(name: str, default: str = "") -> str:
    return env.str(name, default).strip()
