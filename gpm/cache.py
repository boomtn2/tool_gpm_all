"""Lưu danh sách profile và Page theo tên profile vào cache.json, chỉ tải lại khi được yêu cầu."""

import json
import os
import threading
import time
from datetime import datetime
from pathlib import Path

from .paths import DATA_DIR as _DATA_DIR

CACHE_PATH = _DATA_DIR / "cache.json"  # đổi bằng gpm.set_data_dir()
# Khoá cho mọi lần đọc-sửa-ghi: nhiều luồng (chạy nhiều profile, tải Page) cùng ghi cache.json.
_LOCK = threading.RLock()


def _backup_path():
    return CACHE_PATH.with_suffix(".json.bak")


def _load():
    """Đọc cache.json; nếu hỏng (ví dụ mất điện giữa lúc ghi) thì dùng bản sao .bak."""
    with _LOCK:
        for path in (CACHE_PATH, _backup_path()):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                continue
            except (OSError, ValueError) as error:
                print(f"Không đọc được {path.name} ({error}), thử bản sao khác.")
                continue
            if path != CACHE_PATH:
                print(f"Đã khôi phục dữ liệu từ {path.name}.")
            return data
        return {}


def _replace(src, dst):
    """os.replace, thử lại vài lần nếu Windows báo file đang bị chương trình khác (antivirus...) giữ."""
    for attempt in range(10):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == 9:
                raise
            time.sleep(0.05 * (attempt + 1))


def _save(data):
    """Ghi an toàn khi mất điện: ghi file tạm + fsync, giữ bản cũ làm .bak rồi mới thay file chính."""
    with _LOCK:
        tmp = CACHE_PATH.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        if CACHE_PATH.exists():
            _replace(CACHE_PATH, _backup_path())
        _replace(tmp, CACHE_PATH)


def update(func):
    """Đọc cache, gọi func(data) để sửa tại chỗ, rồi ghi lại, tất cả trong khoá."""
    with _LOCK:
        data = _load()
        func(data)
        _save(data)


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def get_profiles():
    """Trả về (danh sách profile [{id, name}], thời điểm cập nhật) hoặc ([], None)."""
    entry = _load().get("profiles") or {}
    return entry.get("items", []), entry.get("updated_at")


def set_profiles(profiles):
    items = [{"id": p["id"], "name": p["name"]} for p in profiles]
    update(lambda data: data.__setitem__("profiles", {"updated_at": _now(), "items": items}))


def get_pages(profile_name):
    """Trả về (danh sách Page [{name, id, url}], thời điểm cập nhật) của profile hoặc ([], None)."""
    entry = (_load().get("pages") or {}).get(profile_name) or {}
    return entry.get("items", []), entry.get("updated_at")


def set_pages(profile_name, pages):
    entry = {"updated_at": _now(), "items": list(pages)}
    update(lambda data: data.setdefault("pages", {}).__setitem__(profile_name, entry))


def get_jobs():
    """Danh sách công việc của màn hình chạy nhiều profile."""
    return _load().get("jobs") or []


def set_jobs(jobs):
    items = [dict(j) for j in jobs]
    update(lambda data: data.__setitem__("jobs", items))


def all_pages():
    """Gom Page đã lưu của mọi profile: [{name, id, profiles: [tên profile, ...]}], sắp theo tên Page."""
    merged = {}
    for profile_name, entry in (_load().get("pages") or {}).items():
        for page in (entry or {}).get("items", []):
            item = merged.setdefault(page["id"], {"name": page["name"], "id": page["id"], "profiles": []})
            if profile_name not in item["profiles"]:
                item["profiles"].append(profile_name)
    return sorted(merged.values(), key=lambda p: (p["name"].casefold(), p["id"]))
