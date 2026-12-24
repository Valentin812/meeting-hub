# -*- coding: utf-8 -*-
"""Нестандартные элементы интерфейса: скруглённая «пилюля» статуса и список встреч карточками."""
import sys
import tkinter as tk
from tkinter import ttk, font as tkfont

import theme

CHIP = {"done": "ok", "text": "meet", "audio": "off", "busy": "busy", "error": "rec"}


def _pixel_rect(canvas, x1, y1, x2, y2, step, **kw):
    """Прямоугольник со ступенчатыми углами — для пиксельной темы."""
    s = step
    pts = [x1 + 2 * s, y1, x2 - 2 * s, y1, x2 - 2 * s, y1 + s, x2 - s, y1 + s, x2 - s, y1 + 2 * s, x2, y1 + 2 * s,
           x2, y2 - 2 * s, x2 - s, y2 - 2 * s, x2 - s, y2 - s, x2 - 2 * s, y2 - s, x2 - 2 * s, y2,
           x1 + 2 * s, y2, x1 + 2 * s, y2 - s, x1 + s, y2 - s, x1 + s, y2 - 2 * s, x1, y2 - 2 * s,
           x1, y1 + 2 * s, x1 + s, y1 + 2 * s, x1 + s, y1 + s, x1 + 2 * s, y1 + s]
    return canvas.create_polygon(pts, **kw)


def _round_rect(canvas, x1, y1, x2, y2, r, **kw):
    r = min(r, (x2 - x1) / 2, (y2 - y1) / 2)
    pts = [x1 + r, y1, x2 - r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y1 + r,
           x2, y2 - r, x2, y2 - r, x2, y2, x2 - r, y2, x2 - r, y2, x1 + r, y2,
           x1 + r, y2, x1, y2, x1, y2 - r, x1, y2 - r, x1, y1 + r, x1, y1 + r, x1, y1, x1 + r, y1]
    return canvas.create_polygon(pts, smooth=True, **kw)


class _Flow:
    """Раскладка «в строку с переносом» для уже созданной рамки: кнопки, не помещающиеся по ширине,
    уходят на следующую строку, а не за край окна."""

    def __init__(self, frame, items, vgap=6):
        self.frame, self.items, self.vgap = frame, items, vgap
        self._job = None
        frame.bind("<Configure>", lambda _e: self.relayout(), add="+")
        for widget, _gap in items:
            widget.bind("<Configure>", lambda _e: self.relayout(), add="+")
        self.relayout()

    def relayout(self):
        if self._job is None:
            try:
                self._job = self.frame.after_idle(self._layout)
            except tk.TclError:
                pass

    def _width(self):
        width = self.frame.winfo_width()
        w = self.frame
        while width <= 1 and w.master is not None:         # рамка ещё без размера — берём ширину родителя
            w = w.master
            width = w.winfo_width()
        return width if width > 1 else 10 ** 6

    def _layout(self):
        self._job = None
        try:
            width, x, y, row_h = self._width(), 0, 0, 0
            for widget, gap in self.items:
                if not widget.winfo_exists():
                    continue
                ww, wh = widget.winfo_reqwidth(), widget.winfo_reqheight()
                if x > 0:
                    x += gap
                    if x + ww > width:
                        x, y, row_h = 0, y + row_h + self.vgap, 0
                widget.place(in_=self.frame, x=x, y=y)
                x += ww
                row_h = max(row_h, wh)
            self.frame.configure(height=max(1, y + row_h))
        except tk.TclError:
            pass


def flowify(frame, vgap=6):
    """Переложить кнопки рамки (упакованные side="left") в строки с переносом. Вызывать после их создания."""
    items = []
    for widget in frame.pack_slaves():
        info = widget.pack_info()
        if info.get("side") != "left":
            continue
        pad = info.get("padx", 0)
        gap = int(pad[0] if isinstance(pad, (tuple, list)) else str(pad).split()[0] or 0)
        widget.pack_forget()
        items.append((widget, gap))
    try:
        frame.pack_configure(fill="x")
    except tk.TclError:
        pass
    frame._flow = _Flow(frame, items, vgap)
    return frame


def _limit_window_redraw(root):
    """Tk сам обновляет изменившиеся виджеты при Configure. Не просим Windows
    вдобавок перерисовать всех их потомков при изменении размера каждого."""
    import ctypes
    from ctypes import wintypes as w

    user = ctypes.windll.user32
    gcl_style, redraw = -26, 0x0001 | 0x0002  # CS_VREDRAW | CS_HREDRAW
    name = ctypes.create_unicode_buffer(32)
    # Только два локальных класса Tk нашего процесса, после появления рамки окна.
    for handle in (root.winfo_id(), int(root.frame(), 0)):
        hwnd = w.HWND(handle)
        if user.GetClassNameW(hwnd, name, len(name)) and name.value in ("TkChild", "TkTopLevel"):
            style = user.GetClassLongW(hwnd, gcl_style)
            if style & redraw:
                user.SetClassLongW(hwnd, gcl_style, style & ~redraw)


def _sizing_window():
    """Именно интерактивное перемещение/растяжение окна в потоке Tk."""
    import ctypes
    from ctypes import wintypes as w

    class ThreadInfo(ctypes.Structure):
        _fields_ = [("size", w.DWORD), ("flags", w.DWORD), ("windows", w.HWND * 6), ("caret", w.RECT)]

    info = ThreadInfo(ctypes.sizeof(ThreadInfo))
    tid = ctypes.windll.kernel32.GetCurrentThreadId()
    return ctypes.windll.user32.GetGUIThreadInfo(tid, ctypes.byref(info)) and info.flags & 2  # GUI_INMOVESIZE


def fill_window(body):
    """При растягивании окна пересчитываем панели и переносы строк после короткой паузы."""
    if not is_windows():
        body.pack(fill="both", expand=True)
        return
    root = body.master
    size = job = None

    def fit():
        nonlocal job
        job = None
        body.place(x=0, y=0, width=size[0], height=size[1])

    def resize(event):
        nonlocal size, job
        if event.widget is not root or size == (event.width, event.height):
            return  # в том числе перенос за заголовок без изменения размеров
        first = size is None
        size = event.width, event.height
        if first:
            _limit_window_redraw(root)
        if job is not None:
            root.after_cancel(job)
        if not first and _sizing_window():
            job = root.after(75, fit)
        else:
            fit()

    root.bind("<Configure>", resize, add="+")


def sash_preview(body, clamp):
    """При движении мыши ведём линию. Один раз перевёрстываем список и текст при отпускании."""
    guide = offset = None

    def press(event):
        nonlocal offset
        cancel()
        if str(body.identify(event.x, event.y)) == "0":
            offset = event.x - body.sashpos(0)
            return "break"                # не начинаем второе перетаскивание в самом ttk

    def drag(event):
        nonlocal guide
        if offset is not None:
            # Полупрозрачную линию Windows перемещает сама, не запрашивая у
            # всех виджетов под ней перерисовку на каждом шаге.
            if guide is None:
                guide = tk.Toplevel(body, bg=ttk.Style(body).lookup("TScale", "lightcolor"), cursor="sb_h_double_arrow")
                guide.overrideredirect(True)
                guide.transient(body.winfo_toplevel())
                guide.attributes("-alpha", .8)
            x = body.winfo_rootx() + clamp(event.x - offset)
            guide.geometry(f"3x{body.winfo_height()}+{x}+{body.winfo_rooty()}")
            return "break"                # не вызываем штатный Drag ttk на каждый пиксель

    def cancel(_event=None):
        nonlocal offset, guide
        if guide is not None:
            guide.destroy()
        offset = guide = None

    def release(event):
        if guide is not None and len(body.panes()) == 2:
            body.sashpos(0, clamp(event.x - offset))
        cancel()

    body.bind("<ButtonPress-1>", press)
    body.bind("<B1-Motion>", drag)
    body.bind("<ButtonRelease-1>", release)
    body.bind("<Unmap>", cancel)
    root = body.winfo_toplevel()
    root.bind("<Escape>", cancel, add="+")
    root.bind("<FocusOut>", lambda e: cancel() if e.widget is root else None, add="+")


def auto_scroll(widget, style="Vertical.TScrollbar", on_scroll=None):
    """Показывать полосу прокрутки у виджета с pack только при переполнении."""
    bar = ttk.Scrollbar(widget.master, style=style, command=widget.yview)

    def update(first, last):
        if float(first) <= 0 and float(last) >= 1:
            if bar.winfo_manager():
                bar.pack_forget()
        else:
            if not bar.winfo_manager():
                bar.pack(side="right", fill="y", before=widget)
            bar.set(first, last)
        if on_scroll:
            on_scroll()

    widget.configure(yscrollcommand=update)


class CornerPopup(tk.Toplevel):
    """Угловое уведомление. При длинном тексте прокручивается только содержимое, кнопки видны всегда."""

    def __init__(self, root, width=310, height=150, compact=False):
        super().__init__(root)
        self.withdraw()
        self.overrideredirect(True)
        self.attributes("-topmost", True)
        self._area = theme.work_area(root)
        self._job = None
        left, top, right, bottom = self._area
        k = theme.ui_scale(root)
        self._margin = round(12 * k)
        self._pad = 6 if compact else 10
        inset = 2 * (self._margin + self._pad + 1)
        self._limit = min(round(width * k), right - left - inset)
        self._height = min(round(height * k), bottom - top - inset)
        self.wrap = max(1, self._limit - 20)  # запас под полосу прокрутки
        panel = ttk.Frame(self, padding=self._pad, relief="solid", borderwidth=1)
        panel.pack(fill="both", expand=True)
        self.bar = ttk.Frame(panel)
        view = ttk.Frame(panel)
        view.pack(fill="both", expand=True)
        self._canvas = tk.Canvas(view, bd=0, highlightthickness=0, width=1, height=1,
                                 bg=ttk.Style(self).lookup("TFrame", "background"))
        self._canvas.pack(side="left", fill="both", expand=True)
        self.content = ttk.Frame(self._canvas)
        self._item = self._canvas.create_window(0, 0, anchor="nw", window=self.content)
        self._scroll = ttk.Scrollbar(view, command=self._canvas.yview)
        self._canvas.configure(yscrollcommand=self._scroll.set)
        self.bind("<MouseWheel>", lambda e: self._canvas.yview_scroll(-1 if e.delta > 0 else 1, "units"))

    def later(self, delay, callback):
        self._job = self.after(delay, callback)

    def destroy(self):
        if self._job is not None:
            self.after_cancel(self._job)
            self._job = None
        super().destroy()

    def button(self, text, command, primary=False):
        btn = ttk.Button(self.bar, text=text, command=command, width=0, padding=(8, 4),
                         style="Accent.TButton" if primary else "TButton")
        btn.pack(side="left", padx=(5, 0))

    def show(self):
        # Размеры известны лишь после заполнения заголовка, текста и кнопок.
        if self.bar.winfo_children():
            self.bar.pack(side="bottom", anchor="e", before=self._canvas.master, pady=(8, 0))
        self.update_idletasks()
        if self.bar.winfo_reqwidth() > self._limit:
            for btn in self.bar.winfo_children():
                btn.pack_configure(side="top", fill="x", padx=0, pady=1)
            self.update_idletasks()
        self._fit()
        self.content.bind("<Configure>", self._fit)
        self.deiconify()

    def _fit(self, _event=None):
        footer = self.bar.winfo_reqheight() + 8 if self.bar.winfo_manager() else 0
        height = self.content.winfo_reqheight()
        visible = max(1, min(height, self._height - footer))
        scroll = 0
        if visible < height:
            self._scroll.pack(side="right", fill="y", before=self._canvas)
            scroll = self._scroll.winfo_reqwidth()
        else:
            self._scroll.pack_forget()
        width = min(self._limit, max(self.content.winfo_reqwidth() + scroll, self.bar.winfo_reqwidth()))
        # Естественная ширина нужна, чтобы Tk сообщил о смене надписи,
        # например «Говорите…» → «Дописываю…», даже при той же высоте.
        limit = max(1, width - scroll)
        self._canvas.itemconfigure(self._item, width=limit if self.content.winfo_reqwidth() > limit else 0)
        self._canvas.configure(scrollregion=(0, 0, width - scroll, height))
        pad = 2 * (self._pad + 1)
        width, height = width + pad, visible + footer + pad
        # Например, после встречи одновременно появляются отложенное уведомление
        # и вопрос о записи. Не закрывать кнопки уже показанного окна.
        left, top, right, bottom = self._area
        for other in self.master.children.values():
            if other is self:
                break
            if not isinstance(other, CornerPopup) or other._area != self._area or not other.winfo_ismapped():
                continue
            x, y = other.winfo_rootx(), other.winfo_rooty()
            if y - top >= height + 2 * self._margin:
                bottom = min(bottom, y)
            elif x - left >= width + 2 * self._margin:
                right = min(right, x)
        self.geometry(theme.corner_geometry((left, top, right, bottom), width, height, self._margin))


def document(parent, pal, on_scroll=None):
    """Общая область чтения для документов и истории переписки."""
    text = tk.Text(parent, width=1, height=1, state="disabled")
    theme.text_style(text, pal, paper=True)
    text.pack(side="left", fill="both", expand=True)
    auto_scroll(text, "Paper.Vertical.TScrollbar", on_scroll)
    return text


class Appearance(ttk.Frame):
    """Выбор темы по миниатюре и пример текста в том же стиле, что и в расшифровке."""

    def __init__(self, master, mode, pal, preview):
        super().__init__(master)
        self.mode = tk.StringVar(self, mode)
        self.text_size = tk.IntVar(self, pal["reading_size"])
        self.tiles = {}
        height = round(84 * theme.ui_scale(self))
        heading = ttk.Frame(self)
        heading.pack(fill="x")
        ttk.Label(heading, text="Тема", style="H2.TLabel").pack(side="left")
        self.system_btn = ttk.Radiobutton(heading, variable=self.mode, value="system", command=preview)
        self.system_btn.pack(side="right")
        self._system_name = None

        grid = ttk.Frame(self)
        grid.pack(fill="x", pady=(12, 4))
        for dark in (False, True):
            names = [name for name in theme.ORDER if theme.THEMES[name]["dark"] == dark]
            row = 2 if dark else 0
            for col, name in enumerate(names):
                grid.columnconfigure(col, weight=1, uniform="themes")
                tile = tk.Canvas(grid, height=height, width=1, bd=0, highlightthickness=0, cursor="hand2")
                tile.grid(row=row, column=col, sticky="ew", padx=4)
                radio = ttk.Radiobutton(grid, text=theme.THEMES[name]["label"], variable=self.mode,
                                        value=name, command=preview, cursor="hand2", style="Theme.TRadiobutton")
                radio.grid(row=row + 1, column=col, pady=(5, 12))
                self.tiles[name] = tile
                tile.bind("<Configure>", lambda _e, n=name: self._draw(n))
                tile.bind("<Button-1>", lambda _e, r=radio: r.invoke())
                tile.bind("<Enter>", lambda _e, n=name: self._draw(n, hover=True))
                tile.bind("<Leave>", lambda _e, n=name: self._draw(n))

        ttk.Frame(self, height=1, style="Rule.TFrame").pack(fill="x", pady=(0, 12))
        ttk.Label(self, text="Размер текста", style="H2.TLabel").pack(anchor="w")
        ttk.Label(self, text="В итогах, задачах, расшифровках и чатах", style="Muted.TLabel").pack(anchor="w")
        sizes = ttk.Frame(self)
        sizes.pack(anchor="w", pady=(8, 8))
        for value, label in theme.READING_SIZES.items():
            ttk.Radiobutton(sizes, text=label, variable=self.text_size, value=value,
                            command=preview).pack(side="left", padx=(0, 24))
        self.sample = tk.Text(self, height=2, width=1, takefocus=False)
        self.sample.insert("end", "00:12   ", "time")
        self.sample.insert("end", "Анна\n", "they")
        self.sample.insert("end", "Покажем команде новый дизайн в пятницу.")
        self.sample.configure(state="disabled")
        self.sample.pack(fill="x")
        self.restyle(pal)

    def destroy(self):
        super().destroy()
        self.mode = self.text_size = None  # освобождаем в потоке Tk, до сборки циклических ссылок

    def restyle(self, pal):
        self.pal = pal
        self.update_system_label()
        theme.text_style(self.sample, pal)
        for name in self.tiles:
            self._draw(name)

    def update_system_label(self):
        name = theme.resolve("system")
        if name != self._system_name:
            self._system_name = name
            self.system_btn.configure(text=f'Как в Windows  ·  сейчас «{theme.THEMES[name]["label"]}»')
        return name

    def _draw(self, name, hover=False):
        cv, p = self.tiles[name], theme.THEMES[name]
        w, h = cv.winfo_width(), cv.winfo_height()
        if w <= 1:
            return
        cv.delete("all")
        selected = self.mode.get() == name
        edge = self.pal["accent"] if selected or hover else self.pal["border"]
        cv.configure(bg=self.pal["bg"])
        _round_rect(cv, 2, 2, w - 2, h - 2, 9, outline=edge, width=2 if selected else 1, fill=p["bg"])

        # Координаты в процентах: та же компоновка, что в главном окне.
        def block(x, y, width, height, color):
            cv.create_rectangle(round(w * x / 100), round(h * y / 100),
                                round(w * (x + width) / 100), round(h * (y + height) / 100),
                                fill=color, outline="")

        nav = theme.sidebar_colors(p)
        block(4, 8, 31, 83, p.get("sidebar", p["bg"]))
        block(7, 13, 5, 9, nav["accent"])
        block(15, 15, 16, 5, nav["text"])
        block(7, 28, 25, 9, nav["surface"])
        block(77, 10, 17, 9, p["accent"])
        block(6, 54, 27, 16, nav["select"])
        block(6, 54, 2, 16, nav["accent"])
        for y, length in ((44, 18), (60, 21), (77, 15)):
            block(10, y, length, 4, nav["select_fg"] if y == 60 else nav["muted"])
        block(39, 29, 36, 6, p["text"])
        block(39, 44, 56, 47, p["surface"])
        block(44, 53, 14, 6, p["accent"])
        block(44, 66, 45, 4, p["muted"])
        block(44, 77, 32, 4, p["muted"])


class Pill(tk.Canvas):
    """Скруглённая метка: текст на цветном фоне."""

    def __init__(self, master, pal, size=10):
        self.font = tkfont.Font(family=theme.FONT, size=size, weight="bold")
        self.h = max(28, self.font.metrics("linespace") + 10)          # при масштабе 125%+ метка выше
        super().__init__(master, height=self.h, width=120, highlightthickness=0, bd=0, bg=pal["bg"])
        self.pal = pal
        self._last = None
        self.bind("<Configure>", lambda _e: self._draw())

    def restyle(self, pal):
        self.pal = pal
        self.font.configure(family=theme.FONT)
        self._last = None

    def set(self, text, bg, fg, outer=None, dot=False):
        if outer and outer != self["bg"]:
            self.configure(bg=outer)
        key = (text, bg, fg, self["bg"], dot)
        if key == self._last:
            return
        self._last = key
        self.configure(width=self.font.measure(text) + (44 if dot else 28))
        self._draw()

    def _draw(self):
        if not self._last:
            return
        text, bg, fg, _, dot = self._last
        w, h = self.winfo_width(), self.h
        self.delete("all")
        if w < 32:
            return
        if self.pal.get("relief") == "pixel":
            _pixel_rect(self, 1, 2, w - 1, h - 2, 3, fill=bg, outline=bg)
        else:
            _round_rect(self, 1, 2, w - 1, h - 2, (h - 4) // 2, fill=bg, outline=bg)
        if dot:
            self.create_oval(13, h // 2 - 4, 21, h // 2 + 4, fill=fg, outline="")
        self.create_text(w // 2 + (8 if dot else 0), h // 2,
                         text=fit_line(text, self.font, w - (40 if dot else 24)), fill=fg, font=self.font)

    def cget_text(self):
        return self._last[0] if self._last else ""


def fit_line(text, font, width):
    """Первая строка с многоточием, если текст не помещается в доступную ширину."""
    text = " ".join(text.split())
    if font.measure(text) <= width:
        return text
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if font.measure(text[:mid].rstrip() + "…") <= width:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo].rstrip() + "…"


class MeetingList(ttk.Frame):
    """Список встреч карточками: день → встречи; заголовок, время и цветная метка состояния.

    rows: [{"day", "iid", "title", "info", "chip", "key"}]. Выбор — on_select(iid), двойной щелчок — on_open(iid).
    """

    def __init__(self, master, pal, on_select, on_open):
        super().__init__(master, style="Side.TFrame")
        self.pal = pal
        self.on_select, self.on_open = on_select, on_open
        self.scale = theme.ui_scale(self)
        self.canvas = tk.Canvas(self, highlightthickness=0, bd=0, bg=pal.get("sidebar", pal["bg"]),
                                width=round(282 * self.scale), takefocus=True)
        self.canvas.pack(side="left", fill="both", expand=True)
        auto_scroll(self.canvas, "Side.Vertical.TScrollbar", self._draw_visible)
        self.canvas.bind("<Configure>", self._draw_visible)
        self.canvas.bind("<Motion>", lambda e: self._hover(self._at(e.y)))
        self.canvas.bind("<Leave>", lambda _e: self._hover(None))
        self.canvas.bind("<Button-1>", self._click)
        self.canvas.bind("<Double-Button-1>", self._double_click)
        self.canvas.bind("<MouseWheel>", self._on_wheel)
        self.canvas.bind("<Down>", lambda _e: self.move(1))
        self.canvas.bind("<Up>", lambda _e: self.move(-1))
        self.canvas.bind("<Return>", lambda _e: self.selected and self.on_open(self.selected))
        self.title_font = tkfont.Font(**self._title_spec())
        self.small_font = tkfont.Font(family=theme.FONT, size=9)
        self.day_font = tkfont.Font(family=theme.FONT, size=9, weight="bold")
        self.cards = {}
        self.order = []
        self.selected = None
        self.hover = None
        self._structure = None
        self._height = round(68 * self.scale)
        self._width = 0
        self._visible = set()

    @staticmethod
    def _title_spec():
        """Полужирный Segoe UI выглядит легче жирного; у ретро-тем остаётся свой шрифт."""
        if theme.FONT == "Segoe UI":
            return {"family": "Segoe UI Semibold", "size": 11}
        return {"family": theme.FONT, "size": 10, "weight": "bold"}

    def _on_wheel(self, e):
        if self.canvas.yview() != (0.0, 1.0):
            self.canvas.yview_scroll(int(-e.delta / 120) or (-1 if e.delta > 0 else 1), "units")

    def _at(self, y):
        y = self.canvas.canvasy(y)
        for iid in self._visible:
            if 0 <= y - self.cards[iid]["top"] < self._height:
                return iid

    def _click(self, event):
        self.select(self._at(event.y), notify=True)

    def _double_click(self, event):
        iid = self._at(event.y)
        if iid is not None and iid == self.selected:
            self.on_open(iid)
        else:
            self.select(iid, notify=True)

    def move(self, step):
        if self.order:
            i = self.order.index(self.selected) if self.selected in self.cards else -1
            self.select(self.order[min(len(self.order) - 1, max(0, i + step))], notify=True)
        return "break"

    # --- данные
    def rows(self):
        return list(self.order)

    def exists(self, iid):
        return iid in self.cards

    def set_pal(self, pal):
        self.pal = pal
        for f in (self.small_font, self.day_font):
            f.configure(family=theme.FONT)
        self.title_font.configure(**{"weight": "normal", **self._title_spec()})
        self.canvas.configure(bg=pal.get("sidebar", pal["bg"]))
        self._layout()

    def _layout(self):
        # Один холст без отдельного окна Windows на каждую встречу и дату.
        # Считаем координаты всего списка, рисуем только видимую часть.
        y, day = 0, None
        heading = self.day_font.metrics("linespace") + 6
        for i, iid in enumerate(self.order):
            card = self.cards[iid]
            card["tag"] = f"card{i}"
            card["heading"] = None
            if day != card["row"]["day"]:
                day = card["row"]["day"]
                y += 18 if i else 6
                card["heading"] = y + heading // 2
                y += heading + 6
            card["top"] = y + 1
            y += self._height + 2
        self._total = max(1, y)
        self.canvas.configure(scrollregion=(0, 0, 0, self._total))
        self._width = 0
        self._draw_visible()

    def set_rows(self, rows):
        structure = [(r["day"], r["iid"]) for r in rows]
        if structure != self._structure:
            self.hover = None
            self.canvas.configure(cursor="")
            self.cards = {r["iid"]: {"row": r} for r in rows}
            self.order = list(self.cards)
            self._structure = structure
            self.selected = None
            self._layout()
            return
        for r in rows:
            card = self.cards[r["iid"]]
            if card["row"] != r:
                card["row"] = r
                self._paint(r["iid"])

    def set_progress(self, iid, chip):
        if iid in self.cards:
            row = self.cards[iid]["row"]
            if row["chip"] != chip or row["key"] != "busy":
                row.update(key="busy", chip=chip)
                self._paint(iid)

    def _draw_visible(self, _event=None):
        cv = self.canvas
        width = cv.winfo_width()
        if width <= 1:
            return
        if width != self._width:
            self._width = width
            self._visible.clear()
            cv.delete("all")
        # Запас в одну строку: вверху и внизу могут быть видны только даты.
        top = cv.canvasy(0)
        bottom = top + cv.winfo_height() + self._height
        visible = set()
        for iid in self.order:
            y = self.cards[iid]["top"]
            if y > bottom:
                break
            if y + self._height >= top:
                visible.add(iid)
        for iid in self._visible - visible:
            cv.delete(self.cards[iid]["tag"])
        added = visible - self._visible
        self._visible = visible
        for iid in added:
            self._paint(iid)
        if self.hover is not None:
            self._hover(self._at(cv.winfo_pointery() - cv.winfo_rooty()))

    def _hover(self, iid):
        if iid == self.hover:
            return
        old, self.hover = self.hover, iid
        self.canvas.configure(cursor="hand2" if iid else "")
        if old in self.cards:
            self._paint(old)
        if iid in self.cards:
            self._paint(iid)

    def _paint(self, iid):
        if iid not in self._visible:
            return
        card = self.cards[iid]
        cv, row, tag = self.canvas, card["row"], card["tag"]
        w, h, top = self._width, self._height, card["top"]
        pal = theme.sidebar_colors(self.pal)
        sel = iid == self.selected
        pad = round(14 * self.scale)
        r = round(11 * self.scale) if pal["relief"] == "flat" else 0
        cv.delete(tag)
        if card["heading"] is not None:
            day, y = row["day"].upper(), card["heading"]
            cv.create_text(15, y, anchor="w", font=self.day_font, fill=pal["muted"], text=day, tags=tag)
            cv.create_line(30 + self.day_font.measure(day), y, w - 12, y, fill=pal["border"], tags=tag)
        if sel or iid == self.hover:
            bg = pal["select"] if sel else pal["hover"]
            _round_rect(cv, 0, top, w, top + h, r, fill=bg, outline="", tags=tag)
        if sel and pal["select"] != pal["accent"]:
            cv.create_line(3, top + pad, 3, top + h - pad, fill=pal["accent"], width=round(3 * self.scale),
                           capstyle="round", tags=tag)
        cv.create_text(pad, top + h * .31, anchor="w", font=self.title_font, fill=pal["select_fg"] if sel else pal["text"],
                       text=fit_line(row["title"], self.title_font, w - 2 * pad), tags=tag)
        bg, fg = pal["pill"][CHIP.get(row["key"], "off")]
        chip = row["chip"]
        end = w - pad
        start = end - self.small_font.measure(chip) - pad
        y, dy = top + round(h * .7), round(10 * self.scale)
        if pal["relief"] == "flat":
            if sel and pal["select"] == pal["accent"]:
                fg = pal["select_fg"]
            radius = round(3 * self.scale)
            cv.create_oval(start, y - radius, start + 2 * radius, y + radius, fill=fg, outline="", tags=tag)
            cv.create_text(end, y, anchor="e", font=self.small_font, fill=fg, text=chip, tags=tag)
        else:
            cv.create_rectangle(start, y - dy, end, y + dy, fill=bg, outline="", tags=tag)
            cv.create_text((start + end) / 2, y, font=self.small_font, fill=fg, text=chip, tags=tag)
        cv.create_text(pad, y, anchor="w", font=self.small_font, fill=pal["select_fg"] if sel else pal["muted"],
                       text=fit_line(row["info"], self.small_font, start - 2 * pad), tags=tag)

    def select(self, iid, notify=False):
        if iid not in self.cards:
            return
        if notify:
            self.canvas.focus_set()
        old, self.selected = self.selected, iid
        if old == iid and not notify:
            return                     # фоновое обновление статуса не сбрасывает прокрутку списка
        if old in self.cards:
            self._paint(old)
        if old != iid:
            self._paint(iid)
        self.see(iid)
        if notify and old != iid:
            self.on_select(iid)

    def see(self, iid):
        top = self.cards[iid]["top"]
        view = self.canvas.canvasy(0)
        if top < view or top + self._height > view + self.canvas.winfo_height():
            self.canvas.yview_moveto(max(0.0, (top - 40) / self._total))


def level_images(root, pal):
    """Шесть состояний шкалы, общие для микрофона и звука ПК. Обновляем без создания картинок в цикле."""
    k = theme.ui_scale(root)
    meters = []
    for level in range(6):
        image = tk.PhotoImage(master=root, width=round(31 * k), height=round(14 * k))
        for i in range(5):
            x = round((5 + 5 * i) * k)
            image.put(pal["pill"]["ok"][1] if i < level else pal["faint"],
                      to=(x, round((8 - i * 2) * k), x + round(3 * k), round(14 * k)))
        meters.append(image)
    return meters


def icon_factory(root, k):
    """Линейные пиктограммы в одном масштабе. Отступ до текста — часть картинки."""
    from PIL import Image, ImageDraw, ImageTk

    def icon(symbol, color, tile=None, gap=6, size=16):
        im = Image.new("RGBA", (64, 64))
        draw = ImageDraw.Draw(im)

        def line(*points):
            draw.line(points, fill=color, width=6, joint="curve")

        if symbol == "notes":
            draw.rounded_rectangle((10, 4, 54, 60), radius=7, outline=color, width=6)
            for y, end in ((20, 43), (32, 43), (44, 35)):
                line(21, y, end, y)
        elif symbol == "tasks":
            for y in (18, 45):
                line(3, y, 11, y + 8, 24, y - 9)
                line(32, y, 60, y)
        elif symbol == "wave":
            for i, height in enumerate((9, 20, 28, 16, 8)):
                x = 6 + 13 * i
                line(x, 32 - height, x, 32 + height)
        elif symbol in ("mic", "mic_off"):
            draw.rounded_rectangle((20, 2, 44, 39), radius=12, fill=color)
            draw.arc((10, 4, 54, 49), 0, 180, fill=color, width=6)
            line(32, 46, 32, 60)
            line(18, 60, 46, 60)
            if symbol == "mic_off":
                draw.line((5, 5, 59, 59), fill=(0, 0, 0, 0), width=15)
                line(5, 5, 59, 59)
        elif symbol == "record":
            draw.ellipse((2, 2, 62, 62), outline=color, width=5)
            draw.ellipse((17, 17, 47, 47), fill=color)
        elif symbol == "stop":
            draw.rounded_rectangle((7, 7, 57, 57), radius=9, fill=color)
        elif symbol == "open":
            line(10, 54, 53, 11)
            line(16, 10, 54, 10, 54, 48)
        elif symbol == "power":
            draw.arc((4, 5, 60, 61), -55, 235, fill=color, width=6)
            line(32, 1, 32, 31)
        elif symbol == "monitor":
            draw.rounded_rectangle((2, 6, 62, 47), radius=7, outline=color, width=5)
            line(32, 46, 32, 58)
            line(16, 58, 48, 58)
        elif symbol == "lock":
            draw.rounded_rectangle((8, 24, 56, 61), radius=8, outline=color, width=5)
            draw.arc((17, 1, 47, 37), 180, 360, fill=color, width=5)
            for x in (19, 45):
                line(x, 18, x, 25)
            line(32, 37, 32, 48)
        elif symbol == "copy":
            draw.rounded_rectangle((19, 19, 60, 60), radius=7, outline=color, width=5)
            line(11, 44, 5, 44, 5, 5, 44, 5, 44, 11)
        elif symbol in ("bell", "silent"):
            draw.arc((11, 6, 53, 50), 180, 360, fill=color, width=5)
            line(13, 27, 12, 38, 6, 47, 58, 47, 52, 38, 51, 27)
            draw.arc((24, 47, 40, 62), 0, 180, fill=color, width=5)
            if symbol == "silent":
                line(4, 3, 60, 60)
        elif symbol == "people":
            draw.ellipse((9, 6, 34, 31), outline=color, width=6)
            draw.arc((0, 37, 43, 74), 180, 360, fill=color, width=6)
            draw.arc((29, 6, 54, 31), -80, 80, fill=color, width=6)
            draw.arc((19, 37, 62, 74), 275, 360, fill=color, width=6)
        elif symbol == "decision":
            line(5, 33, 24, 51, 59, 12)
        elif symbol == "question":
            draw.arc((12, 3, 53, 38), 180, 445, fill=color, width=7)
            line(32, 34, 32, 45)
            draw.ellipse((27, 52, 37, 62), fill=color)
        elif symbol == "book":
            line(32, 16, 23, 10, 4, 8, 4, 50, 23, 52, 32, 57, 41, 52, 60, 50, 60, 8, 41, 10, 32, 16, 32, 56)
        elif symbol == "search":
            draw.ellipse((4, 4, 47, 47), outline=color, width=6)
            line(40, 40, 60, 60)
        elif symbol == "edit":
            line(7, 57, 11, 40, 43, 8, 49, 5, 59, 15, 56, 21, 24, 53, 5, 59)
            line(37, 15, 49, 27)
        elif symbol == "calendar":
            draw.rounded_rectangle((4, 10, 60, 59), radius=9, outline=color, width=5)
            line(6, 25, 58, 25)
            for x in (18, 46):
                line(x, 2, x, 17)
        elif symbol == "export":
            line(32, 3, 32, 41)
            line(17, 26, 32, 41, 47, 26)
            line(6, 40, 6, 56, 58, 56, 58, 40)
        elif symbol == "settings":
            import math
            points = []
            for i in range(8):
                for step, radius in ((0, 23), (1, 23), (2, 30), (3, 30)):
                    angle = (4 * i + step) * math.pi / 16
                    points.append((32 + radius * math.cos(angle), 32 + radius * math.sin(angle)))
            draw.line(points + points[:1], fill=color, width=5, joint="curve")
            draw.ellipse((21, 21, 43, 43), outline=color, width=5)
        elif symbol == "spark":
            line(25, 7, 31, 26, 49, 34, 31, 41, 25, 60, 18, 41, 2, 34, 18, 26, 25, 7)
            line(50, 0, 50, 21)
            line(40, 10, 61, 10)
        elif symbol == "info":
            draw.ellipse((3, 3, 61, 61), outline=color, width=5)
            line(32, 28, 32, 47)
            draw.ellipse((28, 15, 36, 23), fill=color)
        else:
            draw.rounded_rectangle((4, 6, 60, 48), radius=12, outline=color, width=6)
            line(16, 46, 14, 59, 31, 46)
            line(17, 26, 47, 26)
        inset = 24 if tile else 0
        h = 64 + 2 * inset
        box = Image.new("RGBA", (h + 4 * gap, h))
        if tile:
            ImageDraw.Draw(box).rounded_rectangle((0, 0, h - 1, h - 1), 32, fill=tile)
        box.alpha_composite(im, (inset, inset))
        factor = k * size / 64
        dims = round(box.width * factor), round(box.height * factor)
        return ImageTk.PhotoImage(box.resize(dims, Image.Resampling.LANCZOS), master=root)

    return icon


def meeting_images(root, pal):
    from modern import mix
    try:
        icon = icon_factory(root, theme.ui_scale(root))
    except ImportError:
        return (), {}, {}
    nav = theme.sidebar_colors(pal)
    tabs = tuple((icon(name, pal["muted"]), "selected", icon(name, pal["me"]))
                 for name in ("notes", "tasks", "notes", "wave", "people", "spark"))
    sections = {}
    for symbol, kind in (("notes", "meet"), ("decision", "ok"), ("question", "busy"), ("review", "rec")):
        bg, ink = pal["pill"][kind]
        sections[symbol] = icon("info" if symbol == "review" else symbol, ink, bg, gap=10)
    tint = mix(pal["surface"], pal["they"], .14)
    sections["tasks"] = icon("tasks", pal["they"], tint, gap=10)
    sections["spark"] = icon("spark", pal["they"], tint, gap=10)
    sections["info"] = icon("info", pal["muted"], size=14)
    tools = {"book": icon("book", pal["muted"]), "edit": icon("edit", pal["muted"], gap=0, size=15),
             "settings": icon("settings", pal["muted"], gap=0, size=20), "export": icon("export", pal["me"]),
             "mic": icon("mic", pal["text"], gap=3, size=13),
             "calendar": icon("calendar", pal["muted"], gap=7, size=15),
             "search": icon("search", nav["muted"], gap=0), "chat": icon("chat", nav["text"], gap=9)}
    return tabs, sections, tools


def app_icon(size=64):
    """Значок программы как PhotoImage (или None без Pillow)."""
    try:
        from PIL import ImageTk
        import tray
        return ImageTk.PhotoImage(tray.make_app_icon(size))
    except Exception:
        return None


def is_windows():
    return sys.platform.startswith("win")
