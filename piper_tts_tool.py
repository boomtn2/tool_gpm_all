"""Piper TTS (chạy local) — đọc văn bản bằng giọng Việt từ repo

    huggingface.co/congchualong/piper-voices

Tổng hợp giọng HOÀN TOÀN trên máy bằng piper.exe (không cần mạng sau khi đã tải
engine + model lần đầu). Engine piper (kèm espeak-ng) và model được tải tự động
rồi lưu cache cạnh chương trình:
    piper_engine/piper/piper.exe
    piper_models/<ten>.onnx (+ config)

Chỉ dùng thư viện chuẩn (urllib, zipfile, subprocess, winsound, tkinter).
"""
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

try:
    import winsound
except ImportError:            # chỉ có trên Windows
    winsound = None

APP_TITLE = "Piper TTS - giọng Việt chạy local"
REPO = "https://huggingface.co/congchualong/piper-voices/resolve/main/"
PIPER_ZIP = ("https://github.com/rhasspy/piper/releases/download/"
             "2023.11.14-2/piper_windows_amd64.zip")
UA = "Mozilla/5.0"
REQUEST_TIMEOUT = 300
CHUNK = 1 << 16

BASE_DIR = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).parent
ENGINE_DIR = BASE_DIR / "piper_engine"
MODELS_DIR = BASE_DIR / "piper_models"
SETTINGS_FILE = BASE_DIR / "piper_settings.json"
PIPER_EXE = ENGINE_DIR / "piper" / "piper.exe"

BG, PANEL, FG, MUTED, ACCENT = "#1e1f24", "#2a2c33", "#e6e6e6", "#9a9ca5", "#3b82f6"
NO_WINDOW = 0x08000000 if os.name == "nt" else 0

# Danh mục giọng dự phòng (dùng khi chưa tải được voices.json từ HF).
FALLBACK_VOICES = [
    {"name": "Nam Minh", "gender": "male", "audio_path": "namminh.onnx"},
    {"name": "Hoài My", "gender": "female", "audio_path": "hoaimy.onnx"},
    {"name": "Mai Phương", "gender": "female", "audio_path": "maiphuong.onnx"},
    {"name": "Doanh Doanh", "gender": "female", "audio_path": "doanhdoanh.onnx"},
    {"name": "Lệ Yến", "gender": "female", "audio_path": "leyen.onnx"},
    {"name": "Huyền Ngọc", "gender": "female", "audio_path": "huyenngoc.onnx"},
    {"name": "Hồng Tuyến", "gender": "female", "audio_path": "hongtuyen.onnx"},
    {"name": "Dung Diễn", "gender": "female", "audio_path": "dungdien.onnx"},
    {"name": "Mai Linh", "gender": "female", "audio_path": "mailinh250626.onnx"},
    {"name": "Nam Tự Tin", "gender": "male", "audio_path": "namtutin.onnx"},
    {"name": "Duy Oryx", "gender": "male", "audio_path": "duyoryx.onnx"},
    {"name": "Tài An", "gender": "male", "audio_path": "taian2.onnx"},
    {"name": "Ban Mai", "gender": "female", "audio_path": "banmai.onnx"},
]


def read_text(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-16", "cp1258", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        text = raw.decode("utf-8", "replace")
    if path.suffix.lower() == ".srt":
        keep = []
        for line in text.splitlines():
            s = line.strip()
            if not s or s.isdigit() or "-->" in s:
                continue
            keep.append(re.sub(r"<[^>]+>", "", s))
        text = "\n".join(keep)
    return text.strip()


def safe_name(text: str, limit: int = 60) -> str:
    text = re.sub(r"[\r\n\t]+", " ", text or "").strip()
    text = re.sub(r'[\\/:*?"<>|]+', "_", text)
    return re.sub(r"\s+", " ", text)[:limit].strip(" .") or "piper"


def http_get(url: str, dest: Path, progress=None, stop=None):
    """Tải url về dest (ghi .part rồi đổi tên). progress(done, total)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": UA})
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


def load_catalog():
    """Lấy danh mục giọng từ HF (cache), lỗi thì dùng danh sách dự phòng."""
    cache = MODELS_DIR / "voices.json"
    try:
        req = urllib.request.Request(REPO + "voices.json", headers={"User-Agent": UA})
        data = urllib.request.urlopen(req, timeout=30).read()
        voices = json.loads(data.decode("utf-8"))
        MODELS_DIR.mkdir(parents=True, exist_ok=True)
        cache.write_bytes(data)
    except Exception:
        try:
            voices = json.loads(cache.read_text("utf-8"))
        except Exception:
            voices = FALLBACK_VOICES
    out = []
    for v in voices:
        ap = v.get("audio_path")
        if ap and ap.endswith(".onnx"):
            out.append({"name": v.get("name") or ap, "gender": v.get("gender", ""),
                        "audio_path": ap, "description": v.get("description", "")})
    return out or FALLBACK_VOICES


class PiperApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.items = {}            # iid -> {"name","text","path","out"}
        self.stop_flag = threading.Event()
        self.worker = None
        self.settings = self._load_settings()
        self.q = queue.Queue()
        self.catalog = []
        self.voice_map = {}        # nhãn hiển thị -> audio_path

        root.title(APP_TITLE)
        root.geometry("940x660")
        root.minsize(800, 560)
        root.configure(bg=BG)
        self._style()
        self._build()
        root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._pump()
        threading.Thread(target=self._load_voices, daemon=True).start()

    # ---------- settings ----------
    def _load_settings(self):
        try:
            return json.loads(SETTINGS_FILE.read_text("utf-8"))
        except Exception:
            return {}

    def _save_settings(self):
        data = {"voice": self.voice_var.get(), "speed": self.speed_var.get(),
                "out_dir": self.out_var.get()}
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
        st.configure("Horizontal.TScale", background=PANEL, troughcolor=BG)
        st.configure("Horizontal.TProgressbar", background=ACCENT, troughcolor=PANEL)

    def _build(self):
        s = self.settings
        pad = {"padx": 10, "pady": 4}

        top = ttk.Frame(self.root)
        top.pack(fill="x", **pad)
        ttk.Button(top, text="➕ Thêm file", command=self.on_add_files).pack(side="left")
        ttk.Button(top, text="📝 Dán văn bản", command=self.on_paste_text).pack(side="left", padx=6)
        ttk.Button(top, text="🗑 Xoá đã chọn", command=self.on_remove).pack(side="left")
        ttk.Button(top, text="🧹 Xoá hết", command=self.on_clear).pack(side="left", padx=6)
        ttk.Label(top, text="Hỗ trợ .txt, .srt, .md", style="Muted.TLabel").pack(side="left", padx=8)

        mid = ttk.Frame(self.root)
        mid.pack(fill="both", expand=True, **pad)
        cols = ("name", "chars", "status", "out")
        self.tree = ttk.Treeview(mid, columns=cols, show="headings", selectmode="extended")
        for c, t, w, anchor, stretch in (("name", "Nguồn", 240, "w", True), ("chars", "Ký tự", 70, "e", False),
                                         ("status", "Trạng thái", 200, "w", False),
                                         ("out", "File WAV", 300, "w", True)):
            self.tree.heading(c, text=t)
            self.tree.column(c, width=w, anchor=anchor, stretch=stretch)
        sb = ttk.Scrollbar(mid, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.tree.bind("<Double-1>", lambda e: self.on_preview())
        self.tree.bind("<Delete>", lambda e: self.on_remove())

        opt = ttk.Frame(self.root, style="Panel.TFrame", padding=10)
        opt.pack(fill="x", **pad)
        ttk.Label(opt, text="Giọng:", style="Panel.TLabel").grid(row=0, column=0, sticky="w")
        self.voice_var = tk.StringVar(value=s.get("voice", ""))
        self.voice_combo = ttk.Combobox(opt, textvariable=self.voice_var, values=["(đang tải…)"],
                                        state="readonly", width=34)
        self.voice_combo.grid(row=0, column=1, sticky="w", padx=(4, 20))

        ttk.Label(opt, text="Tốc độ:", style="Panel.TLabel").grid(row=0, column=2, sticky="e")
        self.speed_var = tk.DoubleVar(value=float(s.get("speed", 1.0)))
        self.speed_lbl = ttk.Label(opt, text=f"{self.speed_var.get():.2f}x", width=6, style="Panel.TLabel")
        scale = ttk.Scale(opt, from_=0.5, to=1.6, length=160, command=self._on_speed)
        scale.set(self.speed_var.get())
        scale.grid(row=0, column=3, sticky="w", padx=4)
        self.speed_lbl.grid(row=0, column=4, sticky="w")
        scale.bind("<Double-1>", lambda e: (scale.set(1.0), self._on_speed(1.0)))
        ttk.Label(opt, text="(cao hơn = chậm hơn)", style="Panel.TLabel", foreground=MUTED).grid(
            row=0, column=5, sticky="w", padx=6)

        ttk.Label(opt, text="Thư mục lưu:", style="Panel.TLabel").grid(row=1, column=0, sticky="w",
                                                                        pady=(10, 0))
        self.out_var = tk.StringVar(value=s.get("out_dir", str(Path.home() / "Downloads" / "PiperTTS")))
        ttk.Entry(opt, textvariable=self.out_var).grid(row=1, column=1, columnspan=4, sticky="we",
                                                        padx=(4, 6), pady=(10, 0))
        bf = ttk.Frame(opt, style="Panel.TFrame")
        bf.grid(row=1, column=5, sticky="w", pady=(10, 0))
        ttk.Button(bf, text="Chọn...", command=self.on_pick_out).pack(side="left")
        ttk.Button(bf, text="Mở thư mục", command=self.on_open_out).pack(side="left", padx=6)
        opt.columnconfigure(1, weight=1)

        act = ttk.Frame(self.root)
        act.pack(fill="x", **pad)
        self.run_btn = ttk.Button(act, text="▶ Tạo WAV", style="Accent.TButton", command=self.on_run)
        self.run_btn.pack(side="left")
        self.stop_btn = ttk.Button(act, text="■ Dừng", command=self.on_stop, state="disabled")
        self.stop_btn.pack(side="left", padx=6)
        ttk.Button(act, text="🔊 Nghe thử", command=self.on_preview).pack(side="left")
        ttk.Button(act, text="▶ Mở WAV", command=self.on_open_selected).pack(side="left", padx=6)

        self.progress = ttk.Progressbar(self.root, mode="determinate")
        self.progress.pack(fill="x", padx=10, pady=(2, 2))
        self.status_var = tk.StringVar(value="Đang tải danh sách giọng…")
        ttk.Label(self.root, textvariable=self.status_var, style="Muted.TLabel").pack(
            fill="x", padx=10, pady=(0, 8))

    def _on_speed(self, v):
        val = round(float(v) / 0.05) * 0.05
        self.speed_var.set(val)
        self.speed_lbl.configure(text=f"{val:.2f}x")

    # ---------- queue ----------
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
        for i, c in enumerate(("name", "chars", "status", "out")):
            if c in kw:
                vals[i] = kw[c]
        self.tree.item(iid, values=vals)

    def _set_status(self, text):
        self.status_var.set(text)

    def _set_progress(self, value):
        self.progress.configure(value=value)

    # ---------- load voices ----------
    def _load_voices(self):
        cat = load_catalog()
        self.catalog = cat
        labels, mapping = [], {}
        for v in cat:
            g = {"male": "nam", "female": "nữ"}.get(v.get("gender", ""), "")
            label = f"{v['name']}" + (f" ({g})" if g else "")
            # tránh trùng nhãn
            base = label
            n = 2
            while label in mapping:
                label = f"{base} #{n}"
                n += 1
            labels.append(label)
            mapping[label] = v["audio_path"]
        self.voice_map = mapping

        def apply():
            self.voice_combo.configure(values=labels)
            if self.voice_var.get() not in mapping:
                self.voice_var.set(labels[0] if labels else "")
            self.status_var.set(f"Sẵn sàng — {len(labels)} giọng. Lần đầu sẽ tự tải engine + model.")
        self.ui(apply)

    # ---------- file actions ----------
    def _add_item(self, name, text, path=None):
        iid = f"i{time.time_ns()}_{len(self.items)}"
        self.items[iid] = {"name": name, "text": text, "path": path, "out": None}
        self.tree.insert("", "end", iid=iid, values=(name, f"{len(text):,}", "Chờ", ""))

    def on_add_files(self):
        files = filedialog.askopenfilenames(
            title="Chọn file văn bản",
            filetypes=[("Văn bản", "*.txt *.srt *.md"), ("Tất cả", "*.*")])
        known = {it["path"] for it in self.items.values() if it["path"]}
        for f in files:
            if f in known:
                continue
            try:
                text = read_text(Path(f))
            except Exception as e:
                messagebox.showerror(APP_TITLE, f"Không đọc được {f}:\n{e}", parent=self.root)
                continue
            if not text:
                messagebox.showwarning(APP_TITLE, f"File trống: {f}", parent=self.root)
                continue
            self._add_item(Path(f).name, text, f)

    def on_paste_text(self):
        win = tk.Toplevel(self.root)
        win.title("Dán văn bản")
        win.configure(bg=BG)
        win.geometry("640x420")
        win.transient(self.root)
        row = ttk.Frame(win)
        row.pack(fill="x", padx=10, pady=8)
        ttk.Label(row, text="Tên file:").pack(side="left")
        name_var = tk.StringVar(value=time.strftime("piper_%Y%m%d_%H%M%S"))
        ttk.Entry(row, textvariable=name_var, width=36).pack(side="left", padx=6)
        txt = tk.Text(win, wrap="word", bg=PANEL, fg=FG, insertbackground=FG, relief="flat",
                      font=("Segoe UI", 11))
        txt.pack(fill="both", expand=True, padx=10)
        txt.focus_set()

        def ok():
            text = txt.get("1.0", "end").strip()
            name = safe_name(name_var.get().strip()) or "piper"
            if not text:
                messagebox.showwarning(APP_TITLE, "Chưa có nội dung", parent=win)
                return
            self._add_item(name, text)
            win.destroy()

        bar = ttk.Frame(win)
        bar.pack(fill="x", padx=10, pady=8)
        ttk.Button(bar, text="Thêm", style="Accent.TButton", command=ok).pack(side="right")
        ttk.Button(bar, text="Huỷ", command=win.destroy).pack(side="right", padx=6)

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
            os.startfile(d)  # noqa: S606

    def on_open_selected(self):
        for iid in self.tree.selection():
            out = self.items.get(iid, {}).get("out")
            if out and Path(out).exists():
                os.startfile(out)  # noqa: S606
                return
        messagebox.showinfo(APP_TITLE, "Mục đã chọn chưa có file WAV.", parent=self.root)

    def on_preview(self):
        if not winsound:
            return self.on_open_selected()
        for iid in self.tree.selection():
            out = self.items.get(iid, {}).get("out")
            if out and Path(out).exists():
                winsound.PlaySound(str(out), winsound.SND_FILENAME | winsound.SND_ASYNC)
                return
        messagebox.showinfo(APP_TITLE, "Chọn một dòng đã tạo WAV rồi bấm Nghe thử.", parent=self.root)

    def on_stop(self):
        self.stop_flag.set()
        self.status_var.set("Đang dừng…")

    def on_run(self):
        if self.worker and self.worker.is_alive():
            return
        if not self.voice_map:
            messagebox.showinfo(APP_TITLE, "Chưa tải xong danh sách giọng, chờ chút.", parent=self.root)
            return
        audio_path = self.voice_map.get(self.voice_var.get())
        if not audio_path:
            messagebox.showinfo(APP_TITLE, "Hãy chọn một giọng.", parent=self.root)
            return
        todo = [iid for iid in self.items
                if self.tree.exists(iid) and self.tree.item(iid, "values")[2] != "Xong"]
        if not todo:
            messagebox.showinfo(APP_TITLE, "Chưa có nội dung. Thêm file hoặc dán văn bản trước.",
                                parent=self.root)
            return
        self._save_settings()
        self.stop_flag.clear()
        self.run_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        self.worker = threading.Thread(target=self._work, args=(todo, audio_path), daemon=True)
        self.worker.start()

    # ---------- engine / model ----------
    def ensure_engine(self):
        if PIPER_EXE.exists():
            return
        self.ui(self._set_status, "Lần đầu: đang tải engine Piper (~22 MB)…")

        def prog(done, total):
            pct = (done / total * 100) if total else 0
            self.ui(self._set_progress, pct)
            self.ui(self._set_status, f"Tải engine Piper… {done/(1<<20):.1f} MB"
                    + (f" / {total/(1<<20):.1f} MB" if total else ""))
        zip_path = ENGINE_DIR / "piper.zip"
        http_get(PIPER_ZIP, zip_path, prog, self.stop_flag)
        self.ui(self._set_status, "Đang giải nén engine…")
        with zipfile.ZipFile(zip_path) as z:
            z.extractall(ENGINE_DIR)
        try:
            zip_path.unlink()
        except OSError:
            pass
        if not PIPER_EXE.exists():
            raise RuntimeError("Giải nén xong nhưng không thấy piper.exe.")

    def ensure_model(self, audio_path):
        """Tải model + config nếu chưa có. Trả (model_path, config_path)."""
        model = MODELS_DIR / audio_path
        if not model.exists():
            self.ui(self._set_status, f"Đang tải model {audio_path}…")

            def prog(done, total):
                pct = (done / total * 100) if total else 0
                self.ui(self._set_progress, pct)
            http_get(REPO + audio_path, model, prog, self.stop_flag)
        # config riêng của giọng (<ten>.onnx.json) nếu có, không thì dùng config.json chung
        own = MODELS_DIR / (audio_path + ".json")
        if own.exists():
            return model, own
        try:
            http_get(REPO + audio_path + ".json", own, None, self.stop_flag)
            return model, own
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
        shared = MODELS_DIR / "config.json"
        if not shared.exists():
            http_get(REPO + "config.json", shared, None, self.stop_flag)
        return model, shared

    def _synthesize(self, text, model, config, out_path, length_scale):
        """Tổng hợp 1 đoạn văn thành WAV.

        piper.exe trên Windows nhận tham số dòng lệnh theo bảng mã ANSI nên KHÔNG mở được
        đường dẫn có ký tự ngoài ASCII (tên file tiếng Trung, dấu tiếng Việt…). Vì vậy cho
        piper ghi ra file tạm tên ASCII rồi đổi tên sang tên đích bằng Python.
        Đồng thời gộp xuống dòng về một dòng để piper không ghi đè khi văn bản nhiều dòng."""
        out_path.parent.mkdir(parents=True, exist_ok=True)
        text = re.sub(r"\s+", " ", text or "").strip()
        if not text:
            raise RuntimeError("Nội dung rỗng.")
        tmp_dir = Path(tempfile.mkdtemp(prefix="piper_"))
        tmp_wav = tmp_dir / "out.wav"
        cmd = [str(PIPER_EXE), "-m", str(model), "-c", str(config),
               "-f", str(tmp_wav), "--length_scale", f"{length_scale:.3f}"]
        try:
            proc = subprocess.run(cmd, input=text.encode("utf-8"),
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  cwd=str(PIPER_EXE.parent), creationflags=NO_WINDOW)
            if proc.returncode != 0 or not tmp_wav.exists():
                err = proc.stderr.decode("utf-8", "replace").strip().splitlines()
                raise RuntimeError((err[-1] if err else f"piper lỗi (mã {proc.returncode})"))
            if out_path.exists():
                out_path.unlink()
            shutil.move(str(tmp_wav), str(out_path))      # chịu được ổ đĩa khác
        finally:
            try:
                if tmp_wav.exists():
                    tmp_wav.unlink()
                tmp_dir.rmdir()
            except OSError:
                pass

    # ---------- worker ----------
    def _work(self, todo, audio_path):
        out_dir = Path(self.out_var.get().strip() or (Path.home() / "Downloads" / "PiperTTS"))
        length_scale = 1.0 / max(0.3, float(self.speed_var.get()))   # speed 1.0 -> length_scale 1.0
        total = len(todo)
        ok = fail = 0
        try:
            self.ensure_engine()
            model, config = self.ensure_model(audio_path)
        except Exception as e:
            self.ui(self._set_status, f"Lỗi chuẩn bị: {e}")
            self.ui(self._set_progress, 0)
            self.ui(lambda: self.run_btn.configure(state="normal"))
            self.ui(lambda: self.stop_btn.configure(state="disabled"))
            return
        self.ui(self._set_progress, 0)
        for i, iid in enumerate(todo, 1):
            if self.stop_flag.is_set():
                break
            item = self.items.get(iid)
            if not item:
                continue
            self.ui(self._set_status, f"[{i}/{total}] Đang đọc: {item['name']}")
            self.ui(self._set_row, iid, status="Đang tạo giọng…")
            stem = safe_name(Path(item["name"]).stem)
            out_path = out_dir / f"{stem}.wav"
            n = 2
            while out_path.exists() and str(out_path) != item.get("out"):
                out_path = out_dir / f"{stem}_{n}.wav"
                n += 1
            try:
                self._synthesize(item["text"], model, config, out_path, length_scale)
                item["out"] = str(out_path)
                self.ui(self._set_row, iid, status="Xong", out=str(out_path))
                ok += 1
            except Exception as e:
                self.ui(self._set_row, iid, status=f"Lỗi: {e}")
                fail += 1
            self.ui(self._set_progress, i / total * 100)
        msg = (f"Xong {ok}/{total}" + (f", lỗi {fail}" if fail else "")
               + (" (đã dừng)" if self.stop_flag.is_set() else ""))
        self.ui(self._set_status, msg)
        self.ui(self._set_progress, 0)
        self.ui(lambda: self.run_btn.configure(state="normal"))
        self.ui(lambda: self.stop_btn.configure(state="disabled"))

    def _on_close(self):
        self.stop_flag.set()
        self._save_settings()
        if winsound:
            try:
                winsound.PlaySound(None, winsound.SND_PURGE)
            except Exception:
                pass
        self.root.destroy()


def _selftest():
    assert safe_name('a/b:c\n d') == "a_b_c d"
    cat = FALLBACK_VOICES
    assert all(v["audio_path"].endswith(".onnx") for v in cat)
    print("selftest OK")


def main():
    if "--selftest" in sys.argv:
        _selftest()
        return
    root = tk.Tk()
    PiperApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
