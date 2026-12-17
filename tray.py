# -*- coding: utf-8 -*-
"""Значок Meeting Hub в области уведомлений Windows (pystray). Без pystray программа работает как раньше."""
import threading

MEETING_PAUSE = "Пауза до включения во встрече"
MANUAL_PAUSE = "Пауза до включения в Meeting Hub"
MIC_ORANGE = "#ff962e"
MIC_INK = "#351900"


def available():
    try:
        import pystray  # noqa: F401
        from PIL import Image  # noqa: F401
        return True
    except Exception:
        return False


def make_image(recording=False, size=64, muted=False):
    from PIL import Image, ImageDraw
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    if recording and muted:
        # Видно даже на 16 px и при отключённых всплывающих уведомлениях.
        d.rounded_rectangle((2, 2, size - 3, size - 3), radius=size // 5, fill=MIC_ORANGE)
        d.line((size // 2, size // 4, size // 2, size * 9 // 16), fill=MIC_INK, width=max(2, size // 7))
        r = max(1, size // 14)
        x, y = size // 2, size * 3 // 4
        d.ellipse((x - r, y - r, x + r, y + r), fill=MIC_INK)
        return img
    # Во время записи значок целиком красный — заметно и на 16 px.
    d.rounded_rectangle((2, 2, size - 3, size - 3), radius=size // 5,
                        fill=(200, 30, 30, 255) if recording else (26, 95, 180, 255))
    # «M» из линий — читается и на 16 px.
    w = size
    pts = [(w * .22, w * .74), (w * .22, w * .28), (w * .5, w * .56), (w * .78, w * .28), (w * .78, w * .74)]
    d.line(pts, fill=(255, 255, 255, 255), width=max(2, size // 9), joint="curve")
    return img


def make_app_icon(size=256):
    """Значок программы для ярлыков и exe: синий градиент, белая «M». Рисуется крупно и уменьшается."""
    from PIL import Image, ImageDraw
    big = size * 4
    img = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    grad = Image.new("RGBA", (big, big))
    gd = ImageDraw.Draw(grad)
    top, bottom = (52, 130, 232), (20, 70, 150)
    for y in range(big):
        t = y / (big - 1)
        gd.line([(0, y), (big, y)], fill=tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3)) + (255,))
    mask = Image.new("L", (big, big), 0)
    ImageDraw.Draw(mask).rounded_rectangle((big * .03, big * .03, big * .97, big * .97), radius=big * .22, fill=255)
    img.paste(grad, (0, 0), mask)
    d = ImageDraw.Draw(img)
    w = big
    pts = [(w * .24, w * .72), (w * .24, w * .30), (w * .5, w * .55), (w * .76, w * .30), (w * .76, w * .72)]
    d.line(pts, fill=(255, 255, 255, 255), width=int(w * .1), joint="curve")
    for x, y in (pts[0], pts[1], pts[3], pts[4]):
        r = w * .05
        d.ellipse((x - r, y - r, x + r, y + r), fill=(255, 255, 255, 255))
    # три «звуковые» точки под буквой — намёк на запись голоса
    for k, x in enumerate((.38, .5, .62)):
        r = w * (.028 if k != 1 else .035)
        d.ellipse((w * x - r, w * .83 - r, w * x + r, w * .83 + r), fill=(190, 220, 255, 255))
    return img.resize((size, size), Image.LANCZOS)


class Tray:
    """Колбэки вызываются из потока значка — приложение само переносит их в поток интерфейса."""

    def __init__(self, on_open, on_record, on_quit, is_recording=lambda: False, elapsed=lambda: 0.0,
                 on_mute=lambda muted: None, is_muted=lambda: False,
                 on_mute_system=lambda: None, is_system_muted=lambda: False,
                 on_confidential=lambda: None, is_confidential=lambda: False,
                 on_sounds=None, sounds_muted=lambda: False, on_dictate=None,
                 on_restore=None, in_meeting=lambda: False, on_hold_mic=None, on_copy_dictation=None,
                 on_settings=None, auto_mic=lambda: False, dictation_state=lambda: (False, False, ""),
                 on_menu=None, meeting_mic=lambda: (None, ""), on_meeting_mic=None):
        self.on_open, self.on_record, self.on_quit = on_open, on_record, on_quit
        self.on_mute, self.is_muted = on_mute, is_muted
        self.on_mute_system, self.is_system_muted = on_mute_system, is_system_muted
        self.on_confidential, self.is_confidential = on_confidential, is_confidential
        self.on_sounds, self.sounds_muted = on_sounds, sounds_muted
        self.on_dictate = on_dictate
        self.on_copy_dictation = on_copy_dictation
        self.on_settings, self.auto_mic, self.dictation_state = on_settings, auto_mic, dictation_state
        self.on_menu = on_menu
        self.meeting_mic, self.on_meeting_mic = meeting_mic, on_meeting_mic
        self.on_restore, self.in_meeting, self.on_hold_mic = on_restore, in_meeting, on_hold_mic
        self.is_recording = is_recording
        self.elapsed = elapsed
        self.icon = None
        self._recording = None
        self._menu_key = None

    @staticmethod
    def rec_label(seconds):
        m = int(seconds // 60)
        return f"● Запись · {m // 60}:{m % 60:02d}" if m >= 60 else f"● Запись · {m} мин"

    @staticmethod
    def mute_label(muted, auto=False):
        if muted:
            return "Включить микрофон"
        return "Пауза микрофона до речи" if auto else "Выключить микрофон"

    @staticmethod
    def sounds_label(muted):
        return "Вернуть звуки программ" if muted else "Заглушить звуки программ"

    @staticmethod
    def system_label(muted):
        return "Снова писать звук ПК" if muted else "Не писать звук ПК"

    @staticmethod
    def left_click_opens_menu(icon, tray=None):
        """Обе кнопки открывают панель. При недоступности панели остаётся штатное меню pystray."""
        try:
            import ctypes
            from ctypes import wintypes
            from pystray._util import win32
            handlers = icon._message_handlers
            orig = handlers[win32.WM_NOTIFY]
            left, right = win32.WM_LBUTTONUP, win32.WM_RBUTTONUP
        except Exception:
            return False

        def handler(wparam, lparam):
            if lparam in (left, right) and tray is not None and tray.on_menu:
                try:
                    # Координаты нужны в момент щелчка, а не когда Tk разберёт очередь.
                    pos = wintypes.POINT()
                    win32.GetCursorPos(ctypes.byref(pos))
                    tray.on_menu(pos.x, pos.y)
                    return 0
                except Exception:
                    pass
            return orig(wparam, right if lparam == left else lparam)
        handlers[win32.WM_NOTIFY] = handler
        return True

    def _menu(self):
        import pystray
        item, sep = pystray.MenuItem, pystray.Menu.SEPARATOR

        def commands():
            rec = self.is_recording()
            if rec:
                muted, auto = self.is_muted(), self.auto_mic()
                state = self.rec_label(self.elapsed()) + (" · без микрофона" if muted else "")
                yield item(state, None, enabled=False)
                # Команда открытого меню «Включить» не должна выключить уже вернувшийся микрофон.
                yield item(self.mute_label(muted, auto), lambda: self.on_mute(not muted))
                target, hint = self.meeting_mic()
                if hint:
                    yield item(hint, None, enabled=False)
                elif target and self.on_meeting_mic:
                    yield item(MEETING_PAUSE, lambda: self.on_meeting_mic(target))
                if (auto or hint) and self.on_hold_mic:
                    yield item(MANUAL_PAUSE, self.on_hold_mic)
                yield item(self.system_label(self.is_system_muted()), self.on_mute_system)
                yield item("Конфиденциально", self.on_confidential, checked=lambda _: self.is_confidential())
                if self.on_sounds:
                    yield item(self.sounds_label(self.sounds_muted()), self.on_sounds)
                yield item("■ Остановить запись", self.on_record)
                yield sep
            yield item("Открыть Meeting Hub", self.on_open, default=True)
            if not rec:
                yield item("● Начать запись", self.on_record)
            if self.on_dictate:
                yield sep
                active, ready, hotkey = self.dictation_state()
                label = "Завершить диктовку" if active else "Начать диктовку"
                yield item(label + ("\t" + hotkey if hotkey else ""), self.on_dictate)
                if ready and self.on_copy_dictation:
                    yield item("Скопировать диктовку", self.on_copy_dictation)
            yield sep
            if self.on_settings:
                yield item("Настройки…", self.on_settings)
            if not rec and not self.in_meeting() and self.on_restore:
                yield item("Вернуть звук и уведомления", self.on_restore)
            yield sep
            yield item("Выход", self.on_quit)
        return pystray.Menu(commands)

    def start(self):
        import pystray
        menu = self._menu()
        self.icon = pystray.Icon("MeetingHub", make_image(), "Meeting Hub", menu)
        self.left_menu = self.left_click_opens_menu(self.icon, self)
        self.icon.run_detached()
        return self

    def update(self, title):
        if self.icon is None:
            return
        try:
            rec = bool(self.is_recording())
            muted = bool(rec and self.is_muted())
            sys_muted = bool(rec and self.is_system_muted())
            conf = bool(rec and self.is_confidential())
            option = self.meeting_mic() if rec else (None, "")
            key = (rec, self.in_meeting(), int(self.elapsed() // 60) if rec else None, muted, sys_muted, conf,
                   rec and self.auto_mic(), option, self.dictation_state(),
                   bool(rec and self.on_sounds is not None and self.sounds_muted()))
            if key != self._menu_key:               # меню Windows строится заранее — обновляем при смене
                self._menu_key = key
                self.icon.update_menu()
            if (rec, muted) != self._recording:
                self._recording = (rec, muted)
                self.icon.icon = make_image(rec, muted=muted)
            if muted and option[1]:
                title += "\nМикрофон выключен · " + option[1]
            elif muted:
                title += "\nМикрофон: пауза до речи" if self.auto_mic() else "\nМикрофон выключен"
            if sys_muted:
                title += "\nЗвук ПК выключен"
            self.icon.title = title[:120]
        except Exception:
            pass

    def notify(self, text, title="Meeting Hub"):
        try:
            self.icon.notify(text, title)
        except Exception:
            pass

    def stop(self):
        if self.icon is not None:
            icon, self.icon = self.icon, None
            threading.Thread(target=icon.stop, daemon=True).start()
