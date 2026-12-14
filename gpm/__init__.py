"""gpm: đăng Reel và bình luận Facebook qua profile GPMLogin.

Dùng nhanh:

    import gpm
    port, tab = gpm.connect_profile(profile_id)
    url = gpm.run_job(job, port=port, tab_index=tab)

Tài liệu đầy đủ: docs/THU_VIEN_GPM.md (kèm trong gói nguồn).
Các tên bên dưới được nạp khi dùng tới lần đầu, nên `import gpm` rất nhẹ.
"""

__version__ = "1.0.0"

# tên công khai -> module chứa nó
_EXPORTS = {
    # luồng chính
    "connect_profile": "reel_flow", "run_job": "reel_flow", "publish_and_comment": "reel_flow",
    "publish_reel": "reel_flow", "wait_new_page_reel": "reel_flow", "comment_on_url": "reel_flow",
    "comment_on_page_reel": "reel_flow", "reel_matches_text": "reel_flow", "get_initial_page_reel_id": "reel_flow",
    "STAGE_NEW": "reel_flow", "STAGE_POSTING": "reel_flow", "STAGE_POSTED": "reel_flow",
    "STAGE_FOUND": "reel_flow", "STAGE_DONE": "reel_flow", "STAGE_LABELS": "reel_flow",
    # công việc, hẹn giờ, Excel
    "parse_schedule": "jobs", "job_schedule": "jobs", "format_schedule": "jobs", "validate_job": "jobs",
    "SCHEDULE_FORMAT": "jobs",
    "read_jobs": "jobs_excel", "write_template": "jobs_excel",
    # profile GPM và cửa sổ
    "list_profiles": "gpm_profile", "open_profile": "gpm_profile", "open_profile_by_name": "gpm_profile",
    "find_running_profile_port": "gpm_profile", "place_window": "gpm_profile",
    "minimize_window": "gpm_profile", "grid_shape": "gpm_profile",
    "GPMClient": "client", "GPMError": "client",
    # trình duyệt
    "ViewportKeeper": "browser", "get_your_pages": "browser", "open_url": "browser", "evaluate_js": "browser",
    "switchPageByName": "browser", "get_latest_page_reel": "browser",
    # thư mục dữ liệu
    "set_data_dir": "paths", "data_dir": "paths",
}

__all__ = sorted(_EXPORTS) + ["__version__", "cache", "config"]


def __getattr__(name):
    if name in ("cache", "config"):
        from importlib import import_module
        return import_module(f".{name}", __name__)
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module 'gpm' has no attribute {name!r}")
    from importlib import import_module
    value = getattr(import_module(f".{module}", __name__), name)
    globals()[name] = value
    return value


def __dir__():
    return __all__
