import re
import sys
import time
import subprocess
import xml.etree.ElementTree as ET

# Đảm bảo xuất tiếng Việt UTF-8 trên terminal Windows
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

# ==============================================================================
# 1. HÀM LÕI ADB & XỬ LÝ GIAO DIỆN (UI XML)
# ==============================================================================

def invoke_adb_cmd(arguments: list[str], device_id: str = "", *, check: bool = True) -> str:
    cmd = ["adb"]
    if device_id and device_id.strip():
        cmd.extend(["-s", device_id.strip()])
    cmd.extend(arguments)

    creation_flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    result = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=creation_flags,
        timeout=30,
    )
    if check and result.returncode:
        detail = result.stderr.strip() or result.stdout.strip()
        raise RuntimeError(f"ADB thoát với mã {result.returncode}: {detail}")
    return result.stdout.strip()


def get_ui_xml(device_id: str = "") -> str:
    # Ưu tiên xuất trực tiếp qua /dev/tty
    raw = invoke_adb_cmd(["exec-out", "uiautomator", "dump", "/dev/tty"], device_id, check=False)
    match = re.search(r"<hierarchy.*?</hierarchy>", raw, re.DOTALL)
    if match:
        return match.group(0)

    # Dự phòng ghi file tạm nếu giao diện đang chuyển cảnh
    invoke_adb_cmd(["shell", "uiautomator", "dump", "/sdcard/window_dump.xml"], device_id)
    raw_file = invoke_adb_cmd(["exec-out", "cat", "/sdcard/window_dump.xml"], device_id)
    match_file = re.search(r"<hierarchy.*?</hierarchy>", raw_file, re.DOTALL)
    if match_file:
        return match_file.group(0)

    return ""


def tap_node_bounds(node: ET.Element | None, device_id: str = "") -> bool:
    if node is None:
        return False

    bounds_str = node.attrib.get("bounds", "")
    nums = [int(n) for n in re.findall(r"\d+", bounds_str)]
    if len(nums) == 4 and (nums[2] - nums[0]) > 0 and (nums[3] - nums[1]) > 0:
        cx = (nums[0] + nums[2]) // 2
        cy = (nums[1] + nums[3]) // 2
        invoke_adb_cmd(["shell", "input", "tap", str(cx), str(cy)], device_id)
        return True

    return False


# ==============================================================================
# 2. HÀM THAO TÁC TRÊN GOOGLE APP
# ==============================================================================

def click_search_nav_item(device_id: str = "", max_wait_seconds: int = 10) -> bool:
    xpath = (
        ".//node[@class='android.widget.FrameLayout'][@content-desc='Search']"
        "/node[@class='android.widget.LinearLayout'][@resource-id='com.google.android.googlequicksearchbox:id/navigation_bar_item_content_container']"
        "/node[@class='android.widget.FrameLayout'][@resource-id='com.google.android.googlequicksearchbox:id/navigation_bar_item_icon_container']"
    )

    for _ in range(max_wait_seconds):
        xml_str = get_ui_xml(device_id)
        if xml_str:
            try:
                doc = ET.fromstring(xml_str)
                node = doc.find(xpath)
                if node is not None and tap_node_bounds(node, device_id):
                    return True
            except ET.ParseError:
                pass
        time.sleep(1)

    raise TimeoutError(f"Không tìm thấy icon Search trên thanh điều hướng sau {max_wait_seconds} giây.")


def find_and_tap_share(device_id: str = "") -> bool:
    xml_str = get_ui_xml(device_id)
    if not xml_str:
        return False

    try:
        doc = ET.fromstring(xml_str)
    except ET.ParseError:
        return False

    # 1. Tìm trực tiếp nút Share trên thanh công cụ
    share_node = doc.find(".//node[@class='android.widget.ImageButton'][@content-desc='Share link']")
    if share_node is not None and tap_node_bounds(share_node, device_id):
        return True

    # 2. Dự phòng: Mở menu 3 chấm (More options) nếu nút Share bị ẩn
    targets = {"share", "chia sẻ", "share link", "chia sẻ liên kết"}
    for node in doc.iter("node"):
        desc = node.attrib.get("content-desc", "").strip().lower()
        if desc in {"more options", "tùy chọn khác", "more"}:
            if tap_node_bounds(node, device_id):
                time.sleep(1)
                menu_xml = get_ui_xml(device_id)
                if menu_xml:
                    try:
                        menu_doc = ET.fromstring(menu_xml)
                        for m_node in menu_doc.iter("node"):
                            m_text = m_node.attrib.get("text", "").strip().lower()
                            m_desc = m_node.attrib.get("content-desc", "").strip().lower()
                            if m_text in targets or m_desc in targets:
                                return tap_node_bounds(m_node, device_id)
                    except ET.ParseError:
                        pass

    return False

def tap_by_resource_id(resource_id: str, device_id: str = "") -> bool:
    xml_str = get_ui_xml(device_id)
    if not xml_str:
        return False

    try:
        doc = ET.fromstring(xml_str)
        node = doc.find(f".//node[@resource-id='{resource_id}']")
        if node is not None:
            return tap_node_bounds(node, device_id)
    except ET.ParseError:
        pass

    return False

def wrap_share_google_url(url: str) -> str:
    url = url.strip()
    match = re.search(r"^https?://share\.google/([A-Za-z0-9_-]+)", url, re.IGNORECASE)
    if match:
        slug = match.group(1)
        return f"https://www.google.com/share.google?q={slug}"
    return url

# ==============================================================================
# 3. LUỒNG CHÍNH LẤY LINK SHARE.GOOGLE
# ==============================================================================

def get_share_google_link(target_url: str, device_id: str = "", wait_load: float = 6.0) -> str:
    google_pkg = "com.google.android.googlequicksearchbox"

    # 1. Khởi động lại Google App về trạng thái sạch
    invoke_adb_cmd(["shell", "am", "force-stop", google_pkg], device_id)
    time.sleep(0.5)
    invoke_adb_cmd(
        ["shell", "monkey", "-p", google_pkg, "-c", "android.intent.category.LAUNCHER", "1"],
        device_id,
    )
    time.sleep(2)

    # 2. Chuyển sang tab Search để mở ô nhập liệu
    click_search_nav_item(device_id)
    time.sleep(0.8)

    # 3. Nhập URL và nhấn Enter (Keycode 66)
    safe_url = "'" + target_url.replace("'", "'\\''") + "'"
    invoke_adb_cmd(["shell", "input", "text", safe_url], device_id)
    time.sleep(0.6)
    invoke_adb_cmd(["shell", "input", "keyevent", "66"], device_id)

    # 4. Chờ trang web tải xong
    time.sleep(wait_load * 2)

    # 5. Tìm và bấm nút Share (thử tối đa 3 lần)
    shared = False
    for _ in range(3):
        if find_and_tap_share(device_id):
            shared = True
            break
        time.sleep(2)

    if not shared:
        raise RuntimeError("Trang chưa load xong hoặc không tìm thấy nút Share.")

    # 6. Chờ Share Sheet hiện lên và trích xuất link share.google
    time.sleep(2)
    xml_sheet = get_ui_xml(device_id)
    match = re.search(r"https://share\.google/[A-Za-z0-9_-]+", xml_sheet)

    # Đóng Share Sheet
    invoke_adb_cmd(["shell", "input", "keyevent", "4"], device_id)

    # 2. Bấm close_button để đóng trang web
    closed = tap_by_resource_id("com.android.chrome:id/close_button", device_id)
    if not closed:
        time.sleep(0.6)
        tap_by_resource_id("com.android.chrome:id/close_button", device_id)
    time.sleep(0.8)

    if not match:
        raise RuntimeError("Đã mở Share Sheet nhưng không thấy link share.google (kiểm tra đăng nhập Gmail trên Google App).")

    return match.group(0)


# ==============================================================================
# 4. CHẠY THỬ
# ==============================================================================

if __name__ == "__main__":
    target_url = "https://ustoday.shortdrama.info/article/firefighters-dig-through-the-night-for-missing-man-in-california-mudslide-as-boa"
    link = get_share_google_link(target_url=target_url, device_id="emulator-5554")
    print(f"Link tạo được: {link}")
