"""Меню у часов. Создаётся и обслуживается в потоке Tk только на время показа."""
import ctypes
from ctypes import wintypes
import tkinter as tk

import dictation
import theme
import widgets
from modern import mix
from transcriber import stamp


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
        if self.after_close and not self.app._closing:
            self.app.root.after(40, self.after_close)
            self.after_close = None

    def _state(self):
        a = self.app
        rec = a.recorder
        pal = a.pal
        if not a.root.winfo_viewable() and a.settings.get("theme") not in theme.ORDER:
            pal = theme.THEMES[theme.resolve("system")]
        return (pal, rec, bool(rec and rec.mic_muted), bool(rec and rec.auto_unmute_mic and not rec.mic_hold),
                bool(rec and rec.system_muted), bool(rec and rec.confidential),
                a.sounds_are_muted() if rec and a.tray.on_sounds else None,
                a._tray_dictation(), a.detector.in_meeting, a.auto_detect.get())

    def refresh(self):
        """Секундный такт приложения меняет только цифры таймера."""
        state = self._state()
        if state != self.state_key:
            self.state_key = state
            self._draw(*state)
        if self.app.recorder is not None:
            self.canvas.itemconfigure("timer", text=stamp(self.app.recorder.elapsed()))

    def _px(self, v):
        return round(v * self.scale)

    def _box(self, x, y, w, h, color, radius=8, border=""):
        coords = [self._px(v) for v in (x, y, x + w, y + h)]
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

    def _button(self, key, command, x, y, w, h, *, colors=None, stay=False):
        bg, hover = colors or (self.pal["surface"], self.pal["hover"])
        item = self._box(x, y, w, h, bg)
        self.rows[key] = item, bg, hover, command, stay

    def _switch(self, x, y, on):
        """На все строки достаточно двух картинок. Прозрачный фон сохраняет подсветку наведения."""
        p = self.pal
        if p["relief"] != "flat":
            track = p["accent"] if on else mix(p["surface"], p["muted"], .65)
            self._box(x, y - 10, 36, 20, track, 2)
            self._box(x + (19 if on else 3), y - 7, 14, 14, p["accent_fg"] if on else p["surface"], 1)
            return
        if on not in self.images:
            from PIL import Image, ImageDraw, ImageTk
            image = Image.new("RGBA", (144, 80))
            draw = ImageDraw.Draw(image)
            draw.rounded_rectangle((0, 0, 143, 79), 40, fill=p["accent"] if on else None,
                                   outline=None if on else p["muted"], width=5)
            left = 76 if on else 12
            draw.ellipse((left, 12, left + 55, 67), fill=p["accent_fg"] if on else p["muted"])
            size = self._px(36), self._px(20)
            self.images[on] = ImageTk.PhotoImage(image.resize(size, Image.Resampling.LANCZOS), master=self)
        self.canvas.create_image(self._px(x), self._px(y), image=self.images[on], anchor="w")

    def _row(self, key, label, command, symbol, *, switch=None, shortcut=""):
        y, p, height = self.y + 18, self.pal, 36
        if shortcut:
            # Длинное сочетание клавиш переносим под подпись, не обрезая название команды.
            needed = sum(self.tk.call("font", "measure", self._font(size), text)
                         for text, size in ((label, 14), (shortcut, 12)))
            if needed > self._px(self.width - 100):
                height = 60
        self._button(key, command, 8, self.y, self.width - 16, height, stay=switch is not None)
        self._icon(30, y, symbol, p["me"] if key == "dictate" or switch else p["muted"])
        self._text(51, y, label)
        if switch is not None:
            self._switch(self.width - 56, y, switch)
        elif shortcut:
            y += height - 36
            x, anchor = (self.width - 27, "e") if height == 36 else (58, "w")
            text = self._text(x, y, shortcut, p["muted"], 12, anchor=anchor)
            l, _, r, _ = self.canvas.bbox(text)
            badge = self._box(l / self.scale - 5, y - 11, (r - l) / self.scale + 10, 22, p["bg"], 5, p["border"])
            self.canvas.tag_lower(badge, text)
        self.y += height

    def _rule(self):
        self.canvas.create_line(self._px(17), self._px(self.y + 5), self._px(self.width - 17), self._px(self.y + 5),
                                fill=self.pal["border"])
        self.y += 11

    def _draw(self, p, rec, muted, auto, system_off, private, sounds, dictation_state, meeting, detect):
        a = self.app
        active, ready, hotkey = dictation_state
        self.pal = p
        self.width = 382 if p["relief"] == "pixel" else 332
        left, top, right, bottom = self.area
        # По ширине помещаем панель целиком, на низком экране доступна прокрутка.
        self.scale = min(theme.ui_scale(self), (right - left - 16) / self.width,
                         max(1., (bottom - top - 16) / (440 if rec else 297)))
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
            fill, ink = p["pill"]["busy"]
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
            self._button("record", a.toggle_recording_button, 14, 63, w - 28, 40, colors=(fill, mix(fill, ink, .12)))
            self._icon(34, 83, "stop", ink)
            self._text(53, 83, "Остановить запись", ink, bold=True)
            self._text(w - 28, 83, "", ink, 15, True, "e", "timer")
        else:
            self._button("record", a.toggle_recording_button, 14, 63, w - 28, 40,
                         colors=(p["accent"], p["accent_hover"]))
            label = self._text(w / 2 + 13, 83, "Начать запись", p["accent_fg"], bold=True, anchor="center")
            self._icon(self.canvas.bbox(label)[0] / self.scale - 16, 83, "record", p["accent_fg"], 18)
        self.y = 110
        if rec:
            self._row("mic", "Микрофон в записи", lambda: a.toggle_mic_mute(muted=not muted), "mic", switch=not muted)
            if auto:
                self._button("hold", lambda: a.toggle_mic_mute(hold=True), 43, self.y, w - 57, 24, stay=True)
                self._text(51, self.y + 10, "Выключить до ручного включения", p["me"], 12)
                self.y += 24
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
        self._button("settings", a._tray_settings, 8, self.y, w * .57, 36)
        self._icon(30, self.y + 18, "settings", size=18)
        self._text(51, self.y + 18, "Настройки")
        self._button("quit", a.quit_app, w - 112, self.y, 104, 36)
        self._icon(w - 89, self.y + 18, "power", size=16)
        self._text(w - 69, self.y + 18, "Выход")
        self.y += 44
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
                item, bg, hover, *_ = self.rows[name]
                self.canvas.itemconfigure(item, fill=hover if name == key else bg)
        self.selected = key
        self.canvas.configure(cursor="hand2" if key else "arrow")

    def _hit(self, event):
        y = self.canvas.canvasy(event.y)
        for key, (item, *_) in self.rows.items():
            x1, y1, x2, y2 = self.canvas.bbox(item)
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
        _, _, _, command, stay = self.rows[key]
        if not stay and key != "dictate":  # диктовка сама забирает исходное поле перед закрытием
            self.close()
        command()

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
            _, y1, _, y2 = self.canvas.bbox(self.rows[keys[i]][0])
            h = self.canvas.winfo_height()
            if y1 < self.canvas.canvasy(0) or y2 > self.canvas.canvasy(h):
                self.canvas.yview_moveto(max(0, y2 - h if not backwards else y1) / self._px(self.y))
        return "break"
