"""HTTP API nội bộ cho chức năng tạo share.google link.

Dùng chung hàng đợi (LinkQueue) với bot Telegram, nên mọi yêu cầu từ API và từ
Telegram đều xếp hàng chạy lần lượt trên cùng một emulator.

Endpoint (mặc định http://127.0.0.1:8765):
  POST /link-google        body JSON {"url": "...", "wait": true}
  GET  /link-google?url=...&wait=1
  GET  /jobs/<job_id>
  GET  /status

Thuê số Shopee Malaysia (5totp, xem otp_5totp.py):
  GET  /otp/balance | /otp/price | /otp/active
  POST /otp/rent              body {"max_price": 0.5} (tùy chọn)
  GET  /otp/<id>/code?wait=N  N<=30: kiểm tra 1 lần; N>30: chờ tới N giây (hết giờ tự hủy, hoàn tiền)
  POST /otp/<id>/cancel | /otp/<id>/finish | /otp/<id>/retry
"""

import json
import logging
import secrets
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Lock, Thread
from urllib.parse import parse_qs, urlsplit

from otp_5totp import handle_otp_request

API_OWNER = "api"
MAX_WAIT_SECONDS = 600       # chờ tối đa mỗi request đồng bộ, quá thì trả job_id để hỏi lại
JOB_TTL_SECONDS = 3600       # job đã xong được giữ lại 1 giờ để tra cứu
MAX_BODY_BYTES = 64 * 1024


class Job:
    def __init__(self, url):
        self.id = uuid.uuid4().hex
        self.url = url
        self.status = "queued"   # queued | running | done | error
        self.link = None
        self.google_link = None
        self.error = None
        self.created = time.time()
        self.finished = None
        self.done = Event()

    def to_dict(self):
        data = {"job_id": self.id, "status": self.status, "url": self.url}
        if self.status == "done":
            data.update(link=self.link, google_link=self.google_link)
        elif self.status == "error":
            data["error"] = self.error
        return data


class LinkApi:
    def __init__(self, queue, validate_url, api_key=""):
        self.queue = queue
        self.validate_url = validate_url
        self.api_key = api_key
        self.jobs = {}
        self.lock = Lock()

    def submit(self, url):
        job = Job(url)
        with self.lock:
            self._prune()
            self.jobs[job.id] = job

        def on_start():
            job.status = "running"

        def on_done(link, google_link, error):
            if error is None:
                job.status, job.link, job.google_link = "done", link, google_link
            else:
                job.status, job.error = "error", error
            job.finished = time.time()
            job.done.set()

        self.queue.submit(API_OWNER, url, on_start, on_done)
        return job

    def get(self, job_id):
        with self.lock:
            return self.jobs.get(job_id)

    def _prune(self):
        cutoff = time.time() - JOB_TTL_SECONDS
        for job_id in [j.id for j in self.jobs.values() if j.finished and j.finished < cutoff]:
            del self.jobs[job_id]


def make_handler(api):
    class Handler(BaseHTTPRequestHandler):
        server_version = "LinkGoogleAPI/1.0"

        def log_message(self, fmt, *args):
            logging.info("API %s - %s", self.address_string(), fmt % args)

        def send_json(self, code, payload):
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def authorized(self):
            if not api.api_key:
                return True
            given = self.headers.get("X-API-Key", "")
            auth = self.headers.get("Authorization", "")
            if auth.lower().startswith("bearer "):
                given = given or auth[7:].strip()
            if secrets.compare_digest(given.encode(), api.api_key.encode()):
                return True
            self.send_json(401, {"ok": False, "error": "Sai hoặc thiếu API key."})
            return False

        def do_GET(self):
            if not self.authorized():
                return
            parts = urlsplit(self.path)
            path = parts.path.rstrip("/")
            query = parse_qs(parts.query)

            if path.startswith("/otp/"):
                self.send_json(*handle_otp_request("GET", path, query, {}))
            elif path == "/status":
                active = api.queue.active
                self.send_json(200, {
                    "ok": True,
                    "busy": active is not None,
                    "waiting": api.queue.pending.qsize(),
                    "active_url": active[1] if active and active[0] == API_OWNER else None,
                })
            elif path.startswith("/jobs/"):
                job = api.get(path[len("/jobs/"):])
                if job is None:
                    self.send_json(404, {"ok": False, "error": "Không tìm thấy job_id."})
                else:
                    self.send_json(200, {"ok": job.status != "error", **job.to_dict()})
            elif path in {"/link-google", "/link_google"}:
                url = (query.get("url") or [""])[0]
                wait = (query.get("wait") or ["1"])[0].lower() not in {"0", "false", "no"}
                self.create(url, wait)
            else:
                self.send_json(404, {"ok": False, "error": "Endpoint không tồn tại."})

        def do_POST(self):
            if not self.authorized():
                return
            path = urlsplit(self.path).path.rstrip("/")
            if path not in {"/link-google", "/link_google"} and not path.startswith("/otp/"):
                self.send_json(404, {"ok": False, "error": "Endpoint không tồn tại."})
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if length > MAX_BODY_BYTES:
                    raise ValueError
                data = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(data, dict):
                    raise ValueError
            except ValueError:
                self.send_json(400, {"ok": False, "error": "Body phải là JSON object, ví dụ {\"url\": \"https://...\"}."})
                return
            if path.startswith("/otp/"):
                self.send_json(*handle_otp_request("POST", path, {}, data))
                return
            self.create(str(data.get("url", "")).strip(), data.get("wait", True) is not False)

        def create(self, url, wait):
            try:
                url = api.validate_url(url)
            except ValueError as error:
                self.send_json(400, {"ok": False, "error": str(error)})
                return
            position = api.queue.pending.qsize() + (api.queue.active is not None)
            job = api.submit(url)
            if not wait:
                self.send_json(202, {"ok": True, "position": position, **job.to_dict()})
                return
            if not job.done.wait(MAX_WAIT_SECONDS):
                self.send_json(202, {
                    "ok": True,
                    "message": "Job chưa xong, hỏi lại bằng GET /jobs/<job_id>.",
                    **job.to_dict(),
                })
                return
            if job.status == "done":
                self.send_json(200, {"ok": True, **job.to_dict()})
            else:
                self.send_json(502, {"ok": False, **job.to_dict()})

    return Handler


def start_api_server(queue, validate_url, host="127.0.0.1", port=8765, api_key=""):
    """Chạy HTTP API ở luồng nền, trả về server (gọi server.shutdown() để dừng)."""
    api = LinkApi(queue, validate_url, api_key)
    server = ThreadingHTTPServer((host, port), make_handler(api))
    server.daemon_threads = True
    Thread(target=server.serve_forever, daemon=True).start()
    logging.info("Link API đang nghe tại http://%s:%s", host, port)
    return server
