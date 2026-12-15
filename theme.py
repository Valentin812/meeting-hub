# -*- coding: utf-8 -*-
"""Оформление: несколько готовых тем. Все строятся на одной основе (ttk «clam») и палитре,
поэтому цвета, шрифты и рамки полностью наши и одинаково работают на любой Windows.

«Как в Windows» выбирает «Офис» или «Графит» по режиму приложений в Windows.
Любую тему можно выбрать и закрепить вручную.
"""
import os

FONT = "Segoe UI"            # меняется вместе с темой (apply)
MONO = "Consolas"
READING_SIZES = {10: "Компактный", 11: "Обычный", 13: "Крупный"}
DEFAULT_READING_SIZE = 11


def reading_size(value):
    """Размер текста встреч в пунктах, дополнительно к системному масштабу."""
    return value if isinstance(value, int) and value in READING_SIZES else DEFAULT_READING_SIZE


def _pills(ok, rec, busy, meet, off):
    return {"ok": ok, "rec": rec, "busy": busy, "meet": meet, "off": off}


THEMES = {
    "office": dict(
        label="Офис", dark=False, font="Segoe UI", relief="flat",
        bg="#f6f7f9", surface="#ffffff", text="#202632", muted="#525e70", faint="#8591a2",
        sidebar="#eceff3", border="#d8dee7", accent="#175cc6", accent_fg="#ffffff", accent_hover="#124b9f",
        select="#dae7fc", select_fg="#153d78", hover="#e0e6ef", card="#ffffff", btn="#ffffff",
        me="#1959af", they="#704398",
        pill=_pills(("#def3ea", "#146144"), ("#ffe8e8", "#a92e2b"), ("#fff0cd", "#805009"),
                    ("#e5eefe", "#1c54a4"), ("#e5eaf0", "#465063"))),
    "graphite": dict(
        label="Графит", dark=True, font="Segoe UI", relief="flat",
        bg="#202124", surface="#292a2e", text="#f0f1f3", muted="#bbbec6", faint="#8b909b",
        sidebar="#18191c", border="#40434a", accent="#91bcff", accent_fg="#102643", accent_hover="#b2d1ff",
        select="#313f56", select_fg="#eaf2ff", hover="#33363b", card="#292a2e", btn="#292a2e",
        me="#9cc5ff", they="#d9b2f6",
        pill=_pills(("#233f36", "#90ddba"), ("#512e2d", "#ffaea5"), ("#4c3f29", "#f5d28f"),
                    ("#293950", "#a6caff"), ("#3b3e46", "#d1d3d9"))),
    "light": dict(
        label="Светлая", dark=False, font="Segoe UI", relief="flat",
        bg="#e9ebf4", surface="#f6f6fb", text="#1c233b", muted="#515d77", faint="#838da4",
        sidebar="#1e2743", dark_sidebar=True, border="#cdd3e4", accent="#454ec6", accent_fg="#ffffff",
        accent_hover="#343ba8", select="#d8dffe", select_fg="#28368b", hover="#dbe0ef", card="#f6f6fb", btn="#f6f6fb",
        me="#414bbf", they="#87439d",
        pill=_pills(("#d2f2e7", "#12634a"), ("#fde2e1", "#b42318"), ("#ffedcd", "#845000"),
                    ("#e1e6ff", "#3949b3"), ("#e9edf3", "#4a5568"))),
    "dark": dict(
        label="Тёмная", dark=True, font="Segoe UI", relief="flat",
        bg="#252d3e", surface="#30394c", text="#f1f3fc", muted="#b6c1d9", faint="#909db6",
        sidebar="#171e31", border="#434e66", accent="#acbaff", accent_fg="#172044", accent_hover="#c5ceff",
        select="#384c82", select_fg="#f8faff", hover="#343f58", card="#30394c", btn="#333d53",
        me="#acbaff", they="#dfb4ff",
        pill=_pills(("#1e4943", "#87e8cb"), ("#582f33", "#ffb4b0"), ("#51432a", "#f5d98a"),
                    ("#39487b", "#c2cdff"), ("#3a4150", "#d0d6df"))),
    "latte": dict(
        label="Латте", dark=False, font="Segoe UI", relief="flat",
        bg="#f1e8dc", surface="#fbf5eb", text="#3e2c22", muted="#6a5246", faint="#998574",
        sidebar="#e8dbca", border="#d7c5ae", accent="#905027", accent_fg="#ffffff", accent_hover="#783f1f",
        select="#eed0ad", select_fg="#512e1a", hover="#e1d3c2", card="#fbf5eb", btn="#fbf5eb",
        me="#8a4b1f", they="#2f6b6b",
        pill=_pills(("#dbe8cd", "#356426"), ("#f1cfc6", "#a3321f"), ("#f3e0b0", "#74540c"),
                    ("#e7d2b8", "#7a4a24"), ("#e5d9c9", "#6b5746"))),
    "cappuccino": dict(
        label="Капучино", dark=True, font="Segoe UI", relief="flat",
        bg="#42322b", surface="#4e3d35", text="#f4e8d8", muted="#ddc9b9", faint="#a89480",
        sidebar="#342824", border="#695347", accent="#f0b879", accent_fg="#33231a", accent_hover="#ffd198",
        select="#674b39", select_fg="#fff6ea", hover="#533f36", card="#4e3d35", btn="#59463e",
        me="#ffd29a", they="#b9e0d0",
        pill=_pills(("#58673f", "#e6f4cc"), ("#86463d", "#ffdcd2"), ("#7c6029", "#ffecb8"),
                    ("#80614a", "#ffe8cb"), ("#6a5646", "#e8d8c4"))),
    "mac": dict(
        label="Mac (светлая)", dark=False, font="Segoe UI", relief="flat",
        bg="#f6f6f8", surface="#ffffff", text="#1d1d1f", muted="#57575e", faint="#8e8e93",
        sidebar="#dcdde3", border="#c9c9d0", accent="#0a64d0", accent_fg="#ffffff", accent_hover="#0852aa",
        select="#0a64d0", select_fg="#ffffff", hover="#cfd0d8", card="#ffffff", btn="#ffffff",
        me="#0a64d0", they="#8944ab",
        pill=_pills(("#d4ecd6", "#1b6428"), ("#f8d9d6", "#aa2019"), ("#f6e6b8", "#6e5200"),
                    ("#d3e3f8", "#0953b6"), ("#dcdce2", "#4b4b52"))),
    "mac_dark": dict(
        label="Mac (тёмная)", dark=True, font="Segoe UI", relief="flat",
        bg="#262629", surface="#303034", text="#f2f2f7", muted="#b0b0b8", faint="#85858d",
        sidebar="#1c1c1f", border="#46464c", accent="#0a6fe0", accent_fg="#ffffff", accent_hover="#085ec8",
        select="#0a6fe0", select_fg="#ffffff", hover="#2c2c30", card="#303034", btn="#3d3d42",
        me="#6cb4ff", they="#d4a8f5",
        pill=_pills(("#2f4d35", "#a6e3ae"), ("#5c3639", "#ffb3ae"), ("#56482c", "#f5da8e"),
                    ("#2f4968", "#aad2ff"), ("#45454c", "#d0d0d8"))),
    "pixel": dict(
        label="Пиксель-арт", dark=True, font="Courier New", relief="pixel", bold=True,
        bg="#1a1c2c", surface="#262b44", text="#f4f4f4", muted="#94b0c2", faint="#566c86",
        border="#566c86", accent="#ffcd75", accent_fg="#1a1c2c", accent_hover="#ffe0a3",
        select="#3b5dc9", select_fg="#f4f4f4", hover="#333c57", card="#262b44", btn="#333c57",
        me="#73eff7", they="#ffcd75",
        pill=_pills(("#21666e", "#a7f070"), ("#b13e53", "#f4f4f4"), ("#ef7d57", "#1a1c2c"),
                    ("#3b5dc9", "#f4f4f4"), ("#333c57", "#94b0c2"))),
    "win95": dict(
        label="Windows 95", dark=False, font="Tahoma", relief="win95",
        bg="#c0c0c0", surface="#ffffff", text="#000000", muted="#404040", faint="#808080",
        border="#808080", accent="#000080", accent_fg="#ffffff", accent_hover="#1010a0",
        select="#000080", select_fg="#ffffff", hover="#d4d0c8", card="#ffffff", btn="#c0c0c0",
        me="#000080", they="#800080",
        pill=_pills(("#008000", "#ffffff"), ("#c00000", "#ffffff"), ("#ffff00", "#000000"),
                    ("#000080", "#ffffff"), ("#707070", "#ffffff"))),
}
ORDER = ["office", "graphite", "light", "dark", "latte", "cappuccino", "mac", "mac_dark", "pixel", "win95"]


def sidebar_colors(pal):
    """У светлой темы тёмная панель: надписи, поля и выделение берём из парной темы."""
    return THEMES["dark"] if pal.get("dark_sidebar") else pal


def enable_dpi_awareness():
    """Windows: программа сама рисует под масштаб экрана (125%, 150%…), иначе система растягивает
    картинку окна и текст «плывёт». Вызывать до создания окна Tk."""
    if os.name != "nt":
        return False
    import ctypes
    user32 = ctypes.windll.user32
    try:                                            # Windows 10 1703+: контекст «знает системный масштаб»
        user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-2)):
            return True
    except Exception:
        pass
    try:                                            # Windows 8.1+
        if ctypes.windll.shcore.SetProcessDpiAwareness(1) == 0:
            return True
    except Exception:
        pass
    try:                                            # Windows Vista+
        return bool(user32.SetProcessDPIAware())
    except Exception:
        return False


def dpi_state():
    """Для журнала: (масштаб экрана в %, рисует ли программа сама под масштаб)."""
    if os.name != "nt":
        return 100, True
    import ctypes
    try:
        dpi = ctypes.windll.user32.GetDpiForSystem()
    except Exception:
        dpi = 96
    try:
        aware = ctypes.windll.user32.IsProcessDPIAware() != 0
    except Exception:
        aware = False
    return round(dpi * 100 / 96), aware


def ui_scale(widget):
    """Во сколько раз крупнее 100% (1.0 — обычный экран, 1.25 — масштаб 125%)."""
    try:
        return max(1.0, min(3.0, float(widget.tk.call("tk", "scaling")) / (96.0 / 72.0)))
    except Exception:
        return 1.0


def work_area(widget, point=None):
    """Рабочая область без панели задач: у места щелчка либо у активного окна."""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes as w

        class MonitorInfo(ctypes.Structure):
            _fields_ = [("size", w.DWORD), ("screen", w.RECT), ("work", w.RECT), ("flags", w.DWORD)]

        try:
            user = ctypes.WinDLL("user32")
            user.GetForegroundWindow.restype = w.HWND
            user.GetMonitorInfoW.argtypes = [w.HANDLE, ctypes.POINTER(MonitorInfo)]
            if point is not None:
                user.MonitorFromPoint.argtypes = [w.POINT, w.DWORD]
                user.MonitorFromPoint.restype = w.HANDLE
                monitor = user.MonitorFromPoint(w.POINT(*point), 2)  # MONITOR_DEFAULTTONEAREST
            else:
                user.MonitorFromWindow.argtypes = [w.HWND, w.DWORD]
                user.MonitorFromWindow.restype = w.HANDLE
                hwnd = user.GetForegroundWindow() or widget.winfo_id()
                monitor = user.MonitorFromWindow(hwnd, 2)
            info = MonitorInfo(ctypes.sizeof(MonitorInfo))
            if monitor and user.GetMonitorInfoW(monitor, ctypes.byref(info)):
                r = info.work
                return r.left, r.top, r.right, r.bottom
        except (AttributeError, OSError):
            pass
    return 0, 0, widget.winfo_screenwidth(), widget.winfo_screenheight() - 48


def corner_geometry(area, width, height, margin):
    """У Tk «-N» — отступ от правого края, а «+-N» — координата монитора слева."""
    left, top, right, bottom = area
    width = max(1, min(width, right - left - 2 * margin))
    height = max(1, min(height, bottom - top - 2 * margin))
    return f"{width}x{height}+{right - margin - width}+{bottom - margin - height}"


def size(widget, w, h):
    """Размер окна «WxH» с учётом масштаба экрана, но не больше самого экрана."""
    k = ui_scale(widget)
    sw, sh = widget.winfo_screenwidth(), widget.winfo_screenheight()
    return f"{min(int(w * k), sw - 40)}x{min(int(h * k), sh - 80)}"


def windows_dark():
    if os.name != "nt":
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            return winreg.QueryValueEx(k, "AppsUseLightTheme")[0] == 0
    except OSError:
        return False


def resolve(mode):
    if not isinstance(mode, str) or mode not in THEMES:
        return "graphite" if windows_dark() else "office"
    return mode


def _configure_ttk(st, pal):
    f = pal["font"]
    bold = "bold" if pal.get("bold") else "normal"
    bg, sf, tx, br = pal["bg"], pal["surface"], pal["text"], pal["border"]
    kind = pal["relief"]
    st.theme_use("clam")
    if kind == "win95":
        light, dark3, thick, brd = "#ffffff", "#808080", 2, "#000000"
    elif kind == "pixel":
        light, dark3, thick, brd = br, br, 2, br
    else:
        light, dark3, thick, brd = br, br, 1, br
    st.configure(".", background=bg, foreground=tx, fieldbackground=sf, bordercolor=brd, lightcolor=light,
                 darkcolor=dark3, troughcolor=pal["hover"], focuscolor=bg, selectbackground=pal["select"],
                 selectforeground=pal["select_fg"], insertcolor=tx, font=(f, 10, bold))
    st.configure("TFrame", background=bg)
    side = pal.get("sidebar", bg)
    nav = sidebar_colors(pal)
    medium = ("Segoe UI Semibold", 10) if kind == "flat" else (f, 10, bold)
    st.configure("TLabel", background=bg, foreground=tx)
    st.configure("Side.TFrame", background=side)
    st.configure("Paper.TFrame", background=sf, fieldbackground=sf, lightcolor=sf, bordercolor=br)
    st.configure("Side.Small.TLabel", background=side, foreground=nav["muted"], font=(f, 10, bold))
    st.configure("Side.H2.TLabel", background=side, foreground=nav["text"], font=(f, 13, "bold"))
    st.configure("Side.Title.TLabel", background=side, foreground=nav["text"], font=(f, 16, "bold"))
    st.configure("Search.TLabel", background=nav["surface"], foreground=nav["muted"], font=(f, 9))
    st.configure("Rule.TFrame", background=br)
    st.configure("Meeting.TLabel", font=(f, 19 if kind == "flat" else 14, "bold"))
    st.configure("Compact.Meeting.TLabel", font=(f, 16 if kind == "flat" else 14, "bold"))
    st.configure("H2.TLabel", font=(f, 14 if kind == "flat" else 13, "bold"))
    st.configure("Muted.TLabel", foreground=pal["muted"])
    st.configure("Small.TLabel", foreground=pal["muted"], font=(f, 9, bold))
    st.configure("Warning.Small.TLabel", background=pal["pill"]["busy"][0], foreground=pal["pill"]["busy"][1],
                 font=(f, 9, "bold"), padding=(5, 2))
    st.configure("TSeparator", background=br)
    st.configure("TButton", background=pal["btn"], foreground=tx, bordercolor=brd, lightcolor=light,
                 darkcolor=dark3, borderwidth=thick, relief="raised" if kind == "win95" else "flat",
                 padding=(12, 8) if kind == "flat" else (12, 6), anchor="center", focuscolor=pal["accent"])
    st.map("TButton", background=[("pressed", pal["hover"]), ("active", pal["hover"]), ("disabled", bg)],
           foreground=[("disabled", pal["faint"])],
           relief=[("pressed", "sunken")] if kind == "win95" else [])
    st.configure("Side.TButton", background=nav["btn"], foreground=nav["text"], font=medium,
                 focuscolor=nav["accent"])
    st.configure("Add.Side.TButton", padding=(6, 5), font=medium)
    st.configure("Tool.TButton", padding=(7, 5), font=medium, foreground=tx)
    st.configure("Export.TButton", padding=(9, 5), font=medium)
    st.configure("Accent.TButton", background=pal["accent"], foreground=pal["accent_fg"], bordercolor=pal["accent"]
                 if kind != "win95" else brd, lightcolor=pal["accent"] if kind != "win95" else light,
                 darkcolor=pal["accent"] if kind != "win95" else dark3, font=(f, 10, "bold"), focuscolor=pal["accent_fg"])
    st.map("Accent.TButton", background=[("pressed", pal["accent_hover"]), ("active", pal["accent_hover"]),
                                         ("disabled", pal["hover"])],
           foreground=[("disabled", pal["faint"])])
    st.configure("TMenubutton", background=pal["btn"], foreground=tx, bordercolor=brd, lightcolor=light,
                 darkcolor=dark3, borderwidth=thick, relief="raised" if kind == "win95" else "flat",
                 padding=(10, 6), arrowcolor=tx)
    st.map("TMenubutton", background=[("active", pal["hover"])])
    st.configure("Tool.TMenubutton", padding=(7, 5), font=medium, arrowcolor=pal["muted"])
    for name in ("TEntry", "TSpinbox", "TCombobox"):
        st.configure(name, fieldbackground=sf, foreground=tx, bordercolor=brd, lightcolor=sf if kind != "win95"
                     else dark3, darkcolor=sf if kind != "win95" else light, padding=6, insertcolor=tx,
                     arrowcolor=tx, borderwidth=thick, relief="sunken" if kind == "win95" else "flat")
        st.map(name, bordercolor=[("focus", pal["accent"])] if kind != "win95" else [],
               fieldbackground=[("readonly", sf), ("disabled", bg)],
               foreground=[("disabled", pal["faint"])])
    st.configure("Side.TEntry", fieldbackground=nav["surface"], foreground=nav["text"],
                 insertcolor=nav["text"], padding=(round(28 * ui_scale(st.master)), 9, 6, 9))
    st.configure("TCheckbutton", background=bg, foreground=tx, indicatorcolor=sf, indicatorbackground=sf,
                 indicatorforeground=tx, focuscolor=pal["accent"])
    st.map("TCheckbutton", background=[("active", bg)], indicatorcolor=[("selected", pal["accent"])],
           foreground=[("disabled", pal["faint"])])
    st.configure("Private.TCheckbutton", foreground=pal["muted"])
    st.map("Private.TCheckbutton", foreground=[("selected", tx), ("active", tx)])
    st.configure("TRadiobutton", background=bg, foreground=tx, indicatorcolor=sf, focuscolor=pal["accent"])
    st.map("TRadiobutton", background=[("active", bg)], indicatorcolor=[("selected", pal["accent"])])
    st.configure("TNotebook", background=bg, bordercolor=br, lightcolor=bg, darkcolor=bg, tabmargins=(0, 4, 0, 0),
                 borderwidth=thick)
    st.configure("TNotebook.Tab", background=pal["hover"], foreground=pal["muted"], padding=(12, 8),
                 bordercolor=br, lightcolor=pal["hover"], darkcolor=pal["hover"], borderwidth=thick)
    st.configure("Settings.TNotebook.Tab", font=("Segoe UI", 10), padding=(7, 8))
    # В пять колонок должны помещаться и длинные названия при выборе моноширинной темы.
    st.configure("Theme.TRadiobutton", font=("Segoe UI", 10))
    st.configure("Meeting.TNotebook.Tab", font=medium, padding=(13 if kind == "flat" else 8, 9))
    st.map("TNotebook.Tab", background=[("selected", sf), ("active", pal["select"])],
           foreground=[("selected", tx), ("active", pal["select_fg"])],
           lightcolor=[("selected", sf)], darkcolor=[("selected", sf)], padding=[], expand=[])
    st.configure("Treeview", background=sf, fieldbackground=sf, foreground=tx, bordercolor=br, rowheight=34 if kind == "flat" else 30,
                 font=(f, 10, bold), lightcolor=sf, darkcolor=sf, borderwidth=thick)
    st.configure("Meetings.Treeview", rowheight=30, font=(f, 10, bold))
    st.map("Treeview", background=[("selected", pal["select"])], foreground=[("selected", pal["select_fg"])])
    st.configure("Treeview.Heading", background=pal["hover"], foreground=tx, relief="flat", padding=(8, 6),
                 bordercolor=br, lightcolor=pal["hover"], darkcolor=pal["hover"], font=(f, 10, "bold"))
    st.map("Treeview.Heading", background=[("active", pal["select"])])
    st.configure("TScrollbar", background=pal["border"] if kind != "win95" else "#c0c0c0", troughcolor=pal["hover"]
                 if kind != "win95" else "#e0e0e0", bordercolor=bg, arrowcolor=tx, lightcolor=pal["border"]
                 if kind != "win95" else light, darkcolor=pal["border"] if kind != "win95" else dark3,
                 relief="flat" if kind != "win95" else "raised", gripcount=0, arrowsize=14)
    st.map("TScrollbar", background=[("active", pal["muted"])] if kind != "win95" else [])
    st.configure("TProgressbar", background=pal["accent"], troughcolor=pal["hover"], bordercolor=br,
                 lightcolor=pal["accent"], darkcolor=pal["accent"], thickness=12)
    st.configure("TScale", background=bg, troughcolor=pal["hover"], bordercolor=br, lightcolor=pal["accent"],
                 darkcolor=pal["accent"])
    st.configure("TPanedwindow", background=bg)
    st.configure("Sash", background=bg, sashthickness=6)
    st.configure("TLabelframe", background=bg, bordercolor=br)
    st.configure("TLabelframe.Label", background=bg, foreground=tx)
    # Совсем маленькая «растяжка» полосы прокрутки и стрелок — как в стиле темы


def apply(root, mode="system", text_size=None):
    """Включить тему (ключ THEMES или system) и вернуть палитру окна."""
    global FONT
    name = resolve(mode)
    pal = dict(THEMES[name])
    pal["name"], pal["themed"] = name, True
    pal["reading_size"] = reading_size(text_size)
    FONT = pal["font"]
    from tkinter import ttk
    st = ttk.Style(root)
    try:
        _configure_ttk(st, pal)
    except Exception:
        pal["themed"] = False
    else:
        try:
            import modern
            pal["modern"] = modern.install(root, st, pal)       # скруглённые элементы; при сбое — обычный вид
        except Exception:
            pal["modern"] = []
    try:
        root.configure(bg=pal["bg"])
        for opt, val in (("Menu.background", pal["surface"]), ("Menu.foreground", pal["text"]),
                         ("Menu.activeBackground", pal["select"]), ("Menu.activeForeground", pal["select_fg"]),
                         ("Menu.relief", "flat"), ("Menu.borderWidth", 1),
                         ("Toplevel.background", pal["bg"]), ("Listbox.background", pal["surface"]),
                         ("Listbox.foreground", pal["text"]), ("Text.background", pal["surface"]),
                         ("Text.foreground", pal["text"]), ("TCombobox*Listbox.background", pal["surface"]),
                         ("TCombobox*Listbox.foreground", pal["text"]),
                         ("TCombobox*Listbox.selectBackground", pal["select"]),
                         ("TCombobox*Listbox.selectForeground", pal["select_fg"])):
            root.option_add("*" + opt, val)
        recolor(root, pal)
    except Exception:
        pass
    return pal


def recolor(widget, pal):
    """Пройти по уже созданным обычным (не ttk) виджетам: меню и окна."""
    import tkinter as tk
    for w in widget.winfo_children():
        try:
            if isinstance(w, tk.Menu):
                w.configure(background=pal["surface"], foreground=pal["text"], activebackground=pal["select"],
                            activeforeground=pal["select_fg"], font=(pal["font"], 10))
            elif isinstance(w, tk.Toplevel):
                w.configure(bg=pal["bg"])
        except tk.TclError:
            pass
        recolor(w, pal)


def text_style(widget, pal, paper=False):
    """tk.Text под тему: без рамки, с отступами, цветами палитры и тегами разметки."""
    f = pal["font"]
    size = pal["reading_size"]
    b = "bold"
    k = ui_scale(widget)
    padx, pady = (round(20 * k), round(12 * k)) if paper else (18, 14)
    medium = "Segoe UI Semibold" if f == "Segoe UI" else f
    widget.configure(bg=pal["surface"], fg=pal["text"], relief="flat", borderwidth=0, highlightthickness=0,
                     padx=padx, pady=pady, wrap="word", font=(f, size), insertbackground=pal["text"], spacing1=2,
                     spacing2=3, spacing3=4, selectbackground=pal["accent"], selectforeground=pal["accent_fg"],
                     inactiveselectbackground=pal["accent"])
    widget.tag_configure("first_h", font=(f, size + 3, b), spacing1=2, spacing3=6)
    widget.tag_configure("h", font=(f, size + 3, b), spacing1=round(14 * k), spacing3=6)
    widget.tag_configure("muted", foreground=pal["muted"])
    stamp = round(7.5 * size * k)
    widget.tag_configure("time", foreground=pal["muted"], font=(MONO, size - 1), tabs=(stamp,), lmargin2=stamp)
    widget.tag_configure("me", foreground=pal["me"], font=(f, size, b))
    widget.tag_configure("they", foreground=pal["they"], font=(f, size, b))
    widget.tag_configure("ai", foreground=pal["they"], font=(f, size, b))
    widget.tag_configure("hint", foreground=pal["muted"])
    widget.tag_configure("example", foreground=pal["me"], font=(medium, size), spacing1=round(14 * k),
                         lmargin2=round(26 * k), tabs=(round(26 * k),))
    widget.tag_configure("hover_example", underline=True)
    indent = round(38 * k)      # значок раздела 28 + отступ 10
    widget.tag_configure("marker", foreground=pal["me"])
    widget.tag_configure("bullet", lmargin1=round(10 * k), lmargin2=indent, tabs=(indent,), spacing3=5)
    widget.tag_configure("task", font=(medium, size + 1), tabs=(indent,), lmargin2=indent, spacing1=12, spacing3=6)
    widget.tag_configure("assignment", font=(medium, size))
    widget.tag_configure("details", foreground=pal["muted"], lmargin1=indent, lmargin2=indent,
                         spacing1=0, spacing3=10, font=(f, size - 1))
    widget.tag_configure("person", foreground=pal["text"], font=(medium, size - 1))
    widget.tag_configure("deadline", foreground=pal["me"], font=(medium, size - 1))
    widget.tag_configure("source_time", foreground=pal["me"], font=(medium, size - 1))
    widget.tag_configure("speech", spacing1=0, spacing3=round(16 * k), lmargin1=stamp, lmargin2=stamp)
    widget.tag_configure("note", foreground=pal["muted"], font=(f, size - 1), spacing1=round(14 * k))
    widget.tag_configure("now", background=pal["select"], foreground=pal["select_fg"])
    widget.tag_configure("found", background="#ffe27a", foreground="#1b1b1b")
    widget.tag_configure("now_word", background=pal["accent"], foreground=pal["accent_fg"], underline=True)
    widget.tag_configure("lead", font=(f, size + 1), spacing3=6, lmargin1=8, lmargin2=8)
    widget.tag_raise("sel")
