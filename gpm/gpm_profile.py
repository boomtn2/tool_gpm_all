"""Tìm profile GPMLogin và lấy cổng CDP khi mở trình duyệt."""

import ctypes
import json
import math
import re
import subprocess
import sys
import time
from ctypes.wintypes import RECT
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener

from .browser import CDP_CONNECT_TIMEOUT_MS, _cdp_url, _playwright_api, test_cdp
from .client import GPMClient, GPMError
from .setting import GPM_API_PORT


def list_profile_names(*, api_port=GPM_API_PORT):
    """Trả về danh sách tên profile từ tất cả các trang của Local API."""
    client = GPMClient(api_port)
    return [profile["name"] for profile in client.list_profiles()]


def list_profiles(*, api_port=GPM_API_PORT):
    """Trả về toàn bộ profile [{id, name, ...}] từ Local API."""
    return list(GPMClient(api_port).list_profiles())


_PROFILE_ID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_PORT_RE = re.compile(r"--remote-debugging-port=(\d+)")


def running_profile_ports():
    """Trả về {profile_id: cổng CDP} của các profile GPM đang chạy (đọc dòng lệnh tiến trình chrome)."""
    if sys.platform != "win32":
        return {}
    command = (
        "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | "
        "ForEach-Object { $_.CommandLine }"
    )
    try:
        output = subprocess.run(
            ["powershell", "-NoProfile", "-Command", command],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return {}
    ports = {}
    for line in output.splitlines():
        port, profile = _PORT_RE.search(line), _PROFILE_ID_RE.search(line)
        if port and profile:
            ports.setdefault(profile.group(0), int(port.group(1)))
    return ports


def find_running_profile_port(profile_id):
    """Cổng CDP của profile đang chạy, hoặc None."""
    return running_profile_ports().get(profile_id)


def find_profile_id_by_port(port):
    """Id profile đang chạy ở cổng CDP này, hoặc None."""
    return next((pid for pid, p in running_profile_ports().items() if p == port), None)


CDP_READY_TIMEOUT_SECONDS = 30


def _cdp_ready(port):
    """Kiểm tra cổng CDP mà không in log."""
    try:
        with build_opener(ProxyHandler({})).open(f"{_cdp_url(port)}/json/version", timeout=2) as response:
            return bool(json.load(response).get("webSocketDebuggerUrl"))
    except (URLError, OSError, ValueError):
        return False


def _cdp_alive(port):
    try:
        test_cdp(port)
        return True
    except GPMError:
        return False


def open_profile(profile_id, *, api_port=GPM_API_PORT):
    """Mở profile theo id và trả về cổng CDP.

    Profile đang mở sẵn thì dùng cổng của tiến trình đang chạy (GPM có thể trả ProfileInUse
    hoặc một cổng không hoạt động trong trường hợp này).
    """
    running = find_running_profile_port(profile_id)
    if running and _cdp_alive(running):
        print(f"Profile đang mở sẵn, dùng cổng CDP đang chạy: {running}")
        return running

    try:
        info = GPMClient(api_port).start_profile(profile_id) or {}
    except GPMError as error:
        if "ProfileInUse" not in str(error):
            raise
        raise GPMError(
            "GPM báo profile đang được dùng (ProfileInUse) nhưng không tìm thấy tiến trình chrome "
            "có cổng CDP hoạt động. Hãy đóng profile trong GPMLogin rồi mở lại."
        ) from error

    port = info.get("remote_debugging_port")
    if type(port) is not int or not 1 <= port <= 65535:
        raise GPMError(f"GPMLogin không trả về cổng CDP hợp lệ cho profile {profile_id!r}: {info}")

    print(f"GPMLogin đã khởi động profile, cổng CDP {port}. Đợi trình duyệt sẵn sàng (tối đa {CDP_READY_TIMEOUT_SECONDS}s)...")
    deadline = time.monotonic() + CDP_READY_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        if _cdp_ready(port):
            return port
        time.sleep(1)
    running = find_running_profile_port(profile_id)
    raise GPMError(
        f"GPMLogin trả cổng {port} nhưng sau {CDP_READY_TIMEOUT_SECONDS}s trình duyệt vẫn không mở CDP. "
        + (f"Tiến trình chrome của profile đang dùng cổng {running}." if running
           else "Không thấy tiến trình chrome của profile: có thể trình duyệt đã tắt hoặc khởi động lỗi.")
    )


def open_profile_by_name(profile_name, *, api_port=GPM_API_PORT):
    """Mở profile theo tên đầy đủ và trả về cổng CDP thực tế dưới dạng số nguyên."""
    if not profile_name.strip():
        raise GPMError("Tên profile phải có nội dung.")

    client = GPMClient(api_port)
    name = profile_name.casefold()
    matches = [
        profile for profile in client.list_profiles()
        if profile["name"].casefold() == name
    ]
    if not matches:
        raise GPMError(f"Không tìm thấy profile GPM có tên {profile_name!r}.")
    if len(matches) > 1:
        raise GPMError(f"Có nhiều profile GPM trùng tên {profile_name!r}.")

    return open_profile(matches[0]["id"], api_port=api_port)


def _primary_work_area():
    if sys.platform != "win32":
        raise GPMError("Chức năng xếp cửa sổ yêu cầu Windows.")
    area = RECT()
    if not ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(area), 0):
        raise GPMError("Không đọc được vùng làm việc của màn hình chính.")
    return area


def grid_shape(total):
    """Số (cột, hàng) để xếp total cửa sổ: lưới gần vuông, ưu tiên nhiều cột vì màn hình nằm ngang."""
    total = max(1, total)
    cols = math.ceil(math.sqrt(total))
    rows = math.ceil(total / cols)
    return cols, rows


def grid_bounds(slot, total):
    """Vị trí ô thứ slot (từ 0) trong lưới total ô phủ kín vùng làm việc của màn hình chính."""
    area = _primary_work_area()
    cols, rows = grid_shape(total)
    row, col = divmod(slot % (cols * rows), cols)
    xs = [area.left + (area.right - area.left) * i // cols for i in range(cols + 1)]
    ys = [area.top + (area.bottom - area.top) * i // rows for i in range(rows + 1)]
    return {"left": xs[col], "top": ys[row], "width": xs[col + 1] - xs[col], "height": ys[row + 1] - ys[row]}


def _set_window_state(port, bounds):
    """Đổi vị trí/kích thước hoặc trạng thái (normal/minimized) cửa sổ trình duyệt ở cổng CDP."""
    api = _playwright_api()
    try:
        with api.sync_playwright() as playwright:
            browser = playwright.chromium.connect_over_cdp(_cdp_url(port), timeout=CDP_CONNECT_TIMEOUT_MS)
            page = next((p for c in browser.contexts for p in c.pages if not p.url.startswith("devtools:")), None)
            if page is None:
                raise GPMError(f"Trình duyệt ở cổng {port} chưa có tab để xác định cửa sổ.")
            cdp = page.context.new_cdp_session(page)
            window_id = cdp.send("Browser.getWindowForTarget")["windowId"]
            if bounds.get("windowState") != "minimized":
                # Cửa sổ đang phóng to/thu nhỏ phải về normal trước thì mới đặt được vị trí.
                cdp.send("Browser.setWindowBounds", {"windowId": window_id, "bounds": {"windowState": "normal"}})
            cdp.send("Browser.setWindowBounds", {"windowId": window_id, "bounds": bounds})
            cdp.detach()
    except api.Error as error:
        raise GPMError(f"Không chỉnh được cửa sổ trình duyệt ở cổng {port}: {error}") from error


def place_window(port, slot, total):
    """Đặt cửa sổ profile vào ô slot của lưới total ô. Trả về vị trí đã đặt."""
    bounds = grid_bounds(slot, total)
    _set_window_state(port, bounds)
    return bounds


def minimize_window(port):
    _set_window_state(port, {"windowState": "minimized"})


def open_four_profiles(profile_names, *, api_port=GPM_API_PORT):
    """Xếp bốn profile Chromium thành lưới 2×2 và trả về cổng CDP theo tên."""
    names = list(profile_names)
    if len(names) != 4 or any(not name.strip() for name in names):
        raise GPMError("Cần truyền đúng bốn tên profile có nội dung.")
    if len({name.casefold() for name in names}) != 4:
        raise GPMError("Bốn tên profile phải khác nhau.")

    area = _primary_work_area()
    x = (area.left, (area.left + area.right) // 2, area.right)
    y = (area.top, (area.top + area.bottom) // 2, area.bottom)
    api = _playwright_api()
    ports = {}
    with api.sync_playwright() as playwright:
        for index, name in enumerate(names):
            port = open_profile_by_name(name, api_port=api_port)
            row, col = divmod(index, 2)
            try:
                browser = playwright.chromium.connect_over_cdp(
                    _cdp_url(port), timeout=CDP_CONNECT_TIMEOUT_MS
                )
                page = next(
                    (page for context in browser.contexts for page in context.pages
                     if not page.url.startswith("devtools:")),
                    None,
                )
                if page is None:
                    raise GPMError(f"Profile {name!r} chưa có tab để xác định cửa sổ.")
                cdp = page.context.new_cdp_session(page)
                window_id = cdp.send("Browser.getWindowForTarget")["windowId"]
                cdp.send("Browser.setWindowBounds", {
                    "windowId": window_id, "bounds": {"windowState": "normal"}
                })
                cdp.send("Browser.setWindowBounds", {
                    "windowId": window_id,
                    "bounds": {
                        "left": x[col], "top": y[row],
                        "width": x[col + 1] - x[col], "height": y[row + 1] - y[row],
                    },
                })
                cdp.detach()
            except api.Error as error:
                raise GPMError(f"Không xếp được cửa sổ của profile {name!r}: {error}") from error
            ports[name] = port
    return ports
