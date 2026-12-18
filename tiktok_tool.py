"""Tool tải video TikTok (không logo) — dán 1 hay nhiều link, tải hàng loạt.

Dùng API công khai tikwm.com để lấy link tải trực tiếp:
- play   : video KHÔNG logo (độ phân giải thường)
- hdplay : video KHÔNG logo (HD)
- wmplay : video CÓ logo
- music  : nhạc nền (MP3)
- images : bài ảnh (slideshow) -> tải từng ảnh

Chỉ dùng thư viện chuẩn (urllib) nên không cần cài thêm gói.
"""
import json
import os
import queue
import re
import sys
import threading
import time
import tkinter as tk
import urllib.parse
import urllib.request
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

APP_TITLE = "TikTok Downloader - không logo"
API_URL = "https://www.tikwm.com/api/"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122.0 Safari/537.36")
REQUEST_TIMEOUT = 60
CHUNK = 1 << 16
API_GAP = 1.2              # nghỉ giữa các lần gọi API (tránh giới hạn tần suất)

QUALITIES = {
    "HD không logo": "hd",
    "Thường không logo": "sd",
    "Có logo (watermark)": "wm",
}

BASE_DIR = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).parent
SETTINGS_FILE = BASE_DIR / "tiktok_settings.json"

BG, PANEL, FG, MUTED, ACCENT = "#1e1f24", "#2a2c33", "#e6e6e6", "#9a9ca5", "#3b82f6"

_URL_RE = re.compile(r"https?://[^\s'\"]+", re.I)
_TIKTOK_RE = re.compile(r"(tiktok\.com|douyin\.)", re.I)


def find_urls(text: str):
    """Rút các link TikTok (mỗi link một lần, giữ thứ tự) từ văn bản dán vào."""
    seen, out = set(), []
    for m in _URL_RE.findall(text or ""):
        u = m.rstrip(").,]}>​")
        if not _TIKTOK_RE.search(u):
            continue
        if u not in seen:
            seen.add(u)
            out.append(u)
    return out


def safe_name(text: str, limit: int = 60) -> str:
    text = re.sub(r"[\r\n\t]+", " ", text or "").strip()
    text = re.sub(r'[\\/:*?"<>|]+', "_", text)
    text = re.sub(r"\s+", " ", text).strip(" .")
    return text[:limit].strip() or "tiktok"


def api_info(url: str, hd: bool = True) -> dict:
    """Gọi tikwm lấy thông tin + link tải. Ném RuntimeError nếu lỗi."""
    data = urllib.parse.urlencode({"url": url, "hd": "1" if hd else "0"}).encode()
    req = urllib.request.Request(API_URL, data=data, headers={
        "User-Agent": UA, "Accept": "application/json",
        "Referer": "https://www.tikwm.com/",
    })
    last = None
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as r:
                payload = json.load(r)
            if payload.get("code") == 0 and payload.get("data"):
                return payload["data"]
            msg = str(payload.get("msg") or "không rõ")
            last = RuntimeError(f"API báo: {msg}")
            if re.search(r"(?i)limit|rate|frequent|busy", msg):
                time.sleep(3 + attempt * 2)     # bị giới hạn tần suất: chờ rồi thử lại
                continue
            raise last
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
            last = RuntimeError(f"Lỗi mạng/API: {e}")
            time.sleep(1.5 + attempt)
    raise last or RuntimeError("Không gọi được API.")


def download_to(url: str, dest: Path, progress=None, stop=None):
    """Tải 1 link về dest (ghi tạm .part rồi đổi tên). progress(done, total)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": "https://www.tiktok.com/"})
    with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as r:
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        with open(tmp, "wb") as f:
            while True:
                if stop is not None and stop.is_set():
                    raise RuntimeError("Đã dừng")
                buf = r.read(CHUNK)
                if not buf:
                    break
                f.write(buf)
                done += len(buf)
                if progress:
                    progress(done, total)
    os.replace(tmp, dest)
    return dest


class TikTokApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.items = {}            # iid -> {"url", "status", "out"}
        self.stop_flag = threading.Event()
        self.worker = None
        self.settings = self._load_settings()
        self.q = queue.Queue()

        root.title(APP_TITLE)
        root.geometry("920x640")
        root.minsize(780, 540)
        root.configure(bg=BG)
        self._style()
        self._build()
        root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._pump()

    # ---------- settings ----------
    def _load_settings(self):
        try:
            return json.loads(SETTINGS_FILE.read_text("utf-8"))
        except Exception:
            return {}

    def _save_settings(self):
        data = {
            "quality": self.quality_var.get(),
            "music": bool(self.music_var.get()),
            "out_dir": self.out_var.get(),
        }
        try:
            SETTINGS_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")
        except Exception:
            pass

    # ---------- UI ----------
    def _style(self):
        st = ttk.Style(self.root)
        st.theme_use("clam")
        st.configure(".", background=BG, foreground=FG, fieldbackground=PANEL, font=("Segoe UI", 10))
        st.configure("TFrame", background=BG)
        st.configure("Panel.TFrame", background=PANEL)
        st.configure("TLabel", background=BG, foreground=FG)
        st.configure("Muted.TLabel", foreground=MUTED)
        st.configure("Panel.TLabel", background=PANEL)
        st.configure("TButton", background=PANEL, foreground=FG, borderwidth=0, padding=(10, 5))
        st.map("TButton", background=[("active", "#3a3d46"), ("disabled", BG)],
               foreground=[("disabled", "#666")])
        st.configure("Accent.TButton", background=ACCENT, foreground="white")
        st.map("Accent.TButton", background=[("active", "#2563eb"), ("disabled", "#334")])
        st.configure("Treeview", background=PANEL, fieldbackground=PANEL, foreground=FG,
                     rowheight=26, borderwidth=0)
        st.configure("Treeview.Heading", background="#33363f", foreground=FG, relief="flat")
        st.map("Treeview", background=[("selected", "#2f4a7a")])
        st.configure("TCombobox", fieldbackground=PANEL, background=PANEL, foreground=FG, arrowcolor=FG)
        st.map("TCombobox", fieldbackground=[("readonly", PANEL)], foreground=[("readonly", FG)])
        st.configure("TEntry", fieldbackground=PANEL, foreground=FG, insertcolor=FG)
        st.configure("TCheckbutton", background=PANEL, foreground=FG)
        st.map("TCheckbutton", background=[("active", PANEL)])
        st.configure("Horizontal.TProgressbar", background=ACCENT, troughcolor=PANEL)

    def _build(self):
        s = self.settings
        pad = {"padx": 10, "pady": 4}

        # ô dán link
        head = ttk.Frame(self.root)
        head.pack(fill="x", **pad)
        ttk.Label(head, text="Dán link TikTok (mỗi dòng một link, dán cả đoạn cũng được):").pack(
            side="left")
        self.url_text = tk.Text(self.root, height=4, wrap="word", bg=PANEL, fg=FG,
                                insertbackground=FG, relief="flat", font=("Segoe UI", 10))
        self.url_text.pack(fill="x", padx=10)

        top = ttk.Frame(self.root)
        top.pack(fill="x", **pad)
        ttk.Button(top, text="➕ Thêm link vào danh sách", command=self.on_add).pack(side="left")
        ttk.Button(top, text="📋 Dán từ clipboard", command=self.on_paste_clip).pack(side="left", padx=6)
        ttk.Button(top, text="🗑 Xoá đã chọn", command=self.on_remove).pack(side="left")
        ttk.Button(top, text="🧹 Xoá hết", command=self.on_clear).pack(side="left", padx=6)

        # bảng danh sách
        mid = ttk.Frame(self.root)
        mid.pack(fill="both", expand=True, **pad)
        cols = ("url", "status", "out")
        self.tree = ttk.Treeview(mid, columns=cols, show="headings", selectmode="extended")
        for c, t, w, anchor, stretch in (("url", "Link", 320, "w", True),
                                         ("status", "Trạng thái", 200, "w", False),
                                         ("out", "File đã lưu", 320, "w", True)):
            self.tree.heading(c, text=t)
            self.tree.column(c, width=w, anchor=anchor, stretch=stretch)
        sb = ttk.Scrollbar(mid, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.tree.bind("<Double-1>", lambda e: self.on_open_selected())
        self.tree.bind("<Delete>", lambda e: self.on_remove())

        # tuỳ chọn
        opt = ttk.Frame(self.root, style="Panel.TFrame", padding=10)
        opt.pack(fill="x", **pad)
        ttk.Label(opt, text="Chất lượng:", style="Panel.TLabel").grid(row=0, column=0, sticky="w")
        self.quality_var = tk.StringVar(value=s.get("quality", "HD không logo"))
        if self.quality_var.get() not in QUALITIES:
            self.quality_var.set("HD không logo")
        ttk.Combobox(opt, textvariable=self.quality_var, values=list(QUALITIES), state="readonly",
                     width=20).grid(row=0, column=1, sticky="w", padx=(4, 20))
        self.music_var = tk.BooleanVar(value=bool(s.get("music", False)))
        ttk.Checkbutton(opt, text="Tải thêm MP3 nhạc nền", variable=self.music_var).grid(
            row=0, column=2, sticky="w", padx=8)

        ttk.Label(opt, text="Thư mục lưu:", style="Panel.TLabel").grid(row=1, column=0, sticky="w",
                                                                        pady=(10, 0))
        self.out_var = tk.StringVar(value=s.get("out_dir", str(Path.home() / "Downloads" / "TikTok")))
        ttk.Entry(opt, textvariable=self.out_var).grid(row=1, column=1, columnspan=2, sticky="we",
                                                        padx=(4, 6), pady=(10, 0))
        bf = ttk.Frame(opt, style="Panel.TFrame")
        bf.grid(row=1, column=3, sticky="w", pady=(10, 0))
        ttk.Button(bf, text="Chọn...", command=self.on_pick_out).pack(side="left")
        ttk.Button(bf, text="Mở thư mục", command=self.on_open_out).pack(side="left", padx=6)
        opt.columnconfigure(1, weight=1)

        # hành động
        act = ttk.Frame(self.root)
        act.pack(fill="x", **pad)
        self.run_btn = ttk.Button(act, text="⬇ Tải xuống", style="Accent.TButton", command=self.on_run)
        self.run_btn.pack(side="left")
        self.stop_btn = ttk.Button(act, text="■ Dừng", command=self.on_stop, state="disabled")
        self.stop_btn.pack(side="left", padx=6)
        ttk.Button(act, text="▶ Mở file đã chọn", command=self.on_open_selected).pack(side="left")

        self.progress = ttk.Progressbar(self.root, mode="determinate")
        self.progress.pack(fill="x", padx=10, pady=(2, 2))
        self.status_var = tk.StringVar(value="Sẵn sàng")
        ttk.Label(self.root, textvariable=self.status_var, style="Muted.TLabel").pack(
            fill="x", padx=10, pady=(0, 8))

    # ---------- queue cho cập nhật UI từ thread ----------
    def ui(self, fn, *a, **kw):
        self.q.put((fn, a, kw))

    def _pump(self):
        try:
            while True:
                fn, a, kw = self.q.get_nowait()
                try:
                    fn(*a, **kw)
                except tk.TclError:
                    pass
        except queue.Empty:
            pass
        self.root.after(80, self._pump)

    def _set_row(self, iid, **kw):
        if not self.tree.exists(iid):
            return
        vals = list(self.tree.item(iid, "values"))
        for i, c in enumerate(("url", "status", "out")):
            if c in kw:
                vals[i] = kw[c]
        self.tree.item(iid, values=vals)

    def _set_status(self, text):
        self.status_var.set(text)

    def _set_progress(self, value):
        self.progress.configure(value=value)

    # ---------- actions ----------
    def _add_url(self, url):
        if any(it["url"] == url for it in self.items.values()):
            return False
        iid = f"i{time.time_ns()}_{len(self.items)}"
        self.items[iid] = {"url": url, "status": "Chờ", "out": None}
        self.tree.insert("", "end", iid=iid, values=(url, "Chờ", ""))
        return True

    def on_add(self):
        urls = find_urls(self.url_text.get("1.0", "end"))
        if not urls:
            messagebox.showinfo(APP_TITLE, "Không thấy link TikTok trong ô dán.", parent=self.root)
            return
        added = sum(1 for u in urls if self._add_url(u))
        self.url_text.delete("1.0", "end")
        self.status_var.set(f"Đã thêm {added} link (bỏ qua {len(urls) - added} trùng).")

    def on_paste_clip(self):
        try:
            self.url_text.insert("end", self.root.clipboard_get() + "\n")
        except tk.TclError:
            messagebox.showinfo(APP_TITLE, "Clipboard trống.", parent=self.root)

    def on_remove(self):
        for iid in self.tree.selection():
            self.items.pop(iid, None)
            self.tree.delete(iid)

    def on_clear(self):
        if self.worker and self.worker.is_alive():
            return
        self.items.clear()
        self.tree.delete(*self.tree.get_children())

    def on_pick_out(self):
        d = filedialog.askdirectory(title="Chọn thư mục lưu")
        if d:
            self.out_var.set(d)

    def on_open_out(self):
        d = self.out_var.get().strip()
        if d:
            Path(d).mkdir(parents=True, exist_ok=True)
            os.startfile(d)  # noqa: S606 (Windows)

    def on_open_selected(self):
        for iid in self.tree.selection():
            out = self.items.get(iid, {}).get("out")
            if out and Path(out).exists():
                os.startfile(out)  # noqa: S606
                return
        messagebox.showinfo(APP_TITLE, "Mục đã chọn chưa có file.", parent=self.root)

    def on_stop(self):
        self.stop_flag.set()
        self.status_var.set("Đang dừng…")

    def on_run(self):
        if self.worker and self.worker.is_alive():
            return
        pending = [iid for iid, it in self.items.items() if it["status"] not in ("Xong",)]
        if not pending:
            messagebox.showinfo(APP_TITLE, "Chưa có link nào để tải. Bấm '➕ Thêm link' trước.",
                                parent=self.root)
            return
        self._save_settings()
        self.stop_flag.clear()
        self.run_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        self.worker = threading.Thread(target=self._work, args=(pending,), daemon=True)
        self.worker.start()

    # ---------- worker ----------
    def _work(self, pending):
        quality = QUALITIES.get(self.quality_var.get(), "hd")
        want_music = bool(self.music_var.get())
        out_dir = Path(self.out_var.get().strip() or (Path.home() / "Downloads" / "TikTok"))
        total = len(pending)
        ok = fail = 0
        for i, iid in enumerate(pending, 1):
            if self.stop_flag.is_set():
                break
            item = self.items.get(iid)
            if not item:
                continue
            url = item["url"]
            self.ui(self._set_status, f"[{i}/{total}] Lấy thông tin…")
            self.ui(self._set_row, iid, status="Đang lấy thông tin…")
            self.ui(self._set_progress, 0)
            try:
                info = api_info(url, hd=(quality == "hd"))
                saved = self._save_media(info, quality, want_music, out_dir, iid)
                item["out"] = str(saved)
                item["status"] = "Xong"
                self.ui(self._set_row, iid, status="Xong", out=str(saved))
                ok += 1
            except Exception as e:
                item["status"] = "Lỗi"
                self.ui(self._set_row, iid, status=f"Lỗi: {e}")
                fail += 1
            if i < total and not self.stop_flag.is_set():
                time.sleep(API_GAP)      # tránh bị API giới hạn tần suất
        done_msg = (f"Xong {ok}/{total}" + (f", lỗi {fail}" if fail else "")
                    + (" (đã dừng)" if self.stop_flag.is_set() else ""))
        self.ui(self._set_status, done_msg)
        self.ui(self._set_progress, 0)
        self.ui(lambda: self.run_btn.configure(state="normal"))
        self.ui(lambda: self.stop_btn.configure(state="disabled"))

    def _save_media(self, info, quality, want_music, out_dir, iid):
        """Tải media theo info; trả về đường dẫn file chính (video hoặc ảnh đầu tiên)."""
        author = ((info.get("author") or {}).get("unique_id")
                  or (info.get("author") or {}).get("id") or "tiktok")
        vid = str(info.get("id") or int(time.time()))
        title = info.get("title") or ""
        base = f"{safe_name(author, 24)}_{vid}"
        if title.strip():
            base = f"{base}_{safe_name(title, 40)}"

        def on_prog(done, total):
            pct = (done / total * 100) if total else 0
            self.ui(self._set_progress, pct)
            mb = done / (1 << 20)
            self.ui(self._set_row, iid, status=f"Đang tải… {mb:.1f} MB"
                    + (f" / {total / (1 << 20):.1f} MB" if total else ""))

        images = info.get("images") or []
        main = None
        if images:                                   # bài ảnh (slideshow)
            folder = out_dir / base
            for n, img in enumerate(images, 1):
                if self.stop_flag.is_set():
                    raise RuntimeError("Đã dừng")
                dest = folder / f"{n:02d}.jpg"
                self.ui(self._set_row, iid, status=f"Tải ảnh {n}/{len(images)}…")
                download_to(img, dest, None, self.stop_flag)
                main = main or dest
        else:                                        # video
            if quality == "hd":
                link = info.get("hdplay") or info.get("play")
            elif quality == "wm":
                link = info.get("wmplay") or info.get("play")
            else:
                link = info.get("play") or info.get("hdplay")
            if not link:
                raise RuntimeError("API không trả link video.")
            main = download_to(link, out_dir / f"{base}.mp4", on_prog, self.stop_flag)

        if want_music and info.get("music"):
            try:
                download_to(info["music"], out_dir / f"{base}.mp3", None, self.stop_flag)
            except Exception:
                pass
        return main

    # ---------- close ----------
    def _on_close(self):
        self.stop_flag.set()
        self._save_settings()
        self.root.destroy()


def _selftest():
    assert find_urls("xem https://www.tiktok.com/@a/video/1 và https://vt.tiktok.com/x/ nhé") == [
        "https://www.tiktok.com/@a/video/1", "https://vt.tiktok.com/x/"]
    assert find_urls("https://youtube.com/abc") == []
    assert safe_name('a/b:c*?"<>|\n d') == "a_b_c_ d".replace("  ", " ")
    print("selftest OK")


def main():
    if "--selftest" in sys.argv:
        _selftest()
        return
    root = tk.Tk()
    TikTokApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
