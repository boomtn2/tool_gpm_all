"""Giao diện kiểm thử: chọn profile GPM → chọn Page → đăng Reel → quét trang Page tìm Reel mới → bình luận."""

import queue
import sys
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

import inputs  # giá trị mặc định của app (không thuộc thư viện)
from gpm.browser import get_active_tab_index, get_your_pages, open_url, switchPageByName, test_cdp
from gpm.client import GPMError
from gpm import cache
from gpm.gpm_profile import find_profile_id_by_port, list_profiles, open_profile
from gpm import config
from ui_multi import MultiRunWindow
from gpm.reel_flow import (
    comment_on_page_reel,
    comment_on_url,
    get_initial_page_reel_id,
    publish_reel,
    wait_new_page_reel,
)

FACEBOOK_HOME = "https://www.facebook.com/"

STEPS = [
    ("switch", "Chuyển sang Page đã chọn"),
    ("baseline", "Lấy Reel đầu trang Page ban đầu"),
    ("post", "Đăng Reel"),
    ("wait", "Quét trang Page tìm Reel mới"),
    ("comment", "Bình luận"),
]


class StepFailed(Exception):
    """Lỗi đã được ghi log đầy đủ ở một bước, chỉ dùng để dừng luồng."""


class _StdoutToLog:
    """Chuyển print() của các hàm gpm/main vào ô log (vẫn giữ in ra console)."""

    def __init__(self, log_queue, original):
        self.log_queue = log_queue
        self.original = original

    def write(self, text):
        if self.original:
            try:
                self.original.write(text)
            except UnicodeEncodeError:
                # Console cp1252 không in được tiếng Việt: in bản thay thế, không làm hỏng bước đang chạy.
                encoding = getattr(self.original, "encoding", None) or "ascii"
                self.original.write(text.encode(encoding, "replace").decode(encoding))
        # Luồng của màn hình chạy nhiều profile có log_sink riêng (ghi kèm tên profile).
        sink = getattr(threading.current_thread(), "log_sink", None)
        for line in text.splitlines():
            if line.strip():
                if sink:
                    sink(line)
                else:
                    self.log_queue.put(("info", line))

    def flush(self):
        if self.original:
            self.original.flush()


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("GPM · Kiểm thử đăng Reel và bình luận")
        self.geometry("1150x780")
        self.minsize(950, 650)

        self.log_queue = queue.Queue()
        self.tasks = queue.Queue()
        self.busy = False
        self.stop_event = threading.Event()
        self.profiles = []
        self.pages = []
        self.port = None
        self.tab_index = None
        self.profile_name = None  # tên profile đang kết nối, dùng làm khoá cache Page
        self.pages_owner = None   # danh sách Page đang hiển thị thuộc profile nào

        sys.stdout = _StdoutToLog(self.log_queue, sys.__stdout__)
        self._build()
        threading.Thread(target=self._worker, daemon=True).start()
        self.after(100, self._drain_log)
        self._load_cached_profiles()
        self._update_steps_ui()

    # ---------- giao diện ----------
    def _build(self):
        pad = {"padx": 6, "pady": 4}
        main = ttk.PanedWindow(self, orient=tk.VERTICAL)
        main.pack(fill=tk.BOTH, expand=True, padx=8, pady=8)

        top = ttk.Frame(main)
        main.add(top, weight=3)
        top.columnconfigure(0, weight=1)
        top.columnconfigure(1, weight=1)
        top.columnconfigure(2, weight=1)
        top.rowconfigure(0, weight=1)

        # 1. Profile
        f1 = ttk.LabelFrame(top, text="1. Profile GPM")
        f1.grid(row=0, column=0, sticky="nsew", **pad)
        f1.columnconfigure(0, weight=1)
        f1.rowconfigure(2, weight=1)
        ttk.Button(f1, text="↻ Tải lại danh sách profile (GPMLogin)", command=self.on_load_profiles).grid(
            row=0, column=0, columnspan=2, sticky="ew", **pad)
        self.profile_filter = tk.StringVar()
        self.profile_filter.trace_add("write", lambda *_: self._fill_profiles())
        ttk.Entry(f1, textvariable=self.profile_filter).grid(row=1, column=0, columnspan=2, sticky="ew", **pad)
        self.profile_tree = self._tree(f1, ("name", "id"), ("Tên profile", "ID"), (170, 90))
        self.profile_tree.master.grid(row=2, column=0, columnspan=2, sticky="nsew", **pad)
        self.profile_tree.bind("<Double-1>", lambda _e: self.on_open_profile())
        self.profile_tree.bind("<<TreeviewSelect>>", lambda _e: self._on_profile_selected())
        ttk.Button(f1, text="Mở profile đã chọn", command=self.on_open_profile).grid(
            row=3, column=0, columnspan=2, sticky="ew", **pad)
        row = ttk.Frame(f1)
        row.grid(row=4, column=0, columnspan=2, sticky="ew", **pad)
        ttk.Label(row, text="hoặc port CDP:").pack(side=tk.LEFT)
        self.port_var = tk.StringVar(value=str(inputs.PROFILE_CDP_PORT))
        ttk.Entry(row, textvariable=self.port_var, width=8).pack(side=tk.LEFT, padx=4)
        ttk.Button(row, text="Kết nối", command=self.on_connect_port).pack(side=tk.LEFT)
        self.conn_var = tk.StringVar(value="Chưa kết nối")
        ttk.Label(f1, textvariable=self.conn_var, foreground="#555").grid(
            row=5, column=0, columnspan=2, sticky="w", **pad)

        # 2. Page
        f2 = ttk.LabelFrame(top, text="2. Page")
        f2.grid(row=0, column=1, sticky="nsew", **pad)
        f2.columnconfigure(0, weight=1)
        f2.rowconfigure(1, weight=1)
        ttk.Button(f2, text="↻ Tải lại danh sách Page (Facebook)", command=self.on_load_pages).grid(
            row=0, column=0, sticky="ew", **pad)
        self.page_tree = self._tree(f2, ("name", "id"), ("Tên Page", "ID"), (170, 120))
        self.page_tree.master.grid(row=1, column=0, sticky="nsew", **pad)
        self.page_info_var = tk.StringVar(value="Chọn hoặc mở một profile để xem Page đã lưu.")
        ttk.Label(f2, textvariable=self.page_info_var, foreground="#555", wraplength=330).grid(
            row=2, column=0, sticky="w", **pad)

        # 3. Bài đăng
        f3 = ttk.LabelFrame(top, text="3. Chạy test")
        f3.grid(row=0, column=2, sticky="nsew", **pad)
        f3.columnconfigure(0, weight=1)
        f3.rowconfigure(3, weight=1)
        f3.rowconfigure(5, weight=1)
        ttk.Label(f3, text="Đường dẫn video:").grid(row=0, column=0, sticky="w", **pad)
        vrow = ttk.Frame(f3)
        vrow.grid(row=1, column=0, sticky="ew", **pad)
        vrow.columnconfigure(0, weight=1)
        self.video_var = tk.StringVar(value=inputs.VIDEO_PATH)
        ttk.Entry(vrow, textvariable=self.video_var).grid(row=0, column=0, sticky="ew")
        ttk.Button(vrow, text="Chọn…", command=self.on_browse).grid(row=0, column=1, padx=(4, 0))
        ttk.Label(f3, text="Mô tả (caption):").grid(row=2, column=0, sticky="w", **pad)
        self.caption_text = tk.Text(f3, height=4, wrap="word")
        self.caption_text.grid(row=3, column=0, sticky="nsew", **pad)
        self.caption_text.insert("1.0", inputs.VIDEO_TEXT)
        ttk.Label(f3, text="Bình luận sau khi Reel xử lý xong:").grid(row=4, column=0, sticky="w", **pad)
        self.comment_text = tk.Text(f3, height=3, wrap="word")
        self.comment_text.grid(row=5, column=0, sticky="nsew", **pad)
        self.comment_text.insert("1.0", inputs.COMMENT_TEXT)

        fsteps = ttk.LabelFrame(f3, text="Các bước sẽ chạy")
        fsteps.grid(row=6, column=0, sticky="ew", **pad)
        fsteps.columnconfigure(1, weight=1)
        self.step_vars = {}
        for i, (key, label) in enumerate(STEPS):
            var = tk.BooleanVar(value=True)
            var.trace_add("write", lambda *_: self._update_steps_ui())
            self.step_vars[key] = var
            ttk.Checkbutton(fsteps, text=f"{i + 1}. {label}", variable=var).grid(
                row=i, column=0, columnspan=2, sticky="w", padx=6)
        ttk.Label(fsteps, text="URL bài để bình luận:").grid(row=len(STEPS), column=0, sticky="w", padx=6, pady=(4, 0))
        self.comment_url_var = tk.StringVar()
        self.comment_url_entry = ttk.Entry(fsteps, textvariable=self.comment_url_var)
        self.comment_url_entry.grid(row=len(STEPS), column=1, sticky="ew", padx=6, pady=(4, 0))
        self.steps_hint_var = tk.StringVar()
        ttk.Label(fsteps, textvariable=self.steps_hint_var, foreground="#555", wraplength=330).grid(
            row=len(STEPS) + 1, column=0, columnspan=2, sticky="w", padx=6, pady=(2, 4))
        prow = ttk.Frame(fsteps)
        prow.grid(row=len(STEPS) + 2, column=0, columnspan=2, sticky="w", padx=6, pady=(0, 4))
        for text, keys in (("Tất cả", [k for k, _ in STEPS]), ("Chỉ đăng", ["post"]),
                           ("Chỉ bình luận", ["comment"]), ("Bỏ chọn", [])):
            ttk.Button(prow, text=text, command=lambda ks=keys: self._select_steps(ks)).pack(side=tk.LEFT, padx=(0, 4))

        brow = ttk.Frame(f3)
        brow.grid(row=7, column=0, sticky="ew", **pad)
        self.run_btn = ttk.Button(brow, text="▶ Chạy các bước đã chọn", command=self.on_run)
        self.run_btn.pack(side=tk.LEFT, fill=tk.X, expand=True)
        ttk.Button(brow, text="■ Dừng chờ", command=self.on_stop).pack(side=tk.LEFT, padx=(4, 0))
        ttk.Button(brow, text="⚙ Cài đặt", command=self.on_settings).pack(side=tk.LEFT, padx=(4, 0))
        ttk.Button(brow, text="📱 Thuê số Shopee", command=self.on_otp).pack(side=tk.LEFT, padx=(4, 0))
        ttk.Button(f3, text="👥 Chạy nhiều profile cùng lúc…", command=self.on_multi).grid(
            row=8, column=0, sticky="ew", **pad)

        # Log
        flog = ttk.LabelFrame(main, text="Log")
        main.add(flog, weight=2)
        self.log_box = ScrolledText(flog, height=12, wrap="word", font=("Consolas", 10), state="disabled")
        self.log_box.pack(fill=tk.BOTH, expand=True, padx=6, pady=(4, 0))
        for tag, color in {"info": "#222", "step": "#0b5cad", "ok": "#1a7f37",
                           "warn": "#b35900", "error": "#c62828", "trace": "#888"}.items():
            self.log_box.tag_configure(tag, foreground=color)
        self.log_box.tag_configure("step", font=("Consolas", 10, "bold"))
        self.log_box.tag_configure("error", font=("Consolas", 10, "bold"))
        lrow = ttk.Frame(flog)
        lrow.pack(fill=tk.X, padx=6, pady=4)
        self.status_var = tk.StringVar(value="Rảnh")
        ttk.Label(lrow, textvariable=self.status_var).pack(side=tk.LEFT)
        ttk.Button(lrow, text="Lưu log…", command=self.on_save_log).pack(side=tk.RIGHT)
        ttk.Button(lrow, text="Xoá log", command=self.on_clear_log).pack(side=tk.RIGHT, padx=4)

    def _tree(self, parent, columns, headings, widths):
        frame = ttk.Frame(parent)
        tree = ttk.Treeview(frame, columns=columns, show="headings", selectmode="browse")
        for col, head, width in zip(columns, headings, widths):
            tree.heading(col, text=head)
            tree.column(col, width=width, anchor="w")
        scroll = ttk.Scrollbar(frame, orient=tk.VERTICAL, command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)
        return tree

    # ---------- log ----------
    def log(self, level, message):
        self.log_queue.put((level, message))

    def _drain_log(self):
        try:
            while True:
                level, message = self.log_queue.get_nowait()
                stamp = datetime.now().strftime("%H:%M:%S")
                self.log_box.configure(state="normal")
                self.log_box.insert(tk.END, f"[{stamp}] {message}\n", level)
                self.log_box.see(tk.END)
                self.log_box.configure(state="disabled")
        except queue.Empty:
            pass
        self.after(100, self._drain_log)

    def on_clear_log(self):
        self.log_box.configure(state="normal")
        self.log_box.delete("1.0", tk.END)
        self.log_box.configure(state="disabled")

    def on_save_log(self):
        path = filedialog.asksaveasfilename(defaultextension=".log", filetypes=[("Log", "*.log *.txt")],
                                            initialfile=f"gpm-test-{datetime.now():%Y%m%d-%H%M%S}.log")
        if path:
            Path(path).write_text(self.log_box.get("1.0", tk.END), encoding="utf-8")
            self.log("ok", f"Đã lưu log: {path}")

    # ---------- chạy nền ----------
    def _worker(self):
        while True:
            label, func = self.tasks.get()
            self.after(0, self._set_busy, True, label)
            try:
                func()
            except StepFailed:
                pass
            except Exception as error:  # lỗi ngoài các bước đã bọc
                self.log("error", f"LỖI ({label}): {type(error).__name__}: {error}")
                self.log("trace", traceback.format_exc().rstrip())
            finally:
                self.after(0, self._set_busy, False, "Rảnh")

    def _set_busy(self, busy, label):
        self.busy = busy
        self.status_var.set(f"Đang chạy: {label}" if busy else label)
        self.run_btn.configure(state="disabled" if busy else "normal")

    def submit(self, label, func):
        if self.busy:
            messagebox.showinfo("Đang bận", "Đang có tác vụ chạy, hãy đợi xong hoặc bấm Dừng chờ.")
            return
        self.busy = True
        self.tasks.put((label, func))

    def step(self, title, func, *args, **kwargs):
        """Chạy một bước, ghi log bắt đầu/kết thúc/thời gian, lỗi chi tiết thì dừng luồng."""
        self.log("step", f"▶ {title}")
        started = time.monotonic()
        try:
            result = func(*args, **kwargs)
        except Exception as error:
            self.log("error", f"✖ LỖI ở bước '{title}' sau {time.monotonic() - started:.1f}s")
            self.log("error", f"   {type(error).__name__}: {error}")
            cause = error.__cause__
            while cause is not None:
                self.log("error", f"   ↳ nguyên nhân: {type(cause).__name__}: {cause}")
                cause = cause.__cause__
            self.log("trace", traceback.format_exc().rstrip())
            raise StepFailed from error
        self.log("ok", f"✔ Xong '{title}' ({time.monotonic() - started:.1f}s)")
        return result

    def _require_connection(self):
        if self.port is None:
            messagebox.showwarning("Chưa kết nối", "Hãy mở một profile hoặc kết nối bằng port CDP trước.")
            return False
        return True

    def _connect(self, port, profile_name=None):
        self.step(f"Kiểm tra CDP cổng {port}", test_cdp, port)
        if profile_name is None:
            profile_id = find_profile_id_by_port(port)
            profile_name = next((p["name"] for p in self.profiles if p["id"] == profile_id), None)
            if profile_name:
                self.log("info", f"Cổng {port} là của profile '{profile_name}'.")
            else:
                self.log("warn", f"Không xác định được profile ở cổng {port}: danh sách Page sẽ không được lưu cache."
                                 + ("" if profile_id else " (không thấy tiến trình GPM dùng cổng này)"))
        self.profile_name = profile_name
        self.after(0, self._show_cached_pages, profile_name)
        try:
            tab = get_active_tab_index(port=port)
            self.log("info", f"Dùng tab đang chọn: {tab}")
        except GPMError as error:
            tab = 0
            self.log("warn", f"{error} → dùng tab 0.")
        self.port, self.tab_index = port, tab
        self.after(0, self.conn_var.set,
                   f"Đã kết nối · {profile_name or 'profile ?'} · CDP {port} · tab {tab}")

    # ---------- 1. profile ----------
    def _load_cached_profiles(self):
        profiles, updated = cache.get_profiles()
        if profiles:
            self.profiles = profiles
            self._fill_profiles()
            self.log("ok", f"Đã nạp {len(profiles)} profile từ cache (cập nhật {updated}). "
                           "Bấm '↻ Tải lại danh sách profile' khi cần cập nhật.")
        else:
            self.log("ok", "Chưa có cache profile. Bấm '↻ Tải lại danh sách profile' để lấy từ GPMLogin.")

    def on_load_profiles(self):
        def task():
            self.profiles = self.step("Tải danh sách profile từ GPMLogin", list_profiles)
            cache.set_profiles(self.profiles)
            self.log("info", f"Có {len(self.profiles)} profile, đã lưu cache.")
            self.after(0, self._fill_profiles)
        self.submit("Tải profile", task)

    def _on_profile_selected(self):
        selected = self.profile_tree.selection()
        if selected and not self.busy:
            self._show_cached_pages(self.profile_tree.item(selected[0], "values")[0])

    def _fill_profiles(self):
        keyword = self.profile_filter.get().casefold().strip()
        self.profile_tree.delete(*self.profile_tree.get_children())
        for p in self.profiles:
            if keyword in p["name"].casefold():
                self.profile_tree.insert("", tk.END, iid=p["id"], values=(p["name"], p["id"]))

    def on_open_profile(self):
        selected = self.profile_tree.selection()
        if not selected:
            messagebox.showwarning("Chưa chọn", "Chọn một profile trong danh sách.")
            return
        profile_id = selected[0]
        name = self.profile_tree.item(profile_id, "values")[0]

        def task():
            port = self.step(f"Mở profile '{name}'", open_profile, profile_id)
            self.log("info", f"Profile '{name}' mở ở cổng CDP {port}.")
            self.after(0, self.port_var.set, str(port))
            self._connect(port, profile_name=name)
        self.submit("Mở profile", task)

    def on_connect_port(self):
        try:
            port = int(self.port_var.get())
            if not 1 <= port <= 65535:
                raise ValueError
        except ValueError:
            messagebox.showerror("Port sai", "Port CDP phải là số từ 1 đến 65535.")
            return
        self.submit("Kết nối CDP", lambda: self._connect(port))

    # ---------- 2. page ----------
    def on_load_pages(self):
        if not self._require_connection():
            return

        def task():
            pages = self.step("Lấy danh sách Page (facebook.com/pages)", get_your_pages,
                              port=self.port, tab_index=self.tab_index)
            if not pages:
                self.log("warn", "Không đọc được Page nào. Kiểm tra profile đã đăng nhập và có quản lý Page.")
            for p in pages:
                self.log("info", f"  • {p['name']} ({p['id']})")
            self.pages = pages
            self.pages_owner = self.profile_name
            if self.profile_name and pages:
                cache.set_pages(self.profile_name, pages)
                self.log("ok", f"Đã lưu {len(pages)} Page vào cache cho profile '{self.profile_name}'.")
                info = f"{len(pages)} Page của '{self.profile_name}' · vừa tải lại"
            else:
                info = f"{len(pages)} Page (chưa lưu cache: không rõ profile)"
            self.after(0, self._fill_pages, info)
        self.submit("Lấy Page", task)

    def _show_cached_pages(self, profile_name):
        if not profile_name:
            return
        pages, updated = cache.get_pages(profile_name)
        self.pages = pages
        self.pages_owner = profile_name
        if pages:
            info = f"{len(pages)} Page của '{profile_name}' · cache {updated}"
        else:
            info = f"Chưa lưu Page cho '{profile_name}'. Mở profile rồi bấm '↻ Tải lại danh sách Page'."
        self._fill_pages(info)

    def _fill_pages(self, info=None):
        self.page_tree.delete(*self.page_tree.get_children())
        for p in self.pages:
            self.page_tree.insert("", tk.END, iid=p["id"], values=(p["name"], p["id"]))
        if info:
            self.page_info_var.set(info)

    # ---------- cài đặt ----------
    def on_settings(self):
        if getattr(self, "settings_win", None) and self.settings_win.winfo_exists():
            self.settings_win.lift()
            self.settings_win.focus_force()
            return
        SettingsWindow(self)

    def on_multi(self):
        if getattr(self, "multi_win", None) and self.multi_win.winfo_exists():
            self.multi_win.lift()
            self.multi_win.focus_force()
            return
        MultiRunWindow(self)

    def on_otp(self):
        win = getattr(self, "otp_win", None)
        if win is not None and win.winfo_exists():
            win.lift()
            win.focus_force()
            return
        from ui_otp import OtpWindow
        self.otp_win = OtpWindow(self)

    # ---------- 3. đăng & bình luận ----------
    def on_browse(self):
        path = filedialog.askopenfilename(filetypes=[("Video", "*.mp4 *.mov *.m4v *.webm"), ("Tất cả", "*.*")])
        if path:
            self.video_var.set(str(Path(path)))

    def on_stop(self):
        if self.busy:
            self.stop_event.set()
            self.log("warn", "Đã yêu cầu dừng, sẽ dừng ở lần quét trang Page kế tiếp.")

    def _select_steps(self, keys):
        for key, var in self.step_vars.items():
            var.set(key in keys)

    def _update_steps_ui(self):
        on = {k: v.get() for k, v in self.step_vars.items()}
        need_url = on["comment"] and not on["wait"]
        self.comment_url_entry.configure(state="normal" if need_url else "disabled")
        hints = []
        if need_url:
            hints.append("Bình luận không qua bước quét trang Page: nhập URL bài/Reel ở trên.")
        if on["wait"] and not on["baseline"]:
            hints.append("Không lấy Reel ban đầu: Reel cũ trùng nội dung cũng có thể được nhận.")
        if on["wait"] and not on["post"]:
            hints.append("Không đăng Reel: chỉ tìm Reel đăng bằng tay có nội dung khớp mô tả.")
        self.steps_hint_var.set(" ".join(hints))

    def on_run(self):
        if not self._require_connection():
            return
        on = {k: v.get() for k, v in self.step_vars.items()}
        if not any(on.values()):
            messagebox.showwarning("Chưa chọn bước", "Tích ít nhất một bước để chạy.")
            return
        video = self.video_var.get().strip().strip('"')
        caption = self.caption_text.get("1.0", tk.END).strip()
        comment = self.comment_text.get("1.0", tk.END).strip()
        comment_url = self.comment_url_var.get().strip()
        selected = self.page_tree.selection()
        page = next((p for p in self.pages if selected and p["id"] == selected[0]), None)

        errors = []
        if on["switch"]:
            if page is None:
                errors.append("Bước chuyển Page: chưa chọn Page.")
            elif self.pages_owner != self.profile_name:
                errors.append(f"Danh sách Page đang hiển thị là của '{self.pages_owner}', nhưng đang kết nối "
                              f"'{self.profile_name or 'profile ?'}'. Mở đúng profile hoặc tải lại Page.")
        if (on["baseline"] or on["wait"]) and page is None:
            errors.append("Bước quét trang Page: chưa chọn Page (cần ID Page).")
        if on["wait"] and not caption:
            errors.append("Bước quét trang Page: mô tả đang trống, không có gì để so khớp.")
        if on["post"]:
            if not Path(video).is_file():
                errors.append(f"Bước đăng Reel: không thấy file video: {video or '(trống)'}")
            if not caption:
                errors.append("Bước đăng Reel: mô tả đang trống.")
        if on["comment"]:
            if not comment:
                errors.append("Bước bình luận: nội dung bình luận đang trống.")
            if not on["wait"] and not comment_url.startswith("http"):
                errors.append("Bước bình luận không kèm bước quét trang Page: cần nhập URL bài (bắt đầu bằng http).")
        if errors:
            messagebox.showerror("Thiếu thông tin", "\n".join(errors))
            return

        port, tab = self.port, self.tab_index
        self.stop_event.clear()
        chosen = [key for key, _ in STEPS if on[key]]
        labels = dict(STEPS)

        def task():
            total, n = len(chosen), 0
            started = time.monotonic()
            self.log("step", f"===== BẮT ĐẦU · CDP {port} · tab {tab} · "
                             f"bước: {', '.join(labels[k] for k in chosen)} =====")

            def title(text):
                return f"{n}/{total} {text}"

            old_video_id = None
            reel = None
            result_url = None

            if on["switch"]:
                n += 1
                self.step(title("Mở Facebook"), open_url, FACEBOOK_HOME, port=port, tab_index=tab)
                self.step(title(f"Chuyển sang Page '{page['name']}'"), switchPageByName,
                          page["name"], port=port, tab_index=tab)

            if on["baseline"]:
                n += 1
                old_video_id = self.step(title(f"Lấy Reel đầu trang Page {page['id']} ban đầu"),
                                         get_initial_page_reel_id, page["id"], port=port, tab_index=tab)

            if on["post"]:
                n += 1
                self.log("info", f"Video: {video}")
                self.step(title("Đăng Reel"), publish_reel, video, caption, port=port, tab_index=tab)

            if on["wait"]:
                n += 1
                if on["post"]:
                    delay = config.REEL_PUBLISH_DELAY_SECONDS
                    self.log("info", f"Đợi {delay}s sau khi đăng rồi mới quét trang Page...")
                    for _ in range(int(delay * 2)):
                        if self.stop_event.is_set():
                            break
                        time.sleep(0.5)
                reel = self.step(title(f"Quét trang Page mỗi {config.PAGE_REEL_POLL_SECONDS:g}s tìm Reel mới "
                                       f"(tối đa {config.PAGE_REEL_WAIT_TIMEOUT_SECONDS / 60:g} phút)"),
                                 wait_new_page_reel, page["id"], caption, port=port, tab_index=tab,
                                 old_video_id=old_video_id, should_stop=self.stop_event.is_set)
                self.log("info", f"Reel: {reel['reelUrl']} · postId={reel['postId']} · title {reel['title']!r}")

            if on["comment"]:
                n += 1
                if reel is not None:
                    result_url = self.step(title("Bình luận vào Reel vừa đăng"), comment_on_page_reel,
                                           reel, comment, page["id"], port=port, tab_index=tab)
                else:
                    result_url = self.step(title(f"Bình luận vào {comment_url}"), comment_on_url,
                                           comment_url, comment, port=port, tab_index=tab)

            self.log("ok", f"===== HOÀN TẤT {total} bước sau {int(time.monotonic() - started)}s"
                           + (f" · {result_url}" if result_url else "") + " =====")
        self.submit("Chạy test", task)

class SettingsWindow(tk.Toplevel):
    """Màn hình riêng để sửa các tham số thời gian trong config.EDITABLE_SETTINGS."""

    def __init__(self, app):
        super().__init__(app)
        self.app = app
        app.settings_win = self
        self.title("Cài đặt thời gian")
        self.resizable(False, False)
        self.transient(app)

        frame = ttk.Frame(self, padding=12)
        frame.pack(fill=tk.BOTH, expand=True)
        ttk.Label(frame, text="Thay đổi được áp dụng ngay cho lần chạy kế tiếp và lưu vào "
                              f"{config.USER_SETTINGS_PATH.name}.",
                  foreground="#555", wraplength=520).grid(row=0, column=0, columnspan=4, sticky="w", pady=(0, 8))
        ttk.Label(frame, text="Mặc định", foreground="#555").grid(row=1, column=3, sticky="w", padx=(8, 0))

        self.vars = {}
        current = config.current_settings()
        for i, (name, label, unit, factor) in enumerate(config.EDITABLE_SETTINGS, start=2):
            ttk.Label(frame, text=label).grid(row=i, column=0, sticky="w", pady=3)
            var = tk.StringVar(value=self._fmt(current[name] / factor))
            ttk.Entry(frame, textvariable=var, width=10, justify="right").grid(row=i, column=1, padx=(8, 4))
            ttk.Label(frame, text=unit).grid(row=i, column=2, sticky="w")
            ttk.Label(frame, text=f"{self._fmt(config.DEFAULT_SETTINGS[name] / factor)} {unit}",
                      foreground="#555").grid(row=i, column=3, sticky="w", padx=(8, 0))
            self.vars[name] = var

        buttons = ttk.Frame(frame)
        buttons.grid(row=len(config.EDITABLE_SETTINGS) + 2, column=0, columnspan=4, sticky="e", pady=(12, 0))
        ttk.Button(buttons, text="Khôi phục mặc định", command=self.on_reset).pack(side=tk.LEFT)
        ttk.Button(buttons, text="Huỷ", command=self.destroy).pack(side=tk.LEFT, padx=4)
        ttk.Button(buttons, text="Lưu", command=self.on_save).pack(side=tk.LEFT)

    @staticmethod
    def _fmt(value):
        return f"{value:g}"

    def on_reset(self):
        for name, _label, _unit, factor in config.EDITABLE_SETTINGS:
            self.vars[name].set(self._fmt(config.DEFAULT_SETTINGS[name] / factor))

    def on_save(self):
        values, errors = {}, []
        for name, label, _unit, factor in config.EDITABLE_SETTINGS:
            raw = self.vars[name].get().strip().replace(",", ".")
            try:
                number = float(raw) * factor
            except ValueError:
                errors.append(f"{label}: '{raw}' không phải là số.")
                continue
            values[name] = int(number) if number.is_integer() else number
        errors = errors or config.validate_settings(values)
        if errors:
            messagebox.showerror("Cài đặt sai", "\n".join(errors), parent=self)
            return
        try:
            config.save_settings(values)
        except OSError as error:
            messagebox.showerror("Không lưu được", str(error), parent=self)
            return
        changed = ", ".join(f"{label} = {self._fmt(values[name] / factor)} {unit}"
                            for name, label, unit, factor in config.EDITABLE_SETTINGS)
        self.app.log("ok", f"Đã lưu cài đặt: {changed}")
        self.destroy()


if __name__ == "__main__":
    App().mainloop()
