"""Run the local Google share-link workflow from Telegram."""

import json
import logging
import os
import re
import time
from pathlib import Path
from queue import Queue
from threading import Thread
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from link_api import start_api_server
from share_google_link.auto_create_link import get_share_google_link, wrap_share_google_url


DEVICE_ID = "emulator-5554"
TOKEN_FILE = Path(__file__).with_name(".telegram-bot-token")
CREATE_BUTTON = "🔗 Tạo Google Link"
STATUS_BUTTON = "📊 Trạng thái"
CANCEL_BUTTON = "❌ Hủy"


class TelegramError(Exception):
    pass


def telegram_request(token, method, **payload):
    request = Request(
        f"https://api.telegram.org/bot{token}/{method}",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urlopen(request, timeout=45) as response:
            result = json.load(response)
    except HTTPError as error:
        raise TelegramError(f"Telegram {method}: HTTP {error.code}") from None
    except (URLError, TimeoutError, ValueError):
        raise TelegramError(f"Telegram {method}: lỗi kết nối hoặc phản hồi") from None
    if not result.get("ok"):
        raise TelegramError(f"Telegram {method}: mã lỗi {result.get('error_code')}")
    return result["result"]


def send_reply(request, chat_id, reply):
    request("sendMessage", chat_id=chat_id, text=reply[:1900],
            link_preview_options={"is_disabled": True})


def send_keyboard(request, chat_id):
    request(
        "sendMessage",
        chat_id=chat_id,
        text="🤖 Google Share Link Tool",
        reply_markup={
            "keyboard": [[{"text": CREATE_BUTTON}], [{"text": STATUS_BUTTON}, {"text": CANCEL_BUTTON}]],
            "resize_keyboard": True,
            "is_persistent": True,
            "one_time_keyboard": False,
        },
    )


class LinkQueue:
    def __init__(self, request):
        self.request = request
        self.pending = Queue()
        self.active = None
        Thread(target=self.run, daemon=True).start()

    def notify(self, chat_id, reply):
        try:
            send_reply(self.request, chat_id, reply)
        except TelegramError as error:
            logging.warning("%s", error)

    def status(self, chat_id):
        active = self.active
        waiting = self.pending.qsize()
        if active is None:
            return f"Emulator đang rảnh. Đang chờ: {waiting} URL."
        owner, url = active
        current = f"Đang chạy URL:\n{url}" if owner == chat_id else "Emulator đang xử lý URL của tài khoản khác."
        return f"{current}\nĐang chờ: {waiting} URL."

    def submit(self, owner, target_url, on_start, on_done):
        """Thêm job vào hàng đợi chung. on_done(link, google_link, error_text)."""
        self.pending.put((owner, target_url, on_start, on_done))

    def submit_telegram(self, chat_id, target_url):
        def on_start():
            self.notify(chat_id, f"Đang chạy URL:\n{target_url}")

        def on_done(link, google_link, error):
            result = error if error else f"Link tạo được: {link}\nLink Google: {google_link}"
            self.notify(chat_id, f"URL: {target_url[:700]}\n{result}")

        self.submit(chat_id, target_url, on_start, on_done)

    def run(self):
        while True:
            owner, target_url, on_start, on_done = self.pending.get()
            self.active = (owner, target_url)
            link = google_link = error_text = None
            try:
                try:
                    on_start()
                except Exception:
                    logging.exception("Lỗi callback bắt đầu job")
                try:
                    link = get_share_google_link(target_url=target_url, device_id=DEVICE_ID)
                    google_link = wrap_share_google_url(link)
                except Exception as error:
                    logging.exception("Lỗi tạo link trên %s", DEVICE_ID)
                    detail = str(error).strip() or "Không có mô tả lỗi."
                    error_text = f"Lỗi trên {DEVICE_ID} ({type(error).__name__}):\n{detail}"
                try:
                    on_done(link, google_link, error_text)
                except Exception:
                    logging.exception("Lỗi callback kết thúc job")
            finally:
                self.active = None
                self.pending.task_done()


def handle_update(update, request, username, queue, awaiting_urls):
    message = update.get("message", {})
    chat = message.get("chat", {})
    sender_id = message.get("from", {}).get("id")
    if chat.get("type") != "private" or sender_id is None or chat.get("id") != sender_id:
        return

    raw_text = message.get("text", "")
    text = raw_text.strip()
    words = text.split(maxsplit=1)
    command = words[0].lower() if words else ""
    if command in {"/start", f"/start@{username}"}:
        send_keyboard(request, sender_id)
        return
    if text == CREATE_BUTTON:
        awaiting_urls.add(sender_id)
        send_reply(request, sender_id, "Gửi một hoặc nhiều URL, cách nhau bằng dấu cách hoặc xuống dòng.")
        return
    if text == CANCEL_BUTTON:
        if sender_id in awaiting_urls:
            awaiting_urls.remove(sender_id)
            send_reply(request, sender_id, "Đã hủy bước nhập URL.")
        else:
            send_reply(request, sender_id, "Bạn chưa mở bước nhập URL.")
        return
    if text == STATUS_BUTTON or command in {"/status", f"/status@{username}"}:
        send_reply(request, sender_id, queue.status(sender_id))
        return
    direct_command = command.split("@", 1)[0] in {"/link_google", "/link-google"} and (
        "@" not in command or command.endswith(f"@{username}")
    )
    if not direct_command and (sender_id not in awaiting_urls or not text or text.startswith("/")):
        return

    if direct_command and len(words) != 2:
        send_reply(request, sender_id, "Thiếu URL. Cú pháp: /link_google https://example.com/bai-viet")
        return

    # Replace Telegram link labels using their UTF-16 offsets before splitting.
    original = raw_text.encode("utf-16-le")
    for entity in sorted(message.get("entities", []), key=lambda item: item["offset"], reverse=True):
        if entity["type"] == "text_link":
            start = entity["offset"] * 2
            end = start + entity["length"] * 2
            original = original[:start] + entity["url"].encode("utf-16-le") + original[end:]
    arguments = original.decode("utf-16-le")
    if direct_command:
        arguments = arguments.split(maxsplit=1)[1]
    candidates = re.findall(r"\[[^\]\r\n]+\]\([^\s]+\)|\S+", arguments)
    urls = []
    rejected = []
    for candidate in candidates:
        try:
            urls.append(command_url(candidate))
        except ValueError:
            rejected.append(candidate[:120])
    if not urls:
        reply = "Chưa có URL hợp lệ để thêm vào hàng đợi."
    elif queue.active is not None or not queue.pending.empty():
        reply = (
            f"Đã thêm {len(urls)} URL vào hàng đợi vì emulator đang bận. "
            "Bot sẽ báo khi đến lượt xử lý từng URL. Gửi /status để xem tiến độ."
        )
    else:
        reply = f"Đã nhận {len(urls)} URL vào hàng đợi. Gửi /status để xem tiến độ."
    if rejected:
        reply += f"\nCó {len(rejected)} mục không phải URL HTTP/HTTPS hợp lệ:\n" + "\n".join(rejected)
    queue.notify(sender_id, reply)
    if urls:
        awaiting_urls.discard(sender_id)
    for url in urls:
        queue.submit_telegram(sender_id, url)


def command_url(argument):
    markdown = re.fullmatch(r"\[[^\]]+\]\((.+)\)", argument)
    if markdown:
        argument = markdown[1]

    try:
        parsed = urlsplit(argument)
        if (re.search(r'[\s\x00-\x1f\x7f\\<>"]', argument)
                or parsed.scheme not in {"http", "https"}
                or not parsed.hostname
                or parsed.username is not None
                or parsed.netloc.endswith(":")
                or parsed.port == 0):
            raise ValueError
    except ValueError:
        raise ValueError("URL không hợp lệ. Hãy gửi đúng một link bắt đầu bằng http:// hoặc https://.") from None
    return argument


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        if TOKEN_FILE.is_file():
            token = TOKEN_FILE.read_text(encoding="utf-8").strip()
        if not token:
            raise SystemExit("Cần đặt TELEGRAM_BOT_TOKEN hoặc tạo tệp .telegram-bot-token.")
    def request(method, **payload):
        return telegram_request(token, method, **payload)

    try:
        username = request("getMe")["username"].lower()
    except TelegramError as error:
        raise SystemExit(str(error)) from None
    logging.info("Bot @%s đang chờ lệnh trên %s", username, DEVICE_ID)
    queue = LinkQueue(request)
    awaiting_urls = set()

    # HTTP API nội bộ dùng chung hàng đợi với bot.
    try:
        start_api_server(
            queue,
            command_url,
            host=os.environ.get("LINK_API_HOST", "127.0.0.1"),
            port=int(os.environ.get("LINK_API_PORT", "8765")),
            api_key=os.environ.get("LINK_API_KEY", "").strip(),
        )
    except (OSError, ValueError) as error:
        logging.error("Không khởi động được Link API: %s", error)

    offset = 0
    while True:
        try:
            updates = request("getUpdates", offset=offset, timeout=25, allowed_updates=["message"])
        except TelegramError as error:
            logging.warning("%s", error)
            time.sleep(5)
            continue

        for update in updates:
            offset = update["update_id"] + 1
            try:
                handle_update(update, request, username, queue, awaiting_urls)
            except TelegramError as error:
                logging.warning("%s", error)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
