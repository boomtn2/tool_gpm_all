"""Đọc danh sách công việc từ file Excel (.xlsx) và tạo file Excel mẫu.

    write_template(path, pages=None)                 -> tạo file mẫu (kèm sheet Page đã lưu nếu truyền pages)
    read_jobs(path, profiles, pages)                 -> (jobs, errors)

profiles: [{"id", "name"}] (danh sách profile GPM).
pages:    [{"id", "name", "profiles": [tên profile, ...]}] (Page đã lưu, xem gpm.cache.all_pages()).
Cần thư viện openpyxl (pip install openpyxl).
"""

import unicodedata
import uuid
from datetime import date, datetime, time
from pathlib import Path

from .jobs import SCHEDULE_FORMAT, parse_schedule, validate_job

SHEET_JOBS = "Cong viec"
SHEET_GUIDE = "Huong dan"
SHEET_PAGES = "Page da luu"

# (khoá, tiêu đề cột trong file mẫu, bắt buộc, độ rộng, mô tả)
FIELDS = [
    ("schedule", "Hẹn giờ", False, 18,
     "Để trống = chạy ngay. Nhập 14:30, 25/12 08:00, 25/12/2026 08:00 hoặc ô kiểu ngày giờ của Excel. "
     "Chỉ nhập giờ mà giờ đó hôm nay đã qua thì hiểu là ngày mai."),
    ("page_id", "ID Page", True, 20,
     "ID số của Page (xem sheet 'Page da luu'). Có thể bỏ trống nếu điền đúng Tên Page đã lưu."),
    ("page_name", "Tên Page", False, 24,
     "Tên Page dùng để chuyển Page. Bỏ trống thì lấy theo ID Page từ danh sách Page đã lưu."),
    ("profile", "Profile", False, 26,
     "Tên profile GPM. Bỏ trống thì tự chọn profile đã tải Page này."),
    ("video", "Đường dẫn video", True, 45,
     "Đường dẫn đầy đủ (C:\\Videos\\a.mp4) hoặc đường dẫn tương đối so với thư mục chứa file Excel."),
    ("caption", "Caption", True, 50,
     "Mô tả Reel. Dòng đầu là title dùng để tìm Reel sau khi đăng (hashtag được bỏ qua khi so khớp). "
     "Xuống dòng trong ô bằng Alt+Enter."),
    ("comment", "Bình luận", True, 40, "Nội dung bình luận vào Reel sau khi tìm thấy."),
]

# Tên cột khác vẫn nhận (không dấu, không phân biệt hoa thường).
ALIASES = {
    "schedule": ["hen gio", "gio hen", "schedule", "time", "thoi gian"],
    "page_id": ["id page", "page id", "page_id", "id"],
    "page_name": ["ten page", "page", "page name", "page_name"],
    "profile": ["profile", "ten profile", "profile name"],
    "video": ["duong dan video", "video", "file video", "video path"],
    "caption": ["caption", "mo ta", "title", "description", "des"],
    "comment": ["binh luan", "comment"],
}


def _plain(text):
    text = unicodedata.normalize("NFD", str(text or "")).replace("đ", "d").replace("Đ", "D")
    text = "".join(c for c in text if unicodedata.category(c) != "Mn")
    return " ".join(text.replace("_", " ").split()).casefold()


def _openpyxl():
    try:
        import openpyxl
    except ImportError as error:
        raise RuntimeError("Cần cài openpyxl để dùng file Excel: python -m pip install openpyxl") from error
    return openpyxl


def write_template(path, pages=None):
    """Tạo file Excel mẫu: sheet công việc (có 2 dòng ví dụ), sheet hướng dẫn và sheet Page đã lưu."""
    openpyxl = _openpyxl()
    from openpyxl.comments import Comment
    from openpyxl.styles import Alignment, Font, PatternFill

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = SHEET_JOBS
    head_fill = PatternFill("solid", fgColor="1F4E78")
    need_fill = PatternFill("solid", fgColor="C00000")
    for col, (_key, title, required, width, note) in enumerate(FIELDS, start=1):
        cell = ws.cell(row=1, column=col, value=title + (" *" if required else ""))
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = need_fill if required else head_fill
        cell.alignment = Alignment(vertical="center", wrap_text=True)
        cell.comment = Comment(note, "Mẫu")
        ws.column_dimensions[cell.column_letter].width = width
    ws.row_dimensions[1].height = 30
    ws.freeze_panes = "A2"

    first = (pages or [None])[0]
    examples = [
        ["", first["id"] if first else "61500000000000", first["name"] if first else "Tên Page của bạn", "",
         r"C:\Videos\video1.mp4",
         "Storm floods Ventura County homes #VenturaCounty #CaliforniaStorm\nChi tiết thêm ở dòng 2.",
         "Xem thêm tại link trong bio!"],
        ["20:30", first["id"] if first else "61500000000000", "", "",
         "videos\\video2.mp4", "Tiêu đề video thứ hai #BreakingNewsUS", "Bình luận cho video 2"],
    ]
    for r, row in enumerate(examples, start=2):
        for c, value in enumerate(row, start=1):
            ws.cell(row=r, column=c, value=value).alignment = Alignment(vertical="top", wrap_text=True)

    guide = wb.create_sheet(SHEET_GUIDE)
    guide.column_dimensions["A"].width = 22
    guide.column_dimensions["B"].width = 12
    guide.column_dimensions["C"].width = 100
    for c, title in enumerate(("Cột", "Bắt buộc", "Cách điền"), start=1):
        guide.cell(row=1, column=c, value=title).font = Font(bold=True)
    for r, (_key, title, required, _w, note) in enumerate(FIELDS, start=2):
        guide.cell(row=r, column=1, value=title)
        guide.cell(row=r, column=2, value="Có" if required else "Không")
        guide.cell(row=r, column=3, value=note).alignment = Alignment(wrap_text=True, vertical="top")
    tips = [
        "Mỗi dòng ở sheet 'Cong viec' là một video cần đăng. Xoá 2 dòng ví dụ trước khi nhập.",
        "Cột có dấu * (nền đỏ) là bắt buộc. ID Page có thể thay bằng Tên Page nếu tên đó đã lưu và không trùng.",
        "Nhiều dòng cùng profile sẽ chạy lần lượt; các profile khác nhau chạy song song.",
        "Dòng trống bị bỏ qua. Dòng lỗi được báo kèm số dòng, các dòng đúng vẫn được nhập.",
    ]
    for i, tip in enumerate(tips, start=len(FIELDS) + 3):
        guide.cell(row=i, column=1, value="•")
        guide.cell(row=i, column=3, value=tip).alignment = Alignment(wrap_text=True)

    if pages:
        sp = wb.create_sheet(SHEET_PAGES)
        for c, (title, width) in enumerate((("Tên Page", 30), ("ID Page", 22), ("Profile đã tải Page", 60)), start=1):
            sp.cell(row=1, column=c, value=title).font = Font(bold=True)
            sp.column_dimensions[sp.cell(row=1, column=c).column_letter].width = width
        for r, page in enumerate(pages, start=2):
            sp.cell(row=r, column=1, value=page["name"])
            sp.cell(row=r, column=2, value=str(page["id"])).number_format = "@"
            sp.cell(row=r, column=3, value=", ".join(page.get("profiles", [])))
        sp.freeze_panes = "A2"

    # ID Page là dãy số dài: định dạng văn bản để Excel không đổi thành 6.15E+13.
    for r in range(2, 501):
        ws.cell(row=r, column=2).number_format = "@"
    wb.save(path)
    return Path(path)


def _cell_text(value):
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)  # ID Page bị Excel lưu thành số
    return str(value).strip()


def _schedule_value(value):
    """Ô giờ hẹn -> chuỗi SCHEDULE_FORMAT hoặc ''. Ném ValueError nếu sai."""
    if value in (None, ""):
        return ""
    if isinstance(value, datetime):
        return value.strftime(SCHEDULE_FORMAT)
    if isinstance(value, time):
        value = value.strftime("%H:%M")
    elif isinstance(value, date):
        raise ValueError("Giờ hẹn chỉ có ngày, thiếu giờ.")
    when = parse_schedule(str(value))
    return when.strftime(SCHEDULE_FORMAT) if when else ""


def read_jobs(path, profiles, pages, *, check_video=True):
    """Đọc sheet công việc. Trả về (jobs, errors); errors là chuỗi 'Dòng N: ...'.

    Dòng hợp lệ thành job (xem gpm.jobs); dòng lỗi không được đưa vào jobs.
    """
    openpyxl = _openpyxl()
    path = Path(path)
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    ws = wb[SHEET_JOBS] if SHEET_JOBS in wb.sheetnames else wb.worksheets[0]
    rows = ws.iter_rows(values_only=True)
    header = next(rows, None)
    if not header:
        return [], ["File Excel trống."]

    columns = {}
    for index, title in enumerate(header):
        plain = _plain(title).rstrip(" *")
        for key, names in ALIASES.items():
            if plain in names and key not in columns:
                columns[key] = index
    missing = [title for key, title, required, *_ in FIELDS
               if required and key not in columns and key != "page_id"]
    if "page_id" not in columns and "page_name" not in columns:
        missing.insert(0, "ID Page (hoặc Tên Page)")
    if missing:
        return [], [f"Thiếu cột: {', '.join(missing)}. Hãy dùng file Excel mẫu."]

    profile_ids = {p["name"]: p["id"] for p in profiles}
    profile_by_plain = {_plain(p["name"]): p["name"] for p in profiles}
    page_by_id = {str(p["id"]): p for p in pages}
    pages_by_name = {}
    for page in pages:
        pages_by_name.setdefault(_plain(page["name"]), []).append(page)

    jobs, errors = [], []
    for row_number, row in enumerate(rows, start=2):
        def get(key):
            index = columns.get(key)
            return row[index] if index is not None and index < len(row) else None

        values = {key: get(key) for key in columns}
        if all(_cell_text(v) == "" for v in values.values()):
            continue  # dòng trống
        row_errors = []

        page_id = _cell_text(get("page_id"))
        page_name = _cell_text(get("page_name"))
        page = page_by_id.get(page_id)
        if not page_id and page_name:
            found = pages_by_name.get(_plain(page_name), [])
            if len(found) == 1:
                page = found[0]
                page_id = str(page["id"])
            elif len(found) > 1:
                row_errors.append(f"Tên Page '{page_name}' trùng {len(found)} Page, hãy điền ID Page.")
            else:
                row_errors.append(f"Không tìm thấy Page tên '{page_name}' trong Page đã lưu, hãy điền ID Page.")
        if page and not page_name:
            page_name = page["name"]

        profile_text = _cell_text(get("profile"))
        if profile_text:
            profile_name = profile_by_plain.get(_plain(profile_text))
            if not profile_name:
                row_errors.append(f"Không có profile tên '{profile_text}' trong danh sách profile GPM.")
        else:
            owners = [n for n in (page or {}).get("profiles", []) if n in profile_ids]
            profile_name = owners[0] if owners else ""
            if not owners and page_id:
                row_errors.append("Không biết profile nào quản lý Page này: điền cột Profile hoặc tải Page "
                                  "cho profile trước.")

        video = _cell_text(get("video"))
        if video and not Path(video).is_absolute():
            video = str((path.parent / video).resolve())

        try:
            schedule = _schedule_value(get("schedule"))
        except ValueError as error:
            schedule = ""
            row_errors.append(str(error))

        job = {
            "id": uuid.uuid4().hex,
            "profile_name": profile_name or "",
            "profile_id": profile_ids.get(profile_name, ""),
            "page_name": page_name,
            "page_id": page_id,
            "video": video,
            "caption": _cell_text(get("caption")),
            "comment": _cell_text(get("comment")),
            "schedule": schedule,
        }
        # Báo đủ mọi lỗi của dòng một lần (bỏ lỗi "chưa có profile" nếu đã báo lý do cụ thể ở trên).
        row_errors += [e for e in validate_job(job, check_video=check_video)
                       if not (row_errors and e.startswith("Chưa có profile"))]
        if row_errors:
            errors.append(f"Dòng {row_number}: " + " ".join(row_errors))
        else:
            jobs.append(job)
    wb.close()
    return jobs, errors
