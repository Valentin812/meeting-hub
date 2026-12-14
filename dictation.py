# -*- coding: utf-8 -*-
"""Голосовой ввод: нажали сочетание клавиш — говорите, нажали ещё раз — завершили ввод.
По умолчанию текст появляется по ходу речи. Распознавание локальное — тем же движком, что и встречи
(GigaAM, запасной — Whisper); звук никуда не уходит.

Текст вводится в исходное поле, без промежуточного копирования в буфер обмена.
"""
import os
import threading
import time

import numpy as np

RATE = 16000
MAX_SEC = 120            # дольше — диктовка заканчивается сама
MIN_SEC = 0.12
VOICE_RMS = 0.0007
MIN_PEAK = 0.001
LIVE_INTERVAL = 0.7
WINDOW_SEC = 8.0
OVERLAP_SEC = 1.0
AUTO_PAUSE_SEC = 1.2     # пауза после речи — фраза готова, её можно вставлять, не дожидаясь конца диктовки
DEFAULT_HOTKEY = "Ctrl+Alt+Space"

MODS = {"ctrl": 0x2, "control": 0x2, "ctl": 0x2, "alt": 0x1, "shift": 0x4, "win": 0x8}
NAMED = {"space": 0x20, "пробел": 0x20, "enter": 0x0D, "tab": 0x09, "insert": 0x2D, "ins": 0x2D,
         "home": 0x24, "end": 0x23, "pause": 0x13, "pgup": 0x21, "pgdn": 0x22, "`": 0xC0, "~": 0xC0}
MOD_NOREPEAT = 0x4000


class DictationError(Exception):
    pass


def parse_hotkey(text):
    """«Ctrl+Alt+Space» → (модификаторы, код клавиши). Нужен хотя бы один модификатор."""
    parts = [p.strip().lower() for p in str(text or "").replace("-", "+").split("+") if p.strip()]
    if not parts:
        raise DictationError("сочетание не задано")
    mods, key = 0, None
    for p in parts:
        if p in MODS:
            mods |= MODS[p]
        elif key is None:
            key = p
        else:
            raise DictationError(f"в сочетании две обычные клавиши: «{text}»")
    if key is None:
        raise DictationError("добавьте к модификаторам клавишу, например Ctrl+Alt+Space")
    if not mods:
        raise DictationError("нужен Ctrl, Alt, Shift или Win — иначе клавиша перестанет печатать")
    if key in NAMED:
        vk = NAMED[key]
    elif len(key) == 1 and ("a" <= key <= "z" or "0" <= key <= "9"):
        vk = ord(key.upper())
    elif key.startswith("f") and key[1:].isdigit() and 1 <= int(key[1:]) <= 24:
        vk = 0x6F + int(key[1:])
    else:
        raise DictationError(f"неизвестная клавиша «{key}» (буквы A–Z, цифры, F1–F24, Space)")
    return mods, vk


MODIFIER_KEYSYMS = {"Control_L", "Control_R", "Shift_L", "Shift_R", "Alt_L", "Alt_R", "Meta_L", "Meta_R",
                    "Super_L", "Super_R", "Win_L", "Win_R", "Caps_Lock", "Num_Lock", "ISO_Level3_Shift"}
KEY_NAMES = {"space": "Space", "Return": "Enter", "Tab": "Tab", "Insert": "Insert", "Home": "Home", "End": "End",
             "Pause": "Pause", "Prior": "PgUp", "Next": "PgDn", "grave": "`"}


VK_NAMES = {0x20: "Space", 0x0D: "Enter", 0x09: "Tab", 0x2D: "Insert", 0x24: "Home", 0x23: "End", 0x13: "Pause",
            0x21: "PgUp", 0x22: "PgDn", 0xC0: "`"}


def _key_from_vk(vk):
    if vk in VK_NAMES:
        return VK_NAMES[vk]
    if 0x41 <= vk <= 0x5A or 0x30 <= vk <= 0x39:
        return chr(vk)
    if 0x70 <= vk <= 0x87:
        return f"F{vk - 0x6F}"
    return None


def combo_from_event(state, keysym, windows=True, keycode=None):
    """Сочетание из нажатия в окне настроек: (state, keysym) Tk → «Ctrl+Alt+Space».
    None — нажат только модификатор (ждём основную клавишу). DictationError — такое сочетание не подходит."""
    if keysym in MODIFIER_KEYSYMS:
        return None
    parts = []
    if state & 0x4:
        parts.append("Ctrl")
    if state & (0x20000 if windows else 0x8):
        parts.append("Alt")
    if state & 0x1:
        parts.append("Shift")
    vk_key = _key_from_vk(keycode) if windows and keycode else None   # по коду клавиши — не зависит от раскладки
    if keycode in (0x10, 0x11, 0x12, 0x5B, 0x5C, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5) and windows:
        return None
    if vk_key:
        key = vk_key
    elif keysym in KEY_NAMES:
        key = KEY_NAMES[keysym]
    elif len(keysym) == 1 and keysym.isascii() and keysym.isalnum():
        key = keysym.upper()
    elif keysym.startswith("F") and keysym[1:].isdigit():
        key = keysym
    else:
        raise DictationError("эта клавиша не подходит — возьмите букву, цифру, F1–F24 или пробел")
    combo = "+".join(parts + [key])
    parse_hotkey(combo)                                   # без модификатора — ошибка с понятным текстом
    return combo


def is_free(combo):
    """Свободно ли сочетание в Windows: пробуем занять и сразу отпускаем. Не Windows — считаем свободным."""
    mods, vk = parse_hotkey(combo)
    if not supported():
        return True
    import ctypes
    user32 = ctypes.windll.user32
    if not user32.RegisterHotKey(None, 0x7ABC, mods | MOD_NOREPEAT, vk):
        return False
    user32.UnregisterHotKey(None, 0x7ABC)
    return True


def clean_text(segments):
    """Склеить реплики распознавания в одну фразу для поля ввода."""
    text = " ".join((s.get("text") or "").strip() for s in segments if (s.get("text") or "").strip())
    return " ".join(text.split())


# ---------------------------------------------------------------------------
# Обработка текста ИИ: знаки препинания, «без воды», структура
# ---------------------------------------------------------------------------
MODES = {
    "punct": "Только знаки препинания",
    "clean": "Чисто: без воды и слов-паразитов",
    "struct": "Структурировать: абзацы и пункты",
    "raw": "Без обработки (быстрее)",
}
DEFAULT_MODE = "punct"
_COMMON = ("Текст надиктован голосом и распознан автоматически. Верни ТОЛЬКО итоговый текст — без кавычек, "
           "пояснений и вступлений. Ничего не выдумывай и не добавляй от себя; сохрани смысл, факты, имена, числа, "
           "термины и первое лицо автора.")
PROMPTS = {
    "punct": "Ты корректор. Расставь знаки препинания и заглавные буквы. Слова не меняй, не удаляй и не "
             "переставляй — только исправь явные ошибки распознавания. " + _COMMON,
    "clean": "Перепиши текст так, будто автор сам аккуратно его написал: убери слова-паразиты (ну, вот, как бы, "
             "типа, короче, это самое, значит), повторы, оговорки и лишнюю воду; расставь знаки препинания. "
             "Стиль и тон автора сохрани. " + _COMMON,
    "struct": "Перепиши текст так, будто автор сам аккуратно его написал: убери слова-паразиты, повторы и воду, "
              "расставь знаки препинания. Если мыслей несколько — разбей на короткие абзацы, перечисления оформи "
              "списком со строками «- ». Без заголовков. " + _COMMON,
}


def ai_messages(mode, text):
    return [{"role": "system", "content": PROMPTS[mode]}, {"role": "user", "content": text}]


def accept_ai(raw, answer, mode):
    """Ответ ИИ годится? Пустой, раздутый или «болтливый» — берём исходный текст."""
    out = (answer or "").strip().strip("«»\"").strip()
    if not out:
        return raw
    if len(out) > len(raw) * (1.5 if mode == "punct" else 1.3) + 40:
        return raw                                   # ИИ дописал лишнее
    if mode == "punct" and len(out) < len(raw) * 0.7:
        return raw                                   # в режиме знаков слова пропадать не должны
    return out


# ---------------------------------------------------------------------------
# Запись с микрофона
# ---------------------------------------------------------------------------
class MicCapture:
    """Пишет микрофон в память, пока не вызовут stop(). backend — как у записи встреч (open(name, rate))."""

    def __init__(self, backend=None, rate=RATE, block_sec=0.1, max_sec=MAX_SEC):
        self.backend, self.rate, self.block = backend, rate, max(1, int(rate * block_sec))
        self.max_frames = int(max_sec * rate)
        self.chunks, self.error = [], ""
        self.frames_total = 0                     # всего записано за сессию, включая уже забранные фразы
        self.levels = []                          # громкость (RMS) каждого блока — для паузы после речи
        self._stop = threading.Event()
        self.ready = threading.Event()
        self._lock = threading.Lock()
        self._thread = None

    def start(self):
        self.started_at = time.monotonic()
        self._thread = threading.Thread(target=self._run, name="dictation-mic", daemon=True)
        self._thread.start()
        return self

    def _run(self):
        token = source = None
        try:
            if self.backend is None:
                from recorder import AutoBackend
                self.backend = AutoBackend()
            enter = getattr(self.backend, "thread_enter", None)
            if enter is not None:
                try:
                    token = enter()
                except Exception:
                    pass
            if self._stop.is_set():
                return
            source = self.backend.open("mic", self.rate)
            self.ready.set()
            last_block = time.monotonic()
            while not self._stop.is_set() and self.frames_total < self.max_frames:
                block = source.read(self.block)
                if block is not None and len(block):
                    self._append(block)
                    last_block = time.monotonic()
                elif time.monotonic() - last_block > 3:
                    raise DictationError("микрофон перестал передавать звук")
            if self._stop.is_set() and hasattr(source, "drain"):
                for block in source.drain():
                    self._append(block)
        except Exception as e:
            self.error = f"запись прервалась: {e}" if source is not None else f"микрофон недоступен: {e}"
        finally:
            for resource in (source, self.backend):
                close = getattr(resource, "close", None)
                if close is not None:
                    try:
                        close()
                    except Exception:
                        pass
            leave = getattr(self.backend, "thread_exit", None)
            if leave is not None:
                try:
                    leave(token)
                except Exception:
                    pass

    def _append(self, block):
        x = np.asarray(block, dtype=np.float32).reshape(-1)[:self.max_frames - self.frames_total]
        if not len(x):
            return
        level = float(np.sqrt(np.mean(x * x)))
        with self._lock:
            self.chunks.append(x)
            self.levels.append(level)
            self.frames_total += len(x)

    @property
    def full(self):
        return (bool(self.error) or self.frames_total >= self.max_frames or
                (self._thread is not None and time.monotonic() - self.started_at >= self.max_frames / self.rate))

    @property
    def has_speech(self):
        with self._lock:
            return bool(self.levels) and max(self.levels) > VOICE_RMS

    def pause_hit(self, silence_sec=AUTO_PAUSE_SEC, min_speech_sec=MIN_SEC):
        with self._lock:
            return self._paused(silence_sec, min_speech_sec)

    def _paused(self, silence_sec, min_speech_sec):
        if not self.levels:
            return False
        arr = np.asarray(self.levels, dtype=np.float64)
        thr = max(VOICE_RMS, min(0.003, 0.035 * float(np.percentile(arr, 90))))
        voiced = np.flatnonzero(arr > thr)
        if not len(voiced):
            return False
        # PortAudio отдаёт по 50 мс, soundcard — по 100 мс; бывает и последний неполный блок.
        sizes = [len(c) for c in self.chunks] if self.chunks else [self.block] * len(arr)
        return (sum(sizes[i] for i in voiced) >= round(min_speech_sec * self.rate)
                and sum(sizes[voiced[-1] + 1:]) >= round(silence_sec * self.rate))

    def take_paused(self):
        """Проверка и смена буфера атомарны: начало следующего слова не уйдёт в прошлую фразу."""
        with self._lock:
            if not self._paused(AUTO_PAUSE_SEC, MIN_SEC):
                return None
            chunks, self.chunks, self.levels = self.chunks, [], []
        return np.concatenate(chunks)

    def peek(self):
        """Снимок накопленного, не забирая его (живое распознавание по ходу речи)."""
        with self._lock:
            chunks = list(self.chunks)
        return np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.float32)

    def take(self):
        """Забрать накопленное и начать с чистого листа (запись при этом продолжается)."""
        with self._lock:
            chunks, self.chunks, self.levels = self.chunks, [], []
        return np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.float32)

    def request_stop(self):
        self._stop.set()

    def stop(self):
        self.request_stop()
        if self._thread is not None:
            self._thread.join(timeout=3)
            if self._thread.is_alive():
                self.error = "микрофон не отвечает"
        samples = self.take()
        if self.error and not len(samples):
            raise DictationError(self.error)
        return samples


def join_live(committed, suffix):
    """Сшить уже вставленное по ходу речи с новым куском из следующего распознавания."""
    if not committed:
        return suffix
    if not suffix:
        return committed
    return committed + ("" if committed.endswith(" ") else " ") + suffix


class Phrase:
    """Одна растущая фраза. Храним подтверждённое начало и уточняем конец с контекстом."""

    def __init__(self):
        self.confirmed = ""
        self.boundary = 0
        self.overlap = 0
        self.best = ""
        self._tail = []
        self._anchor = None

    def _after_boundary(self, words):
        if self._anchor:
            # Метки могут сдвинуться на 2–3 кадра. Для «в» и «на» это больше
            # половины слова. Найти именно прежнее произнесение в перекрытии.
            matches = [(abs(s["start"] - self._anchor["start"]) + abs(s["end"] - self.boundary), i)
                       for i, s in enumerate(words) if s["text"].casefold() == self._anchor["text"].casefold()
                       and abs(s["start"] - self._anchor["start"]) <= 0.12 * RATE
                       and abs(s["end"] - self.boundary) <= 0.16 * RATE]
            if matches:
                return words[min(matches)[1] + 1:]
        return [s for s in words if (s["start"] + s["end"]) / 2 > self.boundary]

    def _update(self, segments, start, end, *, more, final, gigaam):
        """Привести метки к началу фразы. Не склеивать одинаковые слова по написанию."""
        timed = all(s.get("word") for s in segments)
        if timed:
            segments = [dict(s, start=start + round(s["start"] * RATE), end=start + round(s["end"] * RATE))
                        for s in segments]
            if gigaam and (not final or more):
                # На оборванном звуке декодер иногда выдаёт несколько слов в
                # последнем кадре. Их проверим со следующим блоком микрофона.
                segments = [s for s in segments if end - s["start"] >= RATE * 0.04]
            segments = self._after_boundary(segments)
            if not segments:
                return False
            # После смены окна модель иногда начинает со второго слова хвоста.
            first = segments[0]["start"]
            missing = [s for s in self._tail if s["end"] <= first and s["end"] < end - RATE * 0.35
                       and (s["text"] != segments[0]["text"] or first - s["start"] > 0.16 * RATE)]
            segments = missing + segments

        def joined(parts):
            if not (timed and gigaam):
                return join_live(self.confirmed, clean_text(parts))
            text, prev = self.confirmed, self.boundary
            for part in parts:
                word = part["text"]
                if text and part["start"] - prev > 0.6 * RATE:
                    text += "."
                    word = word[0].upper() + word[1:]
                text = join_live(text, word)
                prev = part["end"]
            return text

        candidate = joined(segments)
        # Укороченный или пустой ответ на то же аудио не должен стирать уже показанное.
        old = self.best.rstrip(".,!?…").casefold()
        new = candidate.rstrip(".,!?…").casefold()
        if old.startswith(new + " ") or old.endswith(" " + new):
            return False
        self.best = candidate
        if final and not more:
            return True

        if timed:
            # В GigaAM метки букв устойчивы уже при небольшом запасе справа.
            # У Whisper метки слов грубее — сохраняем больше контекста.
            n = 0
            for i, segment in enumerate(segments):
                repeated = i < len(self._tail) and self._tail[i]["text"] == segment["text"]
                lookahead = 0.45 if gigaam and repeated else 0.85 if gigaam else 1.0
                if segment["end"] > end - lookahead * RATE:
                    break
                n += 1
            if n:
                advance = segments[n - 1]["end"]
                if advance > self.boundary:
                    self.confirmed = joined(segments[:n])
                    self.boundary = advance
                    self._anchor = segments[n - 1]
                    self.overlap = min(advance, round((0.6 if gigaam else OVERLAP_SEC) * RATE))
                    self._tail = segments[n:]
                    return True
            self._tail = segments
        elif len(segments) > 1 and segments[-2].get("end") is not None:
            advance = start + round(segments[-2]["end"] * RATE)
            if self.boundary < advance < end:
                self.confirmed = join_live(self.confirmed, clean_text(segments[:-1]))
                self.boundary, self.overlap, self._tail = advance, 0, []
                self._anchor = None
                return True
        return False

    def recognize(self, engine, samples, language="ru", *, final=False, stable_only=False):
        """samples — один и тот же растущий буфер до паузы. Не резать слово на границе окна."""
        while True:
            start = self.boundary - self.overlap
            if not self.overlap and len(samples) - start > RATE:
                # После включения микрофона или паузы человек может долго молчать.
                # Оставить запас перед первым звуком, не тратить на тишину всё окно.
                audible = np.abs(samples[start:]) >= MIN_PEAK
                first = int(audible.argmax())
                if not audible[first]:
                    break
                if first > RATE:
                    start += first - round(0.4 * RATE)
            end = min(len(samples), start + int(WINDOW_SEC * RATE))
            piece = samples[start:end]
            more = end < len(samples)
            if len(piece) < MIN_SEC * RATE or end <= self.boundary:
                break
            advanced = False
            segments = []
            if float(np.max(np.abs(samples[max(start, self.boundary):end]))) >= MIN_PEAK:
                if final and not more:
                    # Тихая согласная в конце слова бывает слабее порога речи.
                    # Убираем только цифровую тишину, сохраняем исходный звук целиком.
                    last = np.flatnonzero(piece)[-1] + 1
                    padding = round(0.18 * RATE)
                    piece = np.pad(piece[:last], (0, padding))
                segments = [s for s in engine.transcribe(piece, language=language) if (s.get("text") or "").strip()]
                if segments:
                    advanced = self._update(segments, start, end, more=more, final=final,
                                            gigaam=getattr(engine, "name", "") == "gigaam")
            if not more:
                break
            if not advanced:
                # Даже если ответ пуст, в конце окна может быть начало слова.
                # Без временных меток нельзя вычесть перекрытие из готового текста.
                timed = all(s.get("word") for s in segments)
                self.boundary = end - (round(OVERLAP_SEC * RATE) if timed else 0)
                if not self._tail or self._tail[-1]["end"] <= self.boundary:
                    self.confirmed = self.best
                self.overlap = 0
                self._tail, self._anchor = [], None
        return self.text(engine, final=final, stable_only=stable_only)

    def text(self, engine, *, final, stable_only=False):
        text = self.confirmed if stable_only and not final else self.best
        if text and getattr(engine, "name", "") == "gigaam":
            text = text[0].upper() + text[1:]
            if final and text[-1] not in ".!?…":
                text += "."
        return text if final else text.rstrip(".,!?;:»")


def plan_update(current, target):
    """Замена хвоста: (длина заменяемой части в единицах UTF-16 для EM_SETSEL, вставить).
    current — кусок текущей фразы, который уже стоит в поле."""
    if target == current:
        return (0, "")
    if target.startswith(current):
        return (0, target[len(current):])
    n = len(os.path.commonprefix([current, target]))
    return (len(current[n:].encode("utf-16-le")) // 2, target[n:])


# ---------------------------------------------------------------------------
# Windows: глобальное сочетание клавиш и вставка текста
# ---------------------------------------------------------------------------
def supported():
    return os.name == "nt"


class HotkeyListener:
    """Ловит сочетание клавиш во всей системе (RegisterHotKey) в отдельном потоке и вызывает on_press()."""

    WM_HOTKEY, WM_QUIT = 0x0312, 0x0012

    def __init__(self, hotkey, on_press):
        self.mods, self.vk = parse_hotkey(hotkey)
        self.on_press = on_press
        self.error = ""
        self.ok = False
        self.presses = 0
        self._tid = None
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, name="dictation-hotkey", daemon=True)

    def start(self):
        self._thread.start()
        self._ready.wait(3)
        if self.error:
            raise DictationError(self.error)
        if not self.ok:
            raise DictationError("сочетание не зарегистрировалось (нет ответа от Windows)")
        return self

    def _run(self):
        try:
            import ctypes
            from ctypes import wintypes
            user32, kernel32 = ctypes.WinDLL("user32", use_last_error=True), ctypes.windll.kernel32
            user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
            user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
            self._tid = kernel32.GetCurrentThreadId()
            if not user32.RegisterHotKey(None, 1, self.mods | MOD_NOREPEAT, self.vk):
                code = ctypes.get_last_error()
                self.error = ("сочетание уже занято другой программой — выберите другое в настройках"
                              if code == 1409 else f"Windows не дала зарегистрировать сочетание (код {code})")
                return
            self.ok = True
        except Exception as e:                                  # любая ошибка — видна, а не молча
            self.error = f"{type(e).__name__}: {e}"
            return
        finally:
            self._ready.set()
        msg = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == self.WM_HOTKEY:
                    self.presses += 1
                    try:
                        self.on_press()
                    except Exception:
                        pass
        finally:
            user32.UnregisterHotKey(None, 1)

    def stop(self):
        if self._tid:
            import ctypes
            ctypes.windll.user32.PostThreadMessageW(self._tid, self.WM_QUIT, 0, 0)
            self._thread.join(timeout=2)                     # сочетание освобождено — можно занять заново


def _focus():
    """Активное окно, поле и каретка (если приложение показывает её Windows)."""
    if not supported():
        return None
    import ctypes
    from ctypes import wintypes as w

    class ThreadInfo(ctypes.Structure):
        _fields_ = [("size", w.DWORD), ("flags", w.DWORD), ("active", w.HWND), ("focus", w.HWND),
                    ("capture", w.HWND), ("menu", w.HWND), ("move", w.HWND), ("caret", w.HWND),
                    ("rect", w.RECT)]

    user = ctypes.windll.user32
    user.GetForegroundWindow.restype = w.HWND
    info = ThreadInfo()
    info.size = ctypes.sizeof(info)
    if (not user.GetGUIThreadInfo(0, ctypes.byref(info)) or not info.focus
            or info.active != user.GetForegroundWindow() or info.menu):
        return None
    name = ctypes.create_unicode_buffer(128)
    user.GetClassNameW(w.HWND(info.focus), name, len(name))
    caret = (info.caret, info.rect.left, info.rect.top) if info.caret else None
    return info.active, info.focus, name.value.lower(), caret


def _edit_message(hwnd, msg, wparam=0, lparam=0):
    import ctypes
    result = ctypes.c_size_t()
    if not ctypes.windll.user32.SendMessageTimeoutW(
            ctypes.c_void_p(hwnd), msg, ctypes.c_size_t(wparam), ctypes.c_ssize_t(lparam),
            2, 200, ctypes.byref(result)):  # SMTO_ABORTIFHUNG
        raise DictationError("поле ввода не отвечает")
    return result.value


def _selection(hwnd):
    import ctypes
    start, end = ctypes.c_uint(), ctypes.c_uint()
    _edit_message(hwnd, 0xB0, ctypes.addressof(start), ctypes.addressof(end))  # EM_GETSEL
    return start.value, end.value


def _replace_edit(hwnd, selection, backs, text, rich=False):
    """Обычное поле Windows: меняем диапазон адресно и проверяем фактическую позицию."""
    import ctypes
    if _selection(hwnd) != selection or selection[0] < backs or (backs and selection[0] != selection[1]):
        raise DictationError("курсор переместился")
    start = selection[0] - backs
    if backs:
        _edit_message(hwnd, 0xB1, start, selection[0])  # EM_SETSEL
        if _selection(hwnd) != (start, selection[0]):
            raise DictationError("поле не выделило уточняемый текст")
    text = text.replace("\r\n", "\n").replace("\n", "\r" if rich else "\r\n")
    data = ctypes.create_unicode_buffer(text)
    _edit_message(hwnd, 0xC2, 1, ctypes.addressof(data))  # EM_REPLACESEL с возможностью отмены
    end = start + len(text.encode("utf-16-le")) // 2
    if _selection(hwnd) != (end, end):
        raise DictationError("поле приняло не весь текст")
    return end, end


def modifiers_down():
    if not supported():
        return False
    import ctypes
    return any(ctypes.windll.user32.GetAsyncKeyState(k) & 0x8000 for k in (0x10, 0x11, 0x12, 0x5B, 0x5C))


def _send_unicode(text):
    """Браузеры и нестандартные редакторы: только дописывать, без Backspace и Ctrl+V."""
    import ctypes
    from ctypes import wintypes as w

    class Keyboard(ctypes.Structure):
        _fields_ = [("key", w.WORD), ("scan", w.WORD), ("flags", w.DWORD),
                    ("time", w.DWORD), ("extra", ctypes.c_size_t)]

    class Mouse(ctypes.Structure):
        _fields_ = [("x", w.LONG), ("y", w.LONG), ("data", w.DWORD), ("flags", w.DWORD),
                    ("time", w.DWORD), ("extra", ctypes.c_size_t)]

    class Payload(ctypes.Union):
        _fields_ = [("keyboard", Keyboard), ("mouse", Mouse)]

    class Input(ctypes.Structure):
        _fields_ = [("kind", w.DWORD), ("payload", Payload)]

    keys = memoryview(text.encode("utf-16-le")).cast("H")
    events = (Input * (len(keys) * 2))()
    for i, ch in enumerate(keys):
        for release in (0, 1):
            event = events[2 * i + release]
            event.kind = 1
            event.payload.keyboard = Keyboard(0, ch, 4 | (2 if release else 0), 0, 0)
    if ctypes.windll.user32.SendInput(len(events), events, ctypes.sizeof(Input)) != len(events):
        raise DictationError("Windows не приняла весь текст")


class InputTarget:
    """Цель диктовки фиксируется один раз. В другое окно и поле ввод не переносится."""

    def __init__(self):
        self.focus = _focus()
        self.selection = None
        self.pending = None
        if self.focus and (self.focus[2] == "edit" or self.focus[2].startswith("richedit")):
            try:
                self.selection = _selection(self.focus[1])
            except DictationError:
                self.focus = None

    def matches(self, current):
        if not current or not self.focus or current[:3] != self.focus[:3]:
            return False
        return self.selection is not None or self.pending is not None or not self.focus[3] or current[3] == self.focus[3]

    def moved(self):
        if not self.matches(_focus()):
            return True
        if self.selection is not None or not supported():
            return False
        # У разных полей веб-страницы бывает общий HWND и нет системной каретки.
        # Прекратить ввод при клике, Tab или навигации, в том числе пока считается финал.
        import ctypes
        return any(ctypes.windll.user32.GetAsyncKeyState(k) & 0x8000
                   for k in (0x01, 0x02, 0x09, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28))

    def replace(self, root, backs, text):
        if not backs and not text:
            return
        if self.moved():
            raise DictationError("изменилось окно или положение курсора")
        if self.selection is not None:
            self.selection = _replace_edit(self.focus[1], self.selection, backs, text, self.focus[2] != "edit")
            return
        if backs:
            raise DictationError("это поле не позволяет проверить замену текста")
        if modifiers_down():
            raise DictationError("зажато сочетание клавиш")
        _send_unicode(text)
        sent = self.pending = object()

        # SendInput асинхронный. Проверяем каретку после обработки клавиш приложением.
        def remember_caret():
            if self.pending is not sent:
                return  # уже отправлена следующая порция текста
            now = _focus()
            self.pending = None
            self.focus = now if now and now[:3] == self.focus[:3] else None
        root.after(80, remember_caret)
