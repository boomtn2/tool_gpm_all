"""Điểm vào khi đóng gói exe cho công cụ thuê số Shopee (ui_otp).

Build: .venv/Scripts/pyinstaller ShopeeOtpTool.spec
"""

import os
import sys
from pathlib import Path

if getattr(sys, "frozen", False):
    APP_DIR = Path(sys.executable).resolve().parent
    # cache.json / cài đặt GPM để cạnh file exe.
    os.environ.setdefault("GPM_DATA_DIR", str(APP_DIR))
    # Bản không có cửa sổ console: stdout/stderr là None, ghi nhật ký ra file cạnh exe.
    if sys.stdout is None or sys.stderr is None:
        log = open(APP_DIR / "ShopeeOtpTool.log", "a", encoding="utf-8", errors="replace", buffering=1)
        sys.stdout = sys.stdout or log
        sys.stderr = sys.stderr or log

import ui_otp  # noqa: E402



def selftest():
    """ShopeeOtpTool.exe --selftest : kiểm tra Playwright, GPMLogin và 5totp, ghi kết quả ra log."""
    checks = []
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright():
            pass
        checks.append("playwright: OK")
    except Exception as error:
        checks.append(f"playwright: LỖI {error}")
    try:
        from gpm.client import GPMClient
        checks.append(f"gpm: OK, {len(list(GPMClient().list_profiles()))} profile")
    except Exception as error:
        checks.append(f"gpm: LỖI {error}")
    try:
        from otp_5totp import KEY_FILE, FiveTotpClient
        checks.append(f"key file: {KEY_FILE}")
        checks.append(f"5totp: OK, số dư {FiveTotpClient.from_env().balance()}")
    except Exception as error:
        checks.append(f"5totp: LỖI {error}")
    print("\n".join(checks), flush=True)


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        selftest()
    else:
        ui_otp.main()
