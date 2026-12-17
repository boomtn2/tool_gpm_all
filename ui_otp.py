"""Màn hình thuê số nhận OTP Shopee qua 5totp.com hoặc 2ndLine (chọn nguồn sim trên giao diện).

- Xem số dư, giá và các mức giá; chọn giá tối đa và số lượng rồi thuê.
- Bảng đơn tự hỏi mã OTP vài giây một lần, có mã thì hiện ngay.
- Chuột phải hoặc các nút bên dưới để copy số/mã, hủy (hoàn tiền), hoàn tất, xin mã mới.

Chạy riêng: python ui_otp.py   (hoặc bấm nút trong ui.py)
"""

import json
import os
import queue
import re
import sys
import threading
import time
import traceback
from datetime import datetime, timedelta, timezone
import tkinter as tk
from tkinter import messagebox, ttk

from otp_5totp import KEY_FILE, MALAYSIA, SHOPEE, FiveTotpClient, FiveTotpError
from otp_2ndline import KEY_FILE as SECONDLINE_KEY_FILE, SERVERS as SECONDLINE_SERVERS, SecondLineClient, \
    SecondLineError

# Các nguồn thuê sim: cùng giao diện client (balance, countries, price, rent, status, cancel...).
PROVIDERS = {
    "5totp": {"label": "5totp", "cls": FiveTotpClient, "key_file": KEY_FILE, "env": "FIVETOTP_API_KEY",
              "host": "5totp.com", "test_url": "https://5totp.com/stubs/handler_api.php"},
    "2ndline": {"label": "2ndLine", "cls": SecondLineClient, "key_file": SECONDLINE_KEY_FILE,
                "env": "SECONDLINE_API_KEY", "host": "2ndline.site",
                "test_url": "https://2ndline.site/api/v1/account"},
}
import netmode
from gpm.client import GPMClient, GPMError
from gpm.gpm_profile import place_window, running_profile_ports
import hotmail_web
import outlook_login
import shopee_signup
import ui_theme

# Các hàm gpm in thông báo tiếng Việt bằng print(); console Windows mặc định (cp1252) không in được
# nên print() ném UnicodeEncodeError giữa chừng. Chuyển sang UTF-8, ký tự lỗi thì thay thế.
for _stream in {sys.stdout, sys.stderr, sys.__stdout__, sys.__stderr__}:
    if _stream is not None and hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError):
            pass

SETTINGS_FILE = KEY_FILE.with_name("shopee_tool_settings.json")   # cạnh key: quốc gia, link, luồng…


def load_settings():
    try:
        return json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_settings(data):
    try:
        SETTINGS_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


# Lịch sử gắn email cho tài khoản Shopee + kho email (chỉ email, không mật khẩu) lấy từ tab Outlook.
EMAIL_HISTORY_FILE = KEY_FILE.with_name("shopee_email_history.json")


def load_email_history():
    try:
        data = json.loads(EMAIL_HISTORY_FILE.read_text(encoding="utf-8"))
        return {"pool": list(data.get("pool", [])), "history": list(data.get("history", [])),
                "used": list(data.get("used", []))}      # used: email đã dùng của lịch sử đã xoá
    except (OSError, ValueError, AttributeError):
        return {"pool": [], "history": [], "used": []}


def save_email_history(data):
    try:
        EMAIL_HISTORY_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


POLL_SECONDS = 5
ORDER_MINUTES = 20          # hạn mỗi đơn
CANCEL_WAIT_SECONDS = 180   # nguồn sim chặn hủy ~2 phút đầu (5totp), tự thử lại trong chừng này

STATUS_TEXT = {
    "waiting": "⏳ Chờ mã",
    "ok": "✅ Có mã",
    "retry": "🔁 Chờ mã mới",
    "cancelling": "… Đang hủy",
    "cancel": "✖ Đã hủy",
    "finished": "✔ Hoàn tất",
    "expired": "⌛ Hết hạn",
}
CLOSED = {"cancel", "finished", "expired"}


def parse_utc(text):
    try:
        return datetime.strptime(text, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


class OtpWindow(tk.Toplevel):
    def __init__(self, master, standalone=False):
        super().__init__(master)
        self.settings = load_settings()
        self.country = int(self.settings.get("country", MALAYSIA))
        self.country_name = self.settings.get("country_name", "Malaysia")
        self.country_list = []          # [{id, name, phone_code, cost, count}]
        self.phone_codes = {}           # id quốc gia -> mã quay số
        self.provider = self.settings.get("provider") if self.settings.get("provider") in PROVIDERS else "5totp"
        self.server = self.settings.get("server") or "server1"     # server của 2ndLine
        self.clients = {}           # provider -> client đã kết nối
        self.keys = {}              # provider -> key đang nhập
        mode = self.settings.get("net_mode")
        netmode.install(mode if mode in netmode.MODES else "auto")
        self._proxy_startup_error = None
        try:
            netmode.set_proxy(self.settings.get("api_proxy_kind") or "system",
                              self.settings.get("api_proxy", ""), self.settings.get("api_proxy_type") or "HTTP")
        except ValueError as error:
            netmode.set_proxy("system")
            self._proxy_startup_error = f"Proxy cho API đã lưu không dùng được ({error}), tạm theo Windows."
        self._update_title()
        self.geometry(f"{min(1160, self.winfo_screenwidth()-48)}x{min(860, self.winfo_screenheight()-100)}")
        self.minsize(820, 520)
        self.standalone = standalone

        self.orders = {}            # id -> dict
        self.events = queue.Queue()
        self.closed = False

        self.theme = ui_theme.Theme(self)
        self.sections = []          # (LabelFrame, tiêu đề cổ điển, tiêu đề hiện đại)
        self.hints = []             # (nhãn chú thích, biểu tượng ⓘ thay thế ở giao diện tối)
        self.balance_var_chip = tk.StringVar(value="Số dư: —")
        self.flow_rows_hidden = False
        self._last_log = ""
        self._build()
        self.apply_ui_mode(self.settings.get("ui_mode", "dark"), save=False)
        if self._proxy_startup_error:
            self.log(self._proxy_startup_error, "error")
        elif netmode.proxy_label() and self.api_proxy_kind_var.get() != "system":
            self.log(f"Proxy cho API thuê số: {netmode.proxy_label()}.")
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.after(100, self._drain_events)
        self.after(1000, self._tick)

        # Kết nối mọi nguồn đã có key (để theo dõi tiếp đơn của cả hai), nguồn đang chọn lên trước.
        for name in sorted(PROVIDERS, key=lambda n: n != self.provider):
            key = self._stored_key(name)
            self.keys[name] = key
            if key:
                self.on_connect(name)
        self.key_var.set(self.keys.get(self.provider, ""))
        threading.Thread(target=self._poll_loop, daemon=True).start()
        self.run_bg(lambda: GPMClient().list_groups(), self._show_groups, "Tải nhóm GPM")

    # ------------------------------------------------------------------ UI
    def _make_scroll_body(self):
        """Khung chứa toàn bộ giao diện, cuộn dọc khi cửa sổ thấp hơn nội dung."""
        self._min_content_width = 0
        canvas = tk.Canvas(self, highlightthickness=0, borderwidth=0)
        vsb = ttk.Scrollbar(self, orient=tk.VERTICAL, command=canvas.yview)
        canvas.configure(yscrollcommand=vsb.set)
        hsb = ttk.Scrollbar(self, orient=tk.HORIZONTAL, command=canvas.xview)
        canvas.configure(xscrollcommand=hsb.set)
        vsb.pack(side=tk.RIGHT, fill=tk.Y)
        canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        body = ttk.Frame(canvas)
        item = canvas.create_window(0, 0, window=body, anchor="nw")

        def relayout(_event=None):
            # Rộng theo canvas; cao = max(nội dung, canvas) để bảng đơn vẫn giãn khi cửa sổ lớn.
            width, height = canvas.winfo_width(), max(body.winfo_reqheight(), canvas.winfo_height())
            # Treeview ghi nhớ độ rộng sau khi giãn, không dùng nó làm kích thước tối thiểu.
            minimum = self._min_content_width
            if minimum > width:
                width = minimum
                if not hsb.winfo_manager():
                    hsb.pack(side=tk.BOTTOM, fill=tk.X, before=canvas)
            elif hsb.winfo_manager():
                hsb.pack_forget()
            canvas.itemconfigure(item, width=width, height=height)
            canvas.configure(scrollregion=(0, 0, width, height))
            if height <= canvas.winfo_height():
                canvas.yview_moveto(0)

        # Cập nhật cả khi nội dung đổi chiều cao nhưng canvas vẫn giữ kích thước cũ.
        body.bind("<Map>", relayout)
        self._relayout = relayout
        canvas.bind("<Configure>", relayout)
        body.bind("<Configure>", lambda e: self.after_idle(relayout))

        def on_wheel(event):
            # Widget tự cuộn được (bảng, ô văn bản, combobox...) thì để nó tự xử lý.
            if event.widget.winfo_class() in {"Treeview", "Text", "TCombobox", "TSpinbox", "Listbox"}:
                return
            if canvas.yview() == (0.0, 1.0):
                return
            canvas.yview_scroll(int(-event.delta / 120) or (-1 if event.delta > 0 else 1), "units")

        # Gắn vào bindtag của cửa sổ này: mọi widget con đều nhận, không ảnh hưởng cửa sổ khác.
        self.bind("<MouseWheel>", on_wheel, add="+")
        self._scroll_canvas = canvas
        return body

    def _section(self, parent, title, icon, key=None, summary=None):
        """LabelFrame của một nhóm chức năng; giao diện hiện đại thêm biểu tượng vào tiêu đề.
        Có `key` thì ở giao diện tối bấm tiêu đề để thu gọn / mở rộng; `summary()` hiện cạnh tiêu đề khi thu gọn."""
        frame = ttk.LabelFrame(parent, text=title)
        name, _, note = title.partition("  (")      # phần trong ngoặc -> chú thích khi rê chuột
        self.sections.append({"frame": frame, "title": title, "fancy": name, "note": note.rstrip(")"),
                              "key": key, "summary": summary, "head": None, "stash": None})
        return frame

    @staticmethod
    def _pack_opts(widget):
        return {("in_" if k == "in" else k): v for k, v in widget.pack_info().items()}

    def _section_text(self, sec):
        if not sec["key"]:
            return sec["fancy"]
        if sec["stash"] is None:
            return f"▾  {sec['fancy']}"
        extra = ui_theme.clean_text(sec["summary"]()) if sec["summary"] else ""
        return f"▸  {sec['fancy']}" + (f"   —   {extra}" if extra else "")

    def _set_collapsed(self, sec, collapse, save=True):
        """Thu gọn (ẩn mọi widget con, chỉ còn tiêu đề) hoặc mở rộng một nhóm."""
        frame = sec["frame"]
        if collapse and sec["stash"] is None:
            stash = [(w, "pack", self._pack_opts(w)) for w in frame.pack_slaves()]
            stash += [(w, "grid", {("in_" if k == "in" else k): v for k, v in w.grid_info().items()})
                      for w in frame.grid_slaves()]
            for w, manager, _ in stash:
                w.pack_forget() if manager == "pack" else w.grid_forget()
            sec["stash"] = stash
            # Khung rỗng không tự co lại: ép chiều cao nhỏ, bỏ viền để chỉ còn dòng tiêu đề.
            head = sec["head"]
            frame.configure(style="Collapsed.TLabelframe",
                            height=(head.winfo_reqheight() + 8) if head is not None else 1)
        elif not collapse and sec["stash"] is not None:
            for w, manager, opts in sec["stash"]:
                w.pack(**opts) if manager == "pack" else w.grid(**opts)
            sec["stash"] = None
            frame.configure(height=0, style="")
            self._update_selected()
        if sec["head"] is not None:
            sec["head"].configure(text=self._section_text(sec),
                                  style="Section.Collapsed.TLabel" if sec["stash"] is not None else "Section.TLabel")
            if sec["stash"] is not None:
                frame.configure(height=sec["head"].winfo_reqheight() + 8)
        self.after_idle(self._relayout)
        if save:
            self.settings["collapsed"] = sorted(x["key"] for x in self.sections if x["stash"] is not None)
            if self.flow_rows_hidden:
                self.settings["collapsed"].append("flow")
            save_settings(self.settings)

    def _is_collapsed(self, key):
        return any(sec["key"] == key and sec["stash"] is not None for sec in self.sections)

    def _set_flow_rows(self, hide, save=True):
        """Thu gọn / mở các hàng tuỳ chọn luồng, link, từ khoá trong nhóm Đăng ký (chỉ giao diện tối)."""
        self.after_idle(self._relayout)
        self.flow_rows_hidden = hide
        for row in self.flow_rows:
            if hide and row.winfo_manager():
                row._pack_opts = self._pack_opts(row)
                row.pack_forget()
            elif not hide and not row.winfo_manager() and hasattr(row, "_pack_opts"):
                row.pack(**dict(row._pack_opts, before=self.ptree.master))
        self.flow_toggle.configure(text=("▸  Tuỳ chọn luồng vào trang đăng ký, link, từ khoá Google…" if hide
                                         else "▾  Ẩn tuỳ chọn luồng / link / từ khoá"))
        if save:
            collapsed = [k for k in self.settings.get("collapsed", []) if k != "flow"]
            self.settings["collapsed"] = collapsed + (["flow"] if hide else [])
            save_settings(self.settings)

    def _hint(self, label, row):
        """Dòng chú thích: giao diện tối ẩn đi, thay bằng biểu tượng ⓘ cuối hàng `row` (rê chuột để xem)."""
        icon = ttk.Label(row, text="ⓘ", foreground="#06c", cursor="question_arrow")
        ui_theme.Tooltip(icon, lambda: label.cget("text"), self.theme)
        self.hints.append((label, icon))
        return label

    NET_CHIP = {"#080": "● Đã kết nối", "#c00": "● Lỗi kết nối", "#06c": "● Đang kiểm tra", "#666": "● Chưa kết nối"}

    def _update_net_chip(self):
        if hasattr(self, "chip_net"):
            text = self.NET_CHIP.get(self._net_color, "● Cảnh báo")
            self.chip_net.configure(text=text, foreground=self.theme.color(self._net_color)
                                    if self.theme.mode == "dark" else "")

    def _status(self, text):
        """Chữ trạng thái hiển thị: giao diện tối bỏ emoji cho gọn, màu do tag của bảng thể hiện."""
        return ui_theme.clean_text(text) if self.theme.mode == "dark" and text else text

    def _restripe(self, tree):
        """Giao diện tối: tô sọc dòng chẵn / lẻ (giữ các tag trạng thái khác)."""
        dark = self.theme.mode == "dark"
        for i, item in enumerate(tree.get_children()):
            tags = [t for t in tree.item(item, "tags") if t != "odd"]
            if dark and i % 2:
                tags.append("odd")
            tree.item(item, tags=tags)

    def _accent(self, button):
        """Đánh dấu nút chính (giao diện tối tô màu nhấn)."""
        self.theme.accent_buttons.add(button)
        return button

    def apply_ui_mode(self, mode, save=True):
        """Đổi giữa giao diện cổ điển và tối hiện đại, lưu lựa chọn vào cài đặt."""
        for widget, opts in self.content_layout:
            widget.pack_forget()
            widget.pack(**opts)
        self.theme.apply(mode)
        modern = self.theme.mode == "dark"
        self.ui_mode_var.set(ui_theme.MODES[self.theme.mode])
        if not modern:      # cổ điển: mở hết, bỏ tiêu đề bấm được, hiện lại các hàng tuỳ chọn
            for sec in self.sections:
                self._set_collapsed(sec, False, save=False)
                sec["frame"].configure(labelwidget="", text=sec["title"])
                sec["frame"].pack_configure(padx=8, pady=4)
            self._set_flow_rows(False, save=False)
            self.flow_toggle.pack_forget()
        for label, icon in self.hints:
            if modern and label.winfo_manager():
                info = label.pack_info()
                label._pack_opts = {("in_" if k == "in" else k): v for k, v in info.items()}
                siblings = label.master.pack_slaves()
                after = siblings[siblings.index(label) + 1:]
                if after:   # nhớ vị trí để hiện lại đúng chỗ
                    label._pack_opts["before"] = after[0]
                label.pack_forget()
                icon.pack(side=tk.LEFT, padx=(6, 0))
            elif not modern and not label.winfo_manager():
                icon.pack_forget()
                label.pack(**label._pack_opts)
        if modern:
            collapsed = set(self.settings.get("collapsed", ["flow"]))
            for sec in self.sections:
                frame = sec["frame"]
                frame.pack_configure(padx=12, pady=(8, 0))
                if sec["head"] is None:
                    sec["head"] = ttk.Label(frame, style="Section.TLabel", cursor="hand2" if sec["key"] else "")
                    if sec["key"]:
                        sec["head"].bind("<Button-1>", lambda e, x=sec: self._set_collapsed(x, x["stash"] is None))
                    if sec["note"]:
                        ui_theme.Tooltip(sec["head"], lambda x=sec: x["note"][:1].upper() + x["note"][1:],
                                         self.theme)
                frame.configure(labelwidget=sec["head"])
                if sec["key"]:
                    self._set_collapsed(sec, sec["key"] in collapsed, save=False)
                else:
                    sec["head"].configure(text=self._section_text(sec))
            if not self.flow_toggle.winfo_manager():
                self.flow_toggle.pack(anchor="w", padx=8, pady=(0, 2), before=self.flow_rows[0])
            self._set_flow_rows("flow" in collapsed, save=False)
        # Bảng profile: giao diện tối gộp thêm thông tin đơn thuê số (số, OTP, trạng thái đơn, còn lại, giá).
        if modern:
            self.ptree.configure(displaycolumns=("name", "phone", "code", "ostatus", "remain", "state", "cost",
                                                 "port"), height=8)
            widths = {"name": 170, "phone": 125, "code": 105, "ostatus": 100, "remain": 60, "state": 210,
                      "cost": 55, "port": 55}
            for col, head in (("phone", "Số"), ("state", "Trạng thái profile"), ("ostatus", "Đơn")):
                self.ptree.heading(col, text=head)
        else:
            self.ptree.configure(displaycolumns=("name", "port", "state", "phone", "code"), height=5)
            widths = {"name": 160, "port": 60, "state": 220, "phone": 120, "code": 90}
            for col, head in (("phone", "Số đã điền"), ("state", "Trạng thái")):
                self.ptree.heading(col, text=head)
        for col, width in widths.items():     # cột đã bị giãn ở giao diện kia: đặt lại độ rộng
            self.ptree.column(col, width=width)
        for col in ("phone", "code"):         # tối: nút ⧉ ở đầu ô nên canh trái
            self.ptree.column(col, anchor="w" if modern else "center")
            self.ptree.heading(col, anchor="w" if modern else "center")
        self.ptree.heading("name", anchor="w" if modern else "center")
        for chip in (self.chip_net, self.chip_balance):
            chip.pack_forget()
        if modern:
            self.chip_net.pack(side=tk.RIGHT, padx=(0, 16))
            self.chip_balance.pack(side=tk.RIGHT, padx=(0, 8))
            self._update_net_chip()
        c = self.theme.color
        for tree in (self.tree, self.ptree):
            classic_tree = not modern and tree is self.ptree     # bảng profile cổ điển: không tô màu
            tree.tag_configure("ok", background="" if modern or classic_tree else "#e3f7e3",
                               foreground=ui_theme.GREEN if modern else "")
            tree.tag_configure("closed", foreground="" if classic_tree else c("#888"))
            tree.tag_configure("odd", background=ui_theme.STRIPE if modern else "")
        for oid in self.orders:
            self._render(oid)
        for pid in self.profiles:
            self._render_profile(pid)
        for email, acc in self.outlook_accounts.items():
            self._outlook_set(email, acc["state"])
            if acc.get("web"):
                self._outlook_web_set(email, acc["web"])
        self._restripe(self.ptree)
        self._restripe(self.tree)
        self.tree.tag_configure("closed", foreground=c("#888"))
        self.log_box.tag_configure("error", foreground=c("#c00"))
        self.net_status.configure(fg=c(self._net_color))
        self._show_management(not modern)
        self._show_page(self.current_page)
        if save:
            self.settings["ui_mode"] = self.theme.mode
            save_settings(self.settings)

    def _show_management(self, expanded):
        self.after_idle(self._relayout)
        self.management_open = expanded
        for widget in self.management_controls:
            if expanded:
                widget.grid()
            else:
                widget.grid_remove()
        self.management_toggle.configure(text="Thu gọn" if expanded else "Quản lý profile…")
        if self.theme.mode == "dark":
            self.management_toggle.pack(side=tk.LEFT, padx=(12, 0))
        else:
            self.management_toggle.pack_forget()

    def _show_page(self, page):
        self.current_page = page
        dark = self.theme.mode == "dark"
        if dark:
            self.nav.pack(fill=tk.X, padx=18, pady=(0, 6), before=self._scroll_canvas)
        else:
            self.nav.pack_forget()
        for key, button in self.nav_buttons.items():
            button.configure(style="Active.Nav.TButton" if key == page else "Nav.TButton")
        for widget, opts in self.content_layout:
            widget.pack_forget()
            if dark and widget not in self.pages[page]:
                continue
            if dark:
                opts = dict(opts, padx=18, pady=(8, 6))
                if page == "profiles":
                    opts.update(fill=tk.BOTH, expand=True)
            widget.pack(**opts)
        self.profile_table.pack_configure(fill=tk.BOTH if dark else tk.X, expand=dark)
        self.ptree.pack_configure(fill=tk.BOTH if dark else tk.X)
        # Dành đủ chỗ cho thanh thao tác theo tỉ lệ hiển thị của Windows.
        base = {"profiles": 940, "orders": 1010, "settings": 1050, "outlook": 860, "email": 1000, "log": 480}
        self._min_content_width = round((base[page] if dark else 1080) * self.winfo_fpixels("1i") / 96)
        self._scroll_canvas.xview_moveto(0)
        self._scroll_canvas.yview_moveto(0)
        self.after_idle(self._relayout)

    def _build(self):
        pad = {"padx": 8, "pady": 4}


        # Thanh đầu: tên công cụ + chọn giao diện (cổ điển / tối hiện đại).
        header = ttk.Frame(self, style="Header.TFrame")
        header.pack(fill=tk.X, padx=18, pady=(16, 12))
        ttk.Label(header, text="Shopee OTP Tool", style="Header.TLabel").pack(side=tk.LEFT)
        self.ui_mode_var = tk.StringVar()
        mode_box = ttk.Combobox(header, textvariable=self.ui_mode_var, state="readonly", width=19,
                                values=list(ui_theme.MODES.values()))
        mode_box.pack(side=tk.RIGHT)
        mode_box.bind("<<ComboboxSelected>>", lambda e: self.apply_ui_mode(
            next(k for k, v in ui_theme.MODES.items() if v == self.ui_mode_var.get())))
        ttk.Label(header, text="Giao diện:", style="Sub.TLabel").pack(side=tk.RIGHT, padx=(0, 6))
        # Giao diện tối: thẻ trạng thái (số dư, kết nối) trên thanh đầu, luôn nhìn thấy.
        self.chip_balance = ttk.Label(header, textvariable=self.balance_var_chip, style="Sub.Chip.TLabel")
        self.chip_net = ttk.Label(header, style="Sub.Chip.TLabel")

        self.nav = ttk.Frame(self, style="Nav.TFrame")
        self.current_page = "profiles"
        self.nav_buttons = {}
        for key, title in (("profiles", "Profile GPM"), ("orders", "Thuê số & đơn hàng"),
                           ("settings", "Nguồn SIM & kết nối"), ("outlook", "Outlook"), ("email", "Gắn email Shopee"), ("log", "Nhật ký")):
            button = ttk.Button(self.nav, text=title, command=lambda k=key: self._show_page(k))
            button.pack(side=tk.LEFT, padx=(0, 6))
            self.nav_buttons[key] = button
        body = self._make_scroll_body()
        f1 = self._section(body, "Nguồn sim", "🔑", "source",
                           lambda: f"{PROVIDERS[self.provider]['label']} · {self.balance_var.get()}")
        f1.pack(fill=tk.X, **pad)
        ttk.Label(f1, text="Nguồn:").pack(side=tk.LEFT, padx=(6, 4), pady=6)
        self.provider_var = tk.StringVar(value=PROVIDERS[self.provider]["label"])
        self.provider_box = ttk.Combobox(f1, textvariable=self.provider_var, state="readonly", width=10,
                                         values=[v["label"] for v in PROVIDERS.values()])
        self.provider_box.pack(side=tk.LEFT, padx=(0, 10))
        self.provider_box.bind("<<ComboboxSelected>>", lambda e: self.on_provider())
        ttk.Label(f1, text="Server:").pack(side=tk.LEFT)
        self.server_var = tk.StringVar(value=self.server)
        self.server_box = ttk.Combobox(f1, textvariable=self.server_var, width=9, values=SECONDLINE_SERVERS)
        self.server_box.pack(side=tk.LEFT, padx=(4, 10))
        self.server_box.bind("<<ComboboxSelected>>", lambda e: self.on_server())
        self.server_box.bind("<Return>", lambda e: self.on_server())
        self._sync_server_box()
        ttk.Label(f1, text="API key:").pack(side=tk.LEFT, padx=(0, 4))
        self.key_var = tk.StringVar()
        self.key_entry = ttk.Entry(f1, textvariable=self.key_var, width=46, show="•")
        self.key_entry.pack(side=tk.LEFT)
        self.show_key = tk.BooleanVar(value=False)
        ttk.Checkbutton(f1, text="Hiện", variable=self.show_key,
                        command=lambda: self.key_entry.configure(show="" if self.show_key.get() else "•")
                        ).pack(side=tk.LEFT, padx=4)
        self._accent(ttk.Button(f1, text="Kết nối", command=self.on_connect)).pack(side=tk.LEFT, padx=2)
        ttk.Button(f1, text="Lưu key", command=self.on_save_key).pack(side=tk.LEFT, padx=2)
        self.balance_var = tk.StringVar(value="Số dư: —")
        self.balance_var.trace_add("write", lambda *_: self.balance_var_chip.set(
            f"{PROVIDERS[self.provider]['label']}  ·  {self.balance_var.get()}"))
        ttk.Label(f1, textvariable=self.balance_var, font=("Segoe UI", 10, "bold")).pack(side=tk.RIGHT, padx=8)

        fnet_box = self._section(body, "Kết nối mạng tới API thuê số", "🌐", "net",
                                 lambda: self.net_status_var.get())
        fnet_box.pack(fill=tk.X, **pad)
        fnet = ttk.Frame(fnet_box)
        fnet.pack(fill=tk.X)
        prow = ttk.Frame(fnet_box)
        prow.pack(fill=tk.X, pady=(0, 4))
        ttk.Label(prow, text="Proxy cho API:").pack(side=tk.LEFT, padx=(6, 4))
        self.api_proxy_kind_var = tk.StringVar(value=self.settings.get("api_proxy_kind", "system")
                                               if self.settings.get("api_proxy_kind") in netmode.PROXY_KINDS
                                               else "system")
        for value, text in netmode.PROXY_KINDS.items():
            ttk.Radiobutton(prow, text=text, value=value, variable=self.api_proxy_kind_var,
                            command=self._sync_api_proxy_widgets).pack(side=tk.LEFT, padx=(0, 6))
        self.api_proxy_type_var = tk.StringVar(value=self.settings.get("api_proxy_type") or "HTTP")
        self.api_proxy_type_box = ttk.Combobox(prow, textvariable=self.api_proxy_type_var, state="readonly",
                                               width=8, values=netmode.PROXY_TYPES)
        self.api_proxy_type_box.pack(side=tk.LEFT, padx=(4, 4))
        self.api_proxy_var = tk.StringVar(value=self.settings.get("api_proxy", ""))
        self.api_proxy_entry = ttk.Entry(prow, textvariable=self.api_proxy_var, width=42)
        self.api_proxy_entry.pack(side=tk.LEFT, padx=(0, 4))
        self.api_proxy_entry.bind("<Return>", lambda e: self.on_api_proxy())
        ttk.Button(prow, text="✔ Áp dụng proxy", command=self.on_api_proxy).pack(side=tk.LEFT, padx=(0, 6))
        self._hint(ttk.Label(prow, text="host:port hoặc host:port:user:pass", foreground="#777"), prow).pack(
            side=tk.LEFT)
        self._sync_api_proxy_widgets(apply=False)
        ttk.Label(fnet, text="Gọi API qua:").pack(side=tk.LEFT, padx=(6, 4), pady=4)
        self.net_mode_var = tk.StringVar(value=netmode.get_mode())
        for value, text in netmode.MODES.items():
            ttk.Radiobutton(fnet, text=text, value=value, variable=self.net_mode_var,
                            command=self.on_net_mode).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(fnet, text="🔌 Kiểm tra kết nối", command=self.on_net_check).pack(side=tk.LEFT, padx=(6, 8))
        self.net_status_var = tk.StringVar(value="⚪ Chưa kết nối")
        self._net_color = "#666"
        self.net_status = tk.Label(fnet, textvariable=self.net_status_var, anchor="w", fg="#666",
                                   font=("Segoe UI", 9, "bold"))
        self.net_status.pack(side=tk.LEFT, fill=tk.X, expand=True)

        f2 = self._section(body, "Thuê số Shopee", "📱", "rent",
                           lambda: f"{self.country_name} · {self.price_var.get()}")
        f2.pack(fill=tk.X, **pad)
        crow = ttk.Frame(f2)
        crow.grid(row=0, column=0, columnspan=6, sticky="w", padx=6, pady=(6, 2))
        ttk.Label(crow, text="Quốc gia:").pack(side=tk.LEFT)
        self.country_var = tk.StringVar(value=self.country_name)
        self.country_box = ttk.Combobox(crow, textvariable=self.country_var, width=46, state="readonly")
        self.country_box.pack(side=tk.LEFT, padx=(4, 12))
        self.country_box.bind("<<ComboboxSelected>>", lambda e: self.on_country())
        self.price_var = tk.StringVar(value="Giá: —")
        ttk.Label(crow, textvariable=self.price_var).pack(side=tk.LEFT)
        prow = ttk.Frame(f2)
        prow.grid(row=1, column=0, columnspan=6, sticky="w", padx=6, pady=6)
        self.tiers = []                 # [(giá str, số lượng)] từ getPricesV2
        ttk.Label(prow, text="Giá min (USD):").pack(side=tk.LEFT)
        self.min_price_var = tk.StringVar()
        self.min_price_box = ttk.Combobox(prow, textvariable=self.min_price_var, width=20)
        self.min_price_box.pack(side=tk.LEFT, padx=(4, 12))
        ttk.Label(prow, text="Giá max (USD):").pack(side=tk.LEFT)
        self.max_price_var = tk.StringVar()
        self.max_price_box = ttk.Combobox(prow, textvariable=self.max_price_var, width=20)
        self.max_price_box.pack(side=tk.LEFT, padx=(4, 0))
        ttk.Button(prow, text="✕", width=3, command=lambda: (self.min_price_var.set(""), self.max_price_var.set(""))
                   ).pack(side=tk.LEFT, padx=(4, 16))
        ttk.Label(prow, text="Số lượng:").pack(side=tk.LEFT)
        self.qty_var = tk.IntVar(value=1)
        ttk.Spinbox(prow, from_=1, to=20, textvariable=self.qty_var, width=5).pack(side=tk.LEFT, padx=(4, 0))
        self.rent_btn = self._accent(ttk.Button(prow, text="📱 Thuê số", command=self.on_rent))
        self.rent_btn.pack(side=tk.LEFT, padx=(16, 4))
        ttk.Button(prow, text="↻ Làm mới", command=self.on_refresh).pack(side=tk.LEFT, padx=4)
        self.range_var = tk.StringVar(value="Để trống min/max = không giới hạn (max trống: lấy mức rẻ nhất có thể). "
                                            "Áp dụng cho cả nút Thuê số và Điền số.")
        ttk.Label(f2, textvariable=self.range_var, foreground="#666").grid(
            row=2, column=0, columnspan=6, sticky="w", padx=6, pady=(0, 6))
        for var in (self.min_price_var, self.max_price_var):
            var.trace_add("write", lambda *_: self._update_range_info())

        fg = self._section(body, "Đăng ký Shopee trên profile GPM  (captcha bạn tự giải trong trình duyệt)", "🧩")
        fg.pack(fill=tk.X, **pad)
        top = ttk.Frame(fg)
        top.pack(fill=tk.X, padx=6, pady=(4, 2))
        ttk.Label(top, text="Nhóm:").pack(side=tk.LEFT)
        self.group_var = tk.StringVar()
        self.group_box = ttk.Combobox(top, textvariable=self.group_var, width=18, state="readonly")
        self.group_box.pack(side=tk.LEFT, padx=(4, 10))
        ttk.Label(top, text="Tên đầu:").pack(side=tk.LEFT)
        self.pname_var = tk.StringVar(value="shopee_my")
        ttk.Entry(top, textvariable=self.pname_var, width=14).pack(side=tk.LEFT, padx=(4, 10))
        ttk.Label(top, text="Số profile:").pack(side=tk.LEFT)
        self.pcount_var = tk.IntVar(value=4)
        ttk.Spinbox(top, from_=1, to=12, textvariable=self.pcount_var, width=4,
                    command=self._update_proxy_info).pack(side=tk.LEFT, padx=(4, 10))
        identity = top
        top = ttk.Frame(fg)
        top.pack(fill=tk.X, padx=6, pady=(4, 6))
        ttk.Label(top, text="Proxy:").pack(side=tk.LEFT)
        self.proxy_mode_var = tk.StringVar(value=self.settings.get("proxy_mode", "shared"))
        ttk.Radiobutton(top, text="Dùng chung", value="shared", variable=self.proxy_mode_var,
                        command=self._sync_proxy_mode).pack(side=tk.LEFT, padx=(4, 0))
        ttk.Radiobutton(top, text="Riêng từng profile", value="each", variable=self.proxy_mode_var,
                        command=self._sync_proxy_mode).pack(side=tk.LEFT, padx=(4, 6))
        self.proxy_var = tk.StringVar(value=self.settings.get("proxy", ""))
        self.proxy_entry = ttk.Entry(top, textvariable=self.proxy_var, width=26)
        self.proxy_entry.pack(side=tk.LEFT, padx=(0, 10))
        self.create_btn = self._accent(ttk.Button(identity, text="🆕 Tạo & mở profile", command=self.on_create_profiles))
        self.create_btn.pack(side=tk.RIGHT)

        # Proxy riêng: mỗi dòng một proxy, dòng 1 cho profile 1, dòng 2 cho profile 2...
        self.proxy_frame = ttk.Frame(fg)
        self.proxy_info_var = tk.StringVar()
        ttk.Label(self.proxy_frame, textvariable=self.proxy_info_var, foreground="#555").pack(anchor="w")
        box = ttk.Frame(self.proxy_frame)
        box.pack(fill=tk.X)
        self.proxy_text = tk.Text(box, height=6, width=60, font=("Consolas", 9), wrap="none")
        proxy_sb = ttk.Scrollbar(box, orient=tk.VERTICAL, command=self.proxy_text.yview)
        self.proxy_text.configure(yscrollcommand=proxy_sb.set)
        self.proxy_text.pack(side=tk.LEFT, fill=tk.X, expand=True)
        proxy_sb.pack(side=tk.LEFT, fill=tk.Y)
        self.proxy_text.insert("1.0", self.settings.get("proxy_list", ""))
        self.proxy_text.bind("<KeyRelease>", lambda e: self._update_proxy_info())
        self.pcount_var.trace_add("write", lambda *_: self._update_proxy_info())
        self._proxy_anchor = top
        self._sync_proxy_mode()

        flow_row = ttk.Frame(fg)
        flow_row.pack(fill=tk.X, padx=6, pady=(0, 2))
        ttk.Label(flow_row, text="Luồng vào trang đăng ký:").pack(side=tk.LEFT)
        self.flow_var = tk.StringVar(value=self.settings.get("flow", "google"))
        for value, text in shopee_signup.FLOWS.items():
            ttk.Radiobutton(flow_row, text=text, value=value, variable=self.flow_var).pack(side=tk.LEFT, padx=(6, 0))
        ttk.Button(flow_row, text="▶ Chạy luồng đã chọn", command=lambda: self.on_step("flow")).pack(
            side=tk.LEFT, padx=(12, 4))
        self.autonav_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(flow_row, text="Tự chạy luồng khi mở profile", variable=self.autonav_var).pack(
            side=tk.LEFT, padx=8)

        link_row = ttk.Frame(fg)
        link_row.pack(fill=tk.X, padx=6, pady=(0, 2))
        ttk.Label(link_row, text="Link vào thẳng:").pack(side=tk.LEFT)
        self.link_var = tk.StringVar(value=self.settings.get("signup_url") or shopee_signup.SIGNUP_URL)
        ttk.Entry(link_row, textvariable=self.link_var, width=78).pack(side=tk.LEFT, padx=(4, 4), fill=tk.X, expand=True)
        ttk.Button(link_row, text="↺ Mặc định", command=lambda: self.link_var.set(shopee_signup.SIGNUP_URL)).pack(
            side=tk.LEFT)
        self._hint(ttk.Label(fg, text="Luồng Google sẽ bấm kết quả cùng tên miền với link này (vd shopee.com.my).",
                             foreground="#555"), link_row).pack(anchor="w", padx=8)

        steps = ttk.Frame(fg)
        steps.pack(fill=tk.X, padx=6, pady=(0, 4))
        ttk.Label(steps, text="Từ khoá Google:").pack(side=tk.LEFT)
        self.query_var = tk.StringVar(value=self.settings.get("query") or shopee_signup.DEFAULT_QUERY)
        ttk.Entry(steps, textvariable=self.query_var, width=16).pack(side=tk.LEFT, padx=(4, 8))
        for text, step in (("① Tìm Google", "google"), ("② Vào Shopee", "shopee"),
                           ("③ Bấm Sign Up", "signup"), ("⇢ Vào thẳng link đăng ký", "direct")):
            ttk.Button(steps, text=text, command=lambda st=step: self.on_step(st)).pack(side=tk.LEFT, padx=(0, 4))
        self._hint(ttk.Label(fg, text="Các bước áp dụng cho profile đang chọn (không chọn = tất cả). "
                                      "Gặp captcha Google/Shopee app sẽ chờ bạn tự giải rồi chạy tiếp.",
                             foreground="#555"), steps).pack(anchor="w", padx=8)

        self.flow_rows = [flow_row, link_row, steps]
        self.flow_toggle = ttk.Label(fg, foreground="#06c", cursor="hand2")
        self.flow_toggle.bind("<Button-1>", lambda e: self._set_flow_rows(not self.flow_rows_hidden))

        mid = ttk.Frame(fg)
        mid.pack(fill=tk.X, padx=6, pady=2)
        pcols = ("name", "port", "state", "phone", "code", "ostatus", "remain", "cost")
        pheads = ("Profile", "CDP", "Trạng thái", "Số đã điền", "Mã OTP", "Đơn", "Còn lại", "Giá")
        pwidths = (160, 60, 220, 120, 90, 100, 60, 60)
        self.ptree = ttk.Treeview(mid, columns=pcols, show="headings", height=5, selectmode="extended")
        self._enable_drag_select(self.ptree)
        self.ptree.bind("<Control-c>", self.on_copy_profile_names)
        self.ptree.bind("<Button-3>", self._profile_popup)
        self.ptree.bind("<Delete>", lambda e: self.on_delete_selected())
        for col, head, width in zip(pcols, pheads, pwidths):
            self.ptree.heading(col, text=head)
            self.ptree.column(col, width=width, anchor="w" if col in {"name", "state"} else "center")
        self.ptree.configure(displaycolumns=pcols[:5])
        self.ptree.bind("<<TreeviewSelect>>", lambda e: self._on_profile_select(), add="+")
        self.ptree.bind("<ButtonRelease-1>", self._on_profile_cell_click, add="+")
        self.ptree.bind("<Motion>", self._on_profile_hover, add="+")
        self.ptree.bind("<Leave>", lambda e: self.ptree.configure(cursor=""), add="+")
        psb = ttk.Scrollbar(mid, orient=tk.VERTICAL, command=self.ptree.yview)
        self.ptree.configure(yscrollcommand=psb.set)
        self.ptree.pack(side=tk.LEFT, fill=tk.X, expand=True)
        psb.pack(side=tk.LEFT, fill=tk.Y)

        # Nút thao tác với bảng profile, chia theo nhóm cho dễ tìm.
        bot = ttk.Frame(fg)
        bot.pack(fill=tk.X, padx=6, pady=(2, 6))
        self.autofill_var = tk.BooleanVar(value=True)
        self.email_info_var = tk.StringVar()      # "Kho: N email · còn dùng được: M" (cập nhật ở mục Gắn email)
        self.autoemail_var = tk.BooleanVar(value=self.settings.get("auto_email", False))
        self.autoemailotp_var = tk.BooleanVar(value=self.settings.get("auto_email_otp", False))
        self.autoemailotpweb_var = tk.BooleanVar(value=self.settings.get("auto_email_otp_web", False))
        self.outlook_lock = threading.Lock()     # mỗi lúc chỉ 1 tác vụ điều khiển ứng dụng Outlook
        self.email_otp_pending = {}              # profile_id -> thông tin chờ OTP email
        self.email_otp_mutex = threading.Lock()
        self.email_otp_worker = False
        self.topmost_var = tk.BooleanVar(value=False)
        groups = (
            ("Điền:", (("📱 Điền số cho TẤT CẢ", self.on_fill_all),
                       ("📱 Điền số profile đã chọn", self.on_fill_selected),
                       ("🔢 Điền mã OTP", self.on_fill_otp)),
             lambda row: ttk.Checkbutton(row, text="Tự điền OTP khi có mã", variable=self.autofill_var)),
            ("Hoàn tất:", (("✅ Next + mật khẩu + Sign Up", self.on_finish_selected),),
             self._make_finish_box),
            ("Gắn email:", (("📧 Gắn email cho profile đã chọn", self.on_add_email_selected),
                            ("🔑 Điền OTP email (Outlook)", self.on_email_otp_selected),
                            ("🌐 Điền OTP email (mail web)", self.on_email_otp_web_selected),
                            ("📜 Xem lịch sử email", lambda: self._show_page("email"))),
             self._make_auto_email_box),
            ("Copy:", (("📋 Copy SĐT", lambda: self.on_copy_profile_field("phone_local")),
                       ("📋 Copy OTP", lambda: self.on_copy_profile_field("code")),
                       ("📋 Copy profile", self.on_copy_profile_names)),
             lambda row: ttk.Label(row, text="áp dụng cho profile đang chọn (Ctrl/Shift để chọn nhiều)",
                                   foreground="#777")),
            ("Bảng:", (("↻ Nạp profile đang mở", self.on_load_running),
                       ("▦ Xếp lại cửa sổ", self.on_arrange),
                       ("📋 Copy tên profile", self.on_copy_profile_names),
                       ("🧹 Bỏ khỏi bảng (giữ profile)", self.on_clear_profiles)),
             lambda row: ttk.Checkbutton(row, text="📌 Ghim trên cùng", variable=self.topmost_var,
                                         command=lambda: self.attributes("-topmost", self.topmost_var.get()))),
            ("Đóng / xoá:", (("⏹ Đóng profile trong bảng", self.on_close_profiles),
                             ("🗑 Xoá profile đã chọn", self.on_delete_selected),
                             ("🗑 Xoá TẤT CẢ trong bảng", self.on_delete_profiles)),
             None),
            ("Nhóm:", (("📂 Chuyển nhóm profile đã chọn", self.on_move_group),),
             lambda row: self._make_move_group_box(row)),
        )
        for r, (title, buttons, extra) in enumerate(groups):
            ttk.Label(bot, text=title, foreground="#555").grid(row=r, column=0, sticky="w", padx=(0, 6), pady=2)
            row = ttk.Frame(bot)
            row.grid(row=r, column=1, sticky="w", pady=2)
            for text, cmd in buttons:
                button = ttk.Button(row, text=text, command=cmd)
                if text.startswith("📱 Điền số cho"):
                    self._accent(button)
                button.pack(side=tk.LEFT, padx=(0, 4))
            if extra:
                extra(row).pack(side=tk.LEFT, padx=(8, 0))
        # Hàng "Điền", "Hoàn tất", "Gắn email" và "Copy" luôn hiện; các hàng quản lý còn lại thu gọn được ở giao diện tối.
        self.management_controls = [w for w in bot.grid_slaves() if int(w.grid_info()["row"]) > 3]
        self.management_toggle = ttk.Button(bot.grid_slaves(row=0, column=1)[0],
                                            command=lambda: self._show_management(not self.management_open))
        self.profiles = {}          # profile_id -> {"id","name","port","state","order_id","slot"}
        self.groups = {}

        fsel = self._section(body, "Đơn đang chọn", "🎯", "selected",
                             lambda: f"{self.sel_phone_var.get()} · OTP {self.sel_code_var.get()}")
        fsel.pack(fill=tk.X, **pad)
        big = ("Consolas", 18, "bold")
        self.sel_phone_var = tk.StringVar(value="—")
        self.sel_code_var = tk.StringVar(value="—")
        self.sel_info_var = tk.StringVar(value="Chọn một đơn trong bảng.")
        ttk.Label(fsel, text="Số:").grid(row=0, column=0, sticky="w", padx=(8, 4), pady=6)
        ttk.Label(fsel, textvariable=self.sel_phone_var, font=big, width=13).grid(row=0, column=1, sticky="w")
        ttk.Button(fsel, text="📋 Copy số", command=lambda: self.on_copy("phone_local")).grid(
            row=0, column=2, padx=(4, 24), ipady=4)
        ttk.Label(fsel, text="Mã OTP:").grid(row=0, column=3, sticky="w", padx=(0, 4))
        ttk.Label(fsel, textvariable=self.sel_code_var, font=big, foreground="#0a7a0a", width=9).grid(
            row=0, column=4, sticky="w")
        ttk.Button(fsel, text="📋 Copy mã", command=lambda: self.on_copy("code")).grid(
            row=0, column=5, padx=(4, 24), ipady=4)
        # Profile gắn với đơn: chỉ hiện khi đơn đang chọn đã điền vào một profile.
        self.sel_profile_var = tk.StringVar(value="")
        self.sel_profile_widgets = (
            (ttk.Label(fsel, text="Profile:"), {"row": 0, "column": 6, "sticky": "w", "padx": (0, 4)}),
            (ttk.Label(fsel, textvariable=self.sel_profile_var, font=("Consolas", 12, "bold")),
             {"row": 0, "column": 7, "sticky": "w"}),
            (ttk.Button(fsel, text="📋 Copy tên profile", command=lambda: self.on_copy("profile")),
             {"row": 0, "column": 8, "padx": 4, "ipady": 4}),
        )
        ttk.Label(fsel, textvariable=self.sel_info_var, foreground="#555").grid(
            row=1, column=0, columnspan=9, sticky="w", padx=8, pady=(0, 6))

        f3 = self._section(body, "Đơn thuê số  (bấm vào ô Số hoặc Mã OTP để copy nhanh)", "📋")
        f3.pack(fill=tk.BOTH, expand=True, **pad)
        cols = ("phone_local", "phone", "code", "status", "remain", "cost", "profile", "id")
        heads = ("Số (điền Shopee)", "Số quốc tế", "Mã OTP", "Trạng thái", "Còn lại", "Giá", "Profile", "Mã đơn")
        widths = (120, 120, 90, 110, 60, 60, 130, 200)
        self.tree = ttk.Treeview(f3, columns=cols, show="headings", selectmode="extended")
        for col, head, width in zip(cols, heads, widths):
            self.tree.heading(col, text=head)
            self.tree.column(col, width=width, anchor="w" if col in {"id"} else "center")
        self.tree.tag_configure("ok", background="#e3f7e3")
        self.tree.tag_configure("closed", foreground="#888")
        sb = ttk.Scrollbar(f3, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(6, 0), pady=6)
        sb.pack(side=tk.LEFT, fill=tk.Y, pady=6)
        self.tree.bind("<Double-1>", self._on_double_click)
        self.tree.bind("<<TreeviewSelect>>", lambda e: self._update_selected())
        self._enable_drag_select(self.tree)
        self.tree.bind("<ButtonRelease-1>", self._on_cell_click, add="+")
        self.tree.bind("<Button-3>", self._popup)

        self.menu = tk.Menu(self, tearoff=0)
        self.menu.add_command(label="Copy số (bỏ 60)", command=lambda: self.on_copy("phone_local"))
        self.menu.add_command(label="Copy số quốc tế", command=lambda: self.on_copy("phone"))
        self.menu.add_command(label="Copy mã OTP", command=lambda: self.on_copy("code"))
        self.menu.add_command(label="Copy tên profile", command=lambda: self.on_copy("profile"))
        self.menu.add_separator()
        self.menu.add_command(label="Xin mã mới", command=self.on_retry)
        self.menu.add_command(label="Hoàn tất đơn", command=self.on_finish)
        self.menu.add_command(label="Hủy đơn (hoàn tiền)", command=self.on_cancel)
        self.menu.add_command(label="Hủy TẤT CẢ số chưa có mã", command=self.on_cancel_all)

        brow = ttk.Frame(body)
        brow.pack(fill=tk.X, padx=8)
        for text, cmd in (("Copy số", lambda: self.on_copy("phone_local")),
                          ("Copy mã", lambda: self.on_copy("code")),
                          ("🔁 Xin mã mới", self.on_retry),
                          ("✔ Hoàn tất", self.on_finish),
                          ("✖ Hủy (hoàn tiền)", self.on_cancel),
                          ("✖✖ Hủy tất cả số chưa có mã", self.on_cancel_all),
                          ("Ẩn đơn đã đóng", self.on_clear_closed)):
            ttk.Button(brow, text=text, command=cmd).pack(side=tk.LEFT, padx=(0, 4), pady=2)

        fout = self._build_outlook(body, pad)
        femail = self._build_email_history(body, pad)

        flog = self._section(body, "Nhật ký", "📝", "log", lambda: self._last_log)
        flog.pack(fill=tk.X, **pad)
        log_wrap = ttk.Frame(flog)
        log_wrap.pack(fill=tk.X, padx=6, pady=6)
        self.log_box = tk.Text(log_wrap, height=7, wrap="word", font=("Consolas", 9), state="disabled")
        log_sb = ttk.Scrollbar(log_wrap, orient=tk.VERTICAL, command=self.log_box.yview)
        self.log_box.configure(yscrollcommand=log_sb.set)
        self.log_box.pack(side=tk.LEFT, fill=tk.X, expand=True)
        log_sb.pack(side=tk.LEFT, fill=tk.Y)
        self.log_box.tag_configure("error", foreground="#c00")

        self.profile_table = mid
        self.pages = {"profiles": (fg,), "orders": (f2, fsel, f3, brow),
                      "settings": (f1, fnet_box), "outlook": (fout,), "email": (femail,), "log": (flog,)}
        self.content_layout = [(w, self._pack_opts(w)) for w in body.pack_slaves()]

    # ------------------------------------------------------------ Outlook
    def _build_outlook(self, body, pad):
        """Tự thêm tài khoản Hotmail/Outlook vào ứng dụng Outlook mới (olk.exe), từng tài khoản một."""
        fout = self._section(body, "Đăng nhập Outlook  (thêm tài khoản vào ứng dụng Outlook mới trên Windows)",
                             "✉", "outlook", lambda: self.outlook_summary)
        fout.pack(fill=tk.X, **pad)
        self.outlook_summary = ""
        self.outlook_accounts = {}      # email -> {"password", "state"}
        self.outlook_running = False
        self.outlook_stop = threading.Event()

        top = ttk.Frame(fout)
        top.pack(fill=tk.X, padx=6, pady=(6, 2))
        ttk.Label(top, text="Dán tài khoản, mỗi dòng: email  mật khẩu  [mail xác thực]  "
                            "(Tab hoặc | ngăn cách; cột 3 = mail nhận mã OTP, có thể bỏ trống)").pack(side=tk.LEFT)
        box = ttk.Frame(fout)
        box.pack(fill=tk.X, padx=6)
        self.outlook_text = tk.Text(box, height=5, width=60, font=("Consolas", 9), wrap="none")
        osb = ttk.Scrollbar(box, orient=tk.VERTICAL, command=self.outlook_text.yview)
        self.outlook_text.configure(yscrollcommand=osb.set)
        self.outlook_text.pack(side=tk.LEFT, fill=tk.X, expand=True)
        osb.pack(side=tk.LEFT, fill=tk.Y)

        row = ttk.Frame(fout)
        row.pack(fill=tk.X, padx=6, pady=4)
        self.outlook_add_btn = ttk.Button(row, text="➕ Thêm vào bảng", command=self.on_outlook_add)
        self.outlook_add_btn.pack(side=tk.LEFT, padx=(0, 4))
        self.outlook_run_btn = self._accent(ttk.Button(row, text="▶ Đăng nhập các tài khoản chưa xong",
                                                       command=self.on_outlook_run))
        self.outlook_run_btn.pack(side=tk.LEFT, padx=(0, 4))
        self.outlook_stop_btn = ttk.Button(row, text="⏹ Dừng sau tài khoản này", command=self.on_outlook_stop,
                                           state="disabled")
        self.outlook_stop_btn.pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(row, text="🗑 Xoá dòng đã chọn", command=self.on_outlook_remove).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(row, text="📦 Chuyển vào kho gắn email", command=self.on_outlook_to_pool).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(row, text="📋 Copy email", command=self.on_outlook_copy).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Label(row, text="Chờ tối đa (giây):").pack(side=tk.LEFT, padx=(10, 4))
        self.outlook_timeout_var = tk.IntVar(value=int(self.settings.get("outlook_timeout", 180)))
        ttk.Spinbox(row, from_=60, to=900, increment=30, width=5, textvariable=self.outlook_timeout_var).pack(side=tk.LEFT)

        self._hint(ttk.Label(fout, foreground="#555", wraplength=1000, justify="left",
                             text="Đang chạy thì đừng dùng chuột / bàn phím: cửa sổ đăng nhập Microsoft phải được bấm "
                                  "và gõ trực tiếp. Microsoft đòi mã / captcha thì bạn tự làm trong cửa sổ đó, "
                                  "tool chờ rồi chạy tiếp. Mật khẩu chỉ giữ trong bộ nhớ, không lưu ra file."),
                   row).pack(anchor="w", padx=8)

        mid = ttk.Frame(fout)
        mid.pack(fill=tk.X, padx=6, pady=(2, 6))
        self.otree = ttk.Treeview(mid, columns=("email", "state", "web"), show="headings", height=6,
                                  selectmode="extended")
        self.otree.heading("email", text="Email")
        self.otree.heading("state", text="Ứng dụng Outlook")
        self.otree.heading("web", text="Web (GPM Hotmail)")
        self.otree.column("email", width=260, anchor="w")
        self.otree.column("state", width=300, anchor="w")
        self.otree.column("web", width=300, anchor="w")
        self.otree.bind("<Delete>", lambda e: self.on_outlook_remove())
        self.otree.bind("<Control-c>", lambda e: self.on_outlook_copy())
        self.otree.bind("<Control-a>",
                        lambda e: (self.otree.selection_set(self.otree.get_children()), "break")[1])
        self._enable_drag_select(self.otree)
        otsb = ttk.Scrollbar(mid, orient=tk.VERTICAL, command=self.otree.yview)
        self.otree.configure(yscrollcommand=otsb.set)
        self.otree.pack(side=tk.LEFT, fill=tk.X, expand=True)
        otsb.pack(side=tk.LEFT, fill=tk.Y)
        self._build_outlook_web(fout)
        return fout

    # ------------------------------------------------------------ đăng nhập web trên GPM "Hotmail"
    def _build_outlook_web(self, fout):
        """Đăng nhập nhiều mail trên web trong profile GPM "Hotmail", mỗi mail một cửa sổ phiên riêng,
        tất cả nằm trên màn hình ảo "Hotmail"."""
        self.web_running = False
        self.web_stop = threading.Event()
        self.web_tool_moved = False
        ttk.Separator(fout).pack(fill=tk.X, padx=6, pady=(2, 4))
        row = ttk.Frame(fout)
        row.pack(fill=tk.X, padx=6, pady=(0, 2))
        ttk.Label(row, text="Web:").pack(side=tk.LEFT, padx=(0, 4))
        self.web_run_btn = self._accent(ttk.Button(row, text="🌐 Đăng nhập web (GPM Hotmail)",
                                                   command=self.on_web_login))
        self.web_run_btn.pack(side=tk.LEFT, padx=(0, 4))
        self.web_stop_btn = ttk.Button(row, text="⏹ Dừng", command=self.on_web_stop, state="disabled")
        self.web_stop_btn.pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(row, text="✖ Đóng cửa sổ web đã chọn", command=self.on_web_close).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Label(row, text="Cùng lúc:").pack(side=tk.LEFT, padx=(10, 4))
        self.web_parallel_var = tk.IntVar(value=int(self.settings.get("web_parallel", 4)))
        ttk.Spinbox(row, from_=1, to=12, width=4, textvariable=self.web_parallel_var).pack(side=tk.LEFT)
        row2 = ttk.Frame(fout)
        row2.pack(fill=tk.X, padx=6, pady=(2, 2))
        ttk.Label(row2, text="Màn hình ảo:").pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(row2, text="🖥 Sang màn hình Hotmail", command=self.on_web_goto_desktop).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(row2, text="🏠 Về màn hình chính", command=self.on_web_back_desktop).pack(side=tk.LEFT, padx=(0, 4))
        self.web_follow_var = tk.BooleanVar(value=bool(self.settings.get("web_follow", True)))
        ttk.Checkbutton(row2, text="Mang cửa sổ tool theo", variable=self.web_follow_var,
                        command=lambda: self._save_setting("web_follow", self.web_follow_var.get())).pack(side=tk.LEFT, padx=(6, 0))
        row3 = ttk.Frame(fout)
        row3.pack(fill=tk.X, padx=6, pady=(2, 2))
        ttk.Label(row3, text="Đổi mật khẩu:").pack(side=tk.LEFT, padx=(0, 4))
        self.web_change_btn = ttk.Button(row3, text="🔑 Đổi mật khẩu mail đã chọn",
                                         command=self.on_web_change_password)
        self.web_change_btn.pack(side=tk.LEFT, padx=(0, 4))
        ttk.Label(row3, text="MK mới:").pack(side=tk.LEFT, padx=(8, 2))
        self.web_newpw_var = tk.StringVar()
        self.web_newpw_entry = ttk.Entry(row3, textvariable=self.web_newpw_var, width=20, show="•")
        self.web_newpw_entry.pack(side=tk.LEFT)
        self.web_newpw_show = tk.BooleanVar(value=False)
        ttk.Checkbutton(row3, text="Hiện", variable=self.web_newpw_show,
                        command=lambda: self.web_newpw_entry.configure(
                            show="" if self.web_newpw_show.get() else "•")).pack(side=tk.LEFT, padx=(2, 8))
        self.web_autochange_var = tk.BooleanVar(value=bool(self.settings.get("web_autochange", False)))
        ttk.Checkbutton(row3, text="Đổi MK ngay sau khi đăng nhập", variable=self.web_autochange_var,
                        command=lambda: self._save_setting("web_autochange", self.web_autochange_var.get())).pack(side=tk.LEFT)
        self._hint(ttk.Label(fout, foreground="#555", wraplength=1000, justify="left",
                             text="Mở profile GPM tên \"Hotmail\", mỗi mail một cửa sổ phiên riêng (cookie tách biệt) "
                                  "nên đăng nhập được nhiều mail cùng lúc. Các cửa sổ được đưa sang màn hình ảo "
                                  "\"Hotmail\" (Win+Ctrl+← / → để qua lại), không che màn hình đang làm. "
                                  "Microsoft hỏi mã xác thực thì tool tự điền mail xác thực (cột 3) để gửi mã, "
                                  "rồi tự đọc mã OTP từ sellallmail.com và điền vào. "
                                  "Đổi mật khẩu chạy sau khi đăng nhập xong; cần đã đăng nhập web (có phiên) và nhập 'MK mới'. "
                                  "Đóng profile Hotmail thì các phiên này mất, bấm đăng nhập lại."),
                   row2).pack(anchor="w", padx=8, pady=(0, 6))

    def _save_setting(self, key, value):
        self.settings[key] = value
        save_settings(self.settings)

    def _outlook_web_set(self, email, state):
        acc = self.outlook_accounts.get(email)
        if acc is None:
            return
        acc["web"] = state
        if self.otree.exists(email):
            self.otree.set(email, "web", self._status(state))

    def _tool_hwnd(self):
        import ctypes
        return ctypes.windll.user32.GetAncestor(self.winfo_id(), 2)   # GA_ROOT

    def on_web_goto_desktop(self):
        follow = self.web_follow_var.get()
        hwnd = self._tool_hwnd() if follow else None

        def work():
            hotmail_web.switch_desktop(hwnds=[hwnd] if hwnd else None)
            return bool(hwnd)

        def done(moved):
            self.web_tool_moved = self.web_tool_moved or moved
        self.run_bg(work, done, "Sang màn hình Hotmail")

    def on_web_back_desktop(self):
        hwnd = self._tool_hwnd()

        def work():
            hotmail_web.vdesk("move", "main", hwnds=[hwnd])     # tool luôn về màn hình chính
            hotmail_web.vdesk("switch", "main")

        def done(_r):
            self.web_tool_moved = False
        self.run_bg(work, done, "Về màn hình chính")

    def on_web_stop(self):
        self.web_stop.set()
        self.web_stop_btn.configure(state="disabled")
        self.log("Web Hotmail: không mở thêm cửa sổ mới, chờ các cửa sổ đang chạy xong.")

    def on_web_close(self):
        emails = [e for e in self.otree.selection() if self.outlook_accounts.get(e, {}).get("web_ctx")]
        if not emails:
            messagebox.showinfo("Chưa chọn", "Chọn các dòng đã mở cửa sổ web.", parent=self)
            return
        items = [(e, self.outlook_accounts[e]["web_port"], self.outlook_accounts[e]["web_ctx"]) for e in emails]

        def work():
            for _e, port, ctx in items:
                hotmail_web.close_window(port, ctx)

        def done(_r):
            for e, _p, _c in items:
                acc = self.outlook_accounts.get(e)
                if acc:
                    acc.pop("web_ctx", None)
                    acc["web_ok"] = False
                    self._outlook_web_set(e, "Đã đóng cửa sổ")
            self.log(f"Web Hotmail: đã đóng {len(items)} cửa sổ.")
        self.run_bg(work, done, "Đóng cửa sổ web")

    def _web_change_one(self, email, acc, newpw, ui, set_):
        """Đổi mật khẩu 1 tài khoản đã đăng nhập web (chạy trong luồng nền hiện tại)."""
        set_("🔑 Đổi mật khẩu…")
        try:
            state, msg = hotmail_web.change_password(
                acc["web_port"], acc.get("web_ctx"), email, acc.get("password", ""), newpw,
                verify_email=acc.get("verify", ""), timeout=max(90, int(self.outlook_timeout_var.get())),
                notify=lambda t: set_("🔑 " + t))
        except Exception as error:                       # noqa: BLE001
            state, msg = "fail", str(error).splitlines()[0][:150] if str(error) else "lỗi"
        if state == "ok":
            acc["password"] = newpw                      # phiên này giờ dùng mật khẩu mới
        icon = {"ok": "✅ ", "manual": "⚠ "}.get(state, "❌ ")

        def finish():
            self._outlook_web_set(email, icon + "MK: " + msg)
            self.log(f"Đổi MK {email}: {msg}", None if state == "ok" else "error")
        ui(finish)
        return state == "ok"

    def on_web_change_password(self):
        """Đổi mật khẩu cho các tài khoản đã đăng nhập web đang chọn (hoặc tất cả)."""
        if self.web_running:
            messagebox.showinfo("Đang chạy", "Đang đăng nhập web, chờ xong rồi đổi mật khẩu.", parent=self)
            return
        newpw = self.web_newpw_var.get().strip()
        if not newpw:
            messagebox.showinfo("Thiếu mật khẩu mới", "Nhập 'MK mới' trước khi đổi mật khẩu.", parent=self)
            return
        sel = [e for e in self.otree.selection() if e in self.outlook_accounts]
        emails = [e for e in (sel or list(self.outlook_accounts))
                  if self.outlook_accounts[e].get("web_ctx") and self.outlook_accounts[e].get("web_ok")]
        if not emails:
            messagebox.showinfo("Chưa sẵn sàng",
                                "Chưa có tài khoản nào đã đăng nhập web. Bấm '🌐 Đăng nhập web' trước.",
                                parent=self)
            return
        self.web_change_btn.configure(state="disabled")

        def ui(fn):
            self.events.put(("call", lambda _r: fn(), None))

        try:
            parallel = min(12, max(1, int(self.web_parallel_var.get())))
        except (tk.TclError, ValueError):
            parallel = 4

        def change_one(email):
            acc = self.outlook_accounts.get(email)
            if not acc:
                return False
            set_ = lambda t, e=email: ui(lambda: self._outlook_web_set(e, t))
            try:
                return self._web_change_one(email, acc, newpw, ui, set_)
            except Exception as error:                   # noqa: BLE001
                msg = str(error).splitlines()[0][:150] if str(error) else error.__class__.__name__
                ui(lambda e=email, m=msg: (self._outlook_web_set(e, "❌ MK: " + m),
                                           self.log(f"Đổi MK {e}: {m}", "error")))
                return False

        def work():
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=parallel) as pool:
                results = list(pool.map(change_one, emails))
            return sum(1 for r in results if r), len(emails)

        def done(result):
            self.web_change_btn.configure(state="normal")
            if isinstance(result, tuple):
                self.log(f"Web Hotmail: đổi mật khẩu xong, {result[0]}/{result[1]} tài khoản.")
            self.bell()
        self.log(f"Web Hotmail: đổi mật khẩu {len(emails)} tài khoản, {parallel} cái cùng lúc.")
        self.run_bg(work, done, "Đổi mật khẩu web")

    def on_web_login(self):
        if self.web_running:
            return
        if self.otree.get_children() == () and self.outlook_text.get("1.0", "end").strip():
            self.on_outlook_add()
        selected = [e for e in self.otree.selection() if e in self.outlook_accounts]
        queue_ = [e for e in (selected or self.otree.get_children())
                  if selected or not self.outlook_accounts[e].get("web_ok")]
        if not queue_:
            self.log("Web Hotmail: không có tài khoản nào cần đăng nhập.")
            return
        try:
            parallel = min(12, max(1, int(self.web_parallel_var.get())))
            timeout = max(60, int(self.outlook_timeout_var.get()))
        except (tk.TclError, ValueError):
            parallel, timeout = 4, 180
        self._save_setting("web_parallel", parallel)
        jobs = [(e, self.outlook_accounts[e]["password"]) for e in queue_]
        old = {e: (self.outlook_accounts[e].get("web_port"), self.outlook_accounts[e].get("web_ctx"))
               for e in queue_}
        total_slots = min(len(jobs), 12)
        self.web_running = True
        self.web_stop.clear()
        self.web_run_btn.configure(state="disabled")
        self.web_stop_btn.configure(state="normal")
        for e in queue_:
            self._outlook_web_set(e, "Trong hàng chờ…")
        self.log(f"Web Hotmail: đăng nhập {len(jobs)} mail, {parallel} cửa sổ cùng lúc.")

        def ui(fn):
            self.events.put(("call", lambda _r: fn(), None))

        def one(index, email, password, pid, port):
            if self.web_stop.is_set():
                ui(lambda: self._outlook_web_set(email, "Đã dừng"))
                return False
            set_ = lambda t: ui(lambda: self._outlook_web_set(email, t))
            old_port, old_ctx = old[email]
            if old_ctx and old_port == port:            # chạy lại: thay cửa sổ cũ
                hotmail_web.close_window(port, old_ctx)
            set_("Mở cửa sổ…")
            ctx, target = hotmail_web.new_window(port, hotmail_web.slot_bounds(index % total_slots, total_slots))
            acc = self.outlook_accounts.get(email)
            verify = acc.get("verify", "") if acc else ""
            if acc is not None:
                acc.update(web_ctx=ctx, web_target=target, web_port=port, web_ok=False)
            try:
                hotmail_web.move_profile_windows(pid)
            except GPMError as error:
                ui(lambda: self.log(f"Web Hotmail: {error}", "error"))
            state, msg = hotmail_web.login(port, target, email, password, verify_email=verify,
                                           timeout=timeout, notify=lambda t: set_("… " + t))
            ok = state == "ok"
            if acc is not None:
                acc["web_ok"] = ok
            icon = {"ok": "✅ ", "manual": "⚠ "}.get(state, "❌ ")

            def finish():
                self._outlook_web_set(email, icon + msg)
                self.log(f"Web Hotmail {email}: {msg}", None if ok else "error")
            ui(finish)
            # Đổi mật khẩu ngay sau khi đăng nhập xong (nếu bật và đã nhập mật khẩu mới)
            newpw = self.web_newpw_var.get().strip()
            if ok and self.web_autochange_var.get() and newpw and acc is not None:
                self._web_change_one(email, acc, newpw, ui, set_)
            return ok

        def work():
            from concurrent.futures import ThreadPoolExecutor
            try:
                pid = hotmail_web.find_profile_id()
                port = hotmail_web.open_profile(pid)
                hotmail_web.vdesk("ensure")
                hotmail_web.move_profile_windows(pid)
            except Exception as error:
                ui(lambda: [self._outlook_web_set(e, "Chưa chạy") for e, _ in jobs])
                return str(error) or error.__class__.__name__
            with ThreadPoolExecutor(max_workers=parallel) as pool:
                futures = [pool.submit(self._web_job_safe, one, i, e, pw, pid, port, ui)
                           for i, (e, pw) in enumerate(jobs)]
                ok_count = sum(1 for f in futures if f.result())
            return ok_count, len(jobs)

        def done(result):
            self.web_running = False
            self.web_run_btn.configure(state="normal")
            self.web_stop_btn.configure(state="disabled")
            if isinstance(result, tuple):
                self.log(f"Web Hotmail: xong, {result[0]}/{result[1]} mail đã vào hộp thư.")
            else:
                self.log(f"Web Hotmail: {result}", "error")
            self.bell()
        self.run_bg(work, done, "Đăng nhập web Hotmail")

    def _web_job_safe(self, fn, index, email, password, pid, port, ui):
        try:
            return fn(index, email, password, pid, port)
        except Exception as error:
            msg = str(error).splitlines()[0][:160] if str(error) else error.__class__.__name__
            ui(lambda: (self._outlook_web_set(email, "❌ " + msg),
                        self.log(f"Web Hotmail {email}: {msg}", "error")))
            return False

    def _outlook_set(self, email, state):
        acc = self.outlook_accounts.get(email)
        if acc is None:
            return
        acc["state"] = state
        values = (email, self._status(state), self._status(acc.get("web", "")))
        if self.otree.exists(email):
            self.otree.item(email, values=values)
        else:
            self.otree.insert("", tk.END, iid=email, values=values)
        done = sum(1 for a in self.outlook_accounts.values() if a.get("ok"))
        self.outlook_summary = f"{done}/{len(self.outlook_accounts)} tài khoản đã đăng nhập"

    def on_outlook_add(self):
        """Thêm vào bảng tối đa 'số browser chạy cùng lúc' tài khoản MỚI; các dòng chưa thêm
        vẫn nằm lại ở ô nhập để thêm mẻ sau."""
        raw = self.outlook_text.get("1.0", "end")
        if not raw.strip():
            messagebox.showinfo("Trống", "Dán danh sách tài khoản vào ô trước.", parent=self)
            return
        try:
            limit = min(12, max(1, int(self.web_parallel_var.get())))
        except (tk.TclError, ValueError):
            limit = 4
        added = 0
        remaining = []
        error = None
        for line in raw.splitlines():
            if not line.strip():
                continue                                 # bỏ dòng trống
            if added >= limit:
                remaining.append(line)                   # đã đủ mẻ, để lại ô nhập
                continue
            try:
                accs = outlook_login.parse_accounts(line)
            except ValueError as e:
                error = error or str(e)
                remaining.append(line)                   # dòng sai định dạng: giữ lại
                continue
            if not accs:
                continue
            email, password, verify = accs[0]
            old = self.outlook_accounts.get(email)
            if old:                                      # đã có trong bảng: cập nhật, không tính mẻ
                if verify:
                    old["verify"] = verify
                if password and not old.get("ok"):
                    old["password"] = password
                continue
            self.outlook_accounts[email] = {"password": password, "verify": verify,
                                            "state": "Chờ đăng nhập", "ok": False}
            self._outlook_set(email, "Chờ đăng nhập")
            added += 1
        self.outlook_text.delete("1.0", "end")
        if remaining:
            self.outlook_text.insert("1.0", "\n".join(remaining) + "\n")
        left = sum(1 for l in remaining if l.strip())
        self.log(f"Outlook: thêm {added} tài khoản vào bảng (tối đa {limit} theo số browser). "
                 + (f"Còn {left} dòng ở ô nhập." if left else "") )
        if error:
            messagebox.showwarning("Có dòng sai định dạng",
                                   f"{error}\n(các dòng sai được giữ lại ở ô nhập)", parent=self)

    def on_outlook_to_pool(self):
        """Đưa các email đang chọn (hoặc tất cả) ở bảng Outlook vào kho gắn email Shopee."""
        emails = list(self.otree.selection()) or list(self.outlook_accounts)
        if not emails:
            messagebox.showinfo("Trống", "Chưa có email nào trong bảng Outlook.", parent=self)
            return
        self._add_to_email_pool(emails)
        self.log(f"Đã chuyển {len(emails)} email sang kho gắn email.")

    def on_outlook_remove(self):
        if self.outlook_running:
            messagebox.showinfo("Đang chạy", "Dừng đăng nhập trước khi xoá dòng.", parent=self)
            return
        for email in self.otree.selection():
            self.outlook_accounts.pop(email, None)
            self.otree.delete(email)

    def on_outlook_copy(self):
        emails = list(self.otree.selection()) or list(self.outlook_accounts)
        if emails:
            self.clipboard_clear()
            self.clipboard_append("\n".join(emails))
            self.log(f"Đã copy {len(emails)} email.")

    def on_outlook_stop(self):
        self.outlook_stop.set()
        self.outlook_stop_btn.configure(state="disabled")
        self.log("Outlook: sẽ dừng sau tài khoản đang chạy.")

    def on_outlook_run(self):
        if self.outlook_running:
            return
        if self.otree.get_children() == () and self.outlook_text.get("1.0", "end").strip():
            self.on_outlook_add()
        selected = [e for e in self.otree.selection() if e in self.outlook_accounts]
        queue_ = [e for e in (selected or self.otree.get_children()) if not self.outlook_accounts[e].get("ok")]
        if not queue_:
            self.log("Outlook: không có tài khoản nào cần đăng nhập.")
            return
        try:
            timeout = max(60, int(self.outlook_timeout_var.get()))
        except (tk.TclError, ValueError):
            timeout = 180
        self.settings["outlook_timeout"] = timeout
        save_settings(self.settings)
        self.outlook_running = True
        self.outlook_stop.clear()
        self.outlook_run_btn.configure(state="disabled")
        self.outlook_add_btn.configure(state="disabled")
        self.outlook_stop_btn.configure(state="normal")
        for email in queue_:
            self._outlook_set(email, "Trong hàng chờ…")
        self.log(f"Outlook: bắt đầu đăng nhập {len(queue_)} tài khoản (đừng dùng chuột/bàn phím).")

        def ui(fn):
            self.events.put(("call", lambda _r: fn(), None))

        def work():
            ok_count = 0
            for i, email in enumerate(queue_, 1):
                if self.outlook_stop.is_set():
                    break
                acc = self.outlook_accounts.get(email)
                if not acc:
                    continue
                ui(lambda e=email, n=i: self._outlook_set(e, f"Đang chạy ({n}/{len(queue_)})…"))
                try:
                    with self.outlook_lock:        # không chạy cùng lúc với bước đọc OTP email
                        ok, msg = outlook_login.login(email, acc["password"], timeout=timeout,
                                                      notify=lambda t, e=email: ui(lambda: self._outlook_set(e, f"… {t}")))
                except Exception as error:
                    ok, msg = False, str(error)
                acc["ok"] = ok
                ok_count += ok

                def finish(e=email, ok=ok, msg=msg):
                    self._outlook_set(e, ("✅ " if ok else "❌ ") + msg)
                    self.log(f"Outlook {e}: {'OK' if ok else 'LỖI'} – {msg}", None if ok else "error")
                ui(finish)
            return ok_count, len(queue_)

        def done(result):
            ok_count, total = result
            self.outlook_running = False
            self.outlook_run_btn.configure(state="normal")
            self.outlook_add_btn.configure(state="normal")
            self.outlook_stop_btn.configure(state="disabled")
            self.log(f"Outlook: xong, {ok_count}/{total} tài khoản đăng nhập được.")
            self.bell()
        self.run_bg(work, done, "Đăng nhập Outlook")

    # ------------------------------------------------------------ gắn email Shopee
    HISTORY_COLS = ("time", "profile", "username", "phone", "email", "otp", "status")

    def _build_email_history(self, body, pad):
        """Gắn email (lấy từ kho email tab Outlook) cho tài khoản Shopee trên profile, kèm bảng lịch sử."""
        self.email_data = load_email_history()
        self.email_reserved = set()     # email đang được dùng bởi tác vụ đang chạy
        fe = self._section(body, "Gắn email Shopee  (trên trang Add Email đang mở: lấy username, điền email rồi gửi OTP)",
                           "📧", "email_history", lambda: self.email_info_var.get())
        fe.pack(fill=tk.X, **pad)
        row = ttk.Frame(fe)
        row.pack(fill=tk.X, padx=6, pady=(6, 2))
        self._accent(ttk.Button(row, text="📧 Gắn email cho profile đã chọn",
                                command=self.on_add_email_selected)).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(row, text="🔑 Điền OTP email (Outlook)", command=self.on_email_otp_selected).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(row, text="🌐 Điền OTP email (mail web)", command=self.on_email_otp_web_selected).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(row, text="📋 Copy vùng đã chọn", command=self.on_copy_email_history).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(row, text="🗑 Xoá dòng lịch sử", command=self.on_delete_email_history).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(row, text="🧹 Xoá toàn bộ lịch sử", command=self.on_clear_email_history).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Label(row, textvariable=self.email_info_var, foreground="#555").pack(side=tk.LEFT, padx=(10, 0))
        ttk.Checkbutton(row, text="Tự gắn email sau Sign Up", variable=self.autoemail_var,
                        command=self._save_auto_email).pack(side=tk.LEFT, padx=(10, 0))
        ttk.Checkbutton(row, text="Tự điền OTP email (Outlook)", variable=self.autoemailotp_var,
                        command=self._save_auto_email).pack(side=tk.LEFT, padx=(8, 0))
        ttk.Checkbutton(row, text="Tự điền OTP email (mail web GPM)", variable=self.autoemailotpweb_var,
                        command=self._save_auto_email).pack(side=tk.LEFT, padx=(8, 0))

        inp = ttk.Frame(fe)
        inp.pack(fill=tk.X, padx=6, pady=(4, 2))
        left = ttk.Frame(inp)
        left.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        ttk.Label(left, text="Email đầu vào (mỗi dòng 1 email; dán cả cột email|mật khẩu cũng được):").pack(anchor="w")
        tbox = ttk.Frame(left)
        tbox.pack(fill=tk.BOTH, expand=True)
        self.email_input = tk.Text(tbox, height=6, width=40, font=("Consolas", 9), wrap="none")
        isb = ttk.Scrollbar(tbox, orient=tk.VERTICAL, command=self.email_input.yview)
        self.email_input.configure(yscrollcommand=isb.set)
        self.email_input.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        isb.pack(side=tk.LEFT, fill=tk.Y)
        brow = ttk.Frame(left)
        brow.pack(fill=tk.X, pady=(4, 0))
        ttk.Button(brow, text="➕ Thêm vào kho", command=self.on_email_pool_add).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(brow, text="🗑 Xoá email chưa dùng đã chọn", command=self.on_email_pool_remove).pack(
            side=tk.LEFT, padx=(0, 4))
        ttk.Button(brow, text="📋 Copy email", command=self.on_email_pool_copy).pack(side=tk.LEFT)
        right = ttk.Frame(inp)
        right.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(10, 0))
        ttk.Label(right, text="Kho email (thứ tự cấp: email đã login Outlook trước, rồi theo thứ tự thêm):").pack(anchor="w")
        pbox = ttk.Frame(right)
        pbox.pack(fill=tk.BOTH, expand=True)
        self.pool_tree = ttk.Treeview(pbox, columns=("email", "state"), show="headings", height=6, selectmode="extended")
        self.pool_tree.heading("email", text="Email")
        self.pool_tree.heading("state", text="Trạng thái")
        self.pool_tree.column("email", width=240, anchor="w")
        self.pool_tree.column("state", width=200, anchor="w")
        self.pool_tree.bind("<Delete>", lambda e: self.on_email_pool_remove())
        self.pool_tree.bind("<Control-c>", lambda e: self.on_email_pool_copy())
        self._enable_drag_select(self.pool_tree)
        psb = ttk.Scrollbar(pbox, orient=tk.VERTICAL, command=self.pool_tree.yview)
        self.pool_tree.configure(yscrollcommand=psb.set)
        self.pool_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        psb.pack(side=tk.LEFT, fill=tk.Y)
        ttk.Label(fe, text="Lịch sử gắn email:").pack(anchor="w", padx=8, pady=(6, 0))

        self._hint(ttk.Label(fe, foreground="#555", wraplength=1000, justify="left",
                             text="Mở trang Add Email Address trong profile (tool KHÔNG tự mở link), chọn profile ở tab Profile GPM "
                                  "rồi bấm 'Gắn email': tool chờ tới khi trang hiện ô New Email Address (tối đa 2 phút). Email lấy "
                                  "theo thứ tự trong kho (ưu tiên email đã đăng nhập Outlook xong); email đã gửi cho "
                                  "một tài khoản sẽ không dùng lại. Lịch sử lưu ở file shopee_email_history.json.\n"
                                  "Copy sang Excel: kéo chuột / Ctrl / Shift / Ctrl+A để bôi dòng; bấm tiêu đề cột để "
                                  "chọn cột (Ctrl + bấm để chọn nhiều cột, Esc bỏ chọn); Ctrl+C hoặc chuột phải để copy."),
                   row).pack(anchor="w", padx=8)
        mid = ttk.Frame(fe)
        mid.pack(fill=tk.X, padx=6, pady=(2, 6))
        widths = (115, 150, 120, 100, 220, 80, 250)
        self.etree = ttk.Treeview(mid, columns=self.HISTORY_COLS, show="headings", height=7, selectmode="extended")
        self.history_cols_sel = []      # cột đang "bôi" để copy (rỗng = copy cả dòng)
        for col, width in zip(self.HISTORY_COLS, widths):
            self.etree.column(col, width=width, anchor="w")
        self._render_history_heads()
        self._enable_drag_select(self.etree)
        self.etree.bind("<Control-c>", lambda e: self.on_copy_email_history())
        self.etree.bind("<Control-C>", lambda e: self.on_copy_email_history())
        self.etree.bind("<Control-a>", lambda e: (self.etree.selection_set(self.etree.get_children()), "break")[1])
        self.etree.bind("<Escape>", lambda e: self._select_history_col(None))
        self.etree.bind("<Button-3>", self._history_popup)
        esb = ttk.Scrollbar(mid, orient=tk.VERTICAL, command=self.etree.yview)
        self.etree.configure(yscrollcommand=esb.set)
        self.etree.pack(side=tk.LEFT, fill=tk.X, expand=True)
        esb.pack(side=tk.LEFT, fill=tk.Y)
        seen = set()
        for i, rec in enumerate(self.email_data["history"]):
            if not rec.get("id") or rec["id"] in seen:
                rec["id"] = f"h{i}_{time.time_ns()}"
            seen.add(rec["id"])
            self._render_history(rec)
        self._update_email_info()
        return fe

    def _render_history(self, rec):
        values = tuple(rec.get(c, "") for c in self.HISTORY_COLS)
        if self.etree.exists(rec["id"]):
            self.etree.item(rec["id"], values=values)
        else:
            self.etree.insert("", 0, iid=rec["id"], values=values)

    def _used_emails(self):
        used = {r["email"].lower() for r in self.email_data["history"] if r.get("used")}
        used |= {e.lower() for e in self.email_data.get("used", [])}
        return used | {e.lower() for e in self.email_reserved}

    def _free_emails(self):
        used = self._used_emails()
        ready = [e for e, a in self.outlook_accounts.items() if a.get("ok")]
        ordered = ready + [e for e in self.email_data["pool"] if e not in ready]
        free, seen = [], set()
        for e in ordered:
            if e.lower() not in used and e.lower() not in seen:
                seen.add(e.lower())
                free.append(e)
        return free

    def _update_email_info(self):
        self.email_info_var.set(f"Kho: {len(self.email_data['pool'])} email · còn dùng được: {len(self._free_emails())}")
        self._render_pool()

    def _render_pool(self):
        if not hasattr(self, "pool_tree"):
            return
        owner = {}
        for r in self.email_data["history"]:
            if r.get("used"):
                owner[r["email"].lower()] = r.get("profile", "")
        old_used = {e.lower() for e in self.email_data.get("used", [])}
        reserved = {e.lower() for e in self.email_reserved}
        ready = {e.lower() for e, a in self.outlook_accounts.items() if a.get("ok")}
        selected = set(self.pool_tree.selection())
        self.pool_tree.delete(*self.pool_tree.get_children())
        for email in self.email_data["pool"]:
            key = email.lower()
            if key in reserved:
                state = "⏳ Đang gắn"
            elif key in owner:
                state = f"Đã dùng · {owner[key]}"
            elif key in old_used:
                state = "Đã dùng (lịch sử đã xoá)"
            else:
                state = "✅ Chưa dùng" + (" · đã login Outlook" if key in ready else "")
            self.pool_tree.insert("", tk.END, iid=email, values=(email, self._status(state)))
        keep = [i for i in selected if self.pool_tree.exists(i)]
        if keep:
            self.pool_tree.selection_set(keep)

    @staticmethod
    def _parse_emails(text):
        """Mỗi dòng 1 email; dòng có nhiều cột (Tab, |, ;, dấu phẩy, khoảng trắng) thì lấy cột chứa '@' đầu tiên."""
        emails, bad = [], []
        for raw in text.splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            parts = [p.strip() for p in re.split(r"[\t|;,\s]+", line) if p.strip()]
            found = next((p for p in parts if re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", p)), None)
            (emails if found else bad).append(found or line)
        return emails, bad

    def on_email_pool_add(self):
        emails, bad = self._parse_emails(self.email_input.get("1.0", "end"))
        if not emails:
            messagebox.showinfo("Trống", "Dán email vào ô (mỗi dòng 1 email; copy cả cột email|mật khẩu cũng được).",
                                parent=self)
            return
        before = len(self.email_data["pool"])
        self._add_to_email_pool(emails)
        added = len(self.email_data["pool"]) - before
        self.email_input.delete("1.0", "end")
        used = self._used_emails()
        reused = sum(1 for e in emails if e.lower() in used)
        msg = f"Kho email: thêm {added} email mới ({len(emails) - added} đã có sẵn)"
        if reused:
            msg += f", {reused} email đã dùng trước đó sẽ KHÔNG được cấp lại"
        self.log(msg + "." + (f" Bỏ qua {len(bad)} dòng không phải email." if bad else ""))

    def on_email_pool_remove(self):
        ids = list(self.pool_tree.selection())
        if not ids:
            self.log("Chọn email trong bảng kho để xoá.")
            return
        used = self._used_emails()
        removable = [e for e in ids if e.lower() not in used]
        if len(removable) < len(ids):
            self.log(f"Giữ lại {len(ids) - len(removable)} email đã dùng / đang dùng (không xoá khỏi kho).")
        if not removable:
            return
        drop = {e.lower() for e in removable}
        self.email_data["pool"] = [e for e in self.email_data["pool"] if e.lower() not in drop]
        save_email_history(self.email_data)
        self._update_email_info()
        self.log(f"Đã xoá {len(removable)} email chưa dùng khỏi kho.")

    def on_email_pool_copy(self):
        ids = [i for i in self.pool_tree.get_children() if i in set(self.pool_tree.selection())] or \
            [e for e in self._free_emails()]
        if ids:
            self.clipboard_clear()
            self.clipboard_append("\n".join(ids))  # Tk adds the \r on Windows
            self.log(f"Đã copy {len(ids)} email.")

    def _make_auto_email_box(self, row):
        box = ttk.Frame(row)
        ttk.Checkbutton(box, text="Tự gắn email sau Sign Up", variable=self.autoemail_var,
                        command=self._save_auto_email).pack(side=tk.LEFT)
        ttk.Checkbutton(box, text="Tự điền OTP email (Outlook)", variable=self.autoemailotp_var,
                        command=self._save_auto_email).pack(side=tk.LEFT, padx=(8, 0))
        ttk.Checkbutton(box, text="Tự điền OTP email (mail web GPM)", variable=self.autoemailotpweb_var,
                        command=self._save_auto_email).pack(side=tk.LEFT, padx=(8, 0))
        ttk.Label(box, textvariable=self.email_info_var, foreground="#777").pack(side=tk.LEFT, padx=(10, 0))
        return box

    def _save_auto_email(self):
        self.settings["auto_email"] = self.autoemail_var.get()
        self.settings["auto_email_otp"] = self.autoemailotp_var.get()
        self.settings["auto_email_otp_web"] = self.autoemailotpweb_var.get()
        save_settings(self.settings)

    def _add_to_email_pool(self, emails):
        known = {e.lower() for e in self.email_data["pool"]}
        for e in emails:
            if e.lower() not in known:
                known.add(e.lower())
                self.email_data["pool"].append(e)
        save_email_history(self.email_data)
        self._update_email_info()

    def on_add_email_selected(self):
        ids = list(self.ptree.selection())
        if not ids:
            messagebox.showinfo("Chưa chọn", "Chọn profile (đã đăng nhập Shopee) trong bảng profile.", parent=self)
            return
        targets = [p for p in self._profile_targets(ids) if p.get("port")]
        if not targets:
            self.log("Các profile đã chọn chưa mở.")
            return
        if not self._free_emails():
            messagebox.showwarning("Hết email", "Không còn email nào chưa dùng. Dán thêm email vào ô 'Email đầu vào' "
                                                "ở tab Gắn email Shopee.", parent=self)
            self._show_page("email")
            return
        done_before = self._profiles_with_email()
        again = [p["name"] for p in targets if p["id"] in done_before]
        if again and not messagebox.askyesno(
                "Đã gắn email", f"{len(again)} profile đã được gắn email trước đó ({', '.join(again[:5])}"
                f"{'…' if len(again) > 5 else ''}).\nVẫn gắn email MỚI cho các profile này?", parent=self):
            targets = [p for p in targets if p["id"] not in done_before]
            if not targets:
                return
        self._start_email_jobs(targets)

    def _profiles_with_email(self):
        return {r["profile_id"]: r["email"] for r in self.email_data["history"]
                if r.get("used") and not str(r.get("status", "")).startswith("Lỗi: Shopee không nhận")}

    def _start_email_jobs(self, targets):
        """Cấp email còn trống cho từng profile rồi chạy gắn email (mỗi profile một luồng)."""
        free = self._free_emails()
        if len(free) < len(targets):
            self.log(f"⚠ Chỉ còn {len(free)} email cho {len(targets)} profile, các profile sau sẽ bỏ qua.", "error")
        try:
            site = shopee_signup.site_of(shopee_signup.normalize_url(self.link_var.get()))
        except ValueError:
            site = shopee_signup.DEFAULT_SITE
        for pr, email in zip(targets, free):
            order = self.orders.get(pr.get("order_id") or "") or {}
            rec = {"id": f"h{time.time_ns()}_{len(self.email_data['history'])}", "time": f"{datetime.now():%d/%m %H:%M:%S}", "profile": pr["name"],
                   "profile_id": pr["id"], "username": "", "phone": order.get("phone_local", ""), "email": email,
                   "status": "Đang chạy…", "used": False, "otp": "",
                   "day": f"{datetime.now():%Y-%m-%d}", "since": datetime.now().hour * 60 + datetime.now().minute - 1}
            self.email_reserved.add(email)
            self.email_data["history"].append(rec)
            self._render_history(rec)
            self._set_profile(pr["id"], state="📧 Đang gắn email…")
            self._run_add_email(pr, rec, site)
        self._update_email_info()

    def _run_add_email(self, pr, rec, site):
        pid, port, email = pr["id"], pr["port"], rec["email"]

        def notify(text):
            self.events.put(("call", lambda _r: self._set_profile(pid, state=text), None))

        def work():
            try:
                return shopee_signup.add_email(port, email, notify, site=site), None
            except Exception as error:
                return None, str(error)

        def done(outcome):
            result, error = outcome
            self.email_reserved.discard(email)
            if result:
                rec.update(username=result["username"], used=result["submitted"], status=result["message"])
                self._set_profile(pid, state=f"📧 {result['message']}")
                self.log(f"{pr['name']}: username {result['username'] or '?'} · email {email} · {result['message']}")
                if result["submitted"] and result["message"].startswith("Đã gửi"):
                    if self.autoemailotpweb_var.get():
                        self._email_otp_web_for(pid)
                    elif self.autoemailotp_var.get():
                        self._email_otp_for(pid)
            else:
                rejected = error.startswith("Shopee không nhận email")   # email hỏng / đã có người dùng
                rec.update(status=f"Lỗi: {error}", used=rejected)
                self._set_profile(pid, state=f"Lỗi email: {error}"[:60])
                note = "bỏ email này" if rejected else f"email {email} vẫn dùng lại được"
                self.log(f"{pr['name']}: gắn email lỗi – {error} ({note})", "error")
            self._render_history(rec)
            save_email_history(self.email_data)
            self._update_email_info()
        save_email_history(self.email_data)
        self.run_bg(work, done, f"Gắn email {pr['name']}")

    HISTORY_HEADS = ("Thời gian", "Profile GPM", "Username", "SĐT", "Email", "OTP email", "Trạng thái")

    def _render_history_heads(self):
        for col, head in zip(self.HISTORY_COLS, self.HISTORY_HEADS):
            mark = "✓ " if col in self.history_cols_sel else ""
            self.etree.heading(col, text=mark + head,
                               command=lambda c=col: self._select_history_col(c, add=self._ctrl_down()))

    def _ctrl_down(self):
        # Tk không truyền event cho lệnh của tiêu đề: đọc trạng thái phím Ctrl hiện tại.
        try:
            import ctypes
            return bool(ctypes.windll.user32.GetKeyState(0x11) & 0x8000)
        except Exception:
            return False

    def _select_history_col(self, col, add=False):
        """Bấm tiêu đề = chọn cột đó để copy; Ctrl + bấm = chọn thêm / bỏ cột; bấm lại cột duy nhất = bỏ chọn."""
        if col is None:
            self.history_cols_sel = []
        elif add:
            if col in self.history_cols_sel:
                self.history_cols_sel.remove(col)
            else:
                self.history_cols_sel.append(col)
        else:
            self.history_cols_sel = [] if self.history_cols_sel == [col] else [col]
        self._render_history_heads()
        if self.history_cols_sel:
            names = ", ".join(self.HISTORY_HEADS[self.HISTORY_COLS.index(c)] for c in self._history_cols())
            self.log(f"Đã chọn cột: {names}. Ctrl+C để copy (dòng đã bôi, hoặc cả cột nếu chưa bôi dòng nào).")

    def _history_cols(self):
        """Các cột sẽ copy, theo thứ tự trong bảng."""
        return [c for c in self.HISTORY_COLS if c in self.history_cols_sel] or list(self.HISTORY_COLS)

    def _copy_history(self, rows, cols, header=False):
        idx = [self.HISTORY_COLS.index(c) for c in cols]
        lines = []
        if header:
            lines.append("\t".join(self.HISTORY_HEADS[i] for i in idx))
        for iid in rows:
            values = self.etree.item(iid, "values")
            lines.append("\t".join(re.sub(r"[\t\r\n]+", " ", str(values[i])) if i < len(values) else ""
                                   for i in idx))
        self.clipboard_clear()
        self.clipboard_append("\n".join(lines))  # Tk adds the \r on Windows
        self.log(f"Đã copy {len(rows)} dòng × {len(cols)} cột (dán thẳng vào Excel / Google Sheets).")

    def _history_rows(self, all_if_empty=False):
        """Dòng đã bôi, theo thứ tự hiển thị trên bảng (không theo thứ tự bấm)."""
        selected = set(self.etree.selection())
        rows = [i for i in self.etree.get_children() if i in selected]
        return rows or (list(self.etree.get_children()) if all_if_empty else [])

    def _email_record_of(self, pid):
        """Lần gắn email gần nhất (đã gửi) của profile."""
        recs = [r for r in self.email_data["history"] if r.get("profile_id") == pid and r.get("used")
                and not str(r.get("status", "")).startswith("Lỗi: Shopee không nhận")]
        return recs[-1] if recs else None

    def on_email_otp_selected(self):
        """Bước riêng: đọc OTP email trong Outlook và điền vào Shopee cho các profile đang chọn.
        Chọn ở bảng profile; nếu không có thì lấy profile của các dòng đang chọn ở bảng lịch sử."""
        pids = [i for i in self.ptree.selection() if i in self.profiles]
        if not pids and hasattr(self, "etree"):
            by_id = {r["id"]: r for r in self.email_data["history"]}
            pids = [by_id[i]["profile_id"] for i in self.etree.selection() if i in by_id]
        pids = list(dict.fromkeys(pids))
        if not pids:
            messagebox.showinfo("Chưa chọn", "Chọn profile (bảng profile) hoặc dòng lịch sử email cần điền OTP.",
                                parent=self)
            return
        for pid in pids:
            self._email_otp_for(pid)

    def on_email_otp_web_selected(self):
        """Như trên nhưng đọc OTP email Shopee từ hộp thư đã đăng nhập trên web (profile GPM Hotmail)."""
        pids = [i for i in self.ptree.selection() if i in self.profiles]
        if not pids and hasattr(self, "etree"):
            by_id = {r["id"]: r for r in self.email_data["history"]}
            pids = [by_id[i]["profile_id"] for i in self.etree.selection() if i in by_id]
        pids = list(dict.fromkeys(pids))
        if not pids:
            messagebox.showinfo("Chưa chọn", "Chọn profile (bảng profile) hoặc dòng lịch sử email cần điền OTP.",
                                parent=self)
            return
        for pid in pids:
            self._email_otp_web_for(pid)

    def _email_otp_web_for(self, pid):
        """Đọc OTP email Shopee từ hộp thư web đã đăng nhập của email đó (trong profile GPM Hotmail) rồi điền."""
        pr = self.profiles.get(pid)
        rec = self._email_record_of(pid)
        name = (pr or {}).get("name") or (rec or {}).get("profile") or pid
        if not rec:
            self.log(f"{name}: chưa gắn email nào, bấm 'Gắn email' trước.")
            return
        if not pr or not pr.get("port") or pr.get("state") == "Đã đóng":
            self.log(f"{name}: profile chưa mở trong bảng (bấm '↻ Nạp profile đang mở').")
            return
        email, port = rec["email"], pr["port"]
        acc = self.outlook_accounts.get(email) or next(
            (a for e, a in self.outlook_accounts.items() if e.lower() == email.lower()), None)
        if not acc or not acc.get("web_ctx") or not acc.get("web_port"):
            self.log(f"{name}: email {email} chưa đăng nhập web trong profile Hotmail "
                     f"(mở tab Outlook → '🌐 Đăng nhập web' trước).", "error")
            rec.update(status="Chưa đăng nhập web email này")
            self._render_history(rec)
            self._set_profile(pid, state="Chưa đăng nhập web email này")
            return
        web_port, web_ctx = acc["web_port"], acc["web_ctx"]
        used = [c for r in self.email_data["history"] if r.get("email", "").lower() == email.lower()
                for c in str(r.get("otp_used", "")).split(",") if c]
        info = {"rec": rec, "port": port, "name": name, "email": email}
        rec.update(status="Đang đọc OTP Shopee trong hộp thư web…")
        self._render_history(rec)
        self._set_profile(pid, state="🌐 Đọc OTP Shopee (mail web)…")

        def notify(text):
            self.events.put(("call", lambda _r: self._set_profile(pid, state=text), None))

        def work():
            return hotmail_web.read_shopee_web_otp(web_port, web_ctx, exclude=used,
                                                   timeout=self.EMAIL_OTP_WAIT, notify=notify)

        def done(outcome):
            code, error = outcome
            if code:
                self._fill_email_otp(pid, info, code)
            else:
                self._email_otp_failed(pid, info, error or "Không đọc được mã OTP Shopee")
        self.run_bg(work, done, f"OTP email web {name}")

    EMAIL_OTP_WAIT = 180          # giây chờ thư OTP cho mỗi profile

    def _email_otp_for(self, pid):
        """Đưa profile vào hàng chờ OTP email. Một luồng nền quét hộp thư chung của Outlook cho TẤT CẢ profile
        đang chờ, mỗi mã được gán theo email người nhận ("Tới:") rồi điền vào đúng profile."""
        pr = self.profiles.get(pid)
        rec = self._email_record_of(pid)
        name = (pr or {}).get("name") or (rec or {}).get("profile") or pid
        if not rec:
            self.log(f"{name}: chưa gắn email nào, bấm 'Gắn email' trước.")
            return
        if not pr or not pr.get("port") or pr.get("state") == "Đã đóng":
            self.log(f"{name}: profile chưa mở trong bảng (bấm '↻ Nạp profile đang mở').")
            return
        email = rec["email"]
        used = [c for r in self.email_data["history"] if r.get("email", "").lower() == email.lower()
                for c in str(r.get("otp_used", "")).split(",") if c]
        since = rec.get("since", -1) if rec.get("day") == f"{datetime.now():%Y-%m-%d}" else -1
        with self.email_otp_mutex:
            self.email_otp_pending[pid] = {"email": email, "exclude": used, "since": since, "rec": rec,
                                           "port": pr["port"], "name": name,
                                           "deadline": time.monotonic() + self.EMAIL_OTP_WAIT}
            start = not self.email_otp_worker
            self.email_otp_worker = True
        rec.update(status="Đang chờ OTP email trong Outlook…")
        self._render_history(rec)
        self._set_profile(pid, state="🔑 Chờ OTP email (Outlook)…")
        if start:
            threading.Thread(target=self._email_otp_worker, daemon=True).start()

    def _email_otp_worker(self):
        def ui(fn):
            self.events.put(("call", lambda _r: fn(), None))
        while True:
            with self.email_otp_mutex:
                batch = dict(self.email_otp_pending)
                if not batch:
                    self.email_otp_worker = False
                    return
            wants = {}
            for info in batch.values():
                wants[info["email"].lower()] = {"email": info["email"], "since": info["since"],
                                                "exclude": info["exclude"]}
            with self.outlook_lock:
                codes, error = outlook_login.read_shopee_otps(list(wants.values()), timeout=25)
            now = time.monotonic()
            for pid, info in batch.items():
                code = codes.get(info["email"].lower())
                if code or error or now > info["deadline"]:
                    with self.email_otp_mutex:
                        self.email_otp_pending.pop(pid, None)
                if code:
                    ui(lambda p=pid, i=info, c=code: self._fill_email_otp(p, i, c))
                elif error or now > info["deadline"]:
                    reason = error or f"Chưa thấy thư OTP Shopee gửi tới {info['email']} sau {self.EMAIL_OTP_WAIT} giây"
                    ui(lambda p=pid, i=info, r=reason: self._email_otp_failed(p, i, r))
            if not codes and not error:
                time.sleep(3)

    def _email_otp_failed(self, pid, info, reason):
        rec = info["rec"]
        rec.update(status=f"Lỗi OTP email: {reason}")
        self._render_history(rec)
        save_email_history(self.email_data)
        self._set_profile(pid, state=f"Lỗi OTP email: {reason}"[:60])
        self.log(f"{info['name']}: điền OTP email lỗi – {reason}", "error")

    def _fill_email_otp(self, pid, info, code):
        rec, port, name = info["rec"], info["port"], info["name"]
        rec.update(otp=code, status=f"Đã đọc OTP {code}, đang điền…")
        self._render_history(rec)
        save_email_history(self.email_data)
        self._set_profile(pid, state=f"🔑 OTP {code}, đang điền vào Shopee…")

        def notify(text):
            self.events.put(("call", lambda _r: self._set_profile(pid, state=text), None))

        def work():
            try:
                return shopee_signup.fill_email_otp(port, code, notify), None
            except Exception as error:
                return None, f"OTP {code}: {error}"

        def done(outcome):
            message, error = outcome
            used = ",".join(filter(None, [rec.get("otp_used", ""), code]))
            rec["otp_used"] = used               # mã đã thử thì không dùng lại, kể cả khi lỗi
            if message:
                rec.update(status=f"✅ {message}")
                self._set_profile(pid, state=f"✅ {message}")
                self.log(f"{name}: {message} ({info['email']}, OTP {code})")
            else:
                rec.update(status=f"Lỗi OTP email: {error}")
                self._set_profile(pid, state=f"Lỗi OTP email: {error}"[:60])
                self.log(f"{name}: điền OTP email lỗi – {error}", "error")
            self._render_history(rec)
            save_email_history(self.email_data)
        self.run_bg(work, done, f"OTP email {name}")

    def on_copy_email_history(self, header=False):
        cols = self._history_cols()
        rows = self._history_rows(all_if_empty=bool(self.history_cols_sel))
        if not rows:
            self.log("Bôi chọn dòng (kéo chuột / Ctrl / Shift / Ctrl+A) hoặc bấm tiêu đề cột rồi Ctrl+C.")
            return "break"
        self._copy_history(rows, cols, header)
        return "break"

    def _history_popup(self, event):
        row = self.etree.identify_row(event.y)
        col_id = self.etree.identify_column(event.x)
        if row and row not in self.etree.selection():
            self.etree.selection_set(row)
        col = None
        if col_id.startswith("#") and col_id[1:].isdigit():
            n = int(col_id[1:]) - 1
            if 0 <= n < len(self.HISTORY_COLS):
                col = self.HISTORY_COLS[n]
        rows = self._history_rows()
        all_rows = list(self.etree.get_children())
        menu = tk.Menu(self, tearoff=0)
        menu.add_command(label=f"Copy {len(rows)} dòng đã chọn", state="normal" if rows else "disabled",
                         command=lambda: self._copy_history(rows, self._history_cols()))
        menu.add_command(label=f"Copy {len(rows)} dòng đã chọn (kèm tiêu đề)", state="normal" if rows else "disabled",
                         command=lambda: self._copy_history(rows, self._history_cols(), header=True))
        if col:
            head = self.HISTORY_HEADS[self.HISTORY_COLS.index(col)]
            menu.add_separator()
            menu.add_command(label=f"Copy cột '{head}' của dòng đã chọn", state="normal" if rows else "disabled",
                             command=lambda: self._copy_history(rows, [col]))
            menu.add_command(label=f"Copy cả cột '{head}' ({len(all_rows)} dòng)",
                             command=lambda: self._copy_history(all_rows, [col]))
        menu.add_separator()
        menu.add_command(label=f"Copy toàn bảng ({len(all_rows)} dòng, kèm tiêu đề)",
                         command=lambda: self._copy_history(all_rows, list(self.HISTORY_COLS), header=True))
        menu.add_command(label="Chọn tất cả dòng (Ctrl+A)", command=lambda: self.etree.selection_set(all_rows))
        if self.history_cols_sel:
            menu.add_command(label="Bỏ chọn cột (Esc)", command=lambda: self._select_history_col(None))
        self.theme.style_menu(menu)
        menu.tk_popup(event.x_root, event.y_root)

    def on_clear_email_history(self):
        history = self.email_data["history"]
        if not history:
            self.log("Lịch sử email đang trống.")
            return
        if any(r.get("status") == "Đang chạy…" for r in history) or self.email_reserved:
            messagebox.showinfo("Đang chạy", "Đợi các profile gắn email xong rồi hãy xoá lịch sử.", parent=self)
            return
        used = sorted({r["email"] for r in history if r.get("used")})
        answer = messagebox.askyesnocancel(
            "Xoá toàn bộ lịch sử",
            f"Xoá {len(history)} dòng lịch sử email?\n\n"
            f"• Yes: xoá bảng nhưng VẪN NHỚ {len(used)} email đã dùng (không cấp lại cho tài khoản khác).\n"
            f"• No: xoá hết, {len(used)} email đã dùng sẽ được cấp lại như email mới.\n"
            "• Cancel: không xoá.", icon="warning", parent=self)
        if answer is None:
            return
        if answer:
            known = {e.lower() for e in self.email_data["used"]}
            self.email_data["used"] += [e for e in used if e.lower() not in known]
        else:
            self.email_data["used"] = []
        self.email_data["history"] = []
        self.etree.delete(*self.etree.get_children())
        save_email_history(self.email_data)
        self._update_email_info()
        self.log(f"Đã xoá {len(history)} dòng lịch sử email"
                 + (f", vẫn nhớ {len(used)} email đã dùng." if answer else ", các email được cấp lại."))

    def on_delete_email_history(self):
        ids = set(self.etree.selection())
        if not ids:
            return
        if not messagebox.askyesno("Xoá lịch sử", f"Xoá {len(ids)} dòng lịch sử?\nEmail của các dòng này sẽ được "
                                                  "coi là CHƯA dùng và có thể cấp lại cho tài khoản khác.",
                                   icon="warning", parent=self):
            return
        self.email_data["history"] = [r for r in self.email_data["history"] if r["id"] not in ids]
        for i in ids:
            self.etree.delete(i)
        save_email_history(self.email_data)
        self._update_email_info()

    # ------------------------------------------------------------ helpers
    def log(self, text, tag=None):
        self._last_log = text if len(text) <= 90 else text[:87] + "…"
        self.log_box.configure(state="normal")
        self.log_box.insert(tk.END, f"{datetime.now():%H:%M:%S}  {text}\n", tag)
        self.log_box.see(tk.END)
        self.log_box.configure(state="disabled")

    def run_bg(self, fn, done=None, label=""):
        """Chạy fn ở luồng nền; done(result) chạy lại trên luồng giao diện."""
        def worker():
            try:
                result = fn()
                self.events.put(("call", done, result))
            except FiveTotpError as error:
                self.events.put(("error", f"{label}: {error}" if label else str(error)))
                if getattr(error, "token", None) in ("NETWORK", "BAD_KEY"):
                    self.events.put(("call", lambda _r, e=error: self._net_report_error(e), None))
            except TimeoutError as error:
                self.events.put(("error", f"{label}: {error}" if label else str(error)))
            except Exception as error:
                traceback.print_exc()
                self.events.put(("error", f"{label}: {type(error).__name__}: {error}"))
        threading.Thread(target=worker, daemon=True).start()

    def _drain_events(self):
        try:
            while True:
                kind, *rest = self.events.get_nowait()
                if kind == "call":
                    done, result = rest
                    if done:
                        done(result)
                elif kind == "error":
                    self.log(rest[0], "error")
                elif kind == "status":
                    self._apply_status(*rest)
                elif kind == "revert":
                    oid, prev = rest
                    if oid in self.orders:
                        self.orders[oid]["status"] = prev
                        self._render(oid)
        except queue.Empty:
            pass
        if not self.closed:
            self.after(150, self._drain_events)

    def selected_ids(self, silent=False):
        ids = [i for i in self.tree.selection() if i in self.orders]
        if not ids and not silent:
            messagebox.showinfo("Chưa chọn", "Hãy chọn một hoặc nhiều đơn trong bảng.", parent=self)
        return ids

    def _render(self, oid):
        o = self.orders[oid]
        remain = self._remain_text(o)
        values = (o["phone_local"], o["phone"], o.get("code") or "", self._status(STATUS_TEXT.get(o["status"], o["status"])),
                  remain, self._cost_text(o), o.get("profile") or "", oid)
        tags = ("ok",) if o["status"] == "ok" else ("closed",) if o["status"] in CLOSED else ()
        if self.tree.exists(oid):
            odd = ("odd",) if "odd" in self.tree.item(oid, "tags") else ()
            self.tree.item(oid, values=values, tags=tags + odd)
        else:
            self.tree.insert("", 0, iid=oid, values=values, tags=tags)
            self._restripe(self.tree)
        if oid in self.tree.selection()[:1]:
            self._update_selected()
        pid = o.get("profile_id")
        if pid in self.profiles and self.profiles[pid].get("order_id") == oid:
            self._render_profile(pid)

    @staticmethod
    def _remain_text(o):
        if o.get("status") in CLOSED or not o.get("end"):
            return ""
        secs = int((o["end"] - datetime.now(timezone.utc)).total_seconds())
        return f"{secs // 60}:{secs % 60:02d}" if secs > 0 else "0:00"

    def _update_selected(self):
        ids = self.selected_ids(silent=True)
        if not ids:
            self.sel_phone_var.set("—")
            self.sel_code_var.set("—")
            self.sel_info_var.set("Chọn một đơn trong bảng.")
            self._show_sel_profile(None)
            return
        o = self.orders[ids[0]]
        self.sel_phone_var.set(o["phone_local"])
        self.sel_code_var.set(o.get("code") or "—")
        self._show_sel_profile(o.get("profile"))
        extra = f" · đang chọn {len(ids)} đơn" if len(ids) > 1 else ""
        self.sel_info_var.set(f"+{o['phone']} · {self._status(STATUS_TEXT.get(o['status'], o['status']))} · "
                              f"{o.get('cost') or '?'} USD · đơn {ids[0]}{extra}")

    def _show_sel_profile(self, name):
        """Hiện tên profile + nút copy khi đơn đang chọn có profile, ẩn khi không có."""
        self.sel_profile_var.set(name or "")
        if self._is_collapsed("selected"):
            return
        for widget, opts in self.sel_profile_widgets:
            if name:
                widget.grid(**opts)
            else:
                widget.grid_remove()

    def _select(self, oid):
        if self.tree.exists(oid):
            self.tree.selection_set(oid)
            self.tree.see(oid)
    def _add_order(self, order):
        start = parse_utc(order.get("start_time"))
        end = parse_utc(order.get("end_time")) or (start + timedelta(minutes=ORDER_MINUTES) if start else None)
        order.update(status=order.get("status", "waiting"), end=end, code=order.get("code"), start=start)
        self.orders[order["id"]] = order
        self._render(order["id"])

    # ------------------------------------------------------------ actions
    @property
    def client(self):
        """Client của nguồn sim đang chọn (None nếu chưa kết nối)."""
        return self.clients.get(self.provider)

    def _client_for(self, order):
        return self.clients.get(order.get("provider") or "5totp")

    @staticmethod
    def _stored_key(name):
        info = PROVIDERS[name]
        key = os.environ.get(info["env"], "").strip()
        if not key and info["key_file"].is_file():
            key = info["key_file"].read_text(encoding="utf-8").strip()
        return key

    def _label(self, name=None):
        return PROVIDERS[name or self.provider]["label"]

    def _source_text(self):
        return f"{self._label()}/{self.server}" if self.provider == "2ndline" else self._label()

    def _update_title(self):
        self.title(f"{self._source_text()} · Thuê số Shopee · {self.country_name}")

    def _cost_text(self, o):
        cost = o.get("cost") or ""
        name = o.get("provider") or "5totp"
        if name == "5totp":
            return cost
        return f"{cost} · {self._label(name)}" + (f"/{o['server']}" if o.get("server") else "")

    def _sync_server_box(self):
        """Ô Server chỉ dùng cho 2ndLine."""
        self.server_box.configure(state="normal" if self.provider == "2ndline" else "disabled")

    def on_server(self):
        server = self.server_var.get().strip().lower()
        if not server:
            self.server_var.set(self.server)
            return
        if server == self.server:
            return
        self.server = server
        self.server_var.set(server)
        self.tiers, self.country_list = [], []
        self.country_box["values"] = []
        self.min_price_var.set("")
        self.max_price_var.set("")
        self.price_var.set("Giá: đang tải…")
        self._update_title()
        self._save_settings()
        self.log(f"Đổi server 2ndLine: {server}.")
        if self.provider == "2ndline" and self.key_var.get().strip():
            self.on_connect()

    def on_provider(self):
        index = self.provider_box.current()
        name = list(PROVIDERS)[index] if 0 <= index < len(PROVIDERS) else self.provider
        if name == self.provider:
            return
        self.keys[self.provider] = self.key_var.get().strip()
        self.provider = name
        self.key_var.set(self.keys.get(name) or self._stored_key(name))
        self.tiers, self.country_list = [], []
        self.country_box["values"] = []
        self.min_price_var.set("")
        self.max_price_var.set("")
        self.balance_var.set("Số dư: —")
        self.price_var.set("Giá: —")
        self._sync_server_box()
        self._update_title()
        self._save_settings()
        if not getattr(PROVIDERS[name]["cls"], "supports_min_price", True):
            self.log(f"{self._label()} không hỗ trợ giá min: chỉ áp dụng giá max.")
        if self.key_var.get().strip():
            self.on_connect()
        else:
            self.log(f"Đã chọn nguồn {self._label()}. Nhập API key rồi bấm Kết nối.")

    def on_connect(self, provider=None):
        """Kết nối nguồn sim (mặc định nguồn đang chọn, key lấy từ ô nhập)."""
        name = provider or self.provider
        key = (self.key_var.get() if name == self.provider and provider is None else self.keys.get(name, "")).strip()
        if not key:
            messagebox.showwarning("Thiếu key", f"Nhập API key {self._label(name)}.", parent=self)
            return
        try:
            extra = {"provider": self.server} if name == "2ndline" else {}
            client = PROVIDERS[name]["cls"](key, service=SHOPEE, country=self.country, **extra)
        except FiveTotpError as error:
            self.log(str(error), "error")
            return
        self.clients[name] = client
        self.keys[name] = key
        self.log(f"Đang kết nối {self._label(name)}" + (f" ({self.server})" if name == "2ndline" else "") + "…")
        if name == self.provider:
            self.on_refresh()
            self.run_bg(lambda: (client.countries(), client.active(), name), self._load_countries_and_active,
                        f"Tải quốc gia / đơn đang mở {self._label(name)}")
        else:
            self.run_bg(lambda: (client.active(), name), lambda r: self._load_active(*r),
                        f"Tải đơn đang mở {self._label(name)}")

    def on_save_key(self):
        key = self.key_var.get().strip()
        if not key:
            return
        path = PROVIDERS[self.provider]["key_file"]
        path.write_text(key, encoding="utf-8")
        self.log(f"Đã lưu key {self._label()} vào {path.name}")

    def on_refresh(self):
        if not self.client:
            return
        client, country, source = self.client, self.country, self._source_text()
        self.run_bg(lambda: (client.balance(), client.price(country), country, source), self._show_account, "Làm mới")

    @staticmethod
    def _country_label(c):
        if c.get("count") is None:
            return f"{c['name']} (+{c['phone_code']})"
        return f"{c['name']} (+{c['phone_code']}) · {c['count']:,} số · từ {c['cost']} USD"

    def _load_countries_and_active(self, result):
        countries, active, name = result
        self._load_active(active, name)
        if name != self.provider:
            return
        self.country_list = countries
        self.phone_codes = {c["id"]: c["phone_code"] for c in countries}
        self.country_box["values"] = [self._country_label(c) for c in countries]
        current = next((c for c in countries if c["id"] == self.country), None)
        if current:
            self.country_var.set(self._country_label(current))
        else:
            self.log(f"{self._label()} hiện không có số Shopee ở {self.country_name}, chọn quốc gia khác.")

    def on_country(self):
        index = self.country_box.current()
        if index < 0 or index >= len(self.country_list):
            return
        c = self.country_list[index]
        if c["id"] == self.country:
            return
        self.country, self.country_name = c["id"], c["name"]
        if self.client:
            self.client.country = c["id"]
        self._update_title()
        self.min_price_var.set("")
        self.max_price_var.set("")
        self.tiers = []
        self.price_var.set("Giá: đang tải…")
        self._save_settings()
        self.log(f"Đổi quốc gia thuê số: {c['name']} (+{c['phone_code']}). Nhớ đổi proxy / link đăng ký "
                 "cho khớp quốc gia nếu cần.")
        self.on_refresh()

    # ------------------------------------------------- kết nối mạng IPv4 / IPv6
    def _set_net_status(self, text, color):
        self.net_status_var.set(text)
        self._net_color = color
        self._update_net_chip()
        self.theme.remember(self.net_status, "fg", color)
        self.net_status.configure(fg=self.theme.color(color))

    def _net_report_ok(self, provider):
        info = netmode.last_connection(PROVIDERS[provider]["host"]) or {}
        via = f" qua {info['family']} {info['ip']} · {info['ms']} ms" if info.get("ok") else ""
        if self.api_proxy_kind_var.get() == "custom" and "SOCKS5" not in via:
            via = f" qua {netmode.proxy_label()}"
        self._set_net_status(f"🟢 {self._label(provider)}: đã kết nối{via} · "
                             f"{netmode.MODES[netmode.get_mode()]} · {datetime.now():%H:%M:%S}", "#080")

    def _net_report_error(self, error):
        provider = "2ndline" if isinstance(error, SecondLineError) else "5totp"
        when = f"{datetime.now():%H:%M:%S}"
        mode = netmode.MODES[netmode.get_mode()]
        if error.token == "BAD_KEY":
            self._set_net_status(f"🟡 {self._label(provider)}: mạng OK (tới được máy chủ) nhưng API key sai · {when}",
                                 "#b60")
            return
        reason = netmode.explain(getattr(error, "cause", None) or getattr(error, "detail", "") or str(error))
        where = f"{mode}, {netmode.proxy_label()}"
        self._set_net_status(f"🔴 {self._label(provider)}: không kết nối được ({where}) – {reason} · {when}", "#c00")
        self.log(f"⚠ Lỗi mạng {self._label(provider)} ({where}): {reason}. Thử đổi 'Gọi API qua' sang "
                 "Chỉ IPv4 / Chỉ IPv6, hoặc dùng 'Proxy riêng', rồi bấm 🔌 Kiểm tra kết nối để khoanh vùng.",
                 "error")

    def _sync_api_proxy_widgets(self, apply=True):
        custom = self.api_proxy_kind_var.get() == "custom"
        self.api_proxy_entry.configure(state="normal" if custom else "disabled")
        self.api_proxy_type_box.configure(state="readonly" if custom else "disabled")
        if apply and (not custom or self.api_proxy_var.get().strip()):
            self.on_api_proxy()
        elif apply:
            self.api_proxy_entry.focus_set()
            self.log("Nhập proxy cho API (host:port hoặc host:port:user:pass) rồi bấm ✔ Áp dụng proxy.")

    def on_api_proxy(self):
        kind, ptype = self.api_proxy_kind_var.get(), self.api_proxy_type_var.get()
        try:
            netmode.set_proxy(kind, self.api_proxy_var.get(), ptype)
        except ValueError as error:
            messagebox.showwarning("Proxy sai", f"Proxy cho API không hợp lệ: {error}", parent=self)
            return
        self._save_settings()
        self.log(f"Proxy cho API thuê số: {netmode.proxy_label()}.")
        self.on_net_check()
        if self.client:
            self.on_refresh()

    def on_net_mode(self):
        mode = self.net_mode_var.get()
        netmode.set_mode(mode)
        self.settings["net_mode"] = mode
        self._save_settings()
        self.log(f"Gọi API thuê số qua: {netmode.MODES[mode]}.")
        self.on_net_check()
        if self.client:
            self.on_refresh()

    def on_net_check(self):
        """Chẩn đoán cả hai nguồn: DNS, TCP IPv4 / IPv6 riêng, rồi HTTPS theo chế độ đang chọn."""
        mode = netmode.MODES[netmode.get_mode()]
        self._set_net_status(f"⏳ Đang kiểm tra kết nối ({mode})…", "#06c")
        self.log(f"🔌 Kiểm tra kết nối tới API thuê số (chế độ {mode})…")
        targets = [(name, PROVIDERS[name]["test_url"]) for name in
                   sorted(PROVIDERS, key=lambda n: n != self.provider)]

        def work():
            return [(name, *netmode.diagnose(url)) for name, url in targets]

        def done(results):
            for _name, _ok, lines in results:
                for line in lines:
                    self.log(line, None if "✖" not in line else "error")
            summary = " | ".join(f"{self._label(n)} {'✔' if ok else '✖'}" for n, ok, _ in results)
            all_ok = all(ok for _, ok, _ in results)
            current_ok = next(ok for n, ok, _ in results if n == self.provider)
            color = "#080" if all_ok else ("#b60" if current_ok else "#c00")
            icon = "🟢" if all_ok else ("🟡" if current_ok else "🔴")
            self._set_net_status(f"{icon} Kiểm tra ({mode}): {summary} · {datetime.now():%H:%M:%S}"
                                 + ("" if all_ok else " – xem chi tiết ở nhật ký"), color)
        self.run_bg(work, done, "Kiểm tra kết nối")

    def _save_settings(self):
        self.settings["net_mode"] = netmode.get_mode()
        self.settings.update(api_proxy_kind=self.api_proxy_kind_var.get(), api_proxy_type=self.api_proxy_type_var.get(),
                             api_proxy=self.api_proxy_var.get().strip())
        self.settings.update(auto_finish=self.autofinish_var.get(), signup_password=self.password_var.get())
        self.settings.update(proxy_mode=self.proxy_mode_var.get(), proxy=self.proxy_var.get().strip(),
                             proxy_list=self.proxy_text.get("1.0", "end").strip())
        self.settings.update(provider=self.provider, server=self.server, country=self.country, country_name=self.country_name,
                             signup_url=self.link_var.get().strip(), flow=self.flow_var.get(),
                             query=self.query_var.get().strip())
        save_settings(self.settings)

    def _signup_url(self):
        """Link vào thẳng đã chuẩn hoá; sai thì báo và ném ValueError."""
        try:
            return shopee_signup.normalize_url(self.link_var.get())
        except ValueError as error:
            messagebox.showwarning("Link sai", str(error), parent=self)
            raise

    def _show_account(self, result):
        balance, price, country, source = result
        if country != self.country or source != self._source_text():
            return                      # kết quả cũ của quốc gia / nguồn / server trước
        self.balance_var.set(f"Số dư: {balance:.4f} USD")
        self._net_report_ok(self.provider)
        tiers = sorted(price.get("tiers", {}).items(), key=lambda kv: float(kv[0]))
        if tiers:
            self.price_var.set(f"Giá rẻ nhất: {price.get('cost')} USD · còn {price.get('count') or 0:,} số · "
                               f"{len(tiers)} mức giá")
        else:
            self.price_var.set(f"⚠ {self._source_text()} không có số Shopee ở {self.country_name}")
        self.tiers = tiers
        values = [f"{p}  ({n:,} số)" for p, n in tiers]
        self.max_price_box["values"] = values
        self.min_price_box["values"] = values
        self._update_range_info()

    def _load_active(self, items, provider="5totp"):
        added = 0
        for a in items:
            if a.get("serviceCode") != SHOPEE:
                continue
            if a["activationId"] in self.orders:
                continue
            phone = str(a.get("phoneNumber", ""))
            code = a.get("smsCode")
            try:
                country = int(a.get("countryCode"))
            except (TypeError, ValueError):
                country = None
            dial = self.phone_codes.get(country, "60" if country == MALAYSIA else "")
            self._add_order({
                "id": a["activationId"], "phone": phone, "country": country, "provider": provider,
                "phone_local": phone[len(dial):] if dial and phone.startswith(dial) else phone,
                "cost": a.get("activationCost"), "start_time": a.get("activationTime"),
                "status": "ok" if code else "waiting", "code": code,
            })
            added += 1
        self.log(f"Đã kết nối {self._label(provider)}. Tải {added} đơn Shopee đang mở.")

    def on_rent(self):
        if not self.client:
            messagebox.showwarning("Chưa kết nối", "Nhập API key rồi bấm Kết nối.", parent=self)
            return
        try:
            min_price, max_price = self._price_range()
        except ValueError:
            return
        try:
            qty = max(1, min(20, int(self.qty_var.get())))
        except (tk.TclError, ValueError):
            qty = 1
        client, country, cname, provider = self.client, self.country, self.country_name, self.provider
        if min_price and not getattr(client, "supports_min_price", True):
            self.log(f"{self._label()} không hỗ trợ giá min, bỏ qua giá min.")
            min_price = None
        self.rent_btn.configure(state="disabled")
        self.log(f"Đang thuê {qty} số {cname}{self._range_text(min_price, max_price)}…")

        def work():
            got, errors = [], []
            for _ in range(qty):
                try:
                    got.append(client.rent(max_price, min_price, country))
                except FiveTotpError as error:
                    errors.append(str(error))
                    if error.token in {"NO_BALANCE", "BAD_KEY", "BANNED", "NO_NUMBERS", "WRONG_MAX_PRICE", "BAD_PRICE"}:
                        break
            return got, errors

        def done(result):
            got, errors = result
            self.rent_btn.configure(state="normal")
            for order in got:
                order["provider"] = provider
                self._add_order(order)
                self.log(f"Thuê được +{order['phone']} · {order['cost']} USD · đơn {order['id']}")
            if got:
                self._select(got[-1]["id"])
            for err in errors:
                self.log(f"Thuê số lỗi: {err}", "error")
            self.on_refresh()

        def worker():
            try:
                self.events.put(("call", done, work()))
            except Exception as error:
                self.events.put(("call", done, ([], [f"{type(error).__name__}: {error}"])))
        threading.Thread(target=worker, daemon=True).start()

    def on_copy(self, field):
        ids = self.selected_ids(silent=True)
        values = [str(self.orders[i].get(field) or "") for i in ids]
        values = [v for v in values if v]
        if not values:
            if not ids:
                self.log("Chưa chọn đơn nào để copy.")
            elif field == "code":
                self.log("Đơn đang chọn chưa có mã OTP.")
            elif field == "profile":
                self.log("Đơn đang chọn chưa gắn với profile nào.")
            return
        self.clipboard_clear()
        self.clipboard_append("\n".join(values))
        self.log(f"Đã copy: {', '.join(values)}")

    def _set_status_action(self, label, fn, new_status, need, ids=None):
        """fn(client, activation_id) chạy nền với client đúng nguồn sim của từng đơn."""
        for oid in (ids if ids is not None else self.selected_ids()):
            o = self.orders[oid]
            client = self._client_for(o)
            if not client:
                self.log(f"Bỏ qua {o['phone']}: chưa kết nối {self._label(o.get('provider') or '5totp')}.")
                continue
            if o["status"] not in need:
                self.log(f"Bỏ qua {o['phone']}: không thể {label.lower()} khi đang '{STATUS_TEXT.get(o['status'])}'.")
                continue
            previous = o["status"]
            if new_status == "cancel":
                o["status"] = "cancelling"
                self._render(oid)

            def done(result, oid=oid, phone=o["phone"]):
                self.orders[oid]["status"] = new_status
                if new_status == "retry":
                    self.orders[oid]["code"] = None
                self._render(oid)
                self.log(f"{label} {phone}: {result}")
                self.on_refresh()

            def fail_safe(oid=oid, prev=previous, call=fn, client=client):
                try:
                    return call(client, oid)
                except Exception:
                    self.events.put(("revert", oid, prev))
                    raise
            self.run_bg(fail_safe, done, f"{label} {o['phone']}")

    def on_cancel(self):
        self.log("Hủy đơn: nếu nguồn sim chưa cho hủy (5totp chặn ~2 phút đầu) app sẽ tự thử lại.")
        self._set_status_action("Hủy", lambda c, i: c.cancel(i, wait_allowed=CANCEL_WAIT_SECONDS),
                                "cancel", {"waiting", "retry"})

    def on_cancel_all(self):
        """Hủy hàng loạt mọi số đang chờ mã (chưa nhận OTP)."""
        if not self.clients:
            messagebox.showwarning("Chưa kết nối", "Kết nối nguồn sim trước.", parent=self)
            return
        ids = [i for i, o in self.orders.items() if o["status"] in {"waiting", "retry"} and not o.get("code")]
        if not ids:
            messagebox.showinfo("Không có số", "Không có số nào đang chờ mã để hủy.", parent=self)
            return
        phones = ", ".join(self.orders[i]["phone_local"] for i in ids[:8]) + (" …" if len(ids) > 8 else "")
        if not messagebox.askyesno("Hủy hàng loạt", f"Hủy {len(ids)} số chưa có mã và hoàn tiền?\n{phones}",
                                   parent=self):
            return
        self.log(f"Hủy hàng loạt {len(ids)} số. Nguồn nào chưa cho hủy (5totp chặn ~2 phút đầu) app tự thử lại.")
        self._set_status_action("Hủy", lambda c, i: c.cancel(i, wait_allowed=CANCEL_WAIT_SECONDS),
                                "cancel", {"waiting", "retry"}, ids=ids)

    def _enable_drag_select(self, tree):
        """Nhấn giữ chuột trái và kéo để bôi chọn nhiều dòng liên tiếp."""
        state = {"anchor": None, "dragged": False}
        tree._drag_state = state

        def press(event):
            state["dragged"] = False
            state["anchor"] = tree.identify_row(event.y) or None

        def motion(event):
            anchor = state["anchor"]
            if not anchor or not tree.exists(anchor):
                return
            if event.y < 0:
                tree.yview_scroll(-1, "units")
            elif event.y > tree.winfo_height():
                tree.yview_scroll(1, "units")
            row = tree.identify_row(max(1, min(event.y, tree.winfo_height() - 2)))
            if not row:
                return
            items = tree.get_children("")
            a, b = items.index(anchor), items.index(row)
            if a == b and not state["dragged"]:
                return
            state["dragged"] = True
            tree.selection_set(items[min(a, b):max(a, b) + 1])

        tree.bind("<ButtonPress-1>", press, add="+")
        tree.bind("<B1-Motion>", motion, add="+")

    def on_finish(self):
        self._set_status_action("Hoàn tất", lambda c, i: c.finish(i),
                                "finished", {"ok", "waiting", "retry"})

    def on_retry(self):
        self._set_status_action("Xin mã mới", lambda c, i: c.request_another(i),
                                "retry", {"ok"})

    def on_clear_closed(self):
        for oid in [i for i, o in self.orders.items() if o["status"] in CLOSED]:
            del self.orders[oid]
            if self.tree.exists(oid):
                self.tree.delete(oid)

    def _on_cell_click(self, event):
        if getattr(self.tree, "_drag_state", {}).get("dragged") or event.state & 0x0005:
            return  # đang bôi chọn nhiều dòng / giữ Shift-Ctrl: không copy
        if self.tree.identify_region(event.x, event.y) != "cell":
            return
        field = {"#1": "phone_local", "#2": "phone", "#3": "code"}.get(self.tree.identify_column(event.x))
        row = self.tree.identify_row(event.y)
        if field and row in self.orders and self.orders[row].get(field):
            self.tree.selection_set(row)
            self.on_copy(field)

    def _on_double_click(self, _event):
        ids = self.selected_ids(silent=True)
        if ids:
            self.on_copy("code" if self.orders[ids[0]].get("code") else "phone_local")

    def _popup(self, event):
        row = self.tree.identify_row(event.y)
        if row:
            if row not in self.tree.selection():
                self.tree.selection_set(row)
            self.menu.tk_popup(event.x_root, event.y_root)

    def _profile_popup(self, event):
        """Menu chuột phải của bảng profile: thao tác trên các profile đang chọn."""
        row = self.ptree.identify_row(event.y)
        if not row:
            return
        if row not in self.ptree.selection():
            self.ptree.selection_set(row)
        count = len(self.ptree.selection())
        menu = tk.Menu(self, tearoff=0)
        menu.add_command(label=self._status(f"📱 Điền số ({count} profile)"), command=self.on_fill_selected)
        menu.add_command(label=self._status("🔢 Điền mã OTP"), command=self.on_fill_otp)
        menu.add_command(label=self._status("✅ Next + mật khẩu + Sign Up"), command=self.on_finish_selected)
        menu.add_separator()
        menu.add_command(label=self._status("📧 Gắn email (lấy username)"), command=self.on_add_email_selected)
        menu.add_command(label=self._status("🔑 Điền OTP email (Outlook)"), command=self.on_email_otp_selected)
        menu.add_command(label=self._status("🌐 Điền OTP email (mail web)"), command=self.on_email_otp_web_selected)
        menu.add_separator()
        groups = tk.Menu(menu, tearoff=0)
        for name in self.groups:
            groups.add_command(label=name, command=lambda n=name: self.on_move_group(n))
        self.theme.style_menu(menu)
        self.theme.style_menu(groups)
        menu.add_cascade(label=self._status("📂 Chuyển sang nhóm"), menu=groups,
                         state="normal" if self.groups else "disabled")
        menu.add_command(label=self._status("📋 Copy SĐT"), command=lambda: self.on_copy_profile_field("phone_local"))
        menu.add_command(label=self._status("📋 Copy OTP"), command=lambda: self.on_copy_profile_field("code"))
        menu.add_command(label=self._status("📋 Copy tên profile"), command=self.on_copy_profile_names)
        menu.add_separator()
        menu.add_command(label=self._status("🧹 Bỏ khỏi bảng (giữ profile)"), command=self.on_clear_profiles)
        menu.add_command(label=self._status(f"🗑 Xoá {count} profile khỏi GPM…"), command=self.on_delete_selected)
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    # ------------------------------------------------------------- GPM
    def _show_groups(self, groups):
        self.groups = {g["name"]: g["id"] for g in groups}
        names = list(self.groups)
        self.group_box["values"] = ["(không nhóm)"] + names
        default = next((n for n in names if "shop" in n.lower() and "malay" in n.lower()), None)
        self.group_var.set(default or "(không nhóm)")
        self.move_group_box["values"] = names
        if self.move_group_var.get() not in self.groups:
            self.move_group_var.set("")

    def _make_move_group_box(self, parent):
        """Ô chọn nhóm đích, đặt cạnh nút 'Chuyển nhóm'."""
        box = ttk.Frame(parent)
        ttk.Label(box, text="sang nhóm:").pack(side=tk.LEFT, padx=(0, 4))
        self.move_group_var = tk.StringVar()
        self.move_group_box = ttk.Combobox(box, textvariable=self.move_group_var, width=24, state="readonly",
                                           values=[])
        self.move_group_box.pack(side=tk.LEFT)
        return box

    def on_move_group(self, name=None):
        """Chuyển các profile đang chọn trong bảng sang nhóm GPM chọn ở ô bên cạnh."""
        targets = [self.profiles[i] for i in self.ptree.selection() if i in self.profiles]
        if not targets:
            messagebox.showinfo("Chưa chọn", "Chọn profile cần chuyển nhóm trong bảng profile.", parent=self)
            return
        name = name or self.move_group_var.get()
        group_id = self.groups.get(name)
        if not group_id:
            messagebox.showinfo("Chưa chọn nhóm", "Chọn nhóm đích ở ô bên cạnh nút 'Chuyển nhóm'.", parent=self)
            return
        self.log(f"Đang chuyển {len(targets)} profile sang nhóm '{name}'…")

        def work():
            client, moved, failed = GPMClient(), [], []
            for p in targets:
                try:
                    client.move_to_group(p["id"], group_id)
                    moved.append(p["name"])
                except Exception as error:
                    failed.append(f"{p['name']} ({error})")
            return moved, failed

        def done(result):
            moved, failed = result
            if moved:
                self.log(f"Đã chuyển {len(moved)} profile sang nhóm '{name}': {', '.join(moved)}")
            for item in failed:
                self.log(f"Chuyển nhóm lỗi: {item}", "error")
        self.run_bg(work, done, "Chuyển nhóm")

    @staticmethod
    def _parse_price(text):
        raw = text.split()
        if not raw:
            return None
        value = raw[0].replace(",", ".")
        float(value)                    # ValueError nếu không phải số
        return value                    # giữ nguyên chuỗi (vd "0.0342") để khớp đúng mức giá

    def _price_range(self, silent=False):
        """(min, max) dạng chuỗi hoặc None. Sai thì báo và ném ValueError."""
        try:
            low = self._parse_price(self.min_price_var.get())
            high = self._parse_price(self.max_price_var.get())
        except ValueError:
            if not silent:
                messagebox.showwarning("Giá sai", "Giá min/max phải là số, ví dụ 0.05", parent=self)
            raise
        if low and high and float(low) > float(high):
            if not silent:
                messagebox.showwarning("Giá sai", f"Giá min ({low}) lớn hơn giá max ({high}).", parent=self)
            raise ValueError("min > max")
        return low, high

    @staticmethod
    def _range_text(low, high):
        if low and high:
            return f" (giá {low}–{high} USD)" if low != high else f" (đúng mức {low} USD)"
        if low:
            return f" (giá ≥ {low} USD)"
        if high:
            return f" (giá ≤ {high} USD)"
        return ""

    def _update_range_info(self):
        try:
            low, high = self._price_range(silent=True)
        except ValueError:
            self.range_var.set("⚠ Khoảng giá không hợp lệ (phải là số, min ≤ max).")
            return
        if not low and not high:
            self.range_var.set("Để trống min/max = không giới hạn (max trống: lấy mức rẻ nhất có thể). "
                               "Áp dụng cho cả nút Thuê số và Điền số.")
            return
        inside = [(p, n) for p, n in self.tiers
                  if (not low or float(p) >= float(low)) and (not high or float(p) <= float(high))]
        stock = sum(n for _, n in inside)
        self.range_var.set(f"Khoảng giá{self._range_text(low, high)}: {len(inside)} mức, còn {stock:,} số. "
                           "Áp dụng cho cả nút Thuê số và Điền số.")

    # ------------------------------------------------- bảng profile
    def _render_profile(self, pid):
        pr = self.profiles[pid]
        order = self.orders.get(pr.get("order_id") or "", {})
        status = order.get("status")
        icon = self._copy_icon if self.theme.mode == "dark" else lambda v: v
        values = (icon(pr["name"]), pr.get("port") or "", self._status(pr.get("state", "")),
                  icon(order.get("phone_local", "")), icon(order.get("code") or ""),
                  self._status(STATUS_TEXT.get(status, status or "")), self._remain_text(order) if order else "",
                  self._cost_text(order) if order else "")
        tags = ("ok",) if status == "ok" else ("closed",) if status in CLOSED else ()
        if self.ptree.exists(pid):
            odd = ("odd",) if "odd" in self.ptree.item(pid, "tags") else ()
            self.ptree.item(pid, values=values, tags=tags + odd)
        else:
            self.ptree.insert("", tk.END, iid=pid, values=values, tags=tags)
            self._restripe(self.ptree)

    def _on_profile_select(self):
        """Giao diện tối: chọn một profile thì chọn luôn đơn của nó (hiện ở 'Đơn đang chọn')."""
        sel = self.ptree.selection()
        if self.theme.mode != "dark" or len(sel) != 1 or sel[0] not in self.profiles:
            return
        oid = self.profiles[sel[0]].get("order_id")
        if oid and self.tree.exists(oid):
            self.tree.selection_set(oid)
            self.tree.see(oid)

    COPY_ICON = "⧉"
    COPY_COLUMNS = {"name": "tên profile", "phone": "SĐT", "code": "mã OTP"}

    def _copy_icon(self, value):
        """Ô có nút copy (giao diện tối): biểu tượng ⧉ đứng đầu ô, bấm vào để copy giá trị."""
        return f"{self.COPY_ICON}   {value}" if value else ""

    def _profile_copy_target(self, event):
        """(nhãn, giá trị) nếu chuột đang ở nút ⧉ của ô Profile / Số / Mã OTP, ngược lại None."""
        if self.theme.mode != "dark" or self.ptree.identify_region(event.x, event.y) != "cell":
            return None
        col_id = self.ptree.identify_column(event.x)
        shown = self.ptree["displaycolumns"]
        index = int(col_id[1:]) - 1
        column = shown[index] if index < len(shown) else None
        row = self.ptree.identify_row(event.y)
        if column not in self.COPY_COLUMNS or row not in self.profiles:
            return None
        box = self.ptree.bbox(row, col_id)
        if not box or event.x - box[0] > 28:          # chỉ vùng biểu tượng ở đầu ô
            return None
        pr = self.profiles[row]
        order = self.orders.get(pr.get("order_id") or "", {})
        value = pr["name"] if column == "name" else order.get({"phone": "phone_local", "code": "code"}[column])
        return (self.COPY_COLUMNS[column], str(value)) if value else None

    def _on_profile_hover(self, event):
        self.ptree.configure(cursor="hand2" if self._profile_copy_target(event) else "")

    def _on_profile_cell_click(self, event):
        """Giao diện tối: bấm nút ⧉ trong ô Profile / Số / Mã OTP để copy."""
        if getattr(self.ptree, "_drag_state", {}).get("dragged") or event.state & 0x0005:
            return
        target = self._profile_copy_target(event)
        if target:
            label, value = target
            self.clipboard_clear()
            self.clipboard_append(value)
            self.log(f"Đã copy {label}: {value}")

    def _set_profile(self, pid, **changes):
        if pid in self.profiles:
            self.profiles[pid].update(changes)
            self._render_profile(pid)

    def _open_profiles(self):
        return [p for p in self.profiles.values() if p.get("port") and p.get("state") != "Đã đóng"]

    def _proxy_lines(self):
        return [line.strip() for line in self.proxy_text.get("1.0", "end").splitlines() if line.strip()]

    def _sync_proxy_mode(self):
        self.after_idle(self._relayout)
        each = self.proxy_mode_var.get() == "each"
        self.proxy_entry.configure(state="disabled" if each else "normal")
        if each:
            self.proxy_frame.pack(fill=tk.X, padx=8, pady=(0, 4), after=self._proxy_anchor)
        else:
            self.proxy_frame.pack_forget()
        self._update_proxy_info()

    def _update_proxy_info(self):
        try:
            count = max(1, min(12, int(self.pcount_var.get())))
        except (tk.TclError, ValueError):
            count = 0
        have = len(self._proxy_lines())
        mark = "✔" if have >= count else "⚠"
        self.proxy_info_var.set(f"{mark} Mỗi dòng 1 proxy: dòng 1 → profile 1, dòng 2 → profile 2… "
                                f"Đã nhập {have}/{count} proxy (định dạng như ô proxy GPM, vd host:port:user:pass).")

    def _proxies_for(self, count):
        """Danh sách proxy cho từng profile mới, hoặc None nếu thiếu (đã báo người dùng)."""
        if self.proxy_mode_var.get() != "each":
            return [self.proxy_var.get().strip()] * count
        lines = self._proxy_lines()
        if len(lines) < count:
            messagebox.showwarning("Thiếu proxy", f"Đang tạo {count} profile nhưng mới nhập {len(lines)} proxy.\n"
                                   "Nhập đủ mỗi dòng 1 proxy, hoặc giảm số profile, hoặc chọn 'Dùng chung'.",
                                   parent=self)
            return None
        if len(lines) > count:
            self.log(f"Có {len(lines)} proxy, chỉ dùng {count} dòng đầu cho {count} profile.")
        return lines[:count]

    @staticmethod
    def _proxy_short(proxy):
        """Ẩn user/pass khi ghi log: chỉ giữ host:port."""
        if not proxy:
            return "không proxy"
        body = proxy.split("://", 1)[-1]
        body = body.rsplit("@", 1)[-1]
        return ":".join(body.split(":")[:2])

    def on_create_profiles(self):
        try:
            count = max(1, min(12, int(self.pcount_var.get())))
        except (tk.TclError, ValueError):
            count = 1
        prefix = self.pname_var.get().strip() or "shopee_my"
        group_id = self.groups.get(self.group_var.get())
        proxies = self._proxies_for(count)
        if proxies is None:
            return
        each_proxy = self.proxy_mode_var.get() == "each"
        stamp = datetime.now().strftime("%m%d_%H%M")
        autonav = self.autonav_var.get()
        flow = self.flow_var.get()
        query = self.query_var.get().strip() or shopee_signup.DEFAULT_QUERY
        try:
            url = self._signup_url()
        except ValueError:
            return
        self._save_settings()
        # Ô lưới tính trên tổng số cửa sổ đang mở + mới, để tất cả cùng nằm trên màn hình.
        existing = self._open_profiles()
        total = len(existing) + count
        existing.sort(key=lambda p: p["slot"])
        for i, p in enumerate(existing):
            p["slot"] = i
        if existing:
            ports = [p["port"] for p in existing]
            self.run_bg(lambda: [place_window(port, i, total) for i, port in enumerate(ports)],
                        None, "Xếp cửa sổ")
        self.create_btn.configure(state="disabled")
        self.log(f"Đang tạo {count} profile, xếp {total} cửa sổ trên màn hình…")

        def one(i):
            slot = len(existing) + i
            name = f"{prefix}_{stamp}_{i + 1:02d}"
            proxy = proxies[i]
            if each_proxy:
                note = f"{name}: proxy {self._proxy_short(proxy)}"
                self.events.put(("call", lambda _r, note=note: self.log(note), None))
            try:
                pid = shopee_signup.create_profile(name, group_id, proxy)
            except Exception as error:
                self.events.put(("error", f"Tạo profile {name}: {error}"))
                return
            self.events.put(("call", lambda _r: (self.profiles.__setitem__(pid, {
                "id": pid, "name": name, "port": None, "state": "Đang mở…", "order_id": None, "slot": slot}),
                self._render_profile(pid)), None))
            try:
                port = shopee_signup.open_browser(pid, slot, total)
                self.events.put(("call", lambda _r: self._set_profile(pid, port=port, state="Đã mở trình duyệt"), None))
            except Exception as error:
                msg = f"Lỗi mở: {error}"[:60]
                self.events.put(("call", lambda _r: self._set_profile(pid, state=msg), None))
                self.events.put(("error", f"Mở {name}: {error}"))
                return
            if autonav:
                self._run_nav(pid, name, port, "flow", query, flow, url)

        def work():
            # Tạo lần lượt (GPM xử lý từng yêu cầu), mỗi profile mở trong luồng riêng cho nhanh.
            threads = []
            for i in range(count):
                t = threading.Thread(target=one, args=(i,), daemon=True)
                t.start()
                threads.append(t)
                time.sleep(1.5)
            for t in threads:
                t.join()

        def done(_r):
            self.create_btn.configure(state="normal")
            self.log("Đã xử lý xong các profile. Profile nào ở trạng thái '✅ Trang đăng ký' thì bấm 'Điền số'.")
        self.run_bg(work, done, "Tạo profile")

    def _notifier(self, pid):
        def notify(state):
            self.events.put(("call", lambda _r: self._set_profile(pid, state=state), None))
        return notify

    def _run_nav(self, pid, name, port, step, query, flow="google", url=shopee_signup.SIGNUP_URL):
        """Chạy (trong luồng nền hiện tại) một bước điều hướng cho một profile. Trả True nếu thành công."""
        notify = self._notifier(pid)
        fn = {"google": lambda: shopee_signup.google_search(port, query, notify),
              "shopee": lambda: shopee_signup.open_shopee_result(port, notify, site=shopee_signup.site_of(url)),
              "signup": lambda: shopee_signup.click_signup(port, notify),
              "direct": lambda: shopee_signup.direct_signup(port, notify, url),
              "flow": lambda: shopee_signup.run_flow(port, flow, query, notify, url)}[step]
        try:
            fn()
            return True
        except Exception as error:
            notify(f"Lỗi: {error}"[:70])
            self.events.put(("error", f"{name}: {error}"))
            return False

    def on_step(self, step):
        ids = list(self.ptree.selection()) or list(self.profiles)
        targets = [p for p in self._profile_targets(ids) if p.get("port")]
        if not targets:
            self.log("Không có profile đang mở. Tạo profile hoặc bấm '↻ Nạp profile đang mở'.")
            return
        query = self.query_var.get().strip() or shopee_signup.DEFAULT_QUERY
        flow = self.flow_var.get()
        try:
            url = self._signup_url()
        except ValueError:
            return
        self._save_settings()
        label = {"google": "Tìm Google", "shopee": "Vào Shopee", "signup": "Bấm Sign Up",
                 "direct": "Vào thẳng link đăng ký",
                 "flow": f"Luồng '{shopee_signup.FLOWS[self.flow_var.get()]}'"}[step]
        self.log(f"{label} cho {len(targets)} profile…")

        def work():
            results = []
            def one(pr):
                results.append(self._run_nav(pr["id"], pr["name"], pr["port"], step, query, flow, url))
            threads = [threading.Thread(target=one, args=(pr,), daemon=True) for pr in targets]
            for t in threads:
                t.start()
                time.sleep(0.5)
            for t in threads:
                t.join()
            return sum(results)
        self.run_bg(work, lambda ok: self.log(f"{label}: xong {ok}/{len(targets)} profile."), label)

    def on_arrange(self):
        opened = sorted(self._open_profiles(), key=lambda p: p["slot"])
        if not opened:
            return
        for i, p in enumerate(opened):
            p["slot"] = i
        self.run_bg(lambda: shopee_signup.arrange([p["port"] for p in opened]),
                    lambda _r: self.log(f"Đã xếp {len(opened)} cửa sổ."), "Xếp cửa sổ")

    def _profile_targets(self, ids):
        return [self.profiles[i] for i in ids if i in self.profiles and self.profiles[i].get("state") != "Đã đóng"]

    def on_load_running(self):
        """Nạp các profile GPM đang mở (thuộc nhóm đang chọn) vào bảng, ví dụ sau khi mở lại công cụ."""
        group_id = self.groups.get(self.group_var.get())

        def work():
            ports = running_profile_ports()
            found = []
            for prof in GPMClient().list_profiles():
                if prof["id"] in ports and (not group_id or prof.get("group_id") == group_id):
                    found.append((prof["id"], prof["name"], ports[prof["id"]]))
            return found

        def done(found):
            added = 0
            for pid, name, port in sorted(found, key=lambda x: x[1]):
                if pid in self.profiles:
                    self._set_profile(pid, port=port, state="Đang mở")
                    continue
                self.profiles[pid] = {"id": pid, "name": name, "port": port, "state": "Đang mở",
                                      "order_id": None, "slot": len(self.profiles)}
                self._render_profile(pid)
                added += 1
            where = f"nhóm '{self.group_var.get()}'" if group_id else "mọi nhóm"
            self.log(f"Tìm thấy {len(found)} profile đang mở ({where}), thêm mới {added} vào bảng.")
        self.run_bg(work, done, "Nạp profile")

    def _fill_profiles(self, targets):
        if not self.client:
            messagebox.showwarning("Chưa kết nối", "Chọn nguồn sim, nhập API key rồi bấm Kết nối.", parent=self)
            return
        if not targets:
            self.log("Không có profile nào cần điền số.")
            return
        try:
            min_price, max_price = self._price_range()
        except ValueError:
            return
        client = self.client
        query = self.query_var.get().strip() or shopee_signup.DEFAULT_QUERY
        flow = self.flow_var.get()
        try:
            url = self._signup_url()
        except ValueError:
            return
        country, cname, provider = self.country, self.country_name, self.provider
        if min_price and not getattr(client, "supports_min_price", True):
            self.log(f"{self._label()} không hỗ trợ giá min, bỏ qua giá min.")
            min_price = None
        self._save_settings()
        self.log(f"Đang thuê số {cname}{self._range_text(min_price, max_price)} và điền cho {len(targets)} profile…")

        def one(pr):
            pid = pr["id"]
            if not pr.get("port"):
                self.events.put(("call", lambda _r: self._set_profile(pid, state="Đang mở lại…"), None))
                try:
                    port = shopee_signup.open_browser(pid)
                except Exception as error:
                    msg = f"Lỗi mở: {error}"[:60]
                    self.events.put(("call", lambda _r: self._set_profile(pid, state=msg), None))
                    return
                pr["port"] = port
                self.events.put(("call", lambda _r: self._set_profile(pid, port=port), None))
            # Chỉ thuê số khi đã ở trang đăng ký, tránh mất tiền thuê số vô ích.
            try:
                ready = shopee_signup.on_signup_page(pr["port"])
            except Exception:
                ready = False
            if not ready and not self._run_nav(pid, pr["name"], pr["port"], "flow", query, flow, url):
                return
            self.events.put(("call", lambda _r: self._set_profile(pid, state="Đang thuê số…"), None))
            try:
                order = client.rent(max_price, min_price, country)
            except Exception as error:
                msg = f"Thuê lỗi: {error}"[:60]
                self.events.put(("call", lambda _r: self._set_profile(pid, state=msg), None))
                return
            order.update(profile=pr["name"], port=pr["port"], profile_id=pid, provider=provider)

            def attach(_r):
                self._add_order(order)
                self._set_profile(pid, order_id=order["id"], state="Đang điền số…")
                self.log(f"{pr['name']}: thuê +{order['phone']} · {order['cost']} USD")
            self.events.put(("call", attach, None))
            try:
                shopee_signup.fill_phone(pr["port"], order["phone_local"])
                self.events.put(("call", lambda _r: self._set_profile(pid, state="⏳ Đã điền số: bấm NEXT + captcha"), None))
            except Exception as error:
                msg = f"Điền lỗi: {error}"[:60]
                self.events.put(("call", lambda _r: self._set_profile(pid, state=msg), None))
                return
            threading.Thread(target=self._watch_sms, args=(pid, pr["name"], pr["port"]), daemon=True).start()

        def work():
            threads = [threading.Thread(target=one, args=(pr,), daemon=True) for pr in targets]
            for t in threads:
                t.start()
                time.sleep(0.3)
            for t in threads:
                t.join()
            return len(threads)
        self.run_bg(work, lambda n: (self.log(f"Xong điền số cho {n} profile. Tự bấm NEXT và giải captcha ở từng cửa sổ."),
                                     self.on_refresh()), "Điền số")

    def _watch_sms(self, pid, name, port):
        """Sau khi người dùng bấm NEXT + giải captcha: tự bấm Other Methods → SMS (chạy nền)."""
        def notify(text):
            self.events.put(("call", lambda _r: self._set_profile(pid, state=text), None))
        try:
            chose = shopee_signup.choose_sms(port, notify)
        except Exception as error:
            msg = f"{name}: không tự chọn được SMS ({error})"[:160]
            self.events.put(("call", lambda _r: self.log(msg), None))
            return
        if chose:
            self.events.put(("call", lambda _r: self.log(f"{name}: đã tự chọn gửi mã qua SMS"), None))

    def on_fill_all(self):
        if not self.profiles:
            self.log("Bảng profile đang trống. Bấm 'Tạo & mở profile', hoặc '↻ Nạp profile đang mở' "
                     "nếu profile đã mở từ trước (ví dụ sau khi mở lại công cụ).")
            return
        candidates = self._profile_targets(list(self.profiles))
        targets = [p for p in candidates if not p.get("order_id")]
        if not targets:
            has_number = sum(1 for p in candidates if p.get("order_id"))
            closed = len(self.profiles) - len(candidates)
            self.log(f"Không có profile nào cần điền số: {has_number} profile đã có số, {closed} profile đã đóng. "
                     "Muốn điền lại số mới thì chọn profile rồi bấm 'Điền số profile đã chọn'.")
            return
        self._fill_profiles(targets)

    def on_fill_selected(self):
        ids = list(self.ptree.selection())
        if not ids:
            messagebox.showinfo("Chưa chọn", "Chọn profile trong bảng profile.", parent=self)
            return
        self._fill_profiles(self._profile_targets(ids))

    def on_fill_otp(self):
        # Ưu tiên profile đang chọn; không thì đơn đang chọn.
        orders = [self.orders.get(self.profiles[i].get("order_id") or "") for i in self.ptree.selection()
                  if i in self.profiles]
        orders = [o for o in orders if o] or [self.orders[i] for i in self.selected_ids(silent=True)]
        if not orders:
            messagebox.showinfo("Chưa chọn", "Chọn profile (hoặc đơn) cần điền mã.", parent=self)
            return
        for o in orders:
            if not o.get("code"):
                self.log(f"+{o['phone']} chưa có mã OTP.")
            elif not o.get("port"):
                self.log(f"+{o['phone']} chưa gắn với profile nào.")
            else:
                self._fill_otp_for(o)

    def _fill_otp_for(self, o):
        code, port, name, pid = o["code"], o["port"], o.get("profile"), o.get("profile_id")
        self.log(f"Đang điền mã {code} vào '{name}'…")

        def done(_r):
            self._set_profile(pid, state="✅ Đã điền OTP")
            if self.autofinish_var.get():
                self.log(f"Đã điền mã {code} vào '{name}', đang tự hoàn tất đăng ký…")
                self._finish_for(pid, name, port)
            else:
                self.log(f"Đã điền mã {code} vào '{name}'. Làm tiếp các bước còn lại trong trình duyệt.")
        self.run_bg(lambda: shopee_signup.fill_otp(port, code), done, f"Điền mã {name}")

    def _make_finish_box(self, row):
        box = ttk.Frame(row)
        self.autofinish_var = tk.BooleanVar(value=self.settings.get("auto_finish", False))
        ttk.Checkbutton(box, text="Tự hoàn tất sau khi điền OTP", variable=self.autofinish_var,
                        command=self._save_settings).pack(side=tk.LEFT)
        ttk.Label(box, text="Mật khẩu:").pack(side=tk.LEFT, padx=(10, 4))
        self.password_var = tk.StringVar(value=self.settings.get("signup_password", ""))
        entry = ttk.Entry(box, textvariable=self.password_var, width=18, show="•")
        entry.pack(side=tk.LEFT)
        entry.bind("<FocusOut>", lambda e: self._save_settings())
        shown = tk.BooleanVar(value=False)
        ttk.Checkbutton(box, text="Hiện", variable=shown,
                        command=lambda: entry.configure(show="" if shown.get() else "•")).pack(side=tk.LEFT, padx=4)
        return box

    def _check_password(self):
        problem = shopee_signup.password_problem(self.password_var.get())
        if problem:
            self.log(f"⚠ {problem}")
        return problem is None

    def on_finish_selected(self):
        ids = list(self.ptree.selection())
        if not ids:
            messagebox.showinfo("Chưa chọn", "Chọn profile đã điền OTP trong bảng profile.", parent=self)
            return
        problem = shopee_signup.password_problem(self.password_var.get())
        if problem:
            messagebox.showwarning("Mật khẩu", problem, parent=self)
            return
        self._save_settings()
        for p in self._profile_targets(ids):
            if p.get("port"):
                self._finish_for(p["id"], p["name"], p["port"])
            else:
                self.log(f"{p['name']}: profile chưa mở.")

    def _finish_for(self, pid, name, port):
        if not self._check_password():
            self._set_profile(pid, state="⚠ Chưa có mật khẩu hợp lệ")
            return
        password = self.password_var.get()

        def notify(text):
            self.events.put(("call", lambda _r: self._set_profile(pid, state=text), None))

        def done(_r):
            self._set_profile(pid, state="🎉 Đã đăng ký + đăng nhập")
            self.log(f"🎉 {name}: đăng ký xong và đã đăng nhập.")
            if self.autoemail_var.get():
                self._auto_email(pid)
        self._set_profile(pid, state="Đang bấm Next…")
        self.run_bg(lambda: shopee_signup.finish_signup(port, password, notify), done, f"Hoàn tất {name}")

    def _auto_email(self, pid):
        """Tự gắn email cho profile vừa Sign Up xong (bỏ qua nếu profile đã có email)."""
        pr = self.profiles.get(pid)
        if not pr or not pr.get("port"):
            return
        if pid in self._profiles_with_email():
            self.log(f"{pr['name']}: đã có email, bỏ qua tự gắn email.")
            return
        if not self._free_emails():
            self.log(f"⚠ {pr['name']}: hết email trong kho, không tự gắn được. Dán thêm ở tab Gắn email Shopee.",
                     "error")
            return
        self.log(f"{pr['name']}: tự gắn email sau Sign Up – mở trang Add Email Address trong profile, "
                 "tool chờ tối đa 2 phút…")
        # Đợi Shopee chuyển trang sau đăng ký rồi mới vào trang email.
        self.after(3000, lambda: self._start_email_jobs([pr]))

    def on_close_profiles(self):
        targets = [p for p in self.profiles.values() if p.get("state") != "Đã đóng"]
        if not targets:
            return
        self.log(f"Đang đóng {len(targets)} profile…")
        for p in targets:
            def done(_r, pid=p["id"]):
                self._set_profile(pid, state="Đã đóng")
            self.run_bg(lambda pid=p["id"]: shopee_signup.close_profile(pid), done, f"Đóng {p['name']}")

    def on_delete_profiles(self):
        """Xoá mọi profile đang có trong bảng."""
        targets = list(self.profiles.values())
        if not targets:
            self.log("Bảng profile đang trống, không có gì để xoá.")
            return
        self._delete_profiles(targets, "tất cả")

    def on_delete_selected(self):
        """Xoá các profile đang chọn trong bảng."""
        targets = [self.profiles[i] for i in self.ptree.selection() if i in self.profiles]
        if not targets:
            messagebox.showinfo("Chưa chọn", "Chọn profile cần xoá trong bảng profile.", parent=self)
            return
        self._delete_profiles(targets, "đã chọn")

    def _delete_profiles(self, targets, what):
        names = "\n".join(p["name"] for p in targets[:12]) + ("\n…" if len(targets) > 12 else "")
        if not messagebox.askyesno("Xoá profile",
                                   f"Xoá VĨNH VIỄN {len(targets)} profile {what} khỏi GPMLogin?\n"
                                   f"Không khôi phục được.\n\n{names}", icon="warning", parent=self):
            return
        self.log(f"Đang xoá {len(targets)} profile…")
        for p in targets:
            def done(_r, pid=p["id"], name=p["name"]):
                self.profiles.pop(pid, None)
                if self.ptree.exists(pid):
                    self.ptree.delete(pid)
                self.log(f"Đã xoá {name}")
            self.run_bg(lambda pid=p["id"]: shopee_signup.delete_profile(pid), done, f"Xoá {p['name']}")

    def on_copy_profile_names(self, _event=None):
        """Copy tên profile đang chọn (không chọn thì copy tất cả trong bảng), mỗi tên 1 dòng."""
        ids = [i for i in self.ptree.selection() if i in self.profiles] or \
              [i for i in self.ptree.get_children() if i in self.profiles]
        names = [self.profiles[i]["name"] for i in ids]
        if not names:
            self.log("Bảng profile đang trống, không có tên để copy.")
            return
        self.clipboard_clear()
        self.clipboard_append("\n".join(names))
        self.log(f"Đã copy {len(names)} tên profile: {', '.join(names)}")

    def on_copy_profile_field(self, field):
        """Copy SĐT (phone_local) hoặc mã OTP (code) của các profile đang chọn, mỗi giá trị 1 dòng."""
        label = {"phone_local": "SĐT", "code": "mã OTP"}[field]
        ids = [i for i in self.ptree.selection() if i in self.profiles]
        if not ids:
            messagebox.showinfo("Chưa chọn", f"Chọn profile trong bảng để copy {label}.", parent=self)
            return
        values, missing = [], []
        for pid in ids:
            order = self.orders.get(self.profiles[pid].get("order_id") or "", {})
            (values.append(str(order[field])) if order.get(field) else missing.append(self.profiles[pid]["name"]))
        if missing:
            self.log(f"{len(missing)} profile chưa có {label}: {', '.join(missing)}")
        if not values:
            return
        self.clipboard_clear()
        self.clipboard_append("\n".join(values))
        self.log(f"Đã copy {len(values)} {label}: {', '.join(values)}")

    def on_clear_profiles(self):
        """Chỉ bỏ dòng khỏi bảng: không đóng, không xoá profile trong GPMLogin."""
        selected = [i for i in self.ptree.selection() if i in self.profiles]
        ids = selected or list(self.profiles)
        if not ids:
            return
        if not selected and not messagebox.askyesno(
                "Clear bảng profile",
                f"Bỏ {len(ids)} profile khỏi bảng?\n\nProfile vẫn giữ nguyên trong GPMLogin "
                "(không đóng, không xoá). Muốn hiện lại thì bấm \"↻ Nạp profile đang mở\".",
                parent=self):
            return
        for pid in ids:
            self.profiles.pop(pid, None)
            if self.ptree.exists(pid):
                self.ptree.delete(pid)
        self.log(f"Đã bỏ {len(ids)} profile khỏi bảng (profile trong GPM giữ nguyên).")

    # ----------------------------------------------------------- polling
    def _apply_status(self, oid, status, code):
        o = self.orders.get(oid)
        if not o or o["status"] in CLOSED or o["status"] == "cancelling":
            return
        if status == "ok" and code and code != o.get("code"):
            self.log(f"📩 OTP cho +{o['phone']}: {code}")
            self.bell()
            o["status"], o["code"] = status, code
            self._render(oid)
            self._select(oid)
            if o.get("profile_id"):
                self._set_profile(o["profile_id"], state="📩 Có mã OTP")
            if o.get("port") and self.autofill_var.get():
                self._fill_otp_for(o)
            return
        o["status"] = status
        if code:
            o["code"] = code
        self._render(oid)

    def _poll_loop(self):
        while not self.closed:
            time.sleep(POLL_SECONDS)
            for oid, o in list(self.orders.items()):
                if o["status"] not in {"waiting", "retry", "ok"}:
                    continue
                client = self._client_for(o)
                if not client:
                    continue
                if o.get("end") and datetime.now(timezone.utc) > o["end"] + timedelta(seconds=30):
                    self.events.put(("status", oid, "expired" if o["status"] != "ok" else "finished", None))
                    continue
                try:
                    result = client.status(oid)
                except FiveTotpError as error:
                    if error.token == "NO_ACTIVATION":
                        self.events.put(("status", oid, "expired", None))
                    continue
                except Exception:
                    continue
                self.events.put(("status", oid, result["status"], result["code"]))

    def _tick(self):
        for oid, o in self.orders.items():
            if o["status"] not in CLOSED:
                self._render(oid)
        if self.theme.mode == "dark":   # giữ sọc đúng sau khi thêm / xoá dòng
            self._restripe(self.tree)
            self._restripe(self.ptree)
        for sec in self.sections:       # tóm tắt trên tiêu đề nhóm đang thu gọn
            if sec["head"] is not None and sec["stash"] is not None:
                sec["head"].configure(text=self._section_text(sec))
        if not self.closed:
            self.after(1000, self._tick)

    def on_close(self):
        open_orders = [o for o in self.orders.values() if o["status"] in {"waiting", "retry"}]
        if open_orders and not messagebox.askyesno(
                "Còn đơn đang chờ",
                f"Còn {len(open_orders)} đơn đang chờ mã. Đóng cửa sổ thì app ngừng theo dõi "
                "(đơn hết hạn không có mã thường được nguồn sim tự hoàn tiền). Vẫn đóng?", parent=self):
            return
        self.closed = True
        self._save_settings()
        self.destroy()
        if self.standalone:
            self.master.destroy()


def main():
    root = tk.Tk()
    root.withdraw()
    OtpWindow(root, standalone=True)
    root.mainloop()


if __name__ == "__main__":
    main()
