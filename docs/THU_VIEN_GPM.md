# gpm-reel: thư viện đăng Reel và bình luận Facebook qua GPMLogin

Phiên bản 1.0.0 · tên gói khi cài: `gpm-reel` · tên dùng khi import: `gpm`

Tài liệu này dành cho lập trình viên Python muốn dùng thư viện trong một dự án khác, không cần giao diện `ui.py`.

Thư viện làm được:

- Mở, đóng và liệt kê profile GPMLogin. Profile nào đang mở sẵn thì dùng lại cổng CDP của nó.
- Chuyển sang một Page, đăng Reel, tìm Reel vừa đăng bằng cách quét trang Page và so khớp caption (bỏ qua hashtag), rồi bình luận vào Reel đó.
- Chạy nhiều profile song song, hẹn giờ, đọc danh sách công việc từ Excel.
- Lưu tiến độ từng giai đoạn để chạy tiếp sau khi máy tắt đột ngột mà không đăng trùng.
- Xếp cửa sổ nhiều profile thành lưới và giữ bố cục desktop khi cửa sổ nhỏ.

## 1. Yêu cầu

| Thành phần | Ghi chú |
|---|---|
| Windows 10/11 | Hàm xếp cửa sổ và dò tiến trình profile dùng API của Windows. |
| Python 3.10 trở lên | |
| GPMLogin đang chạy, bật Local API | Mặc định `http://127.0.0.1:9495`. Bản đã thử: GPMLogin Global v5.1.8. |
| `playwright` | Tự cài cùng gói. Thư viện chỉ điều khiển trình duyệt của GPM qua CDP, nên **không cần** chạy `playwright install`. |
| `openpyxl` | Chỉ cần khi dùng Excel. Cài bằng gói phụ `[excel]`. |

## 2. Cài đặt

### Cách A: cài bằng pip (nên dùng)

Gói được build thành một file `.whl` (xem mục 13). Ở dự án mới:

```powershell
# từ file wheel
python -m pip install "C:\duong\dan\gpm_reel-1.0.0-py3-none-any.whl[excel]"

# hoặc thẳng từ thư mục mã nguồn của thư viện (thư mục có pyproject.toml)
python -m pip install "C:\duong\dan\vibecoding[excel]"

# trong lúc đang sửa thư viện: cài kiểu liên kết, sửa code là dùng được ngay
python -m pip install -e "C:\duong\dan\vibecoding[excel]"
```

Bỏ `[excel]` nếu không dùng Excel. Trong `requirements.txt` của dự án mới, có thể ghi đường dẫn file wheel, hoặc `gpm-reel[excel] @ file:///C:/duong/dan/gpm_reel-1.0.0-py3-none-any.whl`.

### Cách B: chép thư mục

Chép nguyên thư mục `gpm/` vào thư mục gốc dự án mới, rồi cài `playwright` và `openpyxl`. Cách này không cần build, nhưng muốn cập nhật thì phải chép lại.

### Kiểm tra

```powershell
python -X utf8 -c "import gpm; print(gpm.__version__, len(gpm.list_profiles()), 'profile', gpm.data_dir())"
python -X utf8 -m gpm list          # hoặc: gpm-cli list
```

### Thư mục dữ liệu và địa chỉ GPM

Thư viện tự tạo hai file trong **thư mục dữ liệu**:

| File | Nội dung |
|---|---|
| `cache.json` (+ `cache.json.bak`) | Danh sách profile, Page đã tải, danh sách công việc kèm trạng thái và tiến độ. |
| `user_settings.json` | Các mốc thời gian đã lưu (xem mục 9). |

Thư mục dữ liệu được chọn theo thứ tự ưu tiên sau:
1. `gpm.set_data_dir(path)` gọi trong code.
2. Biến môi trường `GPM_DATA_DIR`.
3. Nếu chép thư mục `gpm/` vào dự án (cách B): thư mục chứa `gpm/`.
4. Nếu cài bằng pip (cách A): thư mục đang chạy lệnh (`os.getcwd()`).

Với cách A, nên gọi `gpm.set_data_dir(...)` ngay đầu chương trình. Nếu không, `cache.json` sẽ được tạo ở bất kỳ thư mục nào bạn đang đứng khi chạy lệnh.

```python
import gpm
gpm.set_data_dir(r"C:\MyApp\data")
```

Địa chỉ GPMLogin đọc từ biến môi trường **trước khi** `import gpm`. Không đặt thì dùng giá trị mặc định:

| Biến môi trường | Mặc định | Ý nghĩa |
|---|---|---|
| `GPM_BASE_URL` | `http://127.0.0.1` | Địa chỉ máy chạy GPMLogin. |
| `GPM_API_PORT` | `9495` | Cổng Local API. |
| `GPM_CDP_PORT` | `55238` | Cổng CDP mặc định cho hàm cấp thấp khi không truyền `port`. |
| `GPM_DATA_DIR` | (xem trên) | Thư mục dữ liệu. |

## 3. Bắt đầu nhanh: một profile đăng một video

```python
import gpm

gpm.set_data_dir(r"C:\MyApp\data")
profile = next(p for p in gpm.list_profiles() if p["name"] == "Profile 01")

job = {
    "page_name": "Tên Page của bạn",
    "page_id": "61500000000000",
    "video": r"C:\Videos\video1.mp4",
    "caption": "Storm floods Ventura County homes #VenturaCounty #CaliforniaStorm",
    "comment": "Xem thêm tại link trong bio!",
}

try:
    port, tab = gpm.connect_profile(profile["id"])    # mở profile, trả cổng CDP và tab đang chọn
    url = gpm.run_job(job, port=port, tab_index=tab)  # chuyển Page → đăng → tìm Reel mới → bình luận
    print("Đã bình luận:", url)
except gpm.GPMError as error:
    print("Lỗi:", error)
```

Mọi hàm chính đều gọi được trực tiếp qua `gpm.<tên>`, xem danh sách ở mục 11. Cách import từ module con như `from gpm.reel_flow import run_job` vẫn dùng được như trước.

`run_job` thực hiện lần lượt các bước sau:

1. Mở `facebook.com` và chuyển sang Page theo `page_name`.
2. Ghi nhớ Reel đang đứng đầu trang Page (`profile.php?id=<page_id>`).
3. Đăng video kèm caption.
4. Đợi `REEL_PUBLISH_DELAY_SECONDS` (mặc định 60s).
5. Cứ `PAGE_REEL_POLL_SECONDS` (60s) quét trang Page một lần, tối đa `PAGE_REEL_WAIT_TIMEOUT_SECONDS` (20 phút), cho tới khi thấy Reel **khác Reel đã ghi nhớ** và có **dòng đầu caption khớp**.
6. Bình luận vào Reel đó.

## 4. Định dạng một công việc (job)

| Khoá | Bắt buộc | Ý nghĩa |
|---|---|---|
| `page_name` | Có | Tên Page dùng để chuyển Page. Tên phải khớp đúng như trong menu "Xem tất cả trang cá nhân". |
| `page_id` | Có | ID số của Page, dùng để mở trang Page và quét Reel. |
| `video` | Có | Đường dẫn file video. |
| `caption` | Có | Mô tả Reel. Dòng đầu là title dùng để tìm Reel sau khi đăng. |
| `comment` | Có | Nội dung bình luận. |
| `profile_id`, `profile_name` | Khi chạy nhiều profile | Profile sẽ đăng. `run_job` không đọc hai khoá này: bạn tự truyền `port` của profile tương ứng. |
| `schedule` | Không | Giờ hẹn dạng `"YYYY-MM-DD HH:MM"`, để rỗng nghĩa là chạy ngay. Thư viện chỉ lưu và đọc giờ hẹn; việc đợi tới giờ do code của bạn làm (xem mục 7). |

Gọi `gpm.jobs.validate_job(job)` để nhận danh sách lỗi trước khi chạy.

**So khớp caption:** khi so sánh, thư viện bỏ qua hashtag (`#VenturaCounty`), chữ hoa/thường và khoảng trắng thừa. Facebook không hiện hashtag trên trang Page nên cần bỏ qua chúng. `C#` và `#1` không bị coi là hashtag. Caption chỉ toàn hashtag thì không bao giờ khớp. Hàm so khớp là `gpm.reel_flow.reel_matches_text(reel, caption)`.

## 5. Excel

```python
from gpm import cache
from gpm.gpm_profile import list_profiles
from gpm.jobs_excel import read_jobs, write_template

# Tạo file mẫu. Truyền pages để file mẫu có thêm sheet "Page da luu" liệt kê ID Page.
write_template("mau-cong-viec.xlsx", pages=cache.all_pages())

# Đọc file: trả về (jobs hợp lệ, danh sách lỗi "Dòng N: ...")
jobs, errors = read_jobs("cong-viec.xlsx", profiles=list_profiles(), pages=cache.all_pages())
for line in errors:
    print(line)
```

Sheet `Cong viec` gồm các cột:

| Cột | Bắt buộc | Cách điền |
|---|---|---|
| Hẹn giờ | | `14:30`, `25/12 08:00`, `25/12/2026 08:00` hoặc ô kiểu ngày giờ của Excel. Chỉ nhập giờ mà giờ đó đã qua thì hiểu là ngày mai. |
| ID Page | Có* | Có thể bỏ trống nếu điền Tên Page đã lưu và tên đó không trùng với Page khác. |
| Tên Page | | Bỏ trống thì lấy theo ID Page. |
| Profile | | Bỏ trống thì tự chọn profile đã tải Page này. |
| Đường dẫn video | Có | Đường dẫn đầy đủ, hoặc đường dẫn tương đối so với thư mục chứa file Excel. |
| Caption | Có | Xuống dòng trong ô bằng Alt+Enter. |
| Bình luận | Có | |

Cách đọc file:

- Tên cột không phân biệt dấu và hoa/thường. Tên tiếng Anh cũng được nhận, ví dụ `Page ID`, `Video`, `Comment`.
- Dòng trống bị bỏ qua.
- Dòng lỗi không được đưa vào `jobs` và được báo đủ mọi lỗi trong một lần.

Muốn tự khớp profile theo Page, `cache.json` cần có danh sách Page của từng profile. Xem mục 6.

## 6. Profile và danh sách Page

```python
from gpm import cache
from gpm.browser import get_your_pages
from gpm.client import GPMClient
from gpm.gpm_profile import list_profiles, open_profile, find_running_profile_port
from gpm.reel_flow import connect_profile

profiles = list_profiles()                    # [{"id", "name", ...}] từ GPMLogin
cache.set_profiles(profiles)

for p in profiles[:4]:
    port, tab = connect_profile(p["id"])
    pages = get_your_pages(port=port, tab_index=tab)   # [{"name", "id", "url"}]
    if pages:
        cache.set_pages(p["name"], pages)
    GPMClient().stop_profile(p["id"])                  # đóng profile

print(cache.all_pages())   # [{"name", "id", "profiles": [tên profile, ...]}]
```

| Hàm | Kết quả |
|---|---|
| `gpm_profile.list_profiles()` | Danh sách profile trong GPMLogin. |
| `gpm_profile.open_profile(profile_id)` | Mở profile, trả cổng CDP. Profile đang mở sẵn thì dùng lại cổng đang chạy. |
| `reel_flow.connect_profile(profile_id)` | `open_profile`, kiểm tra CDP, trả `(port, tab_index)`. |
| `gpm_profile.find_running_profile_port(profile_id)` | Cổng CDP nếu profile đang mở, không thì `None`. |
| `client.GPMClient().stop_profile(profile_id)` | Đóng profile. |
| `browser.get_your_pages(port=..., tab_index=...)` | Danh sách Page mà tài khoản đang quản lý. |
| `cache.get_pages(name)`, `cache.set_pages(name, pages)`, `cache.all_pages()` | Đọc và ghi Page đã lưu trong `cache.json`. |

## 7. Chạy nhiều profile cùng lúc, có hẹn giờ

Mỗi lần gọi hàm của thư viện đều mở một kết nối Playwright riêng trong luồng đang gọi. Vì vậy có thể chạy **mỗi profile trong một luồng**. Hai quy tắc khi chạy song song:

- **Không** chạy hai công việc cùng lúc trên **cùng một profile**, vì cùng một tab sẽ bị điều khiển chồng lên nhau. Hãy gom các công việc theo profile và chạy lần lượt.
- Giới hạn số profile mở cùng lúc, nên để tối đa 4, để máy không quá tải.

```python
import threading
from datetime import datetime
from gpm.browser import ViewportKeeper
from gpm.client import GPMError
from gpm.gpm_profile import place_window, minimize_window
from gpm.jobs import job_schedule
from gpm.reel_flow import connect_profile, run_job

MAX_PARALLEL = 4
stop_event = threading.Event()              # stop_event.set() để dừng mọi luồng
slots = list(range(MAX_PARALLEL))           # ô trên lưới màn hình
lock = threading.Lock()
gate = threading.Semaphore(MAX_PARALLEL)

def run_profile(profile_jobs):
    profile_jobs.sort(key=lambda j: job_schedule(j) or datetime.min)
    for job in profile_jobs:
        when = job_schedule(job)
        while when and datetime.now() < when and not stop_event.is_set():
            stop_event.wait(1)               # đợi giờ hẹn mà không chiếm ô
        if stop_event.is_set():
            return
        with gate:
            with lock:
                slot = slots.pop(0)
            keeper = None
            try:
                port, tab = connect_profile(job["profile_id"])
                place_window(port, slot, MAX_PARALLEL)       # xếp cửa sổ vào ô
                keeper = ViewportKeeper(port, tab)           # giữ bố cục desktop khi cửa sổ nhỏ
                keeper.start()
                url = run_job(job, port=port, tab_index=tab, should_stop=stop_event.is_set)
                print(job["profile_name"], "xong:", url)
            except GPMError as error:
                print(job["profile_name"], "lỗi:", error)
            finally:
                if keeper:
                    keeper.stop()
                with lock:
                    slots.append(slot)

# jobs: lấy từ read_jobs(...) hoặc tự tạo
groups = {}
for job in jobs:
    groups.setdefault(job["profile_id"], []).append(job)
threads = [threading.Thread(target=run_profile, args=(g,), daemon=True) for g in groups.values()]
for t in threads:
    t.start()
for t in threads:
    t.join()
```

Giao diện `ui_multi.py` làm theo đúng mô hình này, và có thêm khoảng cách giữa các lần mở profile, thu nhỏ cửa sổ đã xong, và cập nhật trạng thái. Có thể đọc file đó làm mẫu đầy đủ.

**Dừng giữa chừng:** truyền `should_stop` (một hàm trả `True` khi muốn dừng) vào `run_job` hoặc `publish_and_comment`. Thư viện kiểm tra cờ này giữa các bước và trong lúc chờ. Khi dừng, thư viện ném `GPMError` với thông báo có chữ "Đã dừng". Bước đang làm dở, ví dụ đang upload, sẽ làm xong rồi mới dừng.

### Chạy tiếp sau khi máy tắt đột ngột, không đăng trùng

`run_job` và `publish_and_comment` nhận `on_progress(progress)`. Hàm này được gọi **mỗi khi công việc sang giai đoạn mới**. Hãy lưu `progress` xuống đĩa ngay trong hàm đó. Khi chạy lại, gán tiến độ đã lưu vào `job["progress"]` thì thư viện sẽ đi tiếp từ giai đoạn đã xong:

| `progress["stage"]` | Nghĩa | Khi chạy lại |
|---|---|---|
| `""` | Chưa bấm Đăng | Đăng từ đầu. An toàn vì chưa có gì lên Facebook. |
| `"posting"` | Đã tới lúc bấm Đăng nhưng chưa xác nhận | **Không đăng lại**, đi tìm Reel trên trang Page. |
| `"posted"` | Facebook đã nhận bài | Chỉ tìm Reel rồi bình luận. |
| `"found"` | Đã tìm thấy Reel (`progress["reel"]`) | Chỉ bình luận. |
| `"done"` | Đã bình luận (`progress["url"]`) | Bỏ qua, trả về `url`. |

```python
import json, os

def save_progress(job, progress):
    job["progress"] = progress
    with open("jobs.json.tmp", "w", encoding="utf-8") as f:
        json.dump(all_jobs, f, ensure_ascii=False)
        f.flush(); os.fsync(f.fileno())      # đẩy xuống đĩa, còn lại khi mất điện
    os.replace("jobs.json.tmp", "jobs.json")

url = run_job(job, port=port, tab_index=tab, on_progress=lambda p: save_progress(job, p))
```

Hằng số giai đoạn và nhãn tiếng Việt nằm trong `gpm.reel_flow`: `STAGE_NEW`, `STAGE_POSTING`, `STAGE_POSTED`, `STAGE_FOUND`, `STAGE_DONE`, `STAGE_LABELS`.

Hai trường hợp còn lại:
- Nếu máy tắt **đúng lúc đang gửi bình luận**, lần chạy sau sẽ bình luận lại, nên có thể bị trùng một bình luận.
- Nếu ở giai đoạn `posting` mà tìm mãi không thấy Reel, có thể video chưa lên được. Hãy kiểm tra Page, rồi xoá `progress` để đăng lại từ đầu.

`gpm.cache` ghi `cache.json` an toàn khi mất điện: ghi file tạm, `fsync`, giữ bản cũ thành `cache.json.bak`, rồi mới thay file chính. Lần đọc sau, nếu file chính hỏng thì tự đọc từ `.bak`. Mọi lần ghi đều có khoá nên nhiều luồng cùng ghi được. Muốn tự sửa dữ liệu trong cache thì dùng `cache.update(lambda data: ...)`.

## 8. Xếp cửa sổ và giữ bố cục desktop

| Hàm | Kết quả |
|---|---|
| `gpm_profile.grid_shape(n)` | Số `(cột, hàng)` để xếp `n` cửa sổ. |
| `gpm_profile.place_window(port, slot, total)` | Đặt cửa sổ vào ô `slot` (đếm từ 0) của lưới `total` ô, phủ kín màn hình chính. |
| `gpm_profile.minimize_window(port)` | Thu nhỏ cửa sổ xuống taskbar. |
| `browser.ViewportKeeper(port, tab, width=None)` | `start()` cho trang thấy màn hình rộng `width` px (mặc định `config.VIEWPORT_WIDTH` = 1366) và thu nhỏ hình cho vừa cửa sổ. `stop()` trả trang về kích thước thật. |

Chrome chỉ giữ chế độ này khi phiên CDP còn mở. `ViewportKeeper` giữ một kết nối riêng trong luồng nền, nên phải gọi `stop()` khi xong việc. Chế độ này chỉ áp dụng cho tab được chỉ định; tab mới mở thêm không bị ảnh hưởng.

## 9. Cấu hình

**Địa chỉ GPMLogin và thư mục dữ liệu:** đặt bằng biến môi trường hoặc `gpm.set_data_dir()` (xem mục 2).

**`gpm/config.py`** chứa các mốc thời gian. Mọi hàm đọc giá trị lúc chạy, nên có thể đổi ngay trong code:

```python
from gpm import config
config.apply_settings({"PAGE_REEL_POLL_SECONDS": 45, "STEP_DELAY_MIN_SECONDS": 2})   # chỉ cho lần chạy này
config.save_settings({**config.current_settings(), "VIEWPORT_WIDTH": 1280})         # lưu vào user_settings.json
```

| Biến | Mặc định | Ý nghĩa |
|---|---:|---|
| `UI_READY_TIMEOUT_SECONDS` | 180 | Đợi phần tử giao diện xuất hiện tối đa. |
| `BUTTON_WAIT_SECONDS` | 60 | Đợi nút Tiếp/Đăng hiện và hết bị khoá. |
| `UPLOAD_UI_TIMEOUT_SECONDS` | 120 | Đợi giao diện soạn Reel sau khi chọn video. |
| `UPLOAD_TIMEOUT_SECONDS` | 600 | Đợi video upload xong. |
| `STEP_DELAY_MIN_SECONDS` / `MAX` | 3 / 6 | Nghỉ ngẫu nhiên giữa các bước. |
| `REEL_PUBLISH_DELAY_SECONDS` | 60 | Đợi sau khi bấm Đăng rồi mới quét trang Page. |
| `PAGE_REEL_POLL_SECONDS` | 60 | Khoảng cách giữa các lần quét trang Page. |
| `PAGE_REEL_WAIT_TIMEOUT_SECONDS` | 1200 | Quét trang Page tối đa (20 phút). |
| `VIEWPORT_WIDTH` | 1366 | Bề rộng trang giả lập khi xếp nhiều profile (0 = tắt). |

`config.save_settings` kiểm tra giá trị trước khi lưu và ném `ValueError` nếu sai. Lần import sau, `user_settings.json` được nạp tự động.

Luôn truyền `port` và `tab_index` rõ ràng cho các hàm thao tác trang. Hai giá trị này lấy từ `gpm.connect_profile()`.

## 10. Log và lỗi

- **Lỗi:** mọi lỗi của thư viện là `gpm.client.GPMError`, với thông báo tiếng Việt nêu rõ bước nào hỏng và đang đợi gì. Lỗi gốc từ Playwright được giữ trong `error.__cause__`.
- **Tiến độ:** thư viện in tiến độ bằng `print()`. Để đưa log vào hệ thống của bạn, hãy thay `sys.stdout` bằng một đối tượng có `write()`.
- **Log theo luồng:** khi chạy nhiều luồng, có thể gắn tên cho từng luồng như cách `ui.py` làm (lớp `_StdoutToLog`). Mỗi luồng đặt `threading.current_thread().log_sink = hàm_ghi_log`, rồi hàm `write()` chuyển dòng log tới `log_sink` của luồng hiện tại.
- **Windows:** nên chạy Python với `-X utf8` (hoặc `PYTHONIOENCODING=utf-8`) để in được tiếng Việt.

## 11. Danh sách module

Tên gọi thẳng được qua `gpm.<tên>`:

| Nhóm | Tên |
|---|---|
| Luồng chính | `connect_profile`, `run_job`, `publish_and_comment`, `publish_reel`, `wait_new_page_reel`, `comment_on_url`, `comment_on_page_reel`, `reel_matches_text`, `get_initial_page_reel_id`, `STAGE_*`, `STAGE_LABELS` |
| Công việc, Excel | `validate_job`, `parse_schedule`, `job_schedule`, `format_schedule`, `SCHEDULE_FORMAT`, `read_jobs`, `write_template` |
| Profile, cửa sổ | `list_profiles`, `open_profile`, `open_profile_by_name`, `find_running_profile_port`, `place_window`, `minimize_window`, `grid_shape`, `GPMClient`, `GPMError` |
| Trình duyệt | `ViewportKeeper`, `get_your_pages`, `get_latest_page_reel`, `open_url`, `evaluate_js`, `switchPageByName` |
| Dữ liệu | `set_data_dir`, `data_dir`, `cache`, `config`, `__version__` |

Theo từng module:


| Module | Nội dung chính |
|---|---|
| `gpm/reel_flow.py` | `connect_profile`, `run_job`, `publish_and_comment`, `publish_reel`, `wait_new_page_reel`, `comment_on_url`, `comment_on_page_reel`, `reel_matches_text`. |
| `gpm/jobs.py` | Định dạng job, `parse_schedule`, `job_schedule`, `format_schedule`, `validate_job`. |
| `gpm/jobs_excel.py` | `write_template`, `read_jobs`. |
| `gpm/gpm_profile.py` | Profile GPM: `list_profiles`, `open_profile`, `find_running_profile_port`, `place_window`, `minimize_window`, `grid_shape`. |
| `gpm/browser.py` | Thao tác trang qua CDP: `open_url`, `evaluate_js`, `wait_for_any`, `switchPageByName`, `upload_video`, `get_your_pages`, `get_latest_page_reel`, `ViewportKeeper`, cùng các XPath của Facebook. |
| `gpm/client.py` | `GPMClient` (Local API: `list_profiles`, `start_profile`, `stop_profile`) và `GPMError`. |
| `gpm/cache.py` | Đọc và ghi `cache.json`: profile, Page, công việc. |
| `gpm/config.py` | Mốc thời gian, nạp và lưu `user_settings.json`. |
| `gpm/setting.py` | Địa chỉ GPMLogin, đọc từ biến môi trường `GPM_BASE_URL`, `GPM_API_PORT`, `GPM_CDP_PORT`. |
| `gpm/paths.py` | Thư mục dữ liệu: `set_data_dir`, `data_dir`. |
| `gpm/__init__.py` | Gom các hàm chính để gọi thẳng `gpm.<tên>`. Module con chỉ được nạp khi dùng tới. |
| `gpm/cli.py` | Lệnh dòng lệnh cấp thấp: `list`, `connect`, `stop`, `test-cdp`, `js`. Chạy bằng `gpm-cli …` hoặc `python -m gpm …`. |

## 12. Giới hạn và lưu ý

- **Facebook đổi giao diện** thì các XPath/CSS trong `gpm/browser.py` và `gpm/config.py` có thể phải cập nhật. Lỗi lúc đó thường có dạng "Hết 180s chờ giao diện: …".
- **Reel ghim:** quét trang Page chỉ đọc Reel đầu tiên. Nếu Page có Reel được ghim, chương trình sẽ luôn đọc Reel ghim đó và không bao giờ thấy bài mới.
- **Cùng Page, cùng caption:** hai công việc đăng lên cùng một Page với dòng đầu caption giống nhau có thể nhận nhầm Reel của nhau. Hãy để caption khác nhau.
- **Hẹn giờ** chỉ chạy khi chương trình và máy đang mở. Hãy tắt chế độ Sleep của Windows khi hẹn giờ dài.
- **Dùng chung `cache.json`:** hai tiến trình cùng ghi `cache.json` một lúc có thể ghi đè dữ liệu của nhau. Nếu cần, hãy dùng `gpm.set_data_dir()` để mỗi ứng dụng có một thư mục riêng.

## 13. Đóng gói và phát hành phiên bản mới

Mã nguồn thư viện gồm thư mục `gpm/`, file `pyproject.toml` và tài liệu này (`docs/THU_VIEN_GPM.md`, được dùng làm mô tả của gói). File wheel **chỉ chứa thư mục `gpm/`**. Các file của app (`main.py`, `ui*.py`, `inputs.py`), `cache.json`, `user_settings.json` và `logs/` không nằm trong gói.

Build file wheel (lần đầu cần mạng để pip tải `setuptools`):

```powershell
python -m pip wheel . --no-deps -w dist
# → dist\gpm_reel-1.0.0-py3-none-any.whl
```

Phát hành phiên bản mới:

1. Tăng số phiên bản **ở cả hai chỗ**: `version` trong `pyproject.toml` và `__version__` trong `gpm/__init__.py`.
2. Build lại wheel như trên.
3. Ở dự án dùng thư viện, chạy `python -m pip install --upgrade <file wheel mới>`.

Quy ước số phiên bản:
- Tăng số cuối (1.0.**1**) khi sửa lỗi, ví dụ cập nhật XPath khi Facebook đổi giao diện.
- Tăng số giữa (1.**1**.0) khi thêm tính năng mà không làm hỏng code cũ.
- Tăng số đầu (**2**.0.0) khi đổi tên hoặc tham số của hàm công khai.
