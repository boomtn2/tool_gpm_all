"""Màn hình tải danh sách Page hàng loạt cho nhiều profile.

Mở tối đa 4 profile cùng lúc (xếp cửa sổ không đè nhau), đọc danh sách Page, lưu cache,
rồi đóng profile đó để mở profile kế tiếp, cứ thế cho tới hết các profile đã chọn.
"""

import queue
import threading
import time
import traceback
from datetime import datetime
import tkinter as tk
from tkinter import messagebox, ttk
from tkinter.scrolledtext import ScrolledText

from gpm import cache
from gpm.browser import ViewportKeeper, get_your_pages
from gpm.client import GPMClient
from gpm.gpm_profile import find_running_profile_port, place_window
from gpm.setting import GPM_API_PORT
from gpm.reel_flow import connect_profile

MAX_PARALLEL = 4


class BatchPagesWindow(tk.Toplevel):
    def __init__(self, parent, on_done=None):
        super().__init__(parent)
        self.parent = parent
        self.on_done = on_done
        self.title("Tải Page hàng loạt")
        self.geometry("820x640")
        self.minsize(700, 520)
        self.transient(parent)

        self.running = False
        self.stop_event = threading.Event()
        self.ui_queue = queue.Queue()
        self.status = {}

        self._build()
        self._fill()
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.after(100, self._drain_ui)

    # ---------- giao diện ----------
    def _build(self):
        pad = {"padx": 6, "pady": 3}
        panes = ttk.PanedWindow(self, orient=tk.VERTICAL)
        panes.pack(fill=tk.BOTH, expand=True, padx=8, pady=8)

        top = ttk.LabelFrame(panes, text="Chọn profile cần tải Page (Ctrl/Shift + bấm để chọn nhiều)")
        panes.add(top, weight=3)
        top.columnconfigure(0, weight=1)
        top.rowconfigure(1, weight=1)

        frow = ttk.Frame(top)
        frow.grid(row=0, column=0, sticky="ew", **pad)
        ttk.Label(frow, text="Lọc:").pack(side=tk.LEFT)
        self.filter_var = tk.StringVar()
        self.filter_var.trace_add("write", lambda *_: self._fill())
        ttk.Entry(frow, textvariable=self.filter_var, width=24).pack(side=tk.LEFT, padx=4)
        ttk.Button(frow, text="Chọn tất cả", command=self.on_select_all).pack(side=tk.LEFT, padx=(8, 0))
        ttk.Button(frow, text="Chọn profile chưa có Page", command=self.on_select_missing).pack(side=tk.LEFT, padx=4)
        ttk.Button(frow, text="Bỏ chọn", command=lambda: self.tree.selection_set(())).pack(side=tk.LEFT)

        holder = ttk.Frame(top)
        holder.grid(row=1, column=0, sticky="nsew", **pad)
        holder.columnconfigure(0, weight=1)
        holder.rowconfigure(0, weight=1)
        cols = (("name", "Profile", 220), ("pages", "Số Page đã lưu", 110),
                ("updated", "Cập nhật", 140), ("status", "Trạng thái", 260))
        self.tree = ttk.Treeview(holder, columns=[c[0] for c in cols], show="headings", selectmode="extended")
        for key, title, width in cols:
            self.tree.heading(key, text=title)
            self.tree.column(key, width=width, anchor="w")
        self.tree.grid(row=0, column=0, sticky="nsew")
        sb = ttk.Scrollbar(holder, orient=tk.VERTICAL, command=self.tree.yview)
        sb.grid(row=0, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=sb.set)
        for tag, color in {"running": "#0b5cad", "ok": "#1a7f37", "error": "#c62828", "wait": "#555"}.items():
            self.tree.tag_configure(tag, foreground=color)
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self._update_count())

        orow = ttk.Frame(top)
        orow.grid(row=2, column=0, sticky="ew", **pad)
        ttk.Label(orow, text="Mở cùng lúc tối đa:").pack(side=tk.LEFT)
        self.max_var = tk.StringVar(value=str(MAX_PARALLEL))
        ttk.Spinbox(orow, from_=1, to=MAX_PARALLEL, width=3, textvariable=self.max_var,
                    state="readonly").pack(side=tk.LEFT, padx=4)
        ttk.Label(orow, text="profile").pack(side=tk.LEFT)
        self.close_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(orow, text="Tải xong thì đóng profile", variable=self.close_var).pack(side=tk.LEFT, padx=(12, 0))
        self.count_var = tk.StringVar()
        ttk.Label(orow, textvariable=self.count_var, foreground="#555").pack(side=tk.RIGHT)

        arow = ttk.Frame(top)
        arow.grid(row=3, column=0, sticky="ew", padx=6, pady=(0, 6))
        arow.columnconfigure(0, weight=3)
        arow.columnconfigure(1, weight=1)
        self.run_btn = ttk.Button(arow, text="▶ Tải Page các profile đã chọn", command=self.on_run)
        self.run_btn.grid(row=0, column=0, sticky="ew", ipady=4)
        self.stop_btn = ttk.Button(arow, text="■ Dừng", command=self.on_stop, state="disabled")
        self.stop_btn.grid(row=0, column=1, sticky="ew", padx=(4, 0), ipady=4)

        flog = ttk.LabelFrame(panes, text="Log")
        panes.add(flog, weight=2)
        self.log_box = ScrolledText(flog, height=8, wrap="word", font=("Consolas", 10), state="disabled")
        self.log_box.pack(fill=tk.BOTH, expand=True, padx=6, pady=4)
        for tag, color in {"info": "#222", "step": "#0b5cad", "ok": "#1a7f37",
                           "warn": "#b35900", "error": "#c62828", "trace": "#888"}.items():
            self.log_box.tag_configure(tag, foreground=color)

    # ---------- dữ liệu ----------
    @staticmethod
    def _profiles():
        return cache.get_profiles()[0]

    def _fill(self):
        keyword = self.filter_var.get().casefold().strip()
        selected = set(self.tree.selection())
        self.tree.delete(*self.tree.get_children())
        for p in self._profiles():
            if keyword and keyword not in p["name"].casefold():
                continue
            self.tree.insert("", tk.END, iid=p["id"], values=self._row(p), tags=(self.status.get(p["id"], ("", ""))[1],))
        keep = [i for i in selected if self.tree.exists(i)]
        if keep:
            self.tree.selection_set(keep)
        self._update_count()

    def _row(self, profile):
        pages, updated = cache.get_pages(profile["name"])
        status = self.status.get(profile["id"], ("", ""))[0]
        return (profile["name"], len(pages) if updated else "chưa tải", updated or "", status)

    def _update_count(self):
        self.count_var.set(f"Đã chọn {len(self.tree.selection())} profile")

    def on_select_all(self):
        self.tree.selection_set(self.tree.get_children())

    def on_select_missing(self):
        missing = [p["id"] for p in self._profiles()
                   if self.tree.exists(p["id"]) and not cache.get_pages(p["name"])[1]]
        self.tree.selection_set(missing)

    # ---------- cập nhật giao diện từ luồng nền ----------
    def _ui(self, func):
        self.ui_queue.put(func)

    def _drain_ui(self):
        try:
            while True:
                func = self.ui_queue.get_nowait()
                try:
                    func()
                except tk.TclError:
                    pass
        except queue.Empty:
            pass
        if self.winfo_exists():
            self.after(100, self._drain_ui)

    def log(self, who, level, message):
        stamp = datetime.now().strftime("%H:%M:%S")
        line = f"[{stamp}] [{who}] {message}\n" if who else f"[{stamp}] {message}\n"

        def write():
            self.log_box.configure(state="normal")
            self.log_box.insert(tk.END, line, level)
            self.log_box.see(tk.END)
            self.log_box.configure(state="disabled")
        self._ui(write)

    def _set_status(self, profile, text, tag):
        def update():
            self.status[profile["id"]] = (text, tag)
            if self.tree.exists(profile["id"]):
                self.tree.item(profile["id"], values=self._row(profile), tags=(tag,))
        self._ui(update)

    # ---------- chạy ----------
    def on_run(self):
        if self.running:
            return
        selected = set(self.tree.selection())
        profiles = [p for p in self._profiles() if p["id"] in selected]
        if not profiles:
            messagebox.showwarning("Chưa chọn", "Chọn ít nhất một profile.", parent=self)
            return
        max_parallel = min(MAX_PARALLEL, max(1, int(self.max_var.get())))
        close_after = self.close_var.get()

        self.running = True
        self.stop_event.clear()
        self.run_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        for p in profiles:
            self._set_status(p, "Đang chờ lượt", "wait")
        self.log(None, "step", f"===== Tải Page cho {len(profiles)} profile · tối đa {max_parallel} cùng lúc"
                               f"{' · tải xong đóng profile' if close_after else ''} =====")

        todo = queue.Queue()
        for p in profiles:
            todo.put(p)
        slots = min(max_parallel, len(profiles))
        self.results = {"ok": 0, "error": 0}
        lock = threading.Lock()
        started = time.monotonic()

        def worker(slot):
            # Mỗi luồng giữ một ô màn hình, lấy lần lượt profile trong hàng đợi.
            while not self.stop_event.is_set():
                try:
                    profile = todo.get_nowait()
                except queue.Empty:
                    return
                ok = self._load_one(profile, slot, slots, close_after)
                with lock:
                    self.results["ok" if ok else "error"] += 1

        threads = [threading.Thread(target=worker, args=(slot,), daemon=True, name=f"pages:{slot}")
                   for slot in range(slots)]
        for i, t in enumerate(threads):
            t.start()
            time.sleep(0.2 * (i > 0))

        def wait_all():
            for t in threads:
                t.join()
            while not todo.empty():  # bị dừng giữa chừng
                self._set_status(todo.get_nowait(), "Đã dừng", "error")
            spent = int(time.monotonic() - started)
            r = self.results
            self.log(None, "ok" if not r["error"] else "warn",
                     f"===== XONG: {r['ok']} profile tải được Page, {r['error']} lỗi/dừng · "
                     f"{spent // 60}p{spent % 60:02d}s =====")

            def done():
                self.running = False
                self.run_btn.configure(state="normal")
                self.stop_btn.configure(state="disabled")
                self._fill()
                if self.on_done:
                    self.on_done()
            self._ui(done)
        threading.Thread(target=wait_all, daemon=True).start()

    def _load_one(self, profile, slot, slots, close_after):
        """Mở một profile, đọc Page, lưu cache, đóng profile. Trả về True nếu đọc được Page."""
        name = profile["name"]
        threading.current_thread().log_sink = lambda line: self.log(name, "info", line)
        was_open = find_running_profile_port(profile["id"]) is not None
        port = None
        keeper = None
        try:
            self._set_status(profile, "Đang mở profile…", "running")
            port, tab = connect_profile(profile["id"])
            try:
                place_window(port, slot, slots)
            except Exception as error:
                self.log(name, "warn", f"Không xếp được cửa sổ: {error}")
            keeper = ViewportKeeper(port, tab)
            try:
                applied = keeper.start()
                if applied:
                    self.log(name, "info", f"Trang hiển thị như màn hình {applied[0]}×{applied[1]}, "
                                           f"thu nhỏ còn {applied[2]:.0%}.")
            except Exception as error:
                keeper = None
                self.log(name, "warn", f"Không thu nhỏ được trang (vẫn chạy tiếp): {error}")
            self._set_status(profile, "Đang đọc danh sách Page…", "running")
            pages = get_your_pages(port=port, tab_index=tab)
            if not pages:
                self.log(name, "warn", "Không đọc được Page nào: giữ nguyên danh sách Page đã lưu (nếu có).")
                self._set_status(profile, "Không thấy Page nào", "error")
                return False
            cache.set_pages(name, pages)
            self.log(name, "ok", f"Lưu {len(pages)} Page: {', '.join(p['name'] for p in pages)}")
            self._set_status(profile, f"Xong · {len(pages)} Page", "ok")
            return True
        except Exception as error:
            self.log(name, "error", f"✖ {type(error).__name__}: {error}")
            self.log(name, "trace", traceback.format_exc().rstrip())
            self._set_status(profile, f"Lỗi: {error}", "error")
            return False
        finally:
            if keeper is not None:
                keeper.stop()
            if close_after and port is not None:
                if was_open:
                    self.log(name, "info", "Profile đã mở sẵn từ trước: giữ nguyên, không đóng.")
                else:
                    try:
                        GPMClient(GPM_API_PORT).stop_profile(profile["id"])
                        self.log(name, "info", "Đã đóng profile.")
                    except Exception as error:
                        self.log(name, "warn", f"Không đóng được profile: {error}")

    def on_stop(self):
        if self.running:
            self.stop_event.set()
            self.log(None, "warn", "Đã yêu cầu dừng: các profile đang tải dở sẽ làm xong rồi dừng, "
                                   "không mở thêm profile mới.")

    def on_close(self):
        if self.running:
            if not messagebox.askyesno("Đang chạy", "Đang tải Page. Dừng và đóng cửa sổ?", parent=self):
                return
            self.stop_event.set()
        self.destroy()
