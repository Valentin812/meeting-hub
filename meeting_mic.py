"""Возврат микрофона при включении в текущей конференции. Только чтение, в фоне на время паузы."""
import ctypes as c
import os
import re
from ctypes import wintypes as w

from appmute import _call, _guid, _proc_name, _release
from meeting_detector import BROWSERS, strip_browser_suffix

_ZOOM_BARS = ("ZPToolBarParentWndClass", "ZPFloatToolbarClass")
_SOUND_LABELS = {
    "включить звук": "off", "отключить звук": "on",
    "unmute": "off", "mute": "on",
    "unmute audio": "off", "mute audio": "on",
}


def button_state(name, *, jitsi=False, zoom_bar=False):
    """Подпись обозначает действие: «Включить микрофон» значит, что сейчас он выключен."""
    label = " ".join(name.casefold().split())
    label = re.sub(r"\s*\((?:(?:ctrl|alt|shift) *\+ *)*[a-zа-я]\)$", "", label)
    if label in ("включить микрофон", "включить свой микрофон", "микрофон выключен",
                 "unmute microphone", "turn on microphone", "unmute mic", "turn on mic"):
        return "off"
    if label in ("выключить микрофон", "отключить микрофон", "выключить свой микрофон", "микрофон включен",
                 "микрофон включён", "mute microphone", "turn off microphone", "mute mic", "turn off mic"):
        return "on"
    # Вне панели звонка Zoom так может называться кнопка звука плеера.
    if zoom_bar and label in _SOUND_LABELS:
        return _SOUND_LABELS[label]
    # Неоднозначная подпись при включённом микрофоне именно в MRM meet (Jitsi).
    if jitsi and label == "вкл/выкл звук":
        return "on"
    if label in ("подключение вашего микрофона", "connecting your microphone"):
        return "pending"
    return "unknown"


def _wait(probe, stop, report):
    """Однократный переход выкл. → вкл. на одной кнопке. Не срабатывает на уже открытый микрофон."""
    previous, armed, retry = None, False, .1
    while not stop.is_set():
        state = probe.read()
        # При смене вкладки проверять только заголовок дёшево. Не пропускаем
        # возвращение к встрече из-за длинного интервала поиска кнопки.
        away = state == "away"
        if away:
            state = "unknown"
        if state == "on" and armed:
            return not stop.is_set()
        if state != "pending":
            armed = state == "off"
        if state != previous and not (state == "unknown" and previous is None and retry == .1):
            report(state)
            previous = state
        # Chrome строит дерево доступности не сразу. Дальше читаем только саму кнопку.
        if state == "unknown":
            delay = .1 if away else retry
            retry = min(2., retry * 2)
        else:
            delay, retry = (.05 if armed else .2), .1
        if stop.wait(delay):
            break
    return False


def can_watch(app, title):
    return bool(app and (title or app == "zoom.exe"))


def wait_for_unmute(app, title, stop, report, *, since):
    if os.name == "nt" and can_watch(app, title):
        probe = _MicButton(app, title)
        if app == "yandextelemost.exe":
            import telemost_mic
            result = telemost_mic.wait_for_unmute(probe._window, stop, report, since)
            if result is not None:
                return result
        ole = c.windll.ole32
        if ole.CoInitializeEx(None, 0) >= 0:
            try:
                with probe:
                    return _wait(probe, stop, report)
            except OSError:
                pass
            finally:
                ole.CoUninitialize()
    report("unknown")
    return False


_ptr, _int = c.c_void_p, c.c_int
_out = c.POINTER(_ptr)


class _VariantInt(c.Structure):
    """VARIANT(VT_I4) для условия UI Automation ControlType == Button."""
    _fields_ = [("vt", c.c_ushort), ("reserved", c.c_ushort * 3), ("value", _int),
                ("padding", c.c_byte * (2 * c.sizeof(_ptr) - 4))]


def _name(item, *, cached=False):
    text = _ptr()
    _call(item, 55 if cached else 23, (_out,), c.byref(text))  # CachedName / CurrentName
    try:
        return c.wstring_at(text) if text else ""
    finally:
        c.windll.oleaut32.SysFreeString(text)


class _MicButton:
    """Привязка к одному HWND, PID и заголовку вкладки, а не ко всем окнам браузера."""
    def __init__(self, app, title):
        self.app, self.title = app, title
        self.jitsi = any(s in title.casefold() for s in ("| mrm meet", "jitsi meet"))
        self.zoom_bar = False
        self.user = c.WinDLL("user32")
        self.user.FindWindowExW.restype = w.HWND
        self.window_title = c.create_unicode_buffer(len(title.encode("utf-16-le")) // 2 + 2)
        self.hwnd = self.pid = None
        self.uia, self.buttons, self.cache, self.button = _ptr(), _ptr(), _ptr(), _ptr()

    def __enter__(self):
        clsid = _guid("E22AD333-B25F-460C-83D0-0581107395C9")  # CUIAutomation8
        iid = _guid("34723AFF-0C9D-49D0-9896-7AB52DF8CD8A")    # IUIAutomation2
        if c.windll.ole32.CoCreateInstance(c.byref(clsid), None, 1, c.byref(iid), c.byref(self.uia)) < 0:
            raise OSError("UI Automation недоступна")
        try:
            _call(self.uia, 61, (w.DWORD,), 1000)  # ConnectionTimeout
            _call(self.uia, 63, (w.DWORD,), 1000)  # TransactionTimeout
            value = _VariantInt(vt=3, value=50000)  # UIA_ButtonControlTypeId
            _call(self.uia, 23, (_int, _VariantInt, _out), 30003, value, c.byref(self.buttons))
            _call(self.uia, 20, (_out,), c.byref(self.cache))
            _call(self.cache, 3, (_int,), 30005)  # UIA_NamePropertyId
        except Exception:
            self.close()
            raise
        return self

    def close(self):
        for obj in (self.button, self.cache, self.buttons, self.uia):
            _release(obj)

    def __exit__(self, *exc):
        self.close()

    def _windows(self, parent, cls):
        hwnd = None
        while hwnd := self.user.FindWindowExW(parent, w.HWND(hwnd), cls, None):
            yield w.HWND(hwnd)

    def _zoom_bars(self):
        """У Zoom отдельная панель без заголовка, в том числе при показе экрана."""
        for cls in _ZOOM_BARS:
            yield from self._windows(None, cls)
        for frame in self._windows(None, "VideoFrameWndClass"):
            yield from self._windows(frame, "ZPToolBarParentWndClass")

    def _window(self):
        pid = w.DWORD()
        if self.app == "zoom.exe" and self.hwnd is None:
            bars = []
            for bar in self._zoom_bars():
                self.user.GetWindowThreadProcessId(bar, c.byref(pid))
                if self.user.IsWindowVisible(bar) and _proc_name(pid.value) == self.app:
                    bars.append((bar, pid.value))
            if len(bars) > 1 or (not bars and not self.title):
                return False
            if bars:
                self.hwnd, self.pid = bars[0]
                self.zoom_bar = True
        if self.hwnd is None:
            matches = []
            hwnd = None
            while hwnd := self.user.FindWindowExW(None, w.HWND(hwnd), None, self.title):
                self.user.GetWindowThreadProcessId(w.HWND(hwnd), c.byref(pid))
                if self.user.IsWindowVisible(w.HWND(hwnd)) and _proc_name(pid.value) == self.app:
                    matches.append((w.HWND(hwnd), pid.value))
            if len(matches) != 1:
                return False
            self.hwnd, self.pid = matches[0]
        self.user.GetWindowThreadProcessId(self.hwnd, c.byref(pid))
        if self.zoom_bar:
            cls = c.create_unicode_buffer(64)
            self.user.GetClassNameW(self.hwnd, cls, len(cls))
            return pid.value == self.pid and cls.value in _ZOOM_BARS and self.user.IsWindowVisible(self.hwnd)
        self.user.GetWindowTextW(self.hwnd, self.window_title, len(self.window_title))
        return pid.value == self.pid and self.window_title.value == self.title and self.user.IsWindowVisible(self.hwnd)

    def _find(self):
        root, document, page, items, count = _ptr(), _ptr(), _ptr(), _ptr(), _int()
        try:
            _call(self.uia, 6, (w.HWND, _out), self.hwnd, c.byref(root))  # ElementFromHandle
            if self.app in BROWSERS:
                # Только веб-страница, без панели браузера и остальных вкладок.
                value = _VariantInt(vt=3, value=50030)  # UIA_DocumentControlTypeId
                _call(self.uia, 23, (_int, _VariantInt, _out), 30003, value, c.byref(document))
                _call(root, 5, (_int, _ptr, _out), 4, document, c.byref(page))  # FindFirst
                if not page or strip_browser_suffix(_name(page)) != strip_browser_suffix(self.title):
                    return False
            _call(page or root, 8, (_int, _ptr, _ptr, _out), 4, self.buttons, self.cache, c.byref(items))
            _call(items, 3, (c.POINTER(_int),), c.byref(count))
            for i in range(count.value):
                item = _ptr()
                _call(items, 4, (_int, _out), i, c.byref(item))
                try:
                    if button_state(_name(item, cached=True), jitsi=self.jitsi, zoom_bar=self.zoom_bar) in ("off", "on"):
                        if self.button:
                            return False  # несколько подходящих кнопок — не угадываем
                        self.button, item = item, None
                finally:
                    _release(item)
            return bool(self.button)
        finally:
            _release(items)
            _release(page)
            _release(document)
            _release(root)

    def read(self):
        state = "unknown"
        try:
            if not self._window():
                if self.hwnd:
                    state = "away"
            elif self.button or self._find():
                current = button_state(_name(self.button), jitsi=self.jitsi, zoom_bar=self.zoom_bar)
                if current == "on":
                    enabled = _int()
                    _call(self.button, 28, (c.POINTER(_int),), c.byref(enabled))
                    if not enabled.value:
                        current = "pending"
                if current != "unknown" and self._window():
                    return current
        except OSError:
            pass  # окно/вкладка или сама кнопка могли исчезнуть во время запроса
        _release(self.button)
        self.button = _ptr()
        return state
