import ast
import os
import sys
import time
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import dictation  # noqa: E402


class Src:
    def __init__(self, value):
        self.value = value

    def read(self, frames):
        time.sleep(frames / dictation.RATE)
        return np.full(frames, self.value, dtype=np.float32)

    def close(self):
        pass


class Backend:
    def __init__(self, value=0.3):
        self.value = value

    def open(self, name, rate):
        assert name == "mic"
        return Src(self.value)


class Engine:
    def transcribe(self, samples, language="ru"):
        return [{"text": " привет  "}, {"text": ""}, {"text": "мир."}]


class DictationTests(unittest.TestCase):
    def test_parse_hotkey(self):
        self.assertEqual(dictation.parse_hotkey("Ctrl+Alt+Space"), (0x3, 0x20))
        self.assertEqual(dictation.parse_hotkey("ctrl + shift + d"), (0x6, ord("D")))
        self.assertEqual(dictation.parse_hotkey("Alt+F9"), (0x1, 0x78))
        for bad in ("", "Space", "Ctrl+Alt", "Ctrl+A+B", "Ctrl+Ж"):
            with self.assertRaises(dictation.DictationError):
                dictation.parse_hotkey(bad)

    def test_combo_from_key_press(self):
        self.assertEqual(dictation.combo_from_event(0x4 | 0x20000, "space"), "Ctrl+Alt+Space")
        self.assertEqual(dictation.combo_from_event(0x4 | 0x1, "d"), "Ctrl+Shift+D")
        self.assertEqual(dictation.combo_from_event(0x20000, "F9"), "Alt+F9")
        self.assertIsNone(dictation.combo_from_event(0x4, "Control_L"))        # ждём основную клавишу
        with self.assertRaises(dictation.DictationError):
            dictation.combo_from_event(0, "space")                              # без модификатора нельзя
        with self.assertRaises(dictation.DictationError):
            dictation.combo_from_event(0x4, "Cyrillic_ve")
        self.assertEqual(dictation.combo_from_event(0x4 | 0x1, "Cyrillic_ve", True, 0x44), "Ctrl+Shift+D")  # русская раскладка
        self.assertIsNone(dictation.combo_from_event(0x4, "??", True, 0x11))
        self.assertTrue(dictation.is_free("Ctrl+Alt+Space"))                   # не Windows — свободно

    def test_ai_modes_and_guard(self):
        raw = "ну вот значит завтра созвон в десять"
        self.assertEqual(dictation.ai_messages("clean", raw)[1]["content"], raw)
        self.assertIn("слова-паразиты", dictation.ai_messages("clean", raw)[0]["content"])
        self.assertEqual(dictation.accept_ai(raw, "«Завтра созвон в 10:00.»", "clean"), "Завтра созвон в 10:00.")
        self.assertEqual(dictation.accept_ai(raw, "", "clean"), raw)
        self.assertEqual(dictation.accept_ai(raw, "Конечно! Вот исправленный текст: " * 5, "clean"), raw)
        self.assertEqual(dictation.accept_ai(raw, "Завтра.", "punct"), raw)          # слова пропали — не берём
        self.assertNotIn("raw", dictation.PROMPTS)

    def test_capture_and_transcribe(self):
        cap = dictation.MicCapture(Backend(0.3)).start()
        time.sleep(0.7)
        samples = cap.stop()
        self.assertGreater(len(samples), 0.4 * dictation.RATE)
        self.assertEqual(dictation.transcribe(Engine(), samples), "привет мир.")

    def test_silence_and_too_short(self):
        cap = dictation.MicCapture(Backend(0.0)).start()
        time.sleep(0.6)
        with self.assertRaises(dictation.DictationError):
            dictation.transcribe(Engine(), cap.stop())
        self.assertEqual(dictation.transcribe(Engine(), np.zeros(100, dtype=np.float32)), "")

    def test_pause_hit_and_take(self):
        cap = dictation.MicCapture(Backend(0.3))
        cap.levels = [0.2] * 10 + [0.0] * 12          # 1 с речи, потом 1.2 с тишины
        self.assertTrue(cap.pause_hit())
        cap.levels = [0.2] * 10 + [0.0] * 11          # тишины ещё мало
        self.assertFalse(cap.pause_hit())
        cap.levels = [0.0] * 30                       # речи не было
        self.assertFalse(cap.pause_hit())
        cap.levels = [0.2] * 3 + [0.0] * 20           # речи меньше 0.4 с — ещё не фраза
        self.assertFalse(cap.pause_hit())
        cap.chunks = [np.full(1600, 0.2, np.float32), np.full(1600, 0.1, np.float32)]
        cap.levels = [0.2, 0.1]
        samples = cap.take()
        self.assertEqual(len(samples), 3200)
        self.assertEqual(cap.chunks, [])
        self.assertEqual(cap.levels, [])
        self.assertEqual(len(cap.take()), 0)

        live = dictation.MicCapture(Backend(0.3)).start()
        time.sleep(0.35)
        self.assertTrue(live.levels)                  # запись считает громкость блоков
        self.assertAlmostEqual(live.levels[0], 0.3, places=5)
        self.assertFalse(live.pause_hit())            # речь только что была — паузы нет
        live.stop()

    def test_live_plan_update_and_peek(self):
        # Допечатать хвост — ничего не стирать
        self.assertEqual(dictation.plan_update("здравствуй", "здравствуй мир"), (0, " мир"))
        # То же самое — ничего не делать
        self.assertEqual(dictation.plan_update("здравствуй", "здравствуй"), (0, ""))
        # Исправить конец: стереть разошедшееся и вставить новое
        self.assertEqual(dictation.plan_update("здравствуй мир", "здравствуй марс"), (2, "арс"))
        # Пустое поле — просто вставить
        self.assertEqual(dictation.plan_update("", "привет"), (0, "привет"))
        # Переписать целиком
        self.assertEqual(dictation.plan_update("старое", "новое"), (6, "новое"))

        cap = dictation.MicCapture(Backend(0.3))
        cap.chunks = [np.full(1600, 0.2, np.float32)]
        cap.levels = [0.2]
        self.assertTrue(cap.has_speech)
        self.assertEqual(len(cap.peek()), 1600)
        self.assertEqual(len(cap.chunks), 1)              # peek ничего не забирает
        self.assertEqual(len(cap.take()), 1600)
        self.assertFalse(cap.has_speech)                  # после take уровней нет

    def test_live_target(self):
        self.assertEqual(dictation.live_target([]), "")
        # Один растущий сегмент: печатаем всё, кроме последних двух слов, точку polish убираем
        self.assertEqual(dictation.live_target([{"text": "раз два три четыре."}]), "раз два")
        # Сегмент из двух слов целиком в хвосте — печатать пока нечего
        self.assertEqual(dictation.live_target([{"text": "раз два."}]), "")
        # Законченный сегмент + растущий
        self.assertEqual(
            dictation.live_target([{"text": "Первое предложение."},
                                   {"text": "второе ещё не кончилось слово."}]),
            "Первое предложение. второе ещё не")

    def test_live_incremental_helpers(self):
        self.assertEqual(dictation.join_live("", "привет"), "привет")
        self.assertEqual(dictation.join_live("привет", ""), "привет")
        self.assertEqual(dictation.join_live("привет", "мир"), "привет мир")
        self.assertEqual(dictation.join_live("привет ", "мир"), "привет мир")
        segs = [{"text": "раз.", "end": 2.0}, {"text": "два три четыре.", "end": 5.0}]
        self.assertEqual(dictation.next_live_from(0, segs), 2 * dictation.RATE)
        self.assertEqual(dictation.next_live_from(123, segs), 123 + 2 * dictation.RATE)
        self.assertEqual(dictation.next_live_from(7, [{"text": "один.", "end": 1.0}]), 7)
        self.assertEqual(dictation.next_live_from(7, []), 7)

    def test_paste_restore_modes(self):
        """restore=False не трогает буфер после вставки (сессия вернёт его сама, один раз в конце)."""
        class FakeRoot:
            def __init__(self):
                self.clip, self.after_calls = "прежний текст", []

            def clipboard_get(self):
                return self.clip

            def clipboard_clear(self):
                self.clip = ""

            def clipboard_append(self, text):
                self.clip += text

            def update(self):
                pass

            def after(self, ms, fn):
                self.after_calls.append((ms, fn))

        real = dictation.supported
        dictation.supported = lambda: False        # без настоящих Ctrl+V в чужие окна
        try:
            root = FakeRoot()
            dictation.paste(root, "фраза один")
            self.assertEqual(root.clip, "фраза один")
            self.assertEqual(len(root.after_calls), 1)      # возврат прежнего запланирован
            root.after_calls[0][1]()
            self.assertEqual(root.clip, "прежний текст")

            root2 = FakeRoot()
            dictation.paste(root2, "фраза один", restore=False)
            dictation.paste(root2, "фраза два", restore=False)
            self.assertEqual(root2.clip, "фраза два")       # вторая вставка заменяет первую в буфере
            self.assertEqual(root2.after_calls, [])         # и ничего не восстанавливает по таймеру
        finally:
            dictation.supported = real

    def test_start_dictation_shows_one_small_notification(self):
        """При включении диктовки — одно маленькое уведомление, без дубля у значка у часов."""
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "app.py"), encoding="utf-8") as fh:
            tree = ast.parse(fh.read())
        app_cls = next(n for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and n.name == "App")
        funcs = {n.name: n for n in app_cls.body if isinstance(n, ast.FunctionDef)}
        start = funcs["_start_dictation"]
        calls = [n for n in ast.walk(start)
                 if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)]
        # Успешный старт — компактный toast; обычный toast в начале функции — ошибка микрофона.
        toasts = [c for c in calls if c.func.attr == "toast"
                  and any(k.arg == "compact" for k in c.keywords)]
        tray_notifies = [c for c in calls if c.func.attr == "notify"]
        self.assertEqual(tray_notifies, [])
        self.assertEqual(len(toasts), 1)
        self.assertEqual(toasts[0].args[0].value, "🎙 Говорите…")
        keywords = {k.arg: k.value for k in toasts[0].keywords}
        self.assertIsInstance(keywords["compact"], ast.Constant)
        self.assertTrue(keywords["compact"].value)
        toast_fn = funcs["toast"]
        self.assertEqual(toast_fn.args.args[-1].arg, "compact")
        self.assertIsInstance(toast_fn.args.defaults[-1], ast.Constant)
        self.assertFalse(toast_fn.args.defaults[-1].value)


if __name__ == "__main__":
    unittest.main()
