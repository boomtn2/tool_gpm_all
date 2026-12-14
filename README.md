# Kết nối profile GPMLogin bằng Python

> **Thư viện `gpm` (gói `gpm-reel`)** dùng được trong dự án khác: cài bằng `pip install .[excel]` hoặc từ file wheel. Hướng dẫn đầy đủ ở [docs/THU_VIEN_GPM.md](docs/THU_VIEN_GPM.md).
>
> Các file app trong thư mục này (`ui.py`, `ui_multi.py`, `ui_pages.py`, `main.py`, `inputs.py`) dùng thư viện đó và không nằm trong gói.

Dùng Local API v1 để liệt kê, mở hoặc đóng profile. Với profile Chromium đang chạy, dùng Chrome DevTools Protocol (CDP) để kiểm tra kết nối và chạy JavaScript trong tab.

## Chuẩn bị

1. Mở GPMLogin trên cùng máy và mở PowerShell tại thư mục chứa `abc.py`.
2. Cài Playwright để dùng lệnh `connect` và `js`.

```powershell
python -m pip install playwright
python -X utf8 abc.py --help
```

Nếu PowerShell không tìm thấy `python`, có thể dùng đường dẫn đến Python 3.12 đã cài trên máy:

```powershell
$pythonExe = "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe"
& $pythonExe -m pip install playwright
& $pythonExe -X utf8 abc.py --help
```

## Cấu hình cổng

Địa chỉ GPM và cổng Local API lấy mặc định trong [gpm/setting.py](gpm/setting.py), đổi được bằng biến môi trường `GPM_BASE_URL`, `GPM_API_PORT`. Cổng CDP mặc định của app nằm trong [inputs.py](inputs.py).

| Biến | Mặc định | Dùng cho |
|---|---:|---|
| `GPM_API_PORT` | `9495` | Local API của GPMLogin. |
| `PROFILE_CDP_PORT` | `55238` | CDP của profile Chromium đang chạy. Cổng có thể thay đổi theo profile hoặc lần mở. |

Để đổi cổng Local API cho một lần chạy, đặt `--port` trước lệnh con. Với CDP, truyền cổng trực tiếp cho `test-cdp` hoặc dùng `js --cdp-port`.

## Chạy main

Mở profile Chromium trong GPMLogin. Trong VS Code, chọn **GPM: Chạy main** ở mục **Run and Debug** rồi nhấn **F5**.

Có thể chạy cùng luồng trong PowerShell:

```powershell
.\.venv\Scripts\python.exe -X utf8 main.py
```

Đổi `PAGE_NAME`, `VIDEO_PATH`, `VIDEO_TEXT`, `COMMENT_TEXT`, cổng CDP và tab trong [inputs.py](inputs.py). Đặt `TAB_INDEX = None` để dùng tab đang chọn hoặc truyền `--tab` và `--port` để ghi đè khi chạy. Hiện `main.py` chỉ chạy bước chuyển Page. Khi bật lại các bước đăng và bình luận, `--text` ghi đè cả hai nội dung cho một lần chạy.

## Lệnh dòng lệnh

| Lệnh | Tham số | Kết quả |
|---|---|---|
| `list` | `--search TÊN` (tùy chọn) | In ID và tên của các profile khớp. Bỏ `--search` để lấy toàn bộ danh sách. |
| `connect` | Một hoặc nhiều `PROFILE_ID` | Mở hoặc kết nối vào từng profile Chromium và in số tab đang mở. |
| `stop` | Một `PROFILE_ID` | Đóng trình duyệt của profile đó. |
| `test-cdp` | `CDP_PORT` (tùy chọn) | Kiểm tra endpoint HTTP `/json/version` và in phiên bản trình duyệt, giao thức CDP. |
| `js` | `--code` hoặc `--file`, cùng các tùy chọn bên dưới | Chạy JavaScript trong tab của profile đang mở và in kết quả JSON. |

```powershell
python -X utf8 abc.py list
python -X utf8 abc.py --port 9495 list --search 'Profile'
python -X utf8 abc.py connect PROFILE_ID_1 PROFILE_ID_2
python -X utf8 abc.py test-cdp 55238
python -X utf8 abc.py stop PROFILE_ID_1
```

Thay `PROFILE_ID_1` và `PROFILE_ID_2` bằng ID từ lệnh `list`. Chạy `python -X utf8 abc.py js --help` để xem trợ giúp cho lệnh `js`.

### Chạy JavaScript

| Tham số | Giá trị |
|---|---|
| `--code CODE` | Chuỗi chứa biểu thức hoặc hàm JavaScript. |
| `--file PATH` | Đường dẫn tới file JavaScript UTF-8 chứa biểu thức hoặc hàm. Chọn đúng một trong `--code` và `--file`. |
| `--cdp-port PORT` | Cổng CDP của profile đang mở. Mặc định lấy từ `PROFILE_CDP_PORT`. |
| `--tab INDEX` | Chỉ số tab, bắt đầu từ `0`. Mặc định là tab đầu tiên. |
| `--arg JSON` | Một giá trị JSON truyền vào hàm JavaScript. Mặc định là `null`. Có thể truyền số, mảng hoặc đối tượng dưới dạng một đối số. |

```powershell
python -X utf8 abc.py js --code 'document.title'
python -X utf8 abc.py js --code 'x => x * 2' --arg 21
python -X utf8 abc.py js --file .\script.js --cdp-port 55238 --tab 0
```

Lệnh thứ hai in `42`. Ví dụ nội dung của `script.js` để đọc thông tin trang:

```js
() => ({ title: document.title, url: location.href })
```

## Gọi từ Python

### Local API trong `gpm.client`

| Hàm | Tham số | Giá trị trả về |
|---|---|---|
| `GPMClient(port=GPM_API_PORT)` | `port` là cổng Local API. | Một client kết nối tới `127.0.0.1`. |
| `client.get(path, **params)` | `path` là đường dẫn tương đối sau `/api/v1/`, ví dụ `"profiles"`. `**params` là tham số query, ví dụ `page=1`. | Trường `data` trong phản hồi của API. |
| `client.list_profiles(search="")` | `search` là từ khóa tìm theo tên. | Lần lượt cung cấp từng profile dưới dạng dictionary và tự chuyển trang. Dùng `list(...)` nếu cần một danh sách. |
| `client.start_profile(profile_id)` | `profile_id` là ID của profile. | Dữ liệu mở profile từ API, có thể chứa `websocket_debugging_url` và `remote_debugging_port`. |
| `client.stop_profile(profile_id)` | `profile_id` là ID của profile cần đóng. | `None` khi thành công. |

```python
from gpm.client import GPMClient

client = GPMClient()
for profile in client.list_profiles(search="Profile"):
    print(profile["id"], profile["name"])
```

### Trình duyệt trong `gpm.browser`

| Hàm | Tham số | Giá trị trả về |
|---|---|---|
| `test_cdp(port)` | `port` là cổng CDP bắt buộc. | In thông tin kết nối, trả về `None`. |
| `connect_profiles(client, profile_ids)` | `client` là một `GPMClient`. `profile_ids` là một tập hợp giá trị có thể lặp, chẳng hạn danh sách ID. | `0` nếu tất cả profile kết nối thành công, `1` nếu có profile lỗi. In kết quả từng profile. |
| `evaluate_js(code, *, port=PROFILE_CDP_PORT, tab_index=0, argument=None)` | `code` là biểu thức hoặc hàm JS. `port` chọn cổng CDP, `tab_index` chọn tab từ `0`, `argument` truyền một giá trị vào hàm JS. Truyền ba tham số tùy chọn theo tên. | Giá trị từ JavaScript được Playwright chuyển về Python. |

```python
from gpm.browser import evaluate_js
from gpm.client import GPMClient

client = GPMClient()
info = client.start_profile("PROFILE_ID")
title = evaluate_js("document.title", port=info["remote_debugging_port"])
result = evaluate_js(
    "({a, b}) => a + b",
    port=info["remote_debugging_port"],
    tab_index=0,
    argument={"a": 10, "b": 32},
)
print(title, result)
```

### Nhập chữ vào ô Lexical

`insert_lexical_text(text, *, port=PROFILE_CDP_PORT, tab_index=0)` chèn `text` vào cuối ô Lexical trong tab đã chọn. Hàm trả về `True` khi trình duyệt báo chèn thành công và báo lỗi nếu số ô Lexical đang hiển thị khác một.

```python
from gpm.browser import insert_lexical_text

insert_lexical_text("Nội dung muốn nhập", port=55238, tab_index=1)
```

## Khi gặp lỗi

- **Local API không phản hồi hoặc trả HTTP 404.** Kiểm tra GPMLogin đang mở và `GPM_API_PORT` trỏ đúng cổng Local API.
- **Không đọc được CDP.** Kiểm tra profile Chromium đang chạy và dùng đúng cổng từ dữ liệu mở profile.
- **Tab không tồn tại.** Mở ít nhất một tab và thử với `--tab 0`.
- **Thiếu Playwright.** Cài Playwright bằng đúng Python dùng để chạy `abc.py`.

Khi gọi từ Python, có thể bắt `GPMError` từ `gpm.client` để xử lý lỗi API, CDP hoặc JavaScript.
