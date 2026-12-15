"""Hai giao diện cho công cụ: "classic" (ttk mặc định của Windows) và "dark" (tối, kiểu thẻ hiện đại).

Dùng:
    theme = Theme(window)
    theme.apply("dark")      # hoặc "classic"; đổi lúc đang chạy được
    theme.color("#c00")      # màu đã đổi cho hợp nền hiện tại
    theme.style_menu(menu)   # menu chuột phải tạo sau

Giao diện tối:
- Mỗi LabelFrame thành một "thẻ": nền sáng hơn nền cửa sổ, viền mảnh, tiêu đề đậm màu nhấn.
- Nút chính (style Accent) màu xanh, nút xoá/hủy (style Danger) chữ đỏ.
- Bảng, ô nhập, combobox, nhật ký, menu đều theo nền tối.
Theme của ttk là chung cho cả ứng dụng Tk nên cửa sổ khác cùng tiến trình cũng đổi theo.
"""

import ctypes
import re
import sys
import tkinter as tk
from tkinter import ttk

MODES = {"classic": "Cổ điển (sáng)", "dark": "Tối chuyên nghiệp"}

# Bảng màu giao diện tối: xám trung tính + một màu nhấn xanh, kiểu ứng dụng doanh nghiệp.
BG = "#0b101a"        # nền cửa sổ
CARD = "#141d2c"      # nền thẻ / nhóm
FIELD = "#0e1521"     # nền ô nhập, bảng
STRIPE = "#101927"    # dòng chẵn/lẻ của bảng
BORDER = "#303e53"
TEXT = "#f1f5fc"
MUTED = "#b4c2d6"
FAINT = "#909fb6"
ACCENT = "#245bd6"
ACCENT_HOVER = "#316be8"
BTN = "#202d42"
BTN_HOVER = "#30425e"
SELECT = "#204780"
GREEN = "#49d6a4"
RED = "#ff818b"
YELLOW = "#f59e0b"

# Màu cố định trong code (viết cho nền sáng) -> màu tương ứng trên nền tối.
DARK_COLORS = {
    "#555": MUTED, "#666": MUTED, "#777": MUTED, "#888": FAINT, "#999": FAINT,
    "#080": GREEN, "#0a7a0a": GREEN, "#c00": RED, "#06c": "#60a5fa", "#b60": YELLOW, "#a60": YELLOW,
    "#e3f7e3": "",
}

# Biểu tượng emoji / ký hiệu trang trí: giao diện chuyên nghiệp bỏ đi, chỉ giữ chữ.
_ICONS = re.compile("[\U0001F000-\U0001FAFF\u2190-\u21FF\u2300-\u23FF\u25A0-\u25FF\u2600-\u27BF"
                    "\u2B00-\u2BFF\uFE0F\u200D]")


def clean_text(text):
    """Bỏ emoji/ký hiệu trang trí; nếu chỉ có ký hiệu (vd nút ✕) thì giữ nguyên."""
    cleaned = " ".join(_ICONS.sub(" ", text).split())
    return cleaned or text

# Lớp widget ttk được đổi sang style "Card.<lớp>" khi nằm trong thẻ.
CARD_CLASSES = {"TFrame", "TLabel", "TCheckbutton", "TRadiobutton"}
DANGER_MARKS = ("🗑", "✖", "Hủy", "Xoá")
TEXT_CLASSES = {"TButton", "TCheckbutton", "TRadiobutton"}   # chữ tĩnh, bỏ biểu tượng ở giao diện tối


class Tooltip:
    """Khung chú thích nhỏ hiện khi rê chuột vào widget; `text` là hàm trả về nội dung."""

    def __init__(self, widget, text, theme):
        self.widget, self.text, self.theme, self.tip = widget, text, theme, None
        widget.bind("<Enter>", self.show, add="+")
        widget.bind("<Leave>", self.hide, add="+")

    def show(self, _event=None):
        self.hide()
        dark = self.theme.mode == "dark"
        self.tip = tk.Toplevel(self.widget)
        self.tip.wm_overrideredirect(True)
        self.tip.attributes("-topmost", True)
        tk.Label(self.tip, text=self.text(), justify="left", wraplength=420, padx=8, pady=5,
                 bg=CARD if dark else "#ffffe1", fg=TEXT if dark else "#000",
                 highlightthickness=1, highlightbackground=BORDER if dark else "#888",
                 font=("Segoe UI", 9)).pack()
        self.tip.geometry(f"+{self.widget.winfo_rootx() + 16}+{self.widget.winfo_rooty() + 20}")

    def hide(self, _event=None):
        if self.tip:
            self.tip.destroy()
            self.tip = None


class Theme:
    def __init__(self, window):
        self.window = window
        self.style = ttk.Style(window)
        self.native = self.style.theme_use()     # theme gốc của Windows (vista / winnative)
        self.mode = "classic"
        self._saved = {}                          # widget -> cấu hình gốc của widget tk thường
        self.accent_buttons = set()               # nút được đánh dấu là nút chính

    # ------------------------------------------------------------ public
    def color(self, value):
        return DARK_COLORS.get(value, value) if self.mode == "dark" else value

    def apply(self, mode):
        self.mode = mode if mode in MODES else "classic"
        if self.mode == "dark":
            self.style.theme_use("clam")
            self._configure_dark_styles()
        else:
            self.style.theme_use(self.native)
            self.style.configure("Header.TLabel", font=("Segoe UI Semibold", 14))
            self.style.configure("Sub.TLabel", foreground="#666")
        self._walk(self.window)
        self._title_bar(self.mode == "dark")

    def style_menu(self, menu):
        if self.mode == "dark":
            menu.configure(bg=CARD, fg=TEXT, activebackground=SELECT, activeforeground="#ffffff",
                           disabledforeground=FAINT, relief="flat", borderwidth=1, font=("Segoe UI", 9))
        else:
            for key in ("bg", "fg", "activebackground", "activeforeground", "disabledforeground", "relief",
                        "borderwidth", "font"):
                menu.configure({key: menu.configure(key)[3]})   # về mặc định

    # ------------------------------------------------------------ ttk styles
    def _configure_dark_styles(self):
        s = self.style
        font = ("Segoe UI", 9)
        semibold = ("Segoe UI Semibold", 9)
        s.configure(".", background=BG, foreground=TEXT, fieldbackground=FIELD, bordercolor=BORDER,
                    lightcolor=BORDER, darkcolor=BORDER, troughcolor=BG, focuscolor=ACCENT,
                    selectbackground=SELECT, selectforeground="#ffffff", insertcolor=TEXT, font=font)
        s.map(".", foreground=[("disabled", FAINT)])

        s.configure("TFrame", background=BG)
        s.configure("Card.TFrame", background=CARD)
        s.configure("TLabel", background=BG, foreground=TEXT)
        s.configure("Card.TLabel", background=CARD, foreground=MUTED)          # nhãn tĩnh: xám
        s.configure("CardValue.TLabel", background=CARD, foreground=TEXT)     # giá trị (textvariable): trắng
        s.configure("Header.TFrame", background=BG)
        s.configure("Header.TLabel", background=BG, foreground=TEXT, font=("Segoe UI Semibold", 16))
        s.configure("Sub.TLabel", background=BG, foreground=FAINT, font=font)
        s.configure("Sub.Chip.TLabel", background=CARD, foreground=TEXT, font=semibold, padding=(10, 3),
                    relief="solid", borderwidth=1, bordercolor=BORDER)

        # Nhóm chức năng: thẻ viền mảnh, tiêu đề chữ trắng đậm (không màu mè).
        s.configure("TLabelframe", background=CARD, bordercolor=BORDER, lightcolor=CARD, darkcolor=CARD,
                    relief="solid", borderwidth=1, padding=(10, 4, 10, 8))
        s.configure("TLabelframe.Label", background=CARD, foreground=TEXT, font=("Segoe UI Semibold", 10))
        s.configure("Collapsed.TLabelframe", background=CARD, bordercolor=BORDER, lightcolor=CARD, darkcolor=CARD,
                    relief="solid", borderwidth=1, padding=0)
        s.configure("Collapsed.TLabelframe.Label", background=CARD)
        s.configure("Section.TLabel", background=CARD, foreground=TEXT, font=("Segoe UI Semibold", 10))
        s.configure("Section.Collapsed.TLabel", background=CARD, foreground=MUTED, font=("Segoe UI Semibold", 10))

        # Nút: phụ = viền mảnh trên nền thẻ, chính = xanh đặc, nguy hiểm = chữ đỏ, hover nền đỏ nhạt.
        s.configure("TButton", background=CARD, foreground=TEXT, bordercolor=BORDER, lightcolor=CARD,
                    darkcolor=CARD, focusthickness=0, padding=(9, 5), font=font)
        s.map("TButton", background=[("pressed", BTN_HOVER), ("active", BTN)],
              lightcolor=[("active", BTN)], darkcolor=[("active", BTN)],
              bordercolor=[("active", "#3b4252")], foreground=[("disabled", FAINT)])
        s.configure("Accent.TButton", background=ACCENT, foreground="#ffffff", bordercolor=ACCENT,
                    lightcolor=ACCENT, darkcolor=ACCENT, font=semibold)
        s.map("Accent.TButton", background=[("pressed", "#1d4ed8"), ("active", ACCENT_HOVER)],
              lightcolor=[("active", ACCENT_HOVER)], darkcolor=[("active", ACCENT_HOVER)],
              bordercolor=[("active", ACCENT_HOVER)])
        # Thanh tab phẳng, không dùng viền sáng mặc định của clam.
        s.configure("Nav.TFrame", background=BG)
        for style, color in (("Nav.TButton", MUTED), ("Active.Nav.TButton", "#81b6ff")):
            s.configure(style, background=BG, foreground=color, relief="flat", borderwidth=0,
                        bordercolor=BG, lightcolor=BG, darkcolor=BG, focuscolor=ACCENT,
                        focusthickness=1, padding=(14, 8), font=semibold)
            states = [("pressed", BTN), ("active", CARD), ("!active", BG)]
            s.map(style, background=states, lightcolor=states, darkcolor=states,
                  bordercolor=states, foreground=[("active", TEXT), ("!active", color)])
        s.configure("Danger.TButton", foreground="#f87171")
        s.map("Danger.TButton", background=[("pressed", "#450a0a"), ("active", "#2a1215")],
              lightcolor=[("active", "#2a1215")], darkcolor=[("active", "#2a1215")],
              bordercolor=[("active", "#7f1d1d")])

        for cls in ("TCheckbutton", "TRadiobutton"):
            for prefix, bg in (("", BG), ("Card.", CARD)):
                s.configure(prefix + cls, background=bg, foreground=TEXT, indicatorbackground=FIELD,
                            indicatorforeground=ACCENT, upperbordercolor=BORDER, lowerbordercolor=BORDER,
                            indicatormargin=(0, 0, 6, 0))
                s.map(prefix + cls, background=[("active", bg)],
                      indicatorbackground=[("selected", FIELD), ("active", BTN)])

        for cls in ("TEntry", "TCombobox", "TSpinbox"):
            s.configure(cls, fieldbackground=FIELD, foreground=TEXT, background=CARD, bordercolor=BORDER,
                        lightcolor=FIELD, darkcolor=FIELD, arrowcolor=MUTED, insertcolor=TEXT, padding=(4, 3))
            s.map(cls, fieldbackground=[("readonly", FIELD), ("disabled", CARD)],
                  foreground=[("disabled", FAINT)], bordercolor=[("focus", ACCENT)],
                  lightcolor=[("focus", ACCENT)], selectbackground=[("readonly", FIELD)],
                  selectforeground=[("readonly", TEXT)], arrowcolor=[("active", TEXT)])

        # Bảng: dòng cao, kẻ sọc nhẹ, tiêu đề cột chữ xám đậm, dòng chọn xanh đậm.
        s.configure("Treeview", background=FIELD, fieldbackground=FIELD, foreground=TEXT, bordercolor=BORDER,
                    lightcolor=BORDER, darkcolor=BORDER, rowheight=max(32, int(self.window.winfo_fpixels("22p"))), font=font)
        s.map("Treeview", background=[("selected", SELECT)], foreground=[("selected", "#ffffff")])
        s.configure("Treeview.Heading", background=BTN, foreground=TEXT, bordercolor=BORDER,
                    lightcolor=CARD, darkcolor=CARD, relief="flat", font=semibold, padding=(6, 8))
        s.map("Treeview.Heading", background=[("active", BTN)], foreground=[("active", TEXT)])

        s.configure("Vertical.TScrollbar", background=BTN, troughcolor=BG, bordercolor=BG, lightcolor=BTN,
                    darkcolor=BTN, arrowcolor=MUTED, gripcount=0, arrowsize=12)
        s.map("Vertical.TScrollbar", background=[("active", BTN_HOVER)])
        s.configure("Horizontal.TScrollbar", **s.configure("Vertical.TScrollbar"))
        s.map("Horizontal.TScrollbar", background=[("active", BTN_HOVER)])

    # ------------------------------------------------------------ widget tree
    def _walk(self, widget, in_card=False):
        cls = widget.winfo_class()
        dark = self.mode == "dark"
        if isinstance(widget, ttk.Widget):
            self._style_ttk(widget, cls, in_card, dark)
        else:
            self._style_tk(widget, cls, dark)
        in_card = in_card or cls == "TLabelframe"
        for child in widget.winfo_children():
            self._walk(child, in_card)

    def _style_ttk(self, widget, cls, in_card, dark):
        current = str(widget.cget("style")) if "style" in widget.keys() else ""
        if current.startswith(("Header.", "Sub.", "Section.", "Nav.")):
            return
        if cls in TEXT_CLASSES and "text" in widget.keys():
            original = self._original(widget, "text")
            widget.configure(text=clean_text(original) if dark else original)
        if cls in CARD_CLASSES:
            style = f"Card.{cls}" if dark and in_card else ""
            if style == "Card.TLabel" and str(widget.cget("textvariable")):
                style = "CardValue.TLabel"
            widget.configure(style=style)
        elif cls == "TButton":
            widget.configure(style=self._button_style(widget) if dark else "")
        elif cls == "TCombobox":
            self._style_combo_list(widget, dark)
        if cls == "TLabel":
            fg = self._original(widget, "foreground")
            if fg:
                widget.configure(foreground=self.color(fg))

    def _button_style(self, button):
        if button in self.accent_buttons:
            return "Accent.TButton"
        text = str(button.cget("text"))
        return "Danger.TButton" if any(mark in text for mark in DANGER_MARKS) else ""

    def _style_combo_list(self, combo, dark):
        try:
            popdown = combo.tk.eval(f"ttk::combobox::PopdownWindow {combo}")
            opts = (f"-background {FIELD} -foreground {TEXT} -selectbackground {SELECT} -selectforeground #ffffff"
                    if dark else "-background SystemWindow -foreground SystemWindowText "
                                 "-selectbackground SystemHighlight -selectforeground SystemHighlightText")
            combo.tk.eval(f"{popdown}.f.l configure {opts}")
        except tk.TclError:
            pass

    def _style_tk(self, widget, cls, dark):
        if cls in {"Text", "Listbox"}:
            dark_opts = {"bg": FIELD, "fg": TEXT, "insertbackground": TEXT, "selectbackground": SELECT,
                         "selectforeground": "#ffffff", "highlightthickness": 1, "highlightbackground": BORDER,
                         "highlightcolor": ACCENT, "relief": "flat"}
        elif cls in {"Canvas", "Toplevel", "Tk"}:   # cửa sổ: lộ ra ở lề quanh thanh đầu / thanh tab
            dark_opts = {"bg": BG}
        elif cls == "Label":
            dark_opts = {"bg": CARD}
        elif cls == "Frame":       # khung bọc của ScrolledText
            dark_opts = {"bg": CARD}
        elif cls == "Menu":
            self.style_menu(widget)
            return
        else:
            return
        saved = self._saved.setdefault(widget, {k: widget.cget(k) for k in dark_opts})
        if dark:
            widget.configure(dark_opts)
        else:
            widget.configure(saved)
        if cls == "Label":    # chữ màu (vd trạng thái mạng) đổi theo nền
            fg = self._original(widget, "fg")
            widget.configure(fg=self.color(fg))

    def _original(self, widget, option):
        """Màu gốc (lúc tạo widget) của một option, nhớ lại để đổi qua lại hai giao diện."""
        key = (widget, option)
        if key not in self._saved:
            self._saved[key] = str(widget.cget(option))
        return self._saved[key]

    def remember(self, widget, option, value):
        """Cập nhật màu gốc khi code đổi màu widget lúc chạy (vd trạng thái mạng)."""
        self._saved[(widget, option)] = value

    # ------------------------------------------------------------ Windows title bar
    def _title_bar(self, dark):
        if sys.platform != "win32":
            return
        try:
            self.window.update_idletasks()
            hwnd = ctypes.windll.user32.GetParent(self.window.winfo_id())
            value = ctypes.c_int(1 if dark else 0)
            for attr in (20, 19):   # DWMWA_USE_IMMERSIVE_DARK_MODE (Win10 20H1+ / bản cũ hơn)
                if ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(value),
                                                              ctypes.sizeof(value)) == 0:
                    break
            # Windows 11 hỗ trợ đặt trực tiếp màu thanh tiêu đề và đường viền.
            if sys.getwindowsversion().build >= 22000:
                for attr, color in ((34, BG), (35, BG), (36, TEXT)):
                    rgb = int.from_bytes(bytes.fromhex(color[1:]), "little")
                    value = ctypes.c_uint(rgb if dark else 0xffffffff)
                    ctypes.windll.dwmapi.DwmSetWindowAttribute(
                        hwnd, attr, ctypes.byref(value), ctypes.sizeof(value))
            ctypes.windll.user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, 0x0037)
        except Exception:
            pass
