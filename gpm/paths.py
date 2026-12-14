"""Thư mục dữ liệu của thư viện: cache.json, user_settings.json.

Thứ tự chọn thư mục:
1. set_data_dir(path) gọi trong code;
2. biến môi trường GPM_DATA_DIR;
3. nếu thư mục gpm/ được chép thẳng vào dự án (không cài qua pip): thư mục chứa gpm/;
4. nếu cài qua pip (gpm nằm trong site-packages): thư mục làm việc hiện tại (os.getcwd()).
"""

import os
from pathlib import Path

_PACKAGE_DIR = Path(__file__).resolve().parent


def _default_data_dir():
    env = os.environ.get("GPM_DATA_DIR")
    if env:
        return Path(env).expanduser().resolve()
    if "site-packages" in _PACKAGE_DIR.parts or "dist-packages" in _PACKAGE_DIR.parts:
        return Path.cwd()
    return _PACKAGE_DIR.parent


DATA_DIR = _default_data_dir()


def data_dir():
    """Thư mục dữ liệu đang dùng."""
    return DATA_DIR


def set_data_dir(path):
    """Đổi thư mục dữ liệu (tạo nếu chưa có), nạp lại cài đặt thời gian từ thư mục mới."""
    global DATA_DIR
    DATA_DIR = Path(path).expanduser().resolve()
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    from . import cache, config  # tránh import vòng
    cache.CACHE_PATH = DATA_DIR / "cache.json"
    config.USER_SETTINGS_PATH = DATA_DIR / "user_settings.json"
    config.apply_settings(config.DEFAULT_SETTINGS)
    config.load_settings()
    return DATA_DIR
