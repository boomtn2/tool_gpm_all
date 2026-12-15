"""Client cho GPMLogin Local API v1."""

import json
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import ProxyHandler, Request, build_opener

from .setting import GPM_API_PORT, GPM_BASE_URL


class GPMError(Exception):
    pass


class GPMClient:
    def __init__(self, port=GPM_API_PORT):
        self.base_url = f"{GPM_BASE_URL}:{port}/api/v1"
        self.opener = build_opener(ProxyHandler({}))

    def get(self, path, **params):
        url = f"{self.base_url}/{path}"
        if params:
            url += "?" + urlencode(params)

        try:
            with self.opener.open(url, timeout=60) as response:
                payload = json.load(response)
        except HTTPError as error:
            raise GPMError(f"GPMLogin trả về HTTP {error.code} cho {path}.") from error
        except (URLError, TimeoutError) as error:
            raise GPMError(
                f"Không kết nối được tới {self.base_url}. "
                "Hãy mở GPMLogin và kiểm tra cổng Local API."
            ) from error
        except ValueError as error:
            raise GPMError("Local API trả về dữ liệu JSON không hợp lệ.") from error

        if not payload.get("success"):
            raise GPMError(payload.get("message") or "Yêu cầu Local API thất bại.")
        return payload.get("data")

    def post(self, path, body):
        request = Request(f"{self.base_url}/{path}", data=json.dumps(body).encode("utf-8"),
                          headers={"Content-Type": "application/json"}, method="POST")
        try:
            with self.opener.open(request, timeout=60) as response:
                payload = json.load(response)
        except HTTPError as error:
            raise GPMError(f"GPMLogin trả về HTTP {error.code} cho {path}.") from error
        except (URLError, TimeoutError) as error:
            raise GPMError(
                f"Không kết nối được tới {self.base_url}. "
                "Hãy mở GPMLogin và kiểm tra cổng Local API."
            ) from error
        except ValueError as error:
            raise GPMError("Local API trả về dữ liệu JSON không hợp lệ.") from error

        if not payload.get("success"):
            raise GPMError(payload.get("message") or "Yêu cầu Local API thất bại.")
        return payload.get("data")

    def create_profile(self, name, group_id=None, raw_proxy=""):
        """Tạo profile mới, trả về dict profile ({id, name, group_id, ...})."""
        body = {"name": name}
        if group_id:
            body["group_id"] = group_id
        if raw_proxy:
            body["raw_proxy"] = raw_proxy
        return self.post("profiles/create", body)

    def update_profile(self, profile_id, **fields):
        """Sửa một số trường của profile (vd group_id=...); trường không truyền giữ nguyên."""
        return self.post(f"profiles/update/{quote(profile_id, safe='')}", fields)

    def move_to_group(self, profile_id, group_id):
        return self.update_profile(profile_id, group_id=group_id)

    def delete_profile(self, profile_id):
        self.get(f"profiles/delete/{quote(profile_id, safe='')}")

    def list_groups(self):
        return self.get("groups", page=1, page_size=100)["data"]

    def list_profiles(self, search=""):
        page = 1
        while True:
            result = self.get("profiles", page=page, page_size=30, search=search)
            yield from result["data"]
            if page >= result["last_page"]:
                return
            page += 1

    def start_profile(self, profile_id):
        return self.get(f"profiles/start/{quote(profile_id, safe='')}")

    def stop_profile(self, profile_id):
        self.get(f"profiles/stop/{quote(profile_id, safe='')}")
