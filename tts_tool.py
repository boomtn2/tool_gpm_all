"""Edge TTS tool: turn text files into MP3 with the Vietnamese voice Nam Minh."""
import asyncio
import json
import os
import queue
import re
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import edge_tts

APP_TITLE = "Edge TTS - Nam Minh"
VOICES = {
    "Nam Minh (nam)": "vi-VN-NamMinhNeural",
    "Hoài My (nữ)": "vi-VN-HoaiMyNeural",
}
CHUNK_CHARS = 180      # Vietnamese voices fail on long requests
PARALLEL = 4
RETRIES = 4
REQUEST_TIMEOUT = 25

BASE_DIR = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).parent
SETTINGS_FILE = BASE_DIR / "tts_settings.json"

BG, PANEL, FG, MUTED, ACCENT = "#1e1f24", "#2a2c33", "#e6e6e6", "#9a9ca5", "#3b82f6"


def read_text(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-16", "cp1258", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if path.suffix.lower() == ".srt":
        lines = []
        for line in text.splitlines():
            s = line.strip()
            if not s or s.isdigit() or "-->" in s:
                continue
            lines.append(re.sub(r"<[^>]+>", "", s))
        text = "\n".join(lines)
    return text.strip()


def split_text(text: str, limit: int = CHUNK_CHARS):
    """Split at paragraph / sentence boundaries so each request stays small."""
    text = re.sub(r"[ \t]+", " ", text)
    parts, cur = [], ""
    pieces = re.split(r"(?<=[.!?…;:\n])\s+", text)
    for p in pieces:
        p = p.strip()
        if not p:
            continue
        while len(p) > limit:  # very long sentence: cut at a space
            cut = p.rfind(", ", 0, limit) + 1
            if cut < limit // 2:
                cut = p.rfind(" ", 0, limit)
            cut = cut if cut > limit // 2 else limit
            if cur:
                parts.append(cur)
                cur = ""
            parts.append(p[:cut].strip())
            p = p[cut:].strip()
        if len(cur) + len(p) + 1 > limit:
            parts.append(cur)
            cur = p
        else:
            cur = f"{cur} {p}" if cur else p
    if cur:
        parts.append(cur)
    return [x for x in parts if re.search(r"\w", x)]


def fmt_pct(v: int) -> str:
    return f"{'+' if v >= 0 else ''}{int(v)}%"


def fmt_hz(v: int) -> str:
    return f"{'+' if v >= 0 else ''}{int(v)}Hz"


async def synth_chunk(text, voice, rate, volume, pitch):
    comm = edge_tts.Communicate(text, voice, rate=rate, volume=volume, pitch=pitch)
    data = bytearray()
    async for msg in comm.stream():
        if msg["type"] == "audio":
            data.extend(msg["data"])
    if not data:
        raise RuntimeError("Không nhận được âm thanh")
    return bytes(data)


class TtsApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.items = {}  # iid -> {"path", "text", "out"}
        self.stop_flag = threading.Event()
        self.worker = None
        self.settings = self._load_settings()
        self.q = queue.Queue()

        root.title(APP_TITLE)
        root.geometry("900x620")
        root.minsize(760, 520)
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
            "voice": self.voice_var.get(),
            "rate": self.rate_var.get(),
            "volume": self.vol_var.get(),
            "pitch": self.pitch_var.get(),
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
        st.configure("TCombobox", fieldbackground=PANEL, background=PANEL, foreground=FG,
                     arrowcolor=FG)
        st.map("TCombobox", fieldbackground=[("readonly", PANEL)], foreground=[("readonly", FG)])
        st.configure("TEntry", fieldbackground=PANEL, foreground=FG, insertcolor=FG)
        st.configure("Horizontal.TScale", background=BG, troughcolor=PANEL)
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

        # file table
        mid = ttk.Frame(self.root)
        mid.pack(fill="both", expand=True, **pad)
        cols = ("name", "chars", "status", "out")
        self.tree = ttk.Treeview(mid, columns=cols, show="headings", selectmode="extended")
        for c, t, w, anchor in (("name", "Nguồn", 260, "w"), ("chars", "Ký tự", 80, "e"),
                                ("status", "Trạng thái", 180, "w"), ("out", "File MP3", 300, "w")):
            self.tree.heading(c, text=t)
            self.tree.column(c, width=w, anchor=anchor, stretch=(c in ("name", "out")))
        sb = ttk.Scrollbar(mid, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.tree.bind("<Double-1>", lambda e: self.on_open_selected())
        self.tree.bind("<Delete>", lambda e: self.on_remove())

        # voice options
        opt = ttk.Frame(self.root, style="Panel.TFrame", padding=10)
        opt.pack(fill="x", **pad)
        ttk.Label(opt, text="Giọng:", style="Panel.TLabel").grid(row=0, column=0, sticky="w")
        self.voice_var = tk.StringVar(value=s.get("voice", "Nam Minh (nam)"))
        if self.voice_var.get() not in VOICES:
            self.voice_var.set("Nam Minh (nam)")
        ttk.Combobox(opt, textvariable=self.voice_var, values=list(VOICES), state="readonly",
                     width=18).grid(row=0, column=1, sticky="w", padx=(4, 20))

        self.rate_var = tk.IntVar(value=int(s.get("rate", 0)))
        self.vol_var = tk.IntVar(value=int(s.get("volume", 0)))
        self.pitch_var = tk.IntVar(value=int(s.get("pitch", 0)))
        for col, (label, var, lo, hi, fmt) in enumerate((
                ("Tốc độ", self.rate_var, -50, 100, fmt_pct),
                ("Âm lượng", self.vol_var, -50, 50, fmt_pct),
                ("Cao độ", self.pitch_var, -50, 50, fmt_hz))):
            f = ttk.Frame(opt, style="Panel.TFrame")
            f.grid(row=0, column=2 + col, sticky="w", padx=8)
            val = ttk.Label(f, text=fmt(var.get()), width=7, style="Panel.TLabel")
            ttk.Label(f, text=label, style="Panel.TLabel").pack(side="left")
            scale = ttk.Scale(f, from_=lo, to=hi, length=110,
                              command=lambda v, var=var, lab=val, fmt=fmt: (
                                  var.set(round(float(v) / 5) * 5), lab.config(text=fmt(var.get()))))
            scale.set(var.get())
            scale.pack(side="left", padx=4)
            val.pack(side="left")
            scale.bind("<Double-1>", lambda e, sc=scale: sc.set(0))

        ttk.Label(opt, text="Thư mục lưu:", style="Panel.TLabel").grid(row=1, column=0, sticky="w",
                                                                         pady=(10, 0))
        self.out_var = tk.StringVar(value=s.get("out_dir", ""))
        ttk.Entry(opt, textvariable=self.out_var).grid(row=1, column=1, columnspan=3, sticky="we",
                                                        padx=(4, 6), pady=(10, 0))
        bf = ttk.Frame(opt, style="Panel.TFrame")
        bf.grid(row=1, column=4, sticky="w", pady=(10, 0))
        ttk.Button(bf, text="Chọn...", command=self.on_pick_out).pack(side="left")
        ttk.Button(bf, text="Mở thư mục", command=self.on_open_out).pack(side="left", padx=6)
        ttk.Label(opt, text="(để trống = lưu cạnh file gốc)", style="Panel.TLabel",
                  foreground=MUTED).grid(row=2, column=1, columnspan=3, sticky="w", padx=4)
        opt.columnconfigure(3, weight=1)

        # actions
        act = ttk.Frame(self.root)
        act.pack(fill="x", **pad)
        self.run_btn = ttk.Button(act, text="▶ Xuất MP3", style="Accent.TButton",
                                  command=self.on_run)
        self.run_btn.pack(side="left")
        self.stop_btn = ttk.Button(act, text="■ Dừng", command=self.on_stop, state="disabled")
        self.stop_btn.pack(side="left", padx=6)
        ttk.Button(act, text="🔊 Nghe thử", command=self.on_preview).pack(side="left")
        ttk.Button(act, text="▶ Mở MP3", command=self.on_open_selected).pack(side="left", padx=6)

        self.progress = ttk.Progressbar(self.root, mode="determinate")
        self.progress.pack(fill="x", padx=10, pady=(2, 2))
        self.status_var = tk.StringVar(value="Sẵn sàng")
        ttk.Label(self.root, textvariable=self.status_var, style="Muted.TLabel").pack(
            fill="x", padx=10, pady=(0, 8))

    # ---------- helpers ----------
    def _set_row(self, iid, **kw):
        if not self.tree.exists(iid):
            return
        vals = list(self.tree.item(iid, "values"))
        for i, c in enumerate(("name", "chars", "status", "out")):
            if c in kw:
                vals[i] = kw[c]
        self.tree.item(iid, values=vals)

    def ui(self, fn, *a, **kw):
        """Queue a UI update from a worker thread; the main loop applies it."""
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

    def _out_path(self, item):
        out_dir = self.out_var.get().strip()
        if item.get("path"):
            src = Path(item["path"])
            folder = Path(out_dir) if out_dir else src.parent
            return folder / (src.stem + ".mp3")
        folder = Path(out_dir) if out_dir else Path.home() / "Downloads"
        return folder / (item["name"] + ".mp3")

    def _add_item(self, name, text, path=None):
        iid = f"i{time.time_ns()}_{len(self.items)}"
        self.items[iid] = {"name": name, "text": text, "path": path, "out": None}
        self.tree.insert("", "end", iid=iid,
                         values=(name, f"{len(text):,}", "Chờ", ""))

    # ---------- actions ----------
    def on_add_files(self):
        files = filedialog.askopenfilenames(
            title="Chọn file văn bản",
            filetypes=[("Văn bản", "*.txt *.srt *.md"), ("Tất cả", "*.*")])
        known = {it["path"] for it in self.items.values()}
        for f in files:
            if f in known:
                continue
            try:
                text = read_text(Path(f))
            except Exception as e:
                messagebox.showerror(APP_TITLE, f"Không đọc được {f}:\n{e}")
                continue
            if not text:
                messagebox.showwarning(APP_TITLE, f"File trống: {f}")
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
        name_var = tk.StringVar(value=time.strftime("tts_%Y%m%d_%H%M%S"))
        ttk.Entry(row, textvariable=name_var, width=36).pack(side="left", padx=6)
        txt = tk.Text(win, wrap="word", bg=PANEL, fg=FG, insertbackground=FG,
                      relief="flat", font=("Segoe UI", 11))
        txt.pack(fill="both", expand=True, padx=10)
        txt.focus_set()

        def ok():
            text = txt.get("1.0", "end").strip()
            name = re.sub(r'[\\/:*?"<>|]+', "_", name_var.get().strip()) or "tts"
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
        if self.worker and self.worker.is_alive():
            return
        for iid in self.tree.selection():
            self.tree.delete(iid)
            self.items.pop(iid, None)

    def on_clear(self):
        if self.worker and self.worker.is_alive():
            return
        self.tree.delete(*self.tree.get_children())
        self.items.clear()

    def on_pick_out(self):
        d = filedialog.askdirectory(title="Chọn thư mục lưu MP3")
        if d:
            self.out_var.set(d)

    def on_open_out(self):
        d = self.out_var.get().strip()
        if not d:
            sel = self.tree.selection() or self.tree.get_children()
            if sel:
                d = str(self._out_path(self.items[sel[0]]).parent)
        if d and Path(d).is_dir():
            os.startfile(d)

    def on_open_selected(self):
        for iid in self.tree.selection():
            out = self.items.get(iid, {}).get("out")
            if out and Path(out).exists():
                os.startfile(out)
                return
        messagebox.showinfo(APP_TITLE, "Chọn một dòng đã xuất xong.")

    def _voice_args(self):
        return (VOICES[self.voice_var.get()], fmt_pct(self.rate_var.get()),
                fmt_pct(self.vol_var.get()), fmt_hz(self.pitch_var.get()))

    def on_preview(self):
        sel = self.tree.selection()
        if sel:
            text = self.items[sel[0]]["text"]
        else:
            text = "Xin chào, đây là giọng đọc Nam Minh của Microsoft Edge."
        sample = split_text(text)[0] if text else ""
        args = self._voice_args()
        self.status_var.set("Đang tạo bản nghe thử...")

        def job():
            try:
                data = asyncio.run(asyncio.wait_for(synth_chunk(sample, *args), 40))
                tmp = Path(os.environ.get("TEMP", ".")) / "edge_tts_preview.mp3"
                tmp.write_bytes(data)
                self.ui(self.status_var.set, "Đang phát bản nghe thử")
                os.startfile(tmp)
            except Exception as e:
                self.ui(self.status_var.set, f"Lỗi nghe thử: {e}")

        threading.Thread(target=job, daemon=True).start()

    def on_stop(self):
        self.stop_flag.set()
        self.status_var.set("Đang dừng sau đoạn hiện tại...")

    def on_run(self):
        if self.worker and self.worker.is_alive():
            return
        sel = [i for i in self.tree.selection() if i in self.items]
        ids = sel or [i for i in self.tree.get_children() if i in self.items]
        if not ids:
            messagebox.showinfo(APP_TITLE, "Chưa có file nào. Bấm 'Thêm file' trước.")
            return
        out_dir = self.out_var.get().strip()
        if out_dir:
            try:
                Path(out_dir).mkdir(parents=True, exist_ok=True)
            except Exception as e:
                messagebox.showerror(APP_TITLE, f"Không tạo được thư mục lưu:\n{e}")
                return
        self._save_settings()
        jobs = [(iid, self.items[iid]["text"], self._out_path(self.items[iid])) for iid in ids]
        args = self._voice_args()
        self.stop_flag.clear()
        self.run_btn.config(state="disabled")
        self.stop_btn.config(state="normal")
        self.worker = threading.Thread(target=self._run_jobs, args=(jobs, args), daemon=True)
        self.worker.start()

    # ---------- worker ----------
    def _run_jobs(self, jobs, args):
        plans = [(iid, split_text(text), out) for iid, text, out in jobs]
        total = sum(len(c) for _, c, _ in plans)
        self.ui(self.progress.config, maximum=max(total, 1), value=0)
        self.done_chunks, ok, fail = 0, 0, 0
        t0 = time.time()

        for n, (iid, chunks, out) in enumerate(plans, 1):
            if self.stop_flag.is_set():
                break
            self.ui(self._set_row, iid, status="Đang xử lý...", out="")
            tmp = out.with_suffix(".mp3.part")
            err = None
            try:
                out.parent.mkdir(parents=True, exist_ok=True)
                parts = asyncio.run(self._synth_file(iid, chunks, args, n, len(plans)))
                with open(tmp, "wb") as fh:
                    for data in parts:  # MP3 frames concatenate cleanly
                        fh.write(data)
            except Exception as e:
                err = str(e) or e.__class__.__name__
            if err:
                fail += 1
                try:
                    tmp.unlink()
                except Exception:
                    pass
                self.ui(self._set_row, iid, status=f"Lỗi: {err}"[:150])
                continue
            os.replace(tmp, out)
            self.items[iid]["out"] = str(out)
            ok += 1
            size = out.stat().st_size / 1024 / 1024
            self.ui(self._set_row, iid, status=f"Xong ({size:.1f} MB)", out=str(out))

        secs = int(time.time() - t0)
        msg = f"Hoàn tất: {ok} thành công, {fail} lỗi – {secs // 60}m{secs % 60:02d}s"
        if self.stop_flag.is_set():
            msg = "Đã dừng. " + msg
        self.ui(self.status_var.set, msg)
        self.ui(self.run_btn.config, state="normal")
        self.ui(self.stop_btn.config, state="disabled")

    async def _synth_file(self, iid, chunks, args, n, nfiles):
        """Synthesize all chunks of one file, PARALLEL at a time, keeping order."""
        sem = asyncio.Semaphore(PARALLEL)
        results = [None] * len(chunks)
        finished = 0

        async def work(k, text):
            nonlocal finished
            async with sem:
                results[k] = await self._synth_robust(text, args)
            finished += 1
            self.done_chunks += 1
            self.ui(self.progress.config, value=self.done_chunks)
            self.ui(self._set_row, iid, status=f"Đang xử lý {finished}/{len(chunks)}")
            self.ui(self.status_var.set,
                    f"File {n}/{nfiles} – đoạn {finished}/{len(chunks)}")

        tasks = [asyncio.create_task(work(k, c)) for k, c in enumerate(chunks)]
        try:
            await asyncio.gather(*tasks)
        except BaseException:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
        return results

    async def _synth_robust(self, text, args, depth=0):
        """Retry a chunk with timeout; if Edge keeps failing, split it in half."""
        last = None
        tries = RETRIES if depth == 0 else 3
        for attempt in range(1, tries + 1):
            if self.stop_flag.is_set():
                raise RuntimeError("Đã dừng")
            try:
                return await asyncio.wait_for(synth_chunk(text, *args), REQUEST_TIMEOUT)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                last = e
                await asyncio.sleep(min(1.5 * attempt, 5))
        halves = split_text(text, max(len(text) // 2, 20))
        if depth < 3 and len(halves) > 1:
            out = []
            for h in halves:
                out.append(await self._synth_robust(h, args, depth + 1))
            return b"".join(out)
        msg = str(last) or last.__class__.__name__
        raise RuntimeError(f"Edge lỗi sau nhiều lần thử: {msg[:80]}")

    def _on_close(self):
        self._save_settings()
        self.stop_flag.set()
        self.root.destroy()


def main():
    if len(sys.argv) >= 3 and sys.argv[1] == "--selftest":
        data = asyncio.run(asyncio.wait_for(
            synth_chunk("Xin chào, đây là giọng Nam Minh.", VOICES["Nam Minh (nam)"],
                        "+0%", "+0%", "+0Hz"), 60))
        Path(sys.argv[2]).write_bytes(data)
        return
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    root = tk.Tk()
    TtsApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
