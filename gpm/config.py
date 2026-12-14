"""Cấu hình GPMLogin và luồng đăng Reel.

Các tham số thời gian trong EDITABLE_SETTINGS sửa được trên giao diện (nút "⚙ Cài đặt"),
giá trị đã sửa lưu ở user_settings.json và được nạp đè lên giá trị mặc định dưới đây.
"""

import json
from pathlib import Path


REEL_CREATE_URL = "https://www.facebook.com/reels/create"
PROFILE_URL = "https://www.facebook.com/profile.php"

UPLOAD_FORM_DELAY_SECONDS = 2
NEXT_STEP_DELAY_SECONDS = 2
EDITOR_DELAY_SECONDS = 0.5
POST_BUTTON_DELAY_SECONDS = 0.5
COMMENT_BUTTON_DELAY_SECONDS = 1
REEL_PUBLISH_DELAY_SECONDS = 60

# Nghỉ ngẫu nhiên giữa các bước (sau khi tải trang, bấm nút, chuyển Page, đăng bài)
# để thao tác chậm lại giống người dùng. Tăng hai số này nếu muốn chậm hơn nữa.
STEP_DELAY_MIN_SECONDS = 3
STEP_DELAY_MAX_SECONDS = 6

NEXT_BUTTON_XPATH = (
    '//div[@role="button" and (@aria-label="Next" or @aria-label="Tiếp") and not(@aria-disabled="true") '
    'and not(ancestor-or-self::*[@aria-hidden="true"])]'
)
POST_BUTTON_XPATH = (
    '//div[@role="button" and (@aria-label="Post" or @aria-label="Đăng") and not(@aria-disabled="true") '
    'and not(ancestor-or-self::*[@aria-hidden="true"])]'
)
NEXT_LABEL_XPATH = '//span[normalize-space()="Next" or normalize-space()="Tiếp"]'
POST_LABEL_XPATH = '//span[normalize-space()="Post" or normalize-space()="Đăng"]'

# Thời gian chờ nút Tiếp/Đăng hiện và hết bị khoá (ví dụ khi video còn đang tải lên).
BUTTON_WAIT_SECONDS = 60

# Sau khi đăng: cứ mỗi PAGE_REEL_POLL_SECONDS quét trang Page một lần, tối đa PAGE_REEL_WAIT_TIMEOUT_SECONDS.
PAGE_REEL_POLL_SECONDS = 60
PAGE_REEL_WAIT_TIMEOUT_SECONDS = 20 * 60

NOTIFICATIONS_URL ="https://www.facebook.com/notifications"
NOTIFICATION_RENDER_DELAY_SECONDS = 3
NOTIFICATION_POLL_SECONDS = 30
NOTIFICATION_WAIT_TIMEOUT_SECONDS = 30 * 60

# Thời gian tối đa đợi một phần tử giao diện xuất hiện (thay cho sleep cố định).
UI_READY_TIMEOUT_SECONDS = 180
# Sau khi chọn video, Facebook cần thời gian xử lý trước khi hiện giao diện soạn Reel.
UPLOAD_UI_TIMEOUT_SECONDS = 120
# Thời gian tối đa đợi video upload xong (thanh % biến mất).
UPLOAD_TIMEOUT_SECONDS = 600

# Khi xếp nhiều profile trên màn hình: trang luôn được hiển thị như màn hình rộng VIEWPORT_WIDTH px
# (thu nhỏ hình cho vừa cửa sổ) để Facebook giữ bố cục desktop. 0 = tắt.
VIEWPORT_WIDTH = 1366


# (tên biến, nhãn, đơn vị hiển thị, hệ số đổi từ đơn vị hiển thị sang giây)
EDITABLE_SETTINGS = [
    ("UI_READY_TIMEOUT_SECONDS", "Đợi phần tử giao diện xuất hiện tối đa", "giây", 1),
    ("BUTTON_WAIT_SECONDS", "Đợi nút Tiếp/Đăng hiện và hết bị khoá tối đa", "giây", 1),
    ("UPLOAD_UI_TIMEOUT_SECONDS", "Đợi giao diện soạn Reel sau khi chọn video tối đa", "giây", 1),
    ("UPLOAD_TIMEOUT_SECONDS", "Đợi video upload xong tối đa", "giây", 1),
    ("STEP_DELAY_MIN_SECONDS", "Nghỉ ngẫu nhiên giữa các bước: từ", "giây", 1),
    ("STEP_DELAY_MAX_SECONDS", "Nghỉ ngẫu nhiên giữa các bước: đến", "giây", 1),
    ("REEL_PUBLISH_DELAY_SECONDS", "Đợi sau khi bấm Đăng rồi mới quét trang Page", "giây", 1),
    ("PAGE_REEL_POLL_SECONDS", "Quét trang Page mỗi", "giây", 1),
    ("PAGE_REEL_WAIT_TIMEOUT_SECONDS", "Quét trang Page tối đa", "phút", 60),
    ("VIEWPORT_WIDTH", "Bề rộng trang khi chạy nhiều profile (0 = tắt thu nhỏ)", "px", 1),
]
DEFAULT_SETTINGS = {name: globals()[name] for name, *_ in EDITABLE_SETTINGS}
from .paths import DATA_DIR as _DATA_DIR

USER_SETTINGS_PATH = _DATA_DIR / "user_settings.json"  # đổi bằng gpm.set_data_dir()


def current_settings():
    return {name: globals()[name] for name, *_ in EDITABLE_SETTINGS}


def validate_settings(values):
    """Trả về danh sách lỗi (rỗng nếu hợp lệ). values tính bằng giây."""
    errors = []
    for name, label, *_ in EDITABLE_SETTINGS:
        value = values.get(name)
        if not isinstance(value, (int, float)) or value < 0:
            errors.append(f"{label}: phải là số không âm.")
    if not errors and values["STEP_DELAY_MIN_SECONDS"] > values["STEP_DELAY_MAX_SECONDS"]:
        errors.append("Nghỉ ngẫu nhiên: 'từ' phải nhỏ hơn hoặc bằng 'đến'.")
    if not errors and 0 < values["VIEWPORT_WIDTH"] < 800:
        errors.append("Bề rộng trang: để 0 (tắt) hoặc từ 800 px trở lên.")
    if not errors and values["PAGE_REEL_POLL_SECONDS"] <= 0:
        errors.append("Quét trang Page mỗi: phải lớn hơn 0.")
    return errors


def apply_settings(values):
    """Áp dụng ngay cho lần chạy hiện tại (các module đọc config.X lúc chạy)."""
    for name, *_ in EDITABLE_SETTINGS:
        if name in values:
            globals()[name] = values[name]


def save_settings(values):
    errors = validate_settings(values)
    if errors:
        raise ValueError("\n".join(errors))
    apply_settings(values)
    tmp = USER_SETTINGS_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(current_settings(), ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(USER_SETTINGS_PATH)


def load_settings():
    try:
        data = json.loads(USER_SETTINGS_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return
    except (OSError, ValueError) as error:
        print(f"Không đọc được {USER_SETTINGS_PATH.name} ({error}), dùng cài đặt mặc định.")
        return
    values = {**current_settings(), **{k: v for k, v in data.items() if k in DEFAULT_SETTINGS}}
    errors = validate_settings(values)
    if errors:
        print(f"{USER_SETTINGS_PATH.name} có giá trị sai, dùng cài đặt mặc định: {' '.join(errors)}")
        return
    apply_settings(values)


load_settings()
