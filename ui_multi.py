"""Màn hình chạy nhiều profile cùng lúc.

Mỗi dòng công việc = 1 profile + 1 Page + video + caption (title) + bình luận riêng.
Các profile khác nhau chạy song song, mỗi profile một luồng; nhiều dòng cùng profile
chạy lần lượt trong luồng của profile đó (một trình duyệt không thể làm hai việc một lúc).
Dòng có giờ hẹn chỉ được mở profile khi tới giờ; lúc đợi không chiếm ô màn hình hay lượt chạy.
"""

import os
import queue
import threading
import time
import traceback
import uuid
from datetime import datetime, timedelta
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

from gpm import cache
import inputs  # giá trị mặc định của app (không thuộc thư viện)
from gpm.browser import ViewportKeeper
from gpm.jobs_excel import read_jobs, write_template
from gpm.jobs import (SCHEDULE_FORMAT, format_remaining, format_schedule, job_schedule, parse_schedule,
                      validate_job)
from gpm.gpm_profile import grid_shape, minimize_window, place_window
from gpm.reel_flow import STAGE_DONE, STAGE_LABELS, STAGE_NEW, connect_profile, run_job

LOG_DIR = Path(__file__).resolve().parent / "logs"
UNFINISHED_TAGS = ("error", "interrupted")   # việc lỗi hoặc bị gián đoạn: chạy tiếp được
ACTIVE_TAGS = ("running", "wait")            # đang chạy/đang chờ lúc chương trình bị tắt


def _stage(job):
    return (job.get("progress") or {}).get("stage", STAGE_NEW)


def _is_done(job):
    return _stage(job) == STAGE_DONE or job.get("tag") == "ok"


COLUMNS = (
    ("schedule", "Hẹn giờ", 85),
    ("profile", "Profile", 130),
    ("page", "Page", 130),
    ("video", "Video", 160),
    ("caption", "Caption (title)", 170),
    ("comment", "Bình luận", 150),
    ("status", "Trạng thái", 230),
)


class MultiRunWindow(tk.Toplevel):
    def __init__(self, app):
        super().__init__(app)
        self.app = app
        app.multi_win = self
        self.title("Chạy nhiều profile cùng lúc")
        self.geometry("1150x720")
        self.minsize(900, 600)

        self.jobs = [dict(j) for j in cache.get_jobs()]
        for job in self.jobs:
            job.setdefault("id", uuid.uuid4().hex)
        self.running = False
        self.stop_event = threading.Event()
        self.threads = []
        self.ui_queue = queue.Queue()
        self.jobs_lock = threading.RLock()
        self.log_lock = threading.Lock()
        self.interrupted = self._mark_interrupted()

        self._build()
        self.page_choices = {}
        self._fill_jobs()
        self._fill_profile_choices()
        self._fill_page_choices()
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.after(100, self._drain_ui)
        if self.interrupted:
            self.after(600, self._offer_resume)

    # ---------- giao diện ----------
    def _build(self):
        pad = {"padx": 6, "pady": 3}
        panes = ttk.PanedWindow(self, orient=tk.VERTICAL)
        panes.pack(fill=tk.BOTH, expand=True, padx=8, pady=8)

        top = ttk.Frame(panes)
        panes.add(top, weight=3)
        top.columnconfigure(0, weight=3)
        top.columnconfigure(1, weight=2)
        top.rowconfigure(0, weight=1)

        # Danh sách công việc
        flist = ttk.LabelFrame(top, text="Danh sách công việc (mỗi dòng: 1 profile đăng 1 video)")
        flist.grid(row=0, column=0, sticky="nsew", **pad)
        flist.columnconfigure(0, weight=1)
        flist.rowconfigure(0, weight=1)
        holder = ttk.Frame(flist)
        holder.grid(row=0, column=0, sticky="nsew", padx=6, pady=4)
        holder.columnconfigure(0, weight=1)
        holder.rowconfigure(0, weight=1)
        self.tree = ttk.Treeview(holder, columns=[c[0] for c in COLUMNS], show="headings", selectmode="extended")
        for key, title, width in COLUMNS:
            self.tree.heading(key, text=title)
            self.tree.column(key, width=width, anchor="w")
        self.tree.grid(row=0, column=0, sticky="nsew")
        sb = ttk.Scrollbar(holder, orient=tk.VERTICAL, command=self.tree.yview)
        sb.grid(row=0, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self._load_selected_into_form())
        for tag, color in {"running": "#0b5cad", "ok": "#1a7f37", "error": "#c62828", "wait": "#555"}.items():
            self.tree.tag_configure(tag, foreground=color)

        lrow = ttk.Frame(flist)
        lrow.grid(row=1, column=0, sticky="ew", padx=6, pady=(0, 4))
        ttk.Button(lrow, text="Xoá dòng đã chọn", command=self.on_delete).pack(side=tk.LEFT)
        ttk.Button(lrow, text="Nhân bản", command=self.on_duplicate).pack(side=tk.LEFT, padx=4)
        ttk.Button(lrow, text="↺ Làm lại từ đầu", command=self.on_reset_status).pack(side=tk.LEFT)
        ttk.Button(lrow, text="⏰ Hẹn giờ hàng loạt…", command=self.on_bulk_schedule).pack(side=tk.LEFT, padx=4)

        xrow = ttk.Frame(flist)
        xrow.grid(row=5, column=0, sticky="ew", padx=6, pady=(0, 6))
        ttk.Button(xrow, text="📥 Nhập công việc từ Excel…", command=self.on_import_excel).pack(side=tk.LEFT)
        ttk.Button(xrow, text="📄 Tải file Excel mẫu…", command=self.on_excel_template).pack(side=tk.LEFT, padx=4)

        rrow = ttk.Frame(flist)
        rrow.grid(row=2, column=0, sticky="ew", padx=6, pady=(0, 6))
        ttk.Label(rrow, text="Số profile chạy cùng lúc tối đa:").pack(side=tk.LEFT)
        self.max_var = tk.StringVar(value="4")
        ttk.Spinbox(rrow, from_=1, to=50, width=4, textvariable=self.max_var).pack(side=tk.LEFT, padx=4)
        ttk.Label(rrow, text="Cách nhau:").pack(side=tk.LEFT, padx=(8, 0))
        self.stagger_var = tk.StringVar(value="15")
        ttk.Spinbox(rrow, from_=0, to=600, width=4, textvariable=self.stagger_var).pack(side=tk.LEFT, padx=4)
        ttk.Label(rrow, text="giây").pack(side=tk.LEFT)
        ttk.Label(rrow, text="· Lỗi thì tự thử lại:").pack(side=tk.LEFT, padx=(8, 0))
        self.retry_var = tk.StringVar(value="2")
        ttk.Spinbox(rrow, from_=0, to=10, width=3, textvariable=self.retry_var).pack(side=tk.LEFT, padx=4)
        ttk.Label(rrow, text="lần, sau").pack(side=tk.LEFT)
        self.retry_delay_var = tk.StringVar(value="60")
        ttk.Spinbox(rrow, from_=0, to=3600, width=4, textvariable=self.retry_delay_var).pack(side=tk.LEFT, padx=4)
        ttk.Label(rrow, text="giây").pack(side=tk.LEFT)
        self.tile_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(flist, text="Tự xếp cửa sổ không đè nhau", variable=self.tile_var).grid(
            row=3, column=0, sticky="w", padx=6, pady=(0, 4))

        # Nút chạy/dừng ở hàng riêng, kéo rộng hết khung để không bị cắt khi cửa sổ hẹp.
        arow = ttk.Frame(flist)
        arow.grid(row=4, column=0, sticky="ew", padx=6, pady=(0, 6))
        arow.columnconfigure(0, weight=3)
        arow.columnconfigure(1, weight=3)
        arow.columnconfigure(2, weight=2)
        self.run_btn = ttk.Button(arow, text="▶ Chạy tất cả", command=self.on_run)
        self.run_btn.grid(row=0, column=0, sticky="ew", ipady=4)
        self.resume_btn = ttk.Button(arow, text="↻ Chạy tiếp / thử lại việc lỗi", command=self.on_resume)
        self.resume_btn.grid(row=0, column=1, sticky="ew", padx=(4, 0), ipady=4)
        self.stop_btn = ttk.Button(arow, text="■ Dừng tất cả", command=self.on_stop, state="disabled")
        self.stop_btn.grid(row=0, column=2, sticky="ew", padx=(4, 0), ipady=4)

        # Form thêm/sửa
        fform = ttk.LabelFrame(top, text="Thêm / sửa công việc")
        fform.grid(row=0, column=1, sticky="nsew", **pad)
        fform.columnconfigure(1, weight=1)
        fform.rowconfigure(5, weight=1)
        fform.rowconfigure(6, weight=1)

        ttk.Label(fform, text="Page:").grid(row=0, column=0, sticky="w", **pad)
        self.page_var = tk.StringVar()
        self.page_combo = ttk.Combobox(fform, textvariable=self.page_var)
        self.page_combo.grid(row=0, column=1, sticky="ew", **pad)
        self.page_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_page_chosen())
        self.page_combo.bind("<KeyRelease>", lambda _e: self._filter_page_choices())
        ttk.Button(fform, text="↻ Tải Page hàng loạt…", command=self.on_batch_pages).grid(row=0, column=2, **pad)

        ttk.Label(fform, text="Profile:").grid(row=1, column=0, sticky="w", **pad)
        self.profile_var = tk.StringVar()
        self.profile_combo = ttk.Combobox(fform, textvariable=self.profile_var, state="readonly")
        self.profile_combo.grid(row=1, column=1, columnspan=2, sticky="ew", **pad)
        self.profile_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_profile_chosen())
        ttk.Label(fform, text="ID Page:").grid(row=2, column=0, sticky="w", **pad)
        self.page_id_var = tk.StringVar()
        ttk.Entry(fform, textvariable=self.page_id_var).grid(row=2, column=1, columnspan=2, sticky="ew", **pad)
        self.page_hint_var = tk.StringVar()
        ttk.Label(fform, textvariable=self.page_hint_var, foreground="#555", wraplength=380).grid(
            row=3, column=0, columnspan=3, sticky="w", padx=6)

        ttk.Label(fform, text="Video:").grid(row=4, column=0, sticky="w", **pad)
        self.video_var = tk.StringVar(value=inputs.VIDEO_PATH)
        ttk.Entry(fform, textvariable=self.video_var).grid(row=4, column=1, sticky="ew", **pad)
        ttk.Button(fform, text="Chọn…", command=self.on_browse).grid(row=4, column=2, **pad)

        ttk.Label(fform, text="Caption:").grid(row=5, column=0, sticky="nw", **pad)
        self.caption_text = tk.Text(fform, height=4, wrap="word")
        self.caption_text.grid(row=5, column=1, columnspan=2, sticky="nsew", **pad)
        ttk.Label(fform, text="Bình luận:").grid(row=6, column=0, sticky="nw", **pad)
        self.comment_text = tk.Text(fform, height=3, wrap="word")
        self.comment_text.grid(row=6, column=1, columnspan=2, sticky="nsew", **pad)

        ttk.Label(fform, text="Hẹn giờ:").grid(row=7, column=0, sticky="w", **pad)
        srow = ttk.Frame(fform)
        srow.grid(row=7, column=1, columnspan=2, sticky="ew", **pad)
        self.schedule_var = tk.StringVar()
        self.schedule_var.trace_add("write", lambda *_: self._update_schedule_hint())
        ttk.Entry(srow, textvariable=self.schedule_var, width=18).pack(side=tk.LEFT)
        for text, minutes in (("+15p", 15), ("+1 giờ", 60)):
            ttk.Button(srow, text=text, width=6,
                       command=lambda m=minutes: self._shift_schedule(m)).pack(side=tk.LEFT, padx=(4, 0))
        ttk.Button(srow, text="Bỏ hẹn", command=lambda: self.schedule_var.set("")).pack(side=tk.LEFT, padx=(4, 0))
        self.schedule_hint_var = tk.StringVar()
        ttk.Label(fform, textvariable=self.schedule_hint_var, foreground="#555", wraplength=380).grid(
            row=8, column=0, columnspan=3, sticky="w", padx=6)
        self._update_schedule_hint()

        frow = ttk.Frame(fform)
        frow.grid(row=9, column=0, columnspan=3, sticky="e", **pad)
        ttk.Button(frow, text="Làm trống", command=self.on_clear_form).pack(side=tk.LEFT)
        ttk.Button(frow, text="Cập nhật dòng đã chọn", command=self.on_update).pack(side=tk.LEFT, padx=4)
        ttk.Button(frow, text="+ Thêm", command=self.on_add).pack(side=tk.LEFT)

        # Log
        flog = ttk.LabelFrame(panes, text="Log (mỗi dòng ghi kèm tên profile)")
        panes.add(flog, weight=2)
        self.log_box = ScrolledText(flog, height=10, wrap="word", font=("Consolas", 10), state="disabled")
        self.log_box.pack(fill=tk.BOTH, expand=True, padx=6, pady=(4, 0))
        for tag, color in {"info": "#222", "step": "#0b5cad", "ok": "#1a7f37",
                           "warn": "#b35900", "error": "#c62828", "trace": "#888"}.items():
            self.log_box.tag_configure(tag, foreground=color)
        brow = ttk.Frame(flog)
        brow.pack(fill=tk.X, padx=6, pady=4)
        self.summary_var = tk.StringVar(value="Chưa chạy.")
        ttk.Label(brow, textvariable=self.summary_var).pack(side=tk.LEFT)
        ttk.Button(brow, text="Lưu log…", command=self.on_save_log).pack(side=tk.RIGHT)
        ttk.Button(brow, text="Xoá log", command=self.on_clear_log).pack(side=tk.RIGHT, padx=4)

    # ---------- cập nhật giao diện từ luồng nền ----------
    def _ui(self, func):
        """Đưa func vào hàng đợi để luồng giao diện chạy (Tkinter không cho gọi trực tiếp từ luồng khác)."""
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

    # ---------- log (gọi được từ mọi luồng) ----------
    def log(self, who, level, message):
        stamp = datetime.now().strftime("%H:%M:%S")
        line = f"[{stamp}] [{who}] {message}\n" if who else f"[{stamp}] {message}\n"
        self._append_log_file(level, line)

        def write():
            self.log_box.configure(state="normal")
            self.log_box.insert(tk.END, line, level)
            self.log_box.see(tk.END)
            self.log_box.configure(state="disabled")
        self._ui(write)

    def _append_log_file(self, level, line):
        """Ghi log ra logs/multi-YYYY-MM-DD.log và đẩy xuống đĩa ngay (còn lại khi mất điện)."""
        try:
            with self.log_lock:
                LOG_DIR.mkdir(exist_ok=True)
                path = LOG_DIR / f"multi-{datetime.now():%Y-%m-%d}.log"
                with open(path, "a", encoding="utf-8") as f:
                    f.write(f"{datetime.now():%Y-%m-%d} {level.upper():5} {line}")
                    f.flush()
                    os.fsync(f.fileno())
        except OSError:
            pass  # không ghi được file log thì vẫn hiện trên màn hình

    def on_clear_log(self):
        self.log_box.configure(state="normal")
        self.log_box.delete("1.0", tk.END)
        self.log_box.configure(state="disabled")

    def on_save_log(self):
        path = filedialog.asksaveasfilename(parent=self, defaultextension=".log",
                                            filetypes=[("Log", "*.log *.txt")],
                                            initialfile=f"gpm-multi-{datetime.now():%Y%m%d-%H%M%S}.log")
        if path:
            Path(path).write_text(self.log_box.get("1.0", tk.END), encoding="utf-8")

    # ---------- danh sách ----------
    def _profiles(self):
        profiles = self.app.profiles or cache.get_profiles()[0]
        return {p["name"]: p["id"] for p in profiles}

    def _fill_profile_choices(self, only=None):
        """Đổ danh sách profile; only = chỉ các profile quản lý Page đang chọn."""
        names = sorted(self._profiles(), key=str.casefold)
        if only:
            names = [n for n in names if n in only] or names
        self.profile_combo.configure(values=names)
        if not self._profiles():
            self.page_hint_var.set("Chưa có danh sách profile: ở màn hình chính bấm '↻ Tải lại danh sách profile'.")

    def _fill_page_choices(self):
        """Đổ danh sách Page của mọi profile đã tải Page. Tên trùng thì thêm ID để phân biệt."""
        pages = cache.all_pages()
        counts = {}
        for p in pages:
            counts[p["name"]] = counts.get(p["name"], 0) + 1
        self.page_choices = {(p["name"] if counts[p["name"]] == 1 else f"{p['name']} ({p['id']})"): p
                             for p in pages}
        self.page_combo.configure(values=list(self.page_choices))
        if not pages:
            self.page_hint_var.set("Chưa có Page nào được lưu: bấm '↻ Tải Page hàng loạt…' để tải Page "
                                   "của các profile. Cũng có thể gõ tên và ID Page bằng tay.")
        else:
            self.page_hint_var.set(f"{len(pages)} Page đã lưu. Chọn Page, profile sẽ tự khớp.")

    def _filter_page_choices(self):
        keyword = self.page_var.get().casefold().strip()
        names = [n for n in self.page_choices if keyword in n.casefold()]
        self.page_combo.configure(values=names)

    def _chosen_page(self):
        """Page đang chọn trong danh sách đã lưu (hoặc None nếu gõ tay)."""
        return self.page_choices.get(self.page_var.get())

    def _on_page_chosen(self):
        page = self._chosen_page()
        if not page:
            return
        self.page_id_var.set(page["id"])
        owners = [n for n in page["profiles"] if n in self._profiles()]
        self._fill_profile_choices(only=owners)
        if self.profile_var.get() not in owners and owners:
            self.profile_var.set(owners[0])
        if not owners:
            self.page_hint_var.set(f"Page có trong cache của {', '.join(page['profiles'])} nhưng không thấy "
                                   "profile này trong danh sách profile GPM.")
        elif len(owners) == 1:
            self.page_hint_var.set(f"Tự chọn profile '{owners[0]}' (profile duy nhất quản lý Page này).")
        else:
            self.page_hint_var.set(f"Page có ở {len(owners)} profile: {', '.join(owners)}. "
                                   f"Đang chọn '{self.profile_var.get()}', có thể đổi ở ô Profile.")

    def _on_profile_chosen(self):
        page = self._chosen_page()
        if page and self.profile_var.get() not in page["profiles"]:
            self.page_hint_var.set(f"Chú ý: chưa thấy Page '{page['name']}' trong danh sách Page đã lưu "
                                   f"của profile '{self.profile_var.get()}'.")

    def on_batch_pages(self):
        from ui_pages import BatchPagesWindow
        win = getattr(self, "batch_win", None)
        if win is not None and win.winfo_exists():
            win.lift()
            win.focus_force()
            return
        self.batch_win = BatchPagesWindow(self, on_done=self._fill_page_choices)

    def _fill_jobs(self):
        selected = set(self.tree.selection())
        self.tree.delete(*self.tree.get_children())
        for job in self.jobs:
            self.tree.insert("", tk.END, iid=job["id"], values=self._row(job), tags=(job.get("tag", ""),))
        keep = [i for i in selected if self.tree.exists(i)]
        if keep:
            self.tree.selection_set(keep)

    @staticmethod
    def _short(text, n=60):
        text = " ".join((text or "").split())
        return text if len(text) <= n else text[:n - 1] + "…"

    def _row(self, job):
        return (format_schedule(job_schedule(job)), job["profile_name"], f"{job['page_name']} ({job['page_id']})", Path(job["video"]).name,
                self._short(job["caption"]), self._short(job["comment"]), job.get("status", ""))

    def _save_jobs(self):
        """Ghi toàn bộ công việc (kể cả trạng thái, giai đoạn, số lần thử) xuống cache.json."""
        with self.jobs_lock:
            cache.set_jobs(self.jobs)

    def _job(self, job_id):
        return next((j for j in self.jobs if j["id"] == job_id), None)

    def _refresh_row(self, job_id):
        def update():
            job = self._job(job_id)
            if job is not None and self.tree.exists(job_id):
                self.tree.item(job_id, values=self._row(job), tags=(job.get("tag", ""),))
        self._ui(update)

    def _set_status(self, job_id, status, tag, **fields):
        """Đổi trạng thái và lưu xuống đĩa ngay (để chạy tiếp được nếu máy tắt đột ngột)."""
        with self.jobs_lock:
            job = self._job(job_id)
            if job is None:
                return
            job.update(fields, status=status, tag=tag, updated_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
            self._save_jobs()
        self._refresh_row(job_id)

    def _set_progress(self, job_id, progress):
        """Lưu giai đoạn của công việc (đã bấm Đăng, đã thấy Reel...) ngay khi đổi."""
        stage = progress.get("stage", STAGE_NEW)
        texts = {STAGE_NEW: "Đang đăng Reel…", "posting": "Đã bấm Đăng, chờ xác nhận…",
                 "posted": "Đã đăng, đang tìm Reel trên Page…", "found": "Đã thấy Reel, đang bình luận…",
                 STAGE_DONE: "Đã bình luận"}
        self._set_status(job_id, texts.get(stage, stage), "running", progress=progress)

    # ---------- chạy tiếp sau sự cố ----------
    def _mark_interrupted(self):
        """Việc đang chạy/đang chờ lúc chương trình bị tắt → đánh dấu 'bị gián đoạn'."""
        found = []
        for job in self.jobs:
            if job.get("tag") in ACTIVE_TAGS:
                when = job.get("updated_at", "")
                job["tag"] = "interrupted"
                job["status"] = (f"⚠ Bị gián đoạn ({STAGE_LABELS.get(_stage(job), _stage(job))})"
                                 + (f" lúc {when[11:16]} {when[8:10]}/{when[5:7]}" if when else ""))
                found.append(job)
        if found:
            cache.set_jobs(self.jobs)
        return found

    def _offer_resume(self):
        jobs = [j for j in self.interrupted if j in self.jobs and not _is_done(j)]
        if not jobs or self.running:
            return
        posted = sum(1 for j in jobs if _stage(j) != STAGE_NEW)
        self.log(None, "warn", f"Phát hiện {len(jobs)} công việc bị gián đoạn ở lần chạy trước "
                               f"({posted} việc đã đăng, chỉ còn tìm Reel/bình luận).")
        if messagebox.askyesno(
                "Chạy tiếp công việc dở dang",
                f"Lần chạy trước bị dừng đột ngột (mất điện, tắt máy hoặc đóng chương trình).\n\n"
                f"Còn {len(jobs)} công việc chưa xong, trong đó {posted} việc ĐÃ ĐĂNG: các việc này sẽ "
                f"không đăng lại mà chỉ tìm Reel và bình luận.\n\nChạy tiếp ngay?", parent=self):
            self._start_run(jobs, "Chạy tiếp việc bị gián đoạn", ask=False)

    def on_resume(self):
        if self.running:
            return
        selected = set(self.tree.selection())
        pool = [j for j in self.jobs if j["id"] in selected] if len(selected) > 1 else self.jobs
        jobs = [j for j in pool if j.get("tag") in UNFINISHED_TAGS and not _is_done(j)]
        if not jobs:
            messagebox.showinfo("Không có việc dở", "Không có công việc nào bị lỗi hoặc bị gián đoạn.", parent=self)
            return
        self._start_run(jobs, "Chạy tiếp / thử lại")

    # ---------- form ----------
    def _form_job(self):
        profile_name = self.profile_var.get().strip()
        page = self._chosen_page()
        job = {
            "profile_name": profile_name,
            "profile_id": self._profiles().get(profile_name, ""),
            "page_name": page["name"] if page else self.page_var.get().strip(),
            "page_id": self.page_id_var.get().strip(),
            "video": self.video_var.get().strip().strip('"'),
            "caption": self.caption_text.get("1.0", tk.END).strip(),
            "comment": self.comment_text.get("1.0", tk.END).strip(),
        }
        errors = []
        try:
            when = parse_schedule(self.schedule_var.get())
            job["schedule"] = when.strftime(SCHEDULE_FORMAT) if when else ""
        except ValueError as error:
            errors.append(str(error))
        errors += validate_job(job)
        if errors:
            messagebox.showerror("Thiếu thông tin", "\n".join(errors), parent=self)
            return None
        return job

    def _load_selected_into_form(self):
        selected = self.tree.selection()
        if len(selected) != 1:
            return
        job = next((j for j in self.jobs if j["id"] == selected[0]), None)
        if not job:
            return
        display = next((k for k, p in self.page_choices.items() if p["id"] == job["page_id"]), job["page_name"])
        self.page_var.set(display)
        self._on_page_chosen()
        self.profile_var.set(job["profile_name"])
        self.page_id_var.set(job["page_id"])
        self.video_var.set(job["video"])
        self.caption_text.delete("1.0", tk.END)
        self.caption_text.insert("1.0", job["caption"])
        self.comment_text.delete("1.0", tk.END)
        self.comment_text.insert("1.0", job["comment"])
        when = job_schedule(job)
        self.schedule_var.set(when.strftime("%d/%m/%Y %H:%M") if when else "")

    # ---------- hẹn giờ ----------
    def _update_schedule_hint(self):
        try:
            when = parse_schedule(self.schedule_var.get())
        except ValueError:
            self.schedule_hint_var.set("Sai định dạng. Ví dụ: 14:30 · 25/12 08:00 · 25/12/2026 08:00")
            return
        if when is None:
            self.schedule_hint_var.set("Để trống = chạy ngay khi bấm Chạy. Ví dụ: 14:30 · 25/12 08:00")
            return
        remaining = (when - datetime.now()).total_seconds()
        if remaining <= 0:
            self.schedule_hint_var.set(f"{when:%d/%m/%Y %H:%M} đã qua: bấm Chạy sẽ chạy ngay.")
        else:
            self.schedule_hint_var.set(f"Sẽ chạy lúc {when:%H:%M} ngày {when:%d/%m/%Y} "
                                       f"(còn {format_remaining(remaining)} tính từ bây giờ).")

    def _shift_schedule(self, minutes):
        try:
            base = parse_schedule(self.schedule_var.get())
        except ValueError:
            base = None
        base = max(base or datetime.now(), datetime.now()).replace(second=0, microsecond=0)
        self.schedule_var.set((base + timedelta(minutes=minutes)).strftime("%d/%m/%Y %H:%M"))

    def on_bulk_schedule(self):
        if self._guard_running():
            return
        selected = [j for j in self.jobs if j["id"] in set(self.tree.selection())]
        if not selected:
            messagebox.showwarning("Chưa chọn", "Chọn các dòng cần hẹn giờ (Ctrl/Shift + bấm).", parent=self)
            return
        BulkScheduleDialog(self, selected)

    def apply_bulk_schedule(self, jobs, start, gap_minutes):
        """Dòng đầu chạy lúc start, mỗi dòng sau cách dòng trước gap_minutes phút (theo thứ tự trong bảng)."""
        for i, job in enumerate(jobs):
            job["schedule"] = (start + timedelta(minutes=gap_minutes * i)).strftime(SCHEDULE_FORMAT) if start else ""
        self._save_jobs()
        self._fill_jobs()
        if start:
            last = start + timedelta(minutes=gap_minutes * (len(jobs) - 1))
            self.log(None, "info", f"Đã hẹn {len(jobs)} dòng: từ {start:%d/%m %H:%M} đến {last:%d/%m %H:%M}, "
                                   f"cách nhau {gap_minutes:g} phút.")
        else:
            self.log(None, "info", f"Đã bỏ hẹn giờ {len(jobs)} dòng.")

    # ---------- Excel ----------
    def on_excel_template(self):
        path = filedialog.asksaveasfilename(parent=self, defaultextension=".xlsx",
                                            filetypes=[("Excel", "*.xlsx")],
                                            initialfile="mau-cong-viec-dang-reel.xlsx")
        if not path:
            return
        try:
            write_template(path, pages=cache.all_pages())
        except Exception as error:
            messagebox.showerror("Không tạo được file mẫu", f"{type(error).__name__}: {error}", parent=self)
            return
        self.log(None, "ok", f"Đã tạo file Excel mẫu: {path}")
        if messagebox.askyesno("Đã tạo file mẫu", f"Đã lưu:\n{path}\n\nMở file ngay?", parent=self):
            os.startfile(path)

    def on_import_excel(self):
        if self._guard_running():
            return
        path = filedialog.askopenfilename(parent=self, filetypes=[("Excel", "*.xlsx *.xlsm"), ("Tất cả", "*.*")])
        if not path:
            return
        profiles = self.app.profiles or cache.get_profiles()[0]
        try:
            jobs, errors = read_jobs(path, profiles, cache.all_pages())
        except PermissionError:
            messagebox.showerror("Không đọc được file", "File đang mở trong Excel và bị khoá. "
                                 "Hãy lưu và đóng file rồi thử lại.", parent=self)
            return
        except Exception as error:
            messagebox.showerror("Không đọc được file", f"{type(error).__name__}: {error}", parent=self)
            return

        for line in errors:
            self.log(None, "error", f"Excel · {line}")
        if not jobs:
            messagebox.showerror("Không nhập được dòng nào",
                                 "\n".join(errors[:15] + ([f"… và {len(errors) - 15} lỗi khác (xem log)"]
                                                          if len(errors) > 15 else [])) or "File không có dòng nào.",
                                 parent=self)
            return
        message = f"Đọc được {len(jobs)} công việc hợp lệ từ {Path(path).name}."
        if errors:
            message += (f"\n\n{len(errors)} dòng lỗi sẽ bị bỏ qua:\n" + "\n".join(errors[:10])
                        + (f"\n… và {len(errors) - 10} lỗi khác (xem log)" if len(errors) > 10 else ""))
        replace = False
        if self.jobs:
            answer = messagebox.askyesnocancel(
                "Nhập từ Excel", message + f"\n\nDanh sách đang có {len(self.jobs)} dòng.\n"
                "Có = thêm vào cuối danh sách · Không = thay toàn bộ danh sách · Huỷ = không nhập", parent=self)
            if answer is None:
                return
            replace = not answer
        elif not messagebox.askyesno("Nhập từ Excel", message + "\n\nNhập vào danh sách?", parent=self):
            return
        self.jobs = jobs if replace else self.jobs + jobs
        self._save_jobs()
        self._fill_jobs()
        self.log(None, "ok", f"Đã nhập {len(jobs)} công việc từ {path}"
                             + (" (thay danh sách cũ)." if replace else "."))

    def on_browse(self):
        path = filedialog.askopenfilename(parent=self, filetypes=[("Video", "*.mp4 *.mov *.m4v *.webm"),
                                                                  ("Tất cả", "*.*")])
        if path:
            self.video_var.set(str(Path(path)))

    def on_clear_form(self):
        self.tree.selection_remove(*self.tree.selection())
        self.page_var.set("")
        self.page_id_var.set("")
        self.profile_var.set("")
        self.schedule_var.set("")
        self._fill_profile_choices()
        self._fill_page_choices()
        self.caption_text.delete("1.0", tk.END)
        self.comment_text.delete("1.0", tk.END)

    def _guard_running(self):
        if self.running:
            messagebox.showinfo("Đang chạy", "Đợi chạy xong hoặc bấm Dừng tất cả rồi hãy sửa danh sách.",
                                parent=self)
            return True
        return False

    def on_add(self):
        if self._guard_running():
            return
        job = self._form_job()
        if job:
            job["id"] = uuid.uuid4().hex
            self.jobs.append(job)
            self._save_jobs()
            self._fill_jobs()
            self.tree.selection_set(job["id"])
            self.tree.see(job["id"])

    def on_update(self):
        if self._guard_running():
            return
        selected = self.tree.selection()
        if len(selected) != 1:
            messagebox.showwarning("Chọn một dòng", "Chọn đúng một dòng để cập nhật.", parent=self)
            return
        job = self._form_job()
        if job:
            index = next(i for i, j in enumerate(self.jobs) if j["id"] == selected[0])
            job["id"] = selected[0]
            old = self.jobs[index]
            for key in ("status", "tag", "progress", "attempts", "last_error", "updated_at"):
                if key in old:  # giữ tiến độ (đã đăng chưa...) để không đăng trùng
                    job[key] = old[key]
            self.jobs[index] = job
            self._save_jobs()
            self._fill_jobs()

    def on_delete(self):
        if self._guard_running():
            return
        selected = set(self.tree.selection())
        if selected and messagebox.askyesno("Xoá", f"Xoá {len(selected)} dòng đã chọn?", parent=self):
            self.jobs = [j for j in self.jobs if j["id"] not in selected]
            self._save_jobs()
            self._fill_jobs()

    def on_duplicate(self):
        if self._guard_running():
            return
        for job_id in self.tree.selection():
            job = next(j for j in self.jobs if j["id"] == job_id)
            copy = {k: v for k, v in job.items()
                    if k not in ("status", "tag", "progress", "attempts", "last_error", "updated_at")}
            copy["id"] = uuid.uuid4().hex
            self.jobs.append(copy)
        self._save_jobs()
        self._fill_jobs()

    def on_reset_status(self):
        """Xoá trạng thái và giai đoạn của các dòng đã chọn (hoặc tất cả) để lần chạy sau làm lại từ đầu."""
        if self._guard_running():
            return
        selected = set(self.tree.selection())
        jobs = [j for j in self.jobs if j["id"] in selected] if selected else list(self.jobs)
        posted = [j for j in jobs if _stage(j) != STAGE_NEW]
        scope = f"{len(jobs)} dòng đã chọn" if selected else f"tất cả {len(jobs)} dòng"
        text = f"Làm lại từ đầu {scope}?"
        if posted:
            text += (f"\n\nCHÚ Ý: {len(posted)} dòng đã bấm Đăng ở lần trước. Làm lại sẽ ĐĂNG VIDEO LẦN NỮA. "
                     "Chỉ làm khi đã kiểm tra trên Page là video chưa lên.")
        if not messagebox.askyesno("Làm lại từ đầu", text, parent=self, icon="warning" if posted else "question"):
            return
        for job in jobs:
            for key in ("status", "tag", "progress", "attempts", "last_error", "updated_at"):
                job.pop(key, None)
        self._save_jobs()
        self._fill_jobs()
        self.log(None, "info", f"Đã đặt lại {len(jobs)} dòng để làm lại từ đầu.")

    # ---------- chạy ----------
    def on_run(self):
        if self.running:
            return
        selected = set(self.tree.selection())
        jobs = [j for j in self.jobs if j["id"] in selected] if len(selected) > 1 else list(self.jobs)
        if not jobs:
            messagebox.showwarning("Trống", "Chưa có công việc nào.", parent=self)
            return
        done = [j for j in jobs if _is_done(j)]
        jobs = [j for j in jobs if not _is_done(j)]
        if not jobs:
            messagebox.showinfo("Đã xong hết", f"{len(done)} công việc đã xong. Muốn chạy lại thì chọn dòng "
                                "rồi bấm '↺ Làm lại từ đầu'.", parent=self)
            return
        scope = "các dòng đã chọn" if len(selected) > 1 else "tất cả"
        self._start_run(jobs, f"Chạy {scope}", skipped_done=len(done))

    def _start_run(self, jobs, title, *, ask=True, skipped_done=0):
        try:
            max_parallel = max(1, int(self.max_var.get()))
            stagger = max(0.0, float(self.stagger_var.get().replace(",", ".")))
            self.retries = max(0, int(self.retry_var.get()))
            self.retry_delay = max(0.0, float(self.retry_delay_var.get().replace(",", ".")))
        except ValueError:
            messagebox.showerror("Sai số", "Số luồng, khoảng cách và số lần thử lại phải là số.", parent=self)
            return

        groups = {}
        for job in jobs:
            groups.setdefault(job["profile_id"], []).append(job)
        now = datetime.now()
        future = [j for j in jobs if job_schedule(j) and job_schedule(j) > now]
        overdue = [j for j in jobs if job_schedule(j) and job_schedule(j) <= now]
        lines = [f"{title}: {len(jobs)} công việc trên {len(groups)} profile, "
                 f"tối đa {max_parallel} profile cùng lúc."]
        resumed = [j for j in jobs if _stage(j) != STAGE_NEW]
        if resumed:
            lines.append(f"• {len(resumed)} công việc đã đăng ở lần trước: không đăng lại, chỉ tìm Reel/bình luận.")
        if skipped_done:
            lines.append(f"• Bỏ qua {skipped_done} công việc đã xong.")
        lines.append(f"• Lỗi thì tự thử lại tối đa {self.retries} lần, cách {self.retry_delay:g}s.")
        if future:
            last = max(job_schedule(j) for j in future)
            lines.append(f"• {len(future)} công việc hẹn giờ, muộn nhất {last:%d/%m %H:%M}: "
                         "giữ chương trình và máy luôn mở tới lúc đó.")
        if overdue:
            lines.append(f"• {len(overdue)} công việc có giờ hẹn đã qua: sẽ chạy ngay.")
        if len(jobs) - len(future) - len(overdue):
            lines.append(f"• {len(jobs) - len(future) - len(overdue)} công việc không hẹn giờ: chạy ngay.")
        if ask and not messagebox.askyesno("Chạy", "\n".join(lines) + "\n\nBắt đầu?", parent=self):
            return

        for job in jobs:
            when = job_schedule(job)
            if when and when > now:
                self._set_status(job["id"], f"⏰ Hẹn {format_schedule(when)}", "wait")
            else:
                self._set_status(job["id"], "Đang chờ lượt", "wait")
        self.running = True
        self.stop_event.clear()
        self.run_btn.configure(state="disabled")
        self.resume_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        self.results = {"ok": 0, "error": 0, "total": len(jobs)}
        self.results_lock = threading.Lock()
        self.started_at = time.monotonic()
        self.summary_var.set(f"Đang chạy {len(jobs)} công việc trên {len(groups)} profile...")
        self.log(None, "step", f"===== BẮT ĐẦU {len(jobs)} công việc · {len(groups)} profile · "
                               f"tối đa {max_parallel} cùng lúc · cách nhau {stagger:g}s =====")

        semaphore = threading.Semaphore(max_parallel)
        # Mỗi profile đang chạy giữ một ô riêng trên lưới màn hình; xong thì trả ô cho profile kế tiếp.
        self.tile = self.tile_var.get()
        self.slot_total = min(max_parallel, len(groups))
        self.slot_pool = queue.Queue()
        for slot in range(self.slot_total):
            self.slot_pool.put(slot)
        self.waiting_for_slot = 0  # số profile đã tới giờ nhưng đang đợi ô trống
        if self.tile:
            cols, rows = grid_shape(self.slot_total)
            self.log(None, "info", f"Xếp cửa sổ theo lưới {cols} cột × {rows} hàng ({self.slot_total} ô).")
        start_lock = threading.Lock()
        last_start = [0.0]

        def wait_turn():
            """Giữ khoảng cách giữa các lần mở profile để GPM và máy không bị dồn tải."""
            with start_lock:
                gap = last_start[0] + stagger - time.monotonic()
                while gap > 0 and not self.stop_event.is_set():
                    time.sleep(min(0.5, gap))
                    gap = last_start[0] + stagger - time.monotonic()
                last_start[0] = time.monotonic()

        self.threads = []
        for profile_jobs in groups.values():
            name = profile_jobs[0]["profile_name"]
            thread = threading.Thread(target=self._run_profile, name=f"job:{name}", daemon=True,
                                      args=(profile_jobs, semaphore, wait_turn))
            self.threads.append(thread)
            thread.start()
        threading.Thread(target=self._wait_all, daemon=True).start()

    def _run_profile(self, jobs, semaphore, wait_turn):
        """Luồng của một profile: đợi tới giờ hẹn của công việc kế tiếp (không chiếm ô màn hình),
        tới giờ thì xin ô, mở profile và chạy mọi công việc đã tới hạn; lặp tới hết."""
        name = jobs[0]["profile_name"]
        threading.current_thread().log_sink = lambda line: self.log(name, "info", line)  # nhận print()
        stop = self.stop_event.is_set
        remaining = sorted(jobs, key=lambda j: job_schedule(j) or datetime.min)

        while remaining:
            when = job_schedule(remaining[0])
            if when and when > datetime.now():
                self.log(name, "info", f"⏰ Đợi tới {when:%d/%m %H:%M} để chạy Page '{remaining[0]['page_name']}'.")
                if not self._wait_until(when, remaining):
                    break
            due = [j for j in remaining if (job_schedule(j) or datetime.min) <= datetime.now()]
            remaining = [j for j in remaining if j not in due]
            with self.results_lock:
                self.waiting_for_slot += 1
            for job in due:
                self._set_status(job["id"], "Đang chờ lượt", "wait")
            with semaphore:
                with self.results_lock:
                    self.waiting_for_slot -= 1
                slot = self.slot_pool.get()
                try:
                    self._run_session(name, due, slot, wait_turn)
                finally:
                    self.slot_pool.put(slot)

        for job in remaining:  # bị dừng khi đang đợi giờ hẹn
            self._finish(job, False, "Đã dừng (chưa tới giờ hẹn)", tag="interrupted")

    def _wait_until(self, when, jobs):
        """Đợi tới when, cập nhật thời gian còn lại mỗi 30s. Trả về False nếu bị dừng."""
        last_update = 0.0
        while True:
            if self.stop_event.is_set():
                return False
            remaining = (when - datetime.now()).total_seconds()
            if remaining <= 0:
                return True
            if time.monotonic() - last_update >= 30:
                last_update = time.monotonic()
                for job in jobs:
                    job_when = job_schedule(job)
                    if job_when:
                        left = format_remaining((job_when - datetime.now()).total_seconds())
                        self._set_status(job["id"], f"⏰ Hẹn {format_schedule(job_when)} (còn {left})", "wait")
            time.sleep(min(0.5, remaining))

    def _run_session(self, name, jobs, slot, wait_turn):
        """Mở profile trong ô slot và chạy lần lượt các công việc đã tới hạn của profile này."""
        stop = self.stop_event.is_set
        port = None
        keeper = None
        try:
            if stop():
                for job in jobs:
                    self._finish(job, False, "Đã dừng trước khi chạy", tag="interrupted")
                return
            wait_turn()
            try:
                for job in jobs:
                    self._set_status(job["id"], "Đang mở profile…", "running")
                for attempt in range(1, self.retries + 2):
                    self.log(name, "step", "▶ Mở profile" + (f" (lần {attempt})" if attempt > 1 else ""))
                    try:
                        port, tab = connect_profile(jobs[0]["profile_id"])
                        break
                    except Exception as error:
                        if attempt > self.retries or stop():
                            raise
                        self.log(name, "warn", f"Mở profile lỗi: {error} → thử lại sau {self.retry_delay:g}s.")
                        if self.stop_event.wait(self.retry_delay):
                            raise
                self.log(name, "ok", f"Profile mở ở cổng CDP {port}, tab {tab}")
                if self.tile:
                    try:
                        b = place_window(port, slot, self.slot_total)
                        self.log(name, "info", f"Đặt cửa sổ vào ô {slot + 1}/{self.slot_total} "
                                               f"({b['width']}×{b['height']} tại {b['left']},{b['top']})")
                    except Exception as error:  # xếp cửa sổ lỗi không làm hỏng việc đăng bài
                        self.log(name, "warn", f"Không xếp được cửa sổ: {error}")
                    keeper = self._keep_viewport(name, port, tab)
            except Exception as error:
                self._log_error(name, "Mở profile", error)
                for job in jobs:
                    self._finish(job, False, f"Lỗi mở profile: {error}")
                return

            for i, job in enumerate(jobs, start=1):
                label = f"công việc {i}/{len(jobs)} · Page '{job['page_name']}'"
                port, tab, keeper = self._run_with_retry(name, job, label, port, tab, slot, keeper)
        finally:
            if keeper is not None:
                keeper.stop()
            with self.results_lock:
                others_waiting = self.waiting_for_slot > 0
            # Có profile khác đang đợi ô: thu nhỏ cửa sổ đã xong để cửa sổ mới không bị che.
            if self.tile and port is not None and others_waiting:
                try:
                    minimize_window(port)
                    self.log(name, "info", f"Đã xong, thu nhỏ cửa sổ để nhường ô {slot + 1}.")
                except Exception as error:
                    self.log(name, "warn", f"Không thu nhỏ được cửa sổ: {error}")

    def _run_with_retry(self, name, job, label, port, tab, slot, keeper):
        """Chạy một công việc; lỗi thì thử lại (mở lại profile nếu cần), tiếp tục từ giai đoạn đã lưu.

        Trả về (port, tab, keeper) đang dùng (có thể đổi nếu trình duyệt phải mở lại).
        """
        stop = self.stop_event.is_set
        for attempt in range(1, self.retries + 2):
            if stop():
                self._finish(job, False, f"Đã dừng ({STAGE_LABELS.get(_stage(job), '')})", tag="interrupted")
                return port, tab, keeper
            with self.jobs_lock:
                job["attempts"] = job.get("attempts", 0) + 1
            stage = _stage(job)
            note = f" · lần thử {attempt}/{self.retries + 1}" if attempt > 1 else ""
            note += f" · tiếp từ: {STAGE_LABELS[stage]}" if stage != STAGE_NEW else ""
            self.log(name, "step", f"▶ Bắt đầu {label}{note}")
            self._set_status(job["id"], "Đang chạy…", "running")
            started = time.monotonic()
            try:
                if attempt > 1:  # trình duyệt có thể đã tắt/treo: kết nối (hoặc mở) lại
                    new_port, tab = connect_profile(job["profile_id"])
                    if new_port != port:
                        self.log(name, "warn", f"Trình duyệt đã mở lại ở cổng {new_port}.")
                        if keeper is not None:
                            keeper.stop()
                        port, keeper = new_port, None
                        if self.tile:
                            try:
                                place_window(port, slot, self.slot_total)
                            except Exception as error:
                                self.log(name, "warn", f"Không xếp được cửa sổ: {error}")
                            keeper = self._keep_viewport(name, port, tab)
                url = run_job(job, port=port, tab_index=tab, should_stop=stop,
                              on_progress=lambda p, job_id=job["id"]: self._set_progress(job_id, p))
            except Exception as error:
                self._log_error(name, label, error)
                with self.jobs_lock:
                    job["last_error"] = f"{type(error).__name__}: {error}"
                if stop():
                    self._finish(job, False, f"Đã dừng ({STAGE_LABELS.get(_stage(job), '')})", tag="interrupted")
                    return port, tab, keeper
                if attempt <= self.retries:
                    self._set_status(job["id"], f"Lỗi lần {attempt}, thử lại sau {self.retry_delay:g}s: {error}",
                                     "wait")
                    self.log(name, "warn", f"Thử lại sau {self.retry_delay:g}s "
                                           f"(còn {self.retries - attempt + 1} lần).")
                    if self.stop_event.wait(self.retry_delay):
                        continue  # bị dừng trong lúc chờ: vòng sau sẽ ghi 'Đã dừng'
                    continue
                self._finish(job, False, f"Lỗi sau {attempt} lần thử: {error}")
                return port, tab, keeper
            spent = int(time.monotonic() - started)
            self.log(name, "ok", f"✔ Xong {label} sau {spent // 60}p{spent % 60:02d}s · {url}")
            self._finish(job, True, f"Xong {datetime.now():%H:%M} · {url}")
            return port, tab, keeper
        return port, tab, keeper

    def _keep_viewport(self, name, port, tab):
        """Giữ trang ở cỡ desktop (thu nhỏ hình cho vừa ô) để Facebook không đổi bố cục."""
        keeper = ViewportKeeper(port, tab)
        try:
            applied = keeper.start()
        except Exception as error:
            self.log(name, "warn", f"Không thu nhỏ được trang (vẫn chạy tiếp): {error}")
            return None
        if applied:
            width, height, scale = applied
            self.log(name, "info", f"Trang hiển thị như màn hình {width}×{height}, thu nhỏ còn {scale:.0%}.")
        return keeper

    def _log_error(self, name, label, error):
        self.log(name, "error", f"✖ LỖI ở {label}: {type(error).__name__}: {error}")
        cause = error.__cause__
        while cause is not None:
            self.log(name, "error", f"   ↳ nguyên nhân: {type(cause).__name__}: {cause}")
            cause = cause.__cause__
        self.log(name, "trace", traceback.format_exc().rstrip())

    def _finish(self, job, ok, status, tag=None):
        self._set_status(job["id"], status, tag or ("ok" if ok else "error"))
        with self.results_lock:
            self.results["ok" if ok else "error"] += 1

    def _wait_all(self):
        for thread in self.threads:
            thread.join()
        spent = int(time.monotonic() - self.started_at)
        r = self.results
        summary = (f"Xong {r['ok']}/{r['total']} công việc, lỗi/dừng {r['error']} · "
                   f"{spent // 60}p{spent % 60:02d}s")
        self.log(None, "ok" if not r["error"] else "warn", f"===== HOÀN TẤT · {summary} =====")

        def done():
            self.running = False
            self.run_btn.configure(state="normal")
            self.resume_btn.configure(state="normal")
            self.stop_btn.configure(state="disabled")
            self.summary_var.set(summary)
        self._ui(done)

    def on_stop(self):
        if self.running:
            self.stop_event.set()
            self.log(None, "warn", "Đã yêu cầu dừng: mỗi profile sẽ dừng ở điểm kiểm tra kế tiếp "
                                   "(bước đang làm dở, ví dụ đang upload, sẽ làm xong bước đó trước).")

    def on_close(self):
        if self.running:
            if not messagebox.askyesno("Đang chạy", "Đang chạy. Dừng tất cả và đóng cửa sổ?", parent=self):
                return
            self.stop_event.set()
        self.app.multi_win = None
        self.destroy()


class BulkScheduleDialog(tk.Toplevel):
    """Hẹn giờ nhiều dòng một lúc: giờ bắt đầu + khoảng cách giữa các dòng."""

    def __init__(self, owner, jobs):
        super().__init__(owner)
        self.owner, self.jobs = owner, jobs
        self.title("Hẹn giờ hàng loạt")
        self.resizable(False, False)
        self.transient(owner)
        frame = ttk.Frame(self, padding=12)
        frame.pack(fill=tk.BOTH, expand=True)
        ttk.Label(frame, text=f"Hẹn giờ cho {len(jobs)} dòng đã chọn (theo thứ tự trong bảng).").grid(
            row=0, column=0, columnspan=3, sticky="w", pady=(0, 8))
        ttk.Label(frame, text="Dòng đầu chạy lúc:").grid(row=1, column=0, sticky="w", pady=3)
        default = (datetime.now() + timedelta(minutes=10)).replace(second=0, microsecond=0)
        self.start_var = tk.StringVar(value=default.strftime("%d/%m/%Y %H:%M"))
        ttk.Entry(frame, textvariable=self.start_var, width=18).grid(row=1, column=1, sticky="w", padx=6)
        ttk.Label(frame, text="Mỗi dòng sau cách:").grid(row=2, column=0, sticky="w", pady=3)
        self.gap_var = tk.StringVar(value="0")
        ttk.Spinbox(frame, from_=0, to=1440, width=6, textvariable=self.gap_var).grid(row=2, column=1, sticky="w", padx=6)
        ttk.Label(frame, text="phút (0 = cùng giờ)").grid(row=2, column=2, sticky="w")
        self.preview_var = tk.StringVar()
        ttk.Label(frame, textvariable=self.preview_var, foreground="#555", wraplength=360).grid(
            row=3, column=0, columnspan=3, sticky="w", pady=(6, 0))
        for var in (self.start_var, self.gap_var):
            var.trace_add("write", lambda *_: self._preview())
        self._preview()
        buttons = ttk.Frame(frame)
        buttons.grid(row=4, column=0, columnspan=3, sticky="e", pady=(10, 0))
        ttk.Button(buttons, text="Bỏ hẹn các dòng này", command=self.on_clear).pack(side=tk.LEFT)
        ttk.Button(buttons, text="Huỷ", command=self.destroy).pack(side=tk.LEFT, padx=4)
        ttk.Button(buttons, text="Áp dụng", command=self.on_apply).pack(side=tk.LEFT)

    def _values(self):
        start = parse_schedule(self.start_var.get())
        if start is None:
            raise ValueError("Chưa nhập giờ bắt đầu.")
        gap = float(self.gap_var.get().replace(",", ".") or 0)
        if gap < 0:
            raise ValueError("Khoảng cách phải từ 0 phút trở lên.")
        return start, gap

    def _preview(self):
        try:
            start, gap = self._values()
        except ValueError as error:
            self.preview_var.set(str(error))
            return
        last = start + timedelta(minutes=gap * (len(self.jobs) - 1))
        self.preview_var.set(f"Từ {start:%d/%m %H:%M} đến {last:%d/%m %H:%M}.")

    def on_apply(self):
        try:
            start, gap = self._values()
        except ValueError as error:
            messagebox.showerror("Sai giờ hẹn", str(error), parent=self)
            return
        self.owner.apply_bulk_schedule(self.jobs, start, gap)
        self.destroy()

    def on_clear(self):
        self.owner.apply_bulk_schedule(self.jobs, None, 0)
        self.destroy()
