"""Thuê số nhận OTP Shopee Malaysia qua 5totp.com (https://5totp.com/en/api-docs).

API key lấy từ biến môi trường FIVETOTP_API_KEY hoặc tệp .5totp-api-key cạnh file này.

Dùng trong code:
    from otp_5totp import FiveTotpClient
    client = FiveTotpClient.from_env()
    order = client.rent()                      # {"id", "phone", "phone_local", "cost", ...}
    code = client.wait_code(order["id"])       # chờ OTP, hết giờ thì tự hủy để hoàn tiền
    client.finish(order["id"])

Dòng lệnh:
    python otp_5totp.py balance | price | rent [max_price] [min_price] | code <id> [timeout] | cancel <id> | finish <id> | retry <id> | active
"""

import http.client
import json
import logging
import os
import sys
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

BASE_URL = "https://5totp.com/stubs/handler_api.php"
# Chạy dạng exe (PyInstaller): lưu key cạnh file exe, không phải thư mục tạm giải nén.
_BASE = Path(sys.executable) if getattr(sys, "frozen", False) else Path(__file__)
KEY_FILE = _BASE.with_name(".5totp-api-key")
SHOPEE = "ka"
MALAYSIA = 7
MALAYSIA_PHONE_CODE = "60"

ERROR_MESSAGES = {
    "NO_KEY": "Thiếu API key.",
    "BAD_KEY": "API key sai.",
    "BAD_ACTION": "Action không hợp lệ.",
    "BAD_SERVICE": "Mã dịch vụ sai.",
    "BAD_STATUS": "Trạng thái không hợp lệ.",
    "BAD_PRICE": "Giá không hợp lệ (giá min lớn hơn giá max).",
    "BAD_NUMBER": "Số điện thoại không hợp lệ.",
    "NO_NUMBERS": "Hết số (ở quốc gia / khoảng giá đã chọn), thử lại sau hoặc nới khoảng giá.",
    "WRONG_MAX_PRICE": "max_price thấp hơn giá rẻ nhất hiện có.",
    "NO_BALANCE": "Không đủ số dư.",
    "NO_ACTIVATION": "Không tìm thấy đơn thuê số.",
    "EARLY_CANCEL_DENIED": "Chưa được phép hủy đơn lúc này.",
    "BANNED": "Tài khoản đang bị khóa.",
    "ERROR_SQL": "Lỗi máy chủ 5totp hoặc gọi quá nhanh.",
}


class FiveTotpError(Exception):
    def __init__(self, token, detail=""):
        self.token = token
        self.detail = detail
        message = ERROR_MESSAGES.get(token, "Phản hồi không mong đợi từ 5totp.")
        super().__init__(f"{token}: {message}" + (f" ({detail})" if detail else ""))


class FiveTotpClient:
    def __init__(self, api_key, service=SHOPEE, country=MALAYSIA, timeout=45):
        if not api_key:
            raise FiveTotpError("NO_KEY", "đặt FIVETOTP_API_KEY hoặc tạo tệp .5totp-api-key")
        self.api_key = api_key.strip()
        self.service = service
        self.country = country
        self.timeout = timeout

    @classmethod
    def from_env(cls, **kwargs):
        key = os.environ.get("FIVETOTP_API_KEY", "").strip()
        if not key and KEY_FILE.is_file():
            key = KEY_FILE.read_text(encoding="utf-8").strip()
        return cls(key, **kwargs)

    # ------------------------------------------------------------------ core
    def _call(self, action, *, as_json=False, **params):
        query = {"action": action, "api_key": self.api_key}
        query.update({k: v for k, v in params.items() if v is not None})
        request = Request(f"{BASE_URL}?{urlencode(query)}", headers={"User-Agent": "python-otp-client"})
        for attempt in range(3):
            try:
                with urlopen(request, timeout=self.timeout) as response:
                    text = response.read().decode("utf-8", "replace").strip()
                break
            except HTTPError as error:
                if error.code == 429 and attempt < 2:
                    time.sleep(1 + attempt)
                    continue
                raise FiveTotpError("ERROR_SQL", f"HTTP {error.code}") from None
            except (URLError, OSError, http.client.HTTPException) as error:
                if attempt < 2:
                    time.sleep(1 + attempt)
                    continue
                failure = FiveTotpError("NETWORK", str(error))
                failure.cause = error           # lỗi gốc, để giao diện giải thích (netmode.explain)
                raise failure from None

        token, _, rest = text.partition(":")
        if token in ERROR_MESSAGES:
            raise FiveTotpError(token, rest.strip())
        if as_json:
            try:
                return json.loads(text)
            except ValueError:
                raise FiveTotpError("BAD_RESPONSE", text[:200]) from None
        return text

    # --------------------------------------------------------------- actions
    def balance(self) -> float:
        text = self._call("getBalance")
        if not text.startswith("ACCESS_BALANCE:"):
            raise FiveTotpError("BAD_RESPONSE", text[:200])
        return float(text.split(":", 1)[1])

    _country_meta = None            # cache getCountries: {"7": {...}}

    def country_meta(self) -> dict:
        """getCountries (có cache): {id: {"eng", "iso2", "countryCode" (mã quay số), ...}}."""
        if FiveTotpClient._country_meta is None:
            FiveTotpClient._country_meta = self._call("getCountries", as_json=True)
        return FiveTotpClient._country_meta

    def phone_code(self, country=None) -> str:
        """Mã quay số của quốc gia, vd Malaysia (7) -> "60"."""
        country = self.country if country is None else country
        if int(country) == MALAYSIA:
            return MALAYSIA_PHONE_CODE
        return str(self.country_meta().get(str(country), {}).get("countryCode", ""))

    def countries(self) -> list:
        """Các quốc gia đang bán số cho dịch vụ: [{id, name, iso2, phone_code, cost, count}], xếp theo tên."""
        meta = self.country_meta()
        prices = self._call("getPrices", as_json=True, service=self.service)
        out = []
        for cid, services in prices.items():
            info = (services or {}).get(self.service) or {}
            if not info.get("count"):
                continue
            m = meta.get(str(cid), {})
            out.append({"id": int(cid), "name": m.get("eng") or f"#{cid}", "iso2": m.get("iso2", ""),
                        "phone_code": str(m.get("countryCode", "")), "cost": info.get("cost"),
                        "count": info.get("count", 0)})
        out.sort(key=lambda c: c["name"].lower())
        return out

    def price(self, country=None) -> dict:
        """Giá rẻ nhất, tổng số lượng và các mức giá {giá: số lượng} của dịch vụ ở quốc gia (mặc định self.country)."""
        country = self.country if country is None else country
        data = self._call("getPrices", as_json=True, service=self.service, country=country)
        info = data.get(str(country), {}).get(self.service, {})
        tiers = self._call("getPricesV2", as_json=True, service=self.service, country=country)
        tiers = tiers.get(str(country), {}).get(self.service, {})
        return {"cost": info.get("cost"), "count": info.get("count", 0), "tiers": tiers}

    def strip_code(self, phone, country=None, code=None) -> str:
        """Bỏ mã quốc gia khỏi số (để điền vào form Shopee)."""
        phone = str(phone)
        code = code or self.phone_code(country)
        return phone[len(code):] if code and phone.startswith(code) else phone

    def rent(self, max_price=None, min_price=None, country=None) -> dict:
        """Thuê một số Shopee có giá trong khoảng [min_price, max_price] USD (bỏ trống = không giới hạn).
        min = max = một mức giá của getPricesV2 thì mua đúng mức đó. country: id quốc gia 5totp (mặc định self.country)."""
        country = self.country if country is None else country
        data = self._call("getNumberV2", as_json=True, service=self.service, country=country,
                          maxPrice=max_price or None, minPrice=min_price or None)
        phone = str(data.get("phoneNumber", ""))
        if not data.get("activationId") or not phone:
            raise FiveTotpError("BAD_RESPONSE", json.dumps(data)[:200])
        local = self.strip_code(phone, country, data.get("countryPhoneCode"))
        return {
            "country": int(country),
            "id": str(data["activationId"]),
            "phone": phone,                  # dạng quốc tế không có dấu +, vd 60123456789
            "phone_local": local,            # bỏ mã quốc gia, để điền vào form Shopee
            "cost": data.get("activationCost"),
            "start_time": data.get("activationTime"),
            "end_time": data.get("activationEndTime"),
        }

    def status(self, activation_id, wait=0) -> dict:
        """wait: số giây long-poll (0–30). Trả {"status": waiting|ok|retry|cancel, "code"}."""
        text = self._call("getStatus", id=activation_id, wait=min(max(int(wait), 0), 30) or None)
        if text.startswith("STATUS_OK:"):
            return {"status": "ok", "code": text.split(":", 1)[1]}
        if text.startswith("STATUS_WAIT_RETRY"):
            return {"status": "retry", "code": None}   # mã cũ, đang chờ mã mới
        if text == "STATUS_WAIT_CODE":
            return {"status": "waiting", "code": None}
        if text == "STATUS_CANCEL":
            return {"status": "cancel", "code": None}
        raise FiveTotpError("BAD_RESPONSE", text[:200])

    def wait_code(self, activation_id, timeout=300, cancel_on_timeout=True):
        """Chờ OTP tới khi có hoặc hết timeout giây. Hết giờ thì hủy đơn (hoàn tiền) và báo TimeoutError."""
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            result = self.status(activation_id, wait=min(30, int(remaining)))
            if result["status"] == "ok":
                return result["code"]
            if result["status"] == "cancel":
                raise FiveTotpError("NO_ACTIVATION", "đơn đã bị hủy hoặc hết hạn")
            if result["status"] == "waiting" and remaining < 30:
                time.sleep(min(3, max(remaining, 0)))
        if cancel_on_timeout:
            try:
                self.cancel(activation_id, wait_allowed=180)
            except FiveTotpError as error:
                logging.warning("Không hủy được đơn %s: %s", activation_id, error)
        raise TimeoutError(f"Không nhận được OTP sau {timeout} giây.")

    def _set_status(self, activation_id, status):
        return self._call("setStatus", id=activation_id, status=status)

    def cancel(self, activation_id, wait_allowed=0) -> str:
        """Hủy và hoàn tiền (chỉ khi chưa nhận mã).

        5totp không cho hủy trong khoảng 2 phút đầu sau khi thuê (EARLY_CANCEL_DENIED).
        wait_allowed > 0: tự thử lại mỗi 10 giây trong tối đa chừng đó giây.
        """
        deadline = time.monotonic() + wait_allowed
        while True:
            try:
                return self._set_status(activation_id, 8)
            except FiveTotpError as error:
                if error.token != "EARLY_CANCEL_DENIED" or time.monotonic() + 10 > deadline:
                    raise
                time.sleep(10)

    def finish(self, activation_id) -> str:
        """Đóng đơn thành công sau khi đã dùng mã."""
        return self._set_status(activation_id, 6)

    def request_another(self, activation_id) -> str:
        """Xin mã OTP mới cho cùng số (sau khi đã nhận mã đầu)."""
        return self._set_status(activation_id, 3)

    def active(self) -> list:
        data = self._call("getActiveActivations", as_json=True)
        if data.get("status") != "success":
            return []
        return data.get("activeActivations", [])


# ============================================================================
# Route cho HTTP API nội bộ (link_api.py gọi vào đây cho các đường dẫn /otp/...)
# ============================================================================

_client = None


def _get_client():
    global _client
    if _client is None:
        _client = FiveTotpClient.from_env()
    return _client


def handle_otp_request(method, path, query, body):
    """Trả (http_status, payload_dict). path đã bỏ dấu / cuối."""
    try:
        client = _get_client()
        parts = path.split("/")[2:]           # "/otp/<...>" -> [...]
        if method == "GET" and parts == ["balance"]:
            return 200, {"ok": True, "balance": client.balance()}
        if method == "GET" and parts == ["price"]:
            return 200, {"ok": True, **client.price((query.get("country") or [None])[0])}
        if method == "GET" and parts == ["countries"]:
            return 200, {"ok": True, "countries": client.countries()}
        if method == "GET" and parts == ["active"]:
            return 200, {"ok": True, "activations": client.active()}
        if method == "POST" and parts == ["rent"]:
            return 200, {"ok": True, **client.rent(body.get("max_price"), body.get("min_price"), body.get("country"))}
        if len(parts) == 2:
            activation_id, action = parts
            if method == "GET" and action == "code":
                wait = int((query.get("wait") or ["0"])[0])
                if wait <= 30:
                    return 200, {"ok": True, "id": activation_id, **client.status(activation_id, wait)}
                cancel = (query.get("cancel_on_timeout") or ["1"])[0] not in {"0", "false"}
                code = client.wait_code(activation_id, timeout=min(wait, 1200), cancel_on_timeout=cancel)
                return 200, {"ok": True, "id": activation_id, "status": "ok", "code": code}
            actions = {"cancel": lambda i: client.cancel(i, wait_allowed=int(body.get("wait_allowed", 0))),
                       "finish": client.finish, "retry": client.request_another}
            if method == "POST" and action in actions:
                return 200, {"ok": True, "id": activation_id, "result": actions[action](activation_id)}
        return 404, {"ok": False, "error": "Endpoint OTP không tồn tại."}
    except TimeoutError as error:
        return 408, {"ok": False, "error": str(error)}
    except FiveTotpError as error:
        status = 503 if error.token in {"NO_KEY", "BAD_KEY", "NETWORK", "ERROR_SQL"} else 400
        return status, {"ok": False, "error_code": error.token, "error": str(error)}
    except ValueError:
        return 400, {"ok": False, "error": "Tham số không hợp lệ."}


# ============================================================================
# Dòng lệnh
# ============================================================================

def main(argv):
    if not argv:
        print(__doc__)
        return 1
    client = FiveTotpClient.from_env()
    cmd, args = argv[0], argv[1:]
    if cmd == "balance":
        print(f"Số dư: {client.balance()} USD")
    elif cmd == "price":
        print(client.price())
    elif cmd == "rent":
        order = client.rent(args[0] if args else None, args[1] if len(args) > 1 else None)
        print(json.dumps(order, ensure_ascii=False, indent=2))
    elif cmd == "code":
        print(f"OTP: {client.wait_code(args[0], timeout=int(args[1]) if len(args) > 1 else 300)}")
    elif cmd in {"cancel", "finish", "retry"}:
        fn = {"cancel": lambda i: client.cancel(i, wait_allowed=180),
              "finish": client.finish, "retry": client.request_another}[cmd]
        print(fn(args[0]))
    elif cmd == "active":
        print(json.dumps(client.active(), ensure_ascii=False, indent=2))
    else:
        print(__doc__)
        return 1
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        sys.exit(main(sys.argv[1:]))
    except (FiveTotpError, TimeoutError) as error:
        print(f"Lỗi: {error}")
        sys.exit(2)
