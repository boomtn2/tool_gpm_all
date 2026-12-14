"""Thuê số nhận OTP qua 2ndLine Developer API v1 (https://2ndline.site/api/v1).

Cùng giao diện với FiveTotpClient (otp_5totp.py) để ui_otp dùng chung:
balance, countries, price, rent, status, cancel, finish, request_another, active, phone_code, strip_code.

- Xác thực: header X-SMS-API-Key (key dạng sms_live_...).
- Nhiều server (provider = server1, server5, server7, server8...), mỗi server kho số và giá riêng.
- Thuê số qua POST /sms/api/number (trả rõ lý do khi không thuê được), hỏi mã / hủy qua /api/v1.
- Danh mục theo chuẩn SMS-Activate: Shopee = "ka", Malaysia = 7, Thailand = 52...
- API không có lệnh liệt kê đơn đang mở, nên đơn đã thuê được lưu vào tệp .2ndline-orders.json
  cạnh key để mở lại công cụ vẫn theo dõi tiếp.
- API không có giá tối thiểu, hoàn tất đơn hay xin mã mới.

Key lấy từ biến môi trường SECONDLINE_API_KEY hoặc tệp .2ndline-api-key (cạnh tệp .5totp-api-key).
"""

import http.client
import json
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from otp_5totp import KEY_FILE as _FIVETOTP_KEY_FILE, FiveTotpError

BASE_URL = "https://2ndline.site/api/v1"
WEB_URL = "https://2ndline.site/sms/api"
PROVIDER = "server1"
SERVERS = [f"server{i}" for i in range(1, 11)]
SHOPEE = "ka"
MALAYSIA = 7
KEY_FILE = _FIVETOTP_KEY_FILE.with_name(".2ndline-api-key")
ORDERS_FILE = _FIVETOTP_KEY_FILE.with_name(".2ndline-orders.json")
ORDER_MINUTES = 20
# Mã quay số dự phòng khi không tải được danh sách quốc gia công khai.
_DIAL_FALLBACK = {7: "60", 52: "66", 10: "84", 6: "62", 4: "63", 196: "65", 0: "7", 187: "1", 16: "44"}


class SecondLineError(FiveTotpError):
    """Lỗi 2ndLine. Kế thừa FiveTotpError để giao diện xử lý chung (thuộc tính token)."""

    def __init__(self, token, detail=""):
        Exception.__init__(self, f"{token}: {detail}" if detail else token)
        self.token = token
        self.detail = detail


class SecondLineClient:
    name = "2ndLine"
    supports_min_price = False
    supports_retry = False
    supports_finish = False

    _dial_codes = None          # cache {id quốc gia: mã quay số}
    _store_lock = threading.Lock()

    def __init__(self, api_key, service=SHOPEE, country=MALAYSIA, provider=PROVIDER, timeout=60):
        api_key = (api_key or "").strip()
        if not api_key:
            raise SecondLineError("NO_KEY", "nhập key 2ndLine (sms_live_...)")
        self.api_key = api_key
        self.service = service
        self.country = country
        self.provider = provider
        self.timeout = timeout

    @classmethod
    def from_env(cls, **kwargs):
        import os
        key = os.environ.get("SECONDLINE_API_KEY", "").strip()
        if not key and KEY_FILE.is_file():
            key = KEY_FILE.read_text(encoding="utf-8").strip()
        return cls(key, **kwargs)

    # ------------------------------------------------------------- HTTP
    def _request(self, method, path, params=None, body=None, retries=2):
        """Gọi API, trả dict JSON khi ok=true. retries chỉ áp dụng cho GET (POST thuê số không tự gửi lại)."""
        url = path if path.startswith("http") else f"{BASE_URL}/{path}"
        if params:
            url += "?" + urlencode({k: v for k, v in params.items() if v is not None})
        data = json.dumps(body).encode() if body is not None else None
        headers = {"X-SMS-API-Key": self.api_key, "User-Agent": "python-otp-client",
                   "Accept": "application/json"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        attempts = retries + 1 if method == "GET" else 1
        last = None
        for attempt in range(attempts):
            try:
                with urlopen(Request(url, data=data, headers=headers, method=method), timeout=self.timeout) as r:
                    text = r.read().decode("utf-8", "replace")
                    status = r.status
            except HTTPError as error:
                text = error.read().decode("utf-8", "replace")
                status = error.code
            except (URLError, TimeoutError, OSError, http.client.HTTPException) as error:
                last = SecondLineError("NETWORK", str(error))
                last.cause = error              # lỗi gốc, để giao diện giải thích (netmode.explain)
                time.sleep(1.5 * (attempt + 1))
                continue
            try:
                payload = json.loads(text)
            except ValueError:
                payload = {"ok": False, "error": text[:200]}
            if status == 401:
                raise SecondLineError("BAD_KEY", payload.get("error") or "key 2ndLine sai")
            if status == 429 or (status >= 500 and method == "GET"):
                last = SecondLineError("SERVER", payload.get("error") or f"HTTP {status}")
                time.sleep(1.5 * (attempt + 1))
                continue
            if not payload.get("ok"):
                raise SecondLineError("API_ERROR" if status < 500 else "SERVER",
                                      payload.get("error") or f"HTTP {status}")
            return payload
        raise last or SecondLineError("NETWORK", "không gọi được 2ndLine")

    # --------------------------------------------------------- danh mục
    def phone_code(self, country=None) -> str:
        country = int(self.country if country is None else country)
        if SecondLineClient._dial_codes is None:
            codes = dict(_DIAL_FALLBACK)
            try:   # danh sách quốc gia công khai của 5totp dùng cùng bộ id SMS-Activate, không cần key
                with urlopen(Request("https://5totp.com/stubs/handler_api.php?action=getCountries",
                                     headers={"User-Agent": "python-otp-client"}), timeout=20) as r:
                    for cid, info in json.loads(r.read().decode()).items():
                        if info.get("countryCode"):
                            codes[int(cid)] = str(info["countryCode"])
            except (OSError, ValueError):
                pass
            SecondLineClient._dial_codes = codes
        return SecondLineClient._dial_codes.get(country, "")

    def strip_code(self, phone, country=None, code=None) -> str:
        phone = "".join(ch for ch in str(phone) if ch.isdigit())
        code = code or self.phone_code(country)
        return phone[len(code):] if code and phone.startswith(code) else phone

    @staticmethod
    def _tiers(entry):
        """Bảng giá một dịch vụ -> ({giá: số lượng}, giá rẻ nhất, số lượng). Mỗi server một kiểu:
        {"prices": {"0.2080": 106408}} | {"cost": 0.335, "count": 314994} | {"0.1400": 20, "0.2900": 997}."""
        entry = entry or {}
        if isinstance(entry.get("prices"), dict):
            prices = entry["prices"]
        elif "cost" in entry:
            prices = {f"{float(entry['cost']):g}": entry.get("count") or 0}
        else:
            prices = {}
            for key, value in entry.items():
                try:
                    float(key)
                except (TypeError, ValueError):
                    continue
                prices[key] = value
        tiers = {}
        for price, count in prices.items():
            try:
                if int(count):
                    tiers[str(price)] = int(count)
            except (TypeError, ValueError):
                continue
        if not tiers:
            return {}, None, 0
        cheapest = min(tiers, key=float)
        return tiers, float(cheapest), max(tiers.values())

    def _price_table(self, country=None):
        params = {"provider": self.provider, "service": self.service}
        if country is not None:
            params["country"] = country
        payload = self._request("GET", "price-options", params)
        result = payload.get("result")
        if result is None and payload.get("raw"):
            result = json.loads(payload["raw"])
        return result or {}

    def balance(self) -> float:
        return float(self._request("GET", "account")["account"]["balance_usd"])

    def countries(self) -> list:
        """Quốc gia có số của dịch vụ trên server đang chọn. Server không trả bảng giá tổng (vd server5)
        thì trả đủ danh sách quốc gia với cost/count = None (giá tải khi chọn từng nước)."""
        names = {str(c["code"]): c["name"] for c in
                 self._request("GET", "countries", {"provider": self.provider}).get("countries", [])}
        try:
            table = self._price_table()
        except SecondLineError:
            table = {}
        if not table:
            out = [{"id": int(cid), "name": name, "iso2": "", "phone_code": self.phone_code(int(cid)),
                    "cost": None, "count": None} for cid, name in names.items() if cid.isdigit()]
            out.sort(key=lambda c: c["name"].lower())
            return out
        out = []
        for cid, services in table.items():
            tiers, cost, count = self._tiers((services or {}).get(self.service))
            if not count:
                continue
            out.append({"id": int(cid), "name": names.get(str(cid), f"#{cid}"), "iso2": "",
                        "phone_code": self.phone_code(int(cid)), "cost": cost, "count": count})
        out.sort(key=lambda c: c["name"].lower())
        return out

    def price(self, country=None) -> dict:
        country = self.country if country is None else country
        table = self._price_table(country)
        tiers, cost, count = self._tiers(table.get(str(country), {}).get(self.service))
        return {"cost": cost, "count": count, "tiers": tiers}

    # -------------------------------------------------------- lưu đơn
    def _load_store(self):
        try:
            return json.loads(ORDERS_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _update_store(self, activation_id, **changes):
        with SecondLineClient._store_lock:
            store = self._load_store()
            if changes.get("_delete"):
                store.pop(activation_id, None)
            else:
                store.setdefault(activation_id, {}).update(changes)
            # bỏ đơn cũ quá 1 ngày
            limit = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")
            store = {k: v for k, v in store.items() if v.get("activationTime", "9") >= limit}
            try:
                ORDERS_FILE.write_text(json.dumps(store, ensure_ascii=False, indent=1), encoding="utf-8")
            except OSError:
                pass

    # ---------------------------------------------------------- đơn thuê
    def rent(self, max_price=None, min_price=None, country=None) -> dict:
        """Thuê một số. 2ndLine chỉ có giá tối đa (min_price bị bỏ qua)."""
        country = self.country if country is None else country
        body = {"provider": self.provider, "service": self.service, "country": str(country)}
        if max_price:
            body["max_price"] = str(max_price)
        payload = self._request("POST", f"{WEB_URL}/number", body=body)
        activation_id, phone, cost = self._parse_number(payload)
        cost = cost or (str(max_price) if max_price else None)
        now = datetime.now(timezone.utc)
        order = {
            "provider": "2ndline",
            "server": self.provider,
            "country": int(country),
            "id": activation_id,
            "phone": phone,
            "phone_local": self.strip_code(phone, country),
            "cost": cost,
            "start_time": now.strftime("%Y-%m-%d %H:%M:%S"),
            "end_time": (now + timedelta(minutes=ORDER_MINUTES)).strftime("%Y-%m-%d %H:%M:%S"),
        }
        self._update_store(activation_id, activationId=activation_id, phoneNumber=phone, server=self.provider,
                           activationCost=order["cost"], countryCode=str(country), serviceCode=self.service,
                           activationTime=order["start_time"], smsCode=None, closed=False)
        return order

    @staticmethod
    def _parse_number(payload):
        """Phản hồi /sms/api/number -> (id, số, giá). Không có số thì ném lỗi kèm lý do của server."""
        activation = payload.get("activation") or {}
        result = payload.get("result")
        raw = payload.get("raw")
        activation_id = activation.get("id")
        phone = activation.get("phone")
        cost = activation.get("price_usd")
        if not activation_id and isinstance(result, dict):
            activation_id = result.get("activationId") or result.get("id")
            phone = result.get("phoneNumber") or result.get("phone")
            cost = result.get("activationCost") or result.get("price_usd") or result.get("cost")
        if not activation_id and isinstance(raw, str):
            text = raw.strip()
            if text.startswith("ACCESS_NUMBER:"):
                parts = text.split(":")
                if len(parts) >= 3:
                    activation_id, phone = parts[1], parts[2]
            elif text.startswith("{"):
                try:
                    data = json.loads(text)
                    activation_id = data.get("activationId") or data.get("id")
                    phone = data.get("phoneNumber") or data.get("phone")
                    cost = data.get("activationCost") or cost
                except ValueError:
                    pass
        # Số tiền thực bị trừ (bảng giá là giá nguồn, 2ndLine có thể tính cao hơn, vd 0.14 -> 0.28).
        charged = payload.get("charge_usd") or payload.get("display_price_usd")
        if charged:
            cost = charged
        phone = "".join(ch for ch in str(phone or "") if ch.isdigit())
        if not activation_id or not phone:
            reason = result.get("reason") if isinstance(result, dict) else None
            token = raw.strip()[:40] if isinstance(raw, str) and raw.strip() else "NO_NUMBER"
            raise SecondLineError(token, SecondLineClient._reason_text(reason) or json.dumps(payload)[:200])
        return str(activation_id), phone, (str(cost) if cost else None)

    @staticmethod
    def _reason_text(reason):
        return {
            "source_insufficient_balance": "server này đang hết tiền ở nguồn cung (lỗi phía 2ndLine), thử server khác",
        }.get(reason, reason or "")

    def _server_of(self, activation_id):
        return self._load_store().get(activation_id, {}).get("server") or self.provider

    def status(self, activation_id, wait=0) -> dict:
        activation = self._request("GET", f"activations/{activation_id}",
                                   {"provider": self._server_of(activation_id)}).get("activation") or {}
        state = str(activation.get("status") or "").lower()
        code = activation.get("code") or None
        if state == "received" or code:
            self._update_store(activation_id, smsCode=code)
            return {"status": "ok", "code": code}
        if state in {"cancelled", "canceled"}:
            self._update_store(activation_id, closed=True)
            return {"status": "cancel", "code": None}
        return {"status": "waiting", "code": None}   # waiting / error (tạm thời): hỏi tiếp

    def cancel(self, activation_id, wait_allowed=0) -> str:
        """Hủy đơn (hoàn tiền tuỳ quy định nhà cung cấp). Lỗi thì thử lại mỗi 10 giây trong wait_allowed giây."""
        deadline = time.monotonic() + max(0, wait_allowed)
        while True:
            try:
                payload = self._request("POST", f"activations/{activation_id}/cancel",
                                        body={"provider": self._server_of(activation_id)})
                self._update_store(activation_id, closed=True)
                activation = payload.get("activation") or {}
                return str(activation.get("status") or payload.get("message") or "cancelled")
            except SecondLineError as error:
                if error.token == "BAD_KEY" or time.monotonic() + 10 > deadline:
                    raise
                time.sleep(10)

    def finish(self, activation_id) -> str:
        self._update_store(activation_id, closed=True)
        return "đã đánh dấu xong (2ndLine không có lệnh hoàn tất)"

    def request_another(self, activation_id) -> str:
        raise SecondLineError("NOT_SUPPORTED", "2ndLine không hỗ trợ xin mã mới cho cùng số")

    def active(self) -> list:
        """Đơn đã thuê qua công cụ này còn trong hạn (API không có lệnh liệt kê đơn)."""
        limit = (datetime.now(timezone.utc) - timedelta(minutes=ORDER_MINUTES + 5)).strftime("%Y-%m-%d %H:%M:%S")
        return [dict(v, provider="2ndline") for v in self._load_store().values()
                if not v.get("closed") and v.get("activationTime", "") >= limit]


def main(argv):
    """python otp_2ndline.py balance | price [country] | countries | rent [max_price] [country] | code <id> | cancel <id>"""
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    client = SecondLineClient.from_env()
    cmd, args = (argv[0] if argv else "balance"), argv[1:]
    if cmd == "balance":
        result = client.balance()
    elif cmd == "price":
        result = client.price(int(args[0]) if args else None)
    elif cmd == "countries":
        result = client.countries()
    elif cmd == "rent":
        result = client.rent(args[0] if args else None, None, int(args[1]) if len(args) > 1 else None)
    elif cmd == "code":
        result = client.status(args[0])
    elif cmd == "cancel":
        result = client.cancel(args[0])
    else:
        print(main.__doc__)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
