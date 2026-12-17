"""Меню у часов. Создаётся и обслуживается в потоке Tk только на время показа."""
import ctypes
import tkinter as tk
from ctypes import wintypes
from dataclasses import dataclass

import dictation
import theme
import widgets
from modern import mix
from transcriber import stamp
from tray import MANUAL_PAUSE, MEETING_PAUSE, MIC_INK, MIC_ORANGE


@dataclass(slots=True)
class _Button:
    item: int
    bg: str
    hover: str
    command: object
    stay: bool
    bounds: tuple


def menu_geometry(point, area, width, height, margin):
    """Раскрыть к центру монитора, в том числе у верхней или боковой панели задач."""
    x, y = point
    left, top, right, bottom = area
    width = max(1, min(width, right - left - 2 * margin))
    height = max(1, min(height, bottom - top - 2 * margin))
    x += margin if x < (left + right) / 2 else -width - margin
    y += margin if y < (top + bottom) / 2 else -height - margin
    x = max(left + margin, min(x, right - width - margin))
    y = max(top + margin, min(y, bottom - height - margin))
    return f"{width}x{height}+{x}+{y}"


class MicReminder(tk.Toplevel):
    """Постоянная метка на время паузы. Не забирает фокус и пропускает щелчки в окно под ней."""

    def __init__(self, root, area):
        super().__init__(root)
        self.withdraw()
        self.overrideredirect(True)
        self.attributes("-topmost", True)
        clear = "#010203" if widgets.is_windows() else MIC_ORANGE
        if widgets.is_windows():
            self.attributes("-transparentcolor", clear)
        self.area = area
        left, top, right, bottom = area
        k = min(theme.ui_scale(root), (right - left) / 280, (bottom - top) / 50)
        self.margin = round(8 * k)
        self.height = round(34 * k)
        cv = tk.Canvas(self, bd=0, highlightthickness=0, bg=clear)
        cv.pack(fill="both", expand=True)
        label = cv.create_text(round(37 * k), self.height // 2, anchor="w", fill=MIC_INK,
                               text="Микрофон в записи выключен", font=("Segoe UI", -round(13 * k), "bold"))
        self.width = cv.bbox(label)[2] + round(14 * k)
        bg = widgets._round_rect(cv, 0, 0, self.width, self.height, self.height // 2,
                                 fill=MIC_ORANGE, outline="")
        cv.tag_lower(bg)
        try:
            self.icon = widgets.icon_factory(root, k)("mic_off", MIC_INK, gap=0, size=18)
            cv.create_image(round(21 * k), self.height // 2, image=self.icon)
        except ImportError:  # без Pillow и значка в трее
            cv.create_text(round(21 * k), self.height // 2, text="!", fill=MIC_INK,
                           font=("Segoe UI", -round(16 * k), "bold"))
        self.position = None

    def show(self):
        self.place_near_clock()
        self.update_idletasks()
        if widgets.is_windows():
            user = ctypes.windll.user32
            user.GetParent.restype = wintypes.HWND
            hwnd = wintypes.HWND(user.GetParent(wintypes.HWND(self.winfo_id())))
            # GWL_EXSTYLE: WS_EX_NOACTIVATE | WS_EX_TRANSPARENT. Слой даёт -transparentcolor.
            user.SetWindowLongW(hwnd, -20, user.GetWindowLongW(hwnd, -20) | 0x08000000 | 0x20)
        self.deiconify()

    def place_near_clock(self):
        # У основной панели задач слева или сверху часы прилегают к другому углу.
        left, top, right, bottom = self.area
        point = (left if left > 0 else right, top if top > 0 else bottom)
        if point == (right, bottom):
            for other in self.master.children.values():
                if isinstance(other, widgets.CornerPopup) and other._area == self.area and other.winfo_ismapped():
                    x, y = other.winfo_rootx(), other.winfo_rooty()
                    if y - top >= self.height + 2 * self.margin:
                        bottom = min(bottom, y)
                    elif x - left >= self.width + 2 * self.margin:
                        right = min(right, x)
        position = menu_geometry(point, (left, top, right, bottom), self.width, self.height, self.margin)
        if position != self.position:
            self.geometry(position)
            self.position = position

    def destroy(self):
        self.icon = None
        super().destroy()


class TrayPanel(tk.Toplevel):
    def __init__(self, app):
        super().__init__(app.root)
        self.withdraw()
        self.app = app
        self.overrideredirect(True)
        self.attributes("-topmost", True)
        self.canvas = tk.Canvas(self, bd=0, highlightthickness=0, cursor="arrow")
        self.canvas.pack(fill="both", expand=True)
        self.rows = {}
        self.images = {}
        self.previous = self.hwnd = self.after_close = None
        self.state_key = self.selected = self.pressed = None
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.bind("<FocusOut>", lambda _: self.close(restore=False))
        self.bind("<Escape>", lambda _: self.close())
        self.bind("<KeyPress>", self._key)
        self.canvas.bind("<Motion>", lambda e: self._select(self._hit(e)))
        self.canvas.bind("<Leave>", lambda _: self._select(None))
        self.canvas.bind("<ButtonPress-1>", self._press)
        self.canvas.bind("<ButtonRelease-1>", self._release)
        self.canvas.bind("<MouseWheel>", lambda e: self.canvas.yview_scroll(-1 if e.delta > 0 else 1, "units"))

    def show(self, point):
        self.point = point
        self.area = theme.work_area(self, point)
        self.app._sync_mic_reminder()
        # У pystray свой поток и своё невидимое окно. Запоминаем окно ввода
        # до активации панели, чтобы вернуть каретку перед запуском диктовки.
        self.input_target = dictation.InputTarget()
        if widgets.is_windows():
            user = ctypes.windll.user32
            user.GetForegroundWindow.restype = user.GetActiveWindow.restype = wintypes.HWND
            self.previous = user.GetForegroundWindow() or user.GetActiveWindow()
        self.refresh()
        self.update_idletasks()
        self.deiconify()
        self.lift()
        if widgets.is_windows():
            # Как и у системного меню pystray, окно должно получить активацию от
            # панели задач. Иначе Esc и щелчок снаружи могут уйти прежнему окну.
            user.GetParent.restype = wintypes.HWND
            self.hwnd = user.GetParent(wintypes.HWND(self.winfo_id()))
            if self.hwnd and user.GetForegroundWindow():
                user.SetForegroundWindow(wintypes.HWND(self.hwnd))
        self.focus_force()

    def close(self, restore=True):
        if self.app._tray_panel is not self:
            return
        self.app._tray_panel = None
        if restore and self.previous and self.hwnd:
            user = ctypes.windll.user32
            foreground = user.GetForegroundWindow()
            if foreground == self.hwnd:
                user.SetForegroundWindow(wintypes.HWND(self.previous))
            elif not foreground and user.GetActiveWindow() == self.hwnd:
                user.SetActiveWindow(wintypes.HWND(self.previous))
        # PhotoImage освобождаем здесь, не оставляем сборщику мусора фоновых потоков.
        self.images.clear()
        self.rows.clear()
        self.state_key = self._image_key = self.pal = None
        self.destroy()
        if not self.app._closing and self.app.recorder is not None and self.app.recorder.mic_muted:
            self.app.root.after_idle(self.app._sync_mic_reminder)
        if self.after_close and not self.app._closing:
            self.app.root.after(40, self.after_close)
            self.after_close = None

    def _state(self):
        a = self.app
        rec = a.recorder
        pal = a.pal
        if not a.root.winfo_viewable() and a.settings.get("theme") not in theme.ORDER:
            pal = theme.THEMES[theme.resolve("system")]
        target, hint = a.meeting_mic_option()
        return (pal, rec, bool(rec and rec.mic_muted), bool(rec and rec.auto_unmute_mic and not rec.mic_hold),
                bool(rec and rec.system_muted), bool(rec and rec.confidential),
                a.sounds_are_muted() if rec and a.tray.on_sounds else None,
                a._tray_dictation(), a.detector.in_meeting, a.auto_detect.get(), target, bool(hint))

    def refresh(self):
        """Секундный такт приложения меняет только цифры таймера."""
        state = self._state()
        if state != self.state_key:
            self.state_key = state
            self._draw(*state)
        if self.app.recorder is not None:
            self.canvas.itemconfigure("timer", text=stamp(self.app.recorder.elapsed()))
            if self.canvas.find_withtag("mic_hint"):
                self.canvas.itemconfigure("mic_hint", text=self.app._mic_wait_hint)

    def _px(self, v):
        return round(v * self.scale)

    def _bounds(self, x, y, w, h):
        return self._px(x), self._px(y), self._px(x + w), self._px(y + h)

    def _box(self, x, y, w, h, color, radius=8, border=""):
        coords = self._bounds(x, y, w, h)
        if self.pal["relief"] == "pixel":
            return widgets._pixel_rect(self.canvas, *coords, self._px(min(3, radius)), fill=color, outline=border)
        if self.pal["relief"] == "win95":
            return self.canvas.create_rectangle(*coords, fill=color, outline=border)
        return widgets._round_rect(self.canvas, *coords, self._px(radius), fill=color, outline=border)

    def _font(self, size, bold=False, mono=False):
        weight = "bold" if bold or self.pal.get("bold") else "normal"
        return (theme.MONO if mono else self.pal["font"], -self._px(size), weight)

    def _text(self, x, y, text, color=None, size=14, bold=False, anchor="w", tag=""):
        return self.canvas.create_text(self._px(x), self._px(y), text=text, anchor=anchor,
                                       font=self._font(size, bold, tag == "timer"),
                                       fill=color or self.pal["text"], tags=tag)

    def _icon(self, x, y, symbol, color=None, size=17):
        key = symbol, color, size
        if key not in self.images:
            self.images[key] = (widgets.app_icon(self._px(size)) if symbol == "logo" else
                                self.icon(symbol, color or self.pal["muted"], gap=0, size=size))
        self.canvas.create_image(self._px(x), self._px(y), image=self.images[key])

    def _button(self, key, command, x, y, w, h, *, colors=None, border="", stay=False):
        bg, hover = colors or (self.pal["surface"], self.pal["hover"])
        item = self._box(x, y, w, h, bg, border=border)
        # bbox у Tk захватывает ещё 1–2 пикселя вокруг рамки. Оставляем весь зазор между кнопками.
        self.rows[key] = _Button(item, bg, hover, command, stay, self._bounds(x, y, w, h))

    def _switch(self, x, y, on):
        """На все строки достаточно двух картинок. Прозрачный фон сохраняет подсветку наведения."""
        p = self.pal
        if p["relief"] != "flat":
            track = p["accent"] if on else mix(p["surface"], p["muted"], .65)
            self._box(x, y - 12, 44, 24, track, 2)
            self._box(x + (23 if on else 3), y - 9, 18, 18, p["accent_fg"] if on else p["surface"], 1)
            return
        if on not in self.images:
            from PIL import Image, ImageDraw, ImageTk
            image = Image.new("RGBA", (144, 80))
            draw = ImageDraw.Draw(image)
            draw.rounded_rectangle((0, 0, 143, 79), 40, fill=p["accent"] if on else None,
                                   outline=None if on else p["muted"], width=5)
            left = 76 if on else 12
            draw.ellipse((left, 12, left + 55, 67), fill=p["accent_fg"] if on else p["muted"])
            size = self._px(44), self._px(24)
            self.images[on] = ImageTk.PhotoImage(image.resize(size, Image.Resampling.LANCZOS), master=self)
        self.canvas.create_image(self._px(x), self._px(y), image=self.images[on], anchor="w")

    def _row(self, key, label, command, symbol, *, switch=None, shortcut=""):
        y, p, height = self.y + 20, self.pal, 40
        if shortcut:
            # Длинное сочетание клавиш переносим под подпись, не обрезая название команды.
            needed = sum(self.tk.call("font", "measure", self._font(size), text)
                         for text, size in ((label, 14), (shortcut, 12)))
            if needed > self._px(self.width - 108):
                height = 64
        self._button(key, command, 8, self.y, self.width - 16, height, stay=switch is not None)
        self._icon(36, y, symbol, p["me"] if key == "dictate" or switch else p["muted"], 18)
        self._text(58, y, label)
        if switch is not None:
            self._switch(self.width - 70, y, switch)
        elif shortcut:
            y += height - 40
            x, anchor = (self.width - 31, "e") if height == 40 else (64, "w")
            text = self._text(x, y, shortcut, p["muted"], 12, anchor=anchor)
            l, _, r, _ = self.canvas.bbox(text)
            badge = self._box(l / self.scale - 5, y - 11, (r - l) / self.scale + 10, 22, p["bg"], 5, p["border"])
            self.canvas.tag_lower(badge, text)
        self.y += height + 4

    def _pause(self, key, label, symbol, command):
        p = self.pal
        self._button(key, command, 14, self.y, self.width - 28, 44, stay=True,
                     colors=(p["bg"], p["hover"]), border=p["border"])
        self._icon(36, self.y + 22, symbol, p["me"], 20)
        self._text(58, self.y + 22, label, size=15)
        self.y += 52

    def _mic_note(self, text, tag=""):
        # Подсказка занимает место выбранной паузы, чтобы кнопки не уезжали из-под мыши.
        fill, ink = self.pal["pill"]["busy"]
        self._box(14, self.y, self.width - 28, 44, fill)
        self._icon(36, self.y + 22, "info", ink, 18)
        self._text(58, self.y + 22, text, ink, 13, tag=tag)
        self.y += 52

    def _microphone(self, muted, auto, target, waiting):
        a, p, w, y = self.app, self.pal, self.width, self.y + 28
        colors = ((p["accent"], p["accent_hover"]) if muted else
                  (mix(p["surface"], p["accent"], .12), mix(p["surface"], p["accent"], .23)))
        self._button("mic", lambda: a.toggle_mic_mute(muted=not muted), 14, self.y, w - 28, 56,
                     colors=colors, stay=True)
        if muted:
            label = self._text(w / 2 + 16, y, "Включить микрофон в записи", p["accent_fg"], 16, True, "center")
            self._icon(self.canvas.bbox(label)[0] / self.scale - 18, y, "mic", p["accent_fg"], 24)
        else:
            self._icon(36, y, "mic", p["me"], 24)
            self._text(58, y, "Микрофон в записи", size=16, bold=True)
            self._switch(w - 70, y, True)
        self.y += 64
        if waiting:
            self._mic_note("", "mic_hint")
        elif target:
            self._pause("meeting_mic", MEETING_PAUSE, "people", lambda: a.pause_until_meeting_mic(target))
        if not muted or auto or waiting:
            self._pause("hold", MANUAL_PAUSE, "logo", lambda: a.toggle_mic_mute(hold=True))
        else:
            self._mic_note("Включение только в Meeting Hub")

    def _rule(self):
        self.canvas.create_line(self._px(17), self._px(self.y + 5), self._px(self.width - 17), self._px(self.y + 5),
                                fill=self.pal["border"])
        self.y += 11

    def _draw(self, p, rec, muted, auto, system_off, private, sounds, dictation_state, meeting, detect, target, waiting):
        a = self.app
        active, ready, hotkey = dictation_state
        self.pal = p
        self.width = 400 if p["relief"] == "pixel" else 360
        left, top, right, bottom = self.area
        self.y = 120 if rec else 116
        # Резервируем место под сочетание клавиш в две строки. На низком экране доступна прокрутка.
        rows = 1 + ready  # диктовка и копирование
        height = self.y + 11 + 48 + (24 if hotkey else 0)
        if rec:
            height += 64 + 52 * (1 + bool(target)) + 11  # микрофон, режимы паузы и разделитель
            rows += 2 + (sounds is not None)
        elif not meeting:
            rows += 1
        height += 44 * rows
        self.scale = min(theme.ui_scale(self), (right - left - 16) / self.width,
                         max(1., (bottom - top - 16) / height))
        if getattr(self, "_image_key", None) != (p, self.scale):
            self._image_key = p, self.scale
            self.images.clear()
            self.icon = widgets.icon_factory(a.root, self.scale)
        self.canvas.delete("all")
        self.canvas.configure(bg=p["surface"])
        self.rows.clear()
        selected, self.selected, self.pressed = self.selected, None, None
        w = self.width
        self._button("open", a.show_window, 8, 7, w - 16, 50)
        self._icon(36, 32, "logo", size=32)
        self._text(63, 22, "Meeting Hub", size=16, bold=True)
        if muted:
            fill, ink = MIC_ORANGE, MIC_INK
            status = "Микрофон на паузе до речи" if auto else "Микрофон выключен"
            note = self._text(63, 43, status, ink, 12)
            l, _, r, _ = self.canvas.bbox(note)
            self.canvas.tag_lower(self._box(58, 33, (r - l) / self.scale + 10, 20, fill, 5), note)
        else:
            status = "Идёт встреча" if meeting else ("Жду встречу" if detect else "Ручной режим")
            if rec or active:
                status = "Идёт запись" if rec else "Идёт диктовка"
            self._text(63, 42, status, p["muted"], 12)
        self._text(w - 40, 31, "Открыть", p["me"], 13, anchor="e")
        self._icon(w - 27, 31, "open", p["me"], 13)

        if rec:
            fill, ink = p["pill"]["rec"]
            self._button("record", a.toggle_recording_button, 14, 63, w - 28, 44, colors=(fill, mix(fill, ink, .12)))
            self._icon(36, 85, "stop", ink, 18)
            self._text(58, 85, "Остановить запись", ink, 15, True)
            self._text(w - 28, 85, "", ink, 16, True, "e", "timer")
        else:
            self._button("record", a.toggle_recording_button, 14, 63, w - 28, 44,
                         colors=(p["accent"], p["accent_hover"]))
            label = self._text(w / 2 + 13, 85, "Начать запись", p["accent_fg"], 15, True, "center")
            self._icon(self.canvas.bbox(label)[0] / self.scale - 16, 85, "record", p["accent_fg"], 18)
        if rec:
            self._microphone(muted, auto, target, waiting)
            self._row("system", "Звук ПК в записи", a.toggle_system_mute, "monitor", switch=not system_off)
            self._row("private", "Конфиденциально", a.toggle_recording_confidential, "lock", switch=private)
            if sounds is not None:
                self._row("sounds", "Заглушить звуки программ", a.toggle_win_sounds, "silent", switch=sounds)
            self._rule()
        self._row("dictate", "Завершить диктовку" if active else "Начать диктовку", a.toggle_dictation,
                  "wave", shortcut=hotkey)
        if ready:
            self._row("copy", "Скопировать диктовку", a.copy_dictation, "copy")
        if not rec and not meeting:
            self._row("restore", "Вернуть звук и уведомления", a.restore_all_sounds, "bell")
        self._rule()
        self._button("settings", a._tray_settings, 8, self.y, w * .57, 40)
        self._icon(36, self.y + 20, "settings", size=18)
        self._text(58, self.y + 20, "Настройки")
        self._button("quit", a.quit_app, w - 124, self.y, 116, 40)
        self._icon(w - 96, self.y + 20, "power", size=18)
        self._text(w - 74, self.y + 20, "Выход")
        self.y += 48
        width, height = self._px(w), self._px(self.y)
        self.canvas.create_rectangle(0, 0, width - 1, height - 1, outline=p["border"])
        self.canvas.configure(scrollregion=(0, 0, width, height))
        self.geometry(menu_geometry(self.point, self.area, width, height, 8))
        self._select(selected if selected in self.rows else None)

    def _select(self, key):
        if self.selected == key:
            return
        for name in (self.selected, key):
            if name in self.rows:
                button = self.rows[name]
                self.canvas.itemconfigure(button.item, fill=button.hover if name == key else button.bg)
        self.selected = key
        self.canvas.configure(cursor="hand2" if key else "arrow")

    def _hit(self, event):
        y = self.canvas.canvasy(event.y)
        for key, button in self.rows.items():
            x1, y1, x2, y2 = button.bounds
            if x1 <= event.x < x2 and y1 <= y < y2:
                return key

    def _press(self, event):
        self.pressed = self._hit(event)

    def _release(self, event):
        key, self.pressed = self.pressed, None
        if key and key == self._hit(event):
            self._invoke(key)

    def _invoke(self, key):
        # При автовозврате микрофона или смене встречи старый щелчок не должен
        # переключить уже новое состояние.
        if self.state_key != self._state():
            self.refresh()
            return
        button = self.rows[key]
        if not button.stay and key != "dictate":  # диктовка сама забирает исходное поле перед закрытием
            self.close()
        button.command()

    def _key(self, event):
        keys = list(self.rows)
        if event.keysym in ("Return", "space") and self.selected:
            self._invoke(self.selected)
        elif event.keysym in ("Down", "Up", "Tab", "Left", "Right", "Home", "End"):
            backwards = event.keysym in ("Up", "Left") or (event.keysym == "Tab" and event.state & 1)
            if self.selected not in self.rows or event.keysym in ("Home", "End"):
                i = -1 if backwards or event.keysym == "End" else 0
            else:
                i = (keys.index(self.selected) + (-1 if backwards else 1)) % len(keys)
            self._select(keys[i])
            _, y1, _, y2 = self.rows[keys[i]].bounds
            h = self.canvas.winfo_height()
            if y1 < self.canvas.canvasy(0) or y2 > self.canvas.canvasy(h):
                self.canvas.yview_moveto(max(0, y2 - h if not backwards else y1) / self._px(self.y))
        return "break"
