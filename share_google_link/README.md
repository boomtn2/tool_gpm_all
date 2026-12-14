
Powershell run bot tele:
& "C:\Users\ADMIN\Downloads\vibecoding\.venv\Scripts\python.exe" "C:\Users\ADMIN\Downloads\vibecoding\telegram_bot.py"

## API nội bộ (chạy cùng bot Telegram)

Khi chạy telegram_bot.py, API tự bật tại http://127.0.0.1:8765, dùng chung hàng đợi với bot
(job từ API và Telegram chạy lần lượt trên cùng emulator).

Biến môi trường (tùy chọn): LINK_API_HOST (mặc định 127.0.0.1), LINK_API_PORT (8765),
LINK_API_KEY (nếu đặt thì phải gửi header `X-API-Key` hoặc `Authorization: Bearer ...`).

- POST /link-google   body {"url": "https://...", "wait": true}
    wait=true  -> chờ xong, trả 200 {"ok", "job_id", "status":"done", "url", "link", "google_link"}
                  lỗi thì trả 502 {"ok": false, "error": ...}; chờ quá 600 giây thì trả 202 kèm job_id
    wait=false -> trả ngay 202 {"job_id", "status":"queued", "position"}
- GET  /link-google?url=https://...&wait=1   (giống POST)
- GET  /jobs/<job_id>  -> trạng thái queued | running | done | error
- GET  /status         -> {"busy", "waiting"}

Ví dụ Python:
    import requests
    r = requests.post("http://127.0.0.1:8765/link-google", json={"url": "https://example.com/bai"}, timeout=900)
    print(r.json()["google_link"])
