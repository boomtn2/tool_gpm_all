"""Địa chỉ kết nối GPMLogin.

Đổi được bằng biến môi trường (đặt trước khi import gpm), không cần sửa file khi đã cài qua pip:
    GPM_BASE_URL      mặc định http://127.0.0.1
    GPM_API_PORT      mặc định 9495 (cổng Local API của GPMLogin)
    GPM_CDP_PORT      mặc định 55238 (cổng CDP cho hàm cấp thấp khi không truyền port)
"""

import os

GPM_BASE_URL = os.environ.get("GPM_BASE_URL", "http://127.0.0.1").rstrip("/")
GPM_API_PORT = int(os.environ.get("GPM_API_PORT", "9495"))
# Cổng CDP mặc định cho các hàm cấp thấp khi không truyền port (nên luôn truyền port rõ ràng).
DEFAULT_CDP_PORT = int(os.environ.get("GPM_CDP_PORT", "55238"))
