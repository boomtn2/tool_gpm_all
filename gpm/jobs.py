"""Mô hình "công việc" (job) dùng chung cho giao diện, file Excel và code gọi thư viện.

Một job là dict:
    {
        "profile_name": str, "profile_id": str,   # profile GPM sẽ đăng
        "page_name": str, "page_id": str,         # Page cần chuyển sang và quét Reel
        "video": str,                             # đường dẫn file video
        "caption": str, "comment": str,           # mô tả Reel và nội dung bình luận
        "schedule": "YYYY-MM-DD HH:MM" | "",      # giờ hẹn, rỗng = chạy ngay
    }
"""

from datetime import datetime, timedelta
from pathlib import Path


SCHEDULE_FORMAT = "%Y-%m-%d %H:%M"


def parse_schedule(text, now=None):
    """Đọc giờ hẹn. Nhận 'HH:MM', 'DD/MM HH:MM', 'DD/MM/YYYY HH:MM' hoặc 'YYYY-MM-DD HH:MM'.

    Trả về datetime, hoặc None nếu để trống. Chỉ nhập 'HH:MM' mà giờ đó hôm nay đã qua thì hiểu là ngày mai.
    Ném ValueError nếu sai định dạng.
    """
    text = " ".join((text or "").split())
    if not text:
        return None
    now = now or datetime.now()
    for fmt in ("%H:%M", "%d/%m %H:%M", "%d/%m/%Y %H:%M", SCHEDULE_FORMAT):
        try:
            value = datetime.strptime(text, fmt)
        except ValueError:
            continue
        if fmt == "%H:%M":
            value = now.replace(hour=value.hour, minute=value.minute, second=0, microsecond=0)
            if value <= now:
                value += timedelta(days=1)
        elif fmt == "%d/%m %H:%M":
            value = value.replace(year=now.year)
        return value
    raise ValueError(f"Giờ hẹn '{text}' sai định dạng. Dùng HH:MM, DD/MM HH:MM hoặc DD/MM/YYYY HH:MM.")


def job_schedule(job):
    value = job.get("schedule")
    return datetime.strptime(value, SCHEDULE_FORMAT) if value else None


def format_schedule(value, now=None):
    """'14:30' nếu là hôm nay, 'mai 08:00', hoặc '25/12 08:00'."""
    if value is None:
        return ""
    today = (now or datetime.now()).date()
    if value.date() == today:
        return value.strftime("%H:%M")
    if value.date() == today + timedelta(days=1):
        return "mai " + value.strftime("%H:%M")
    if value.year != today.year:
        return value.strftime("%d/%m/%Y %H:%M")
    return value.strftime("%d/%m %H:%M")


def format_remaining(seconds):
    seconds = max(0, int(seconds))
    days, seconds = divmod(seconds, 86400)
    hours, rest = divmod(seconds, 3600)
    if days:
        return f"{days} ngày {hours}g"
    return f"{hours}g{rest // 60:02d}p" if hours else f"{rest // 60}p{rest % 60:02d}s"


def validate_job(job, *, check_video=True):
    """Trả về danh sách lỗi của một job (rỗng nếu hợp lệ)."""
    errors = []
    if not job.get("profile_id"):
        errors.append("Chưa có profile (hoặc không tìm thấy profile quản lý Page này).")
    if not job.get("page_name"):
        errors.append("Chưa có tên Page.")
    if not str(job.get("page_id", "")).isdigit():
        errors.append("ID Page phải là dãy số.")
    if check_video and not Path(job.get("video") or "").is_file():
        errors.append(f"Không thấy file video: {job.get('video') or '(trống)'}")
    if not job.get("caption"):
        errors.append("Caption đang trống.")
    if not job.get("comment"):
        errors.append("Bình luận đang trống.")
    if job.get("schedule"):
        try:
            datetime.strptime(job["schedule"], SCHEDULE_FORMAT)
        except ValueError:
            errors.append(f"Giờ hẹn '{job['schedule']}' phải có dạng YYYY-MM-DD HH:MM.")
    return errors
