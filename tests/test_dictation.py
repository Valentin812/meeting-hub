import ast
import os
import queue
import sys
import threading
import time
import unittest
from unittest import mock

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
        self.assertEqual(dictation.Phrase().recognize(Engine(), samples, final=True), "привет мир.")

    def test_microphone_open_error_finishes_capture_and_releases_backend(self):
        backend = mock.Mock()
        backend.open.side_effect = OSError("нет устройства")
        cap = dictation.MicCapture(backend).start()
        cap._thread.join(2)
        self.assertTrue(cap.full)
        with self.assertRaisesRegex(dictation.DictationError, "микрофон недоступен"):
            cap.stop()
        backend.close.assert_called_once()
        backend.thread_exit.assert_called_once_with(backend.thread_enter.return_value)

    def test_silence_and_too_short(self):
        cap = dictation.MicCapture(Backend(0.0)).start()
        time.sleep(0.6)
        self.assertEqual(dictation.Phrase().recognize(Engine(), cap.stop(), final=True), "")
        self.assertEqual(dictation.Phrase().recognize(Engine(), np.ones(100, dtype=np.float32), final=True), "")

    def test_stop_keeps_inflight_block_and_portaudio_queue(self):
        import recorder
        src = recorder._PortAudioSource.__new__(recorder._PortAudioSource)
        src.channels, src.rate, src.dev_rate = 2, 16000, 48000
        src.q = queue.Queue()
        src.stream = mock.Mock()
        reading = threading.Event()
        read = src.read

        def finish_block(n):
            reading.set()
            cap._stop.wait(2)
            return read(n)

        src.read = finish_block
        for value in (0.25, 0.5, 0.75):
            src.q.put(np.full(2400 * 2, value, dtype=np.float32).tobytes())
        backend = mock.Mock()
        backend.open.return_value = src
        cap = dictation.MicCapture(backend)
        cap.start()
        self.assertTrue(reading.wait(2))
        np.testing.assert_array_equal(cap.stop(), np.repeat([0.25, 0.5, 0.75], 800))
        src.stream.close.assert_called_once()
        backend.close.assert_called_once()

    def test_pause_hit_and_take(self):
        cap = dictation.MicCapture(Backend(0.3))
        cap.levels = [0.2] * 10 + [0.0] * 12          # 1 с речи, потом 1.2 с тишины
        self.assertTrue(cap.pause_hit())
        cap.levels = [0.2] * 10 + [0.0] * 11          # тишины ещё мало
        self.assertFalse(cap.pause_hit())
        cap.levels = [0.0] * 30                       # речи не было
        self.assertFalse(cap.pause_hit())
        cap.levels = [0.2] + [0.0] * 20               # одиночный короткий щелчок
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

    def test_portaudio_pause_uses_actual_frames_and_short_quiet_speech(self):
        cap = dictation.MicCapture(None)
        cap.levels = [0.0015] * 6 + [0.0] * 13  # 300 мс слова, 650 мс паузы
        cap.chunks = [np.full(800, level, np.float32) for level in cap.levels]
        self.assertTrue(cap.has_speech)
        self.assertIsNone(cap.take_paused())
        cap.levels.extend([0.0] * 11)
        cap.chunks.extend([np.zeros(800, np.float32)] * 11)
        self.assertEqual(len(cap.take_paused()), 30 * 800)
        self.assertFalse(cap.has_speech)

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

    def test_live_shows_short_answers_and_empty_final_keeps_preview(self):
        engine = mock.Mock()
        engine.name = "gigaam"
        engine.transcribe.side_effect = [[{"text": "да"}], [{"text": "да конечно"}], []]
        samples = np.full(dictation.RATE, 0.0015, dtype=np.float32)
        phrase = dictation.Phrase()
        self.assertEqual(phrase.recognize(engine, samples[:5000]), "Да")
        self.assertEqual(phrase.recognize(engine, samples), "Да конечно")
        self.assertEqual(phrase.recognize(engine, samples, final=True), "Да конечно.")

    def test_partial_final_keeps_previously_recognized_words(self):
        samples = np.full(dictation.RATE * 2, .01, np.float32)
        for shorter in ("первое", "второе слово"):
            engine = mock.Mock()
            engine.transcribe.side_effect = [[{"text": "первое второе слово"}], [{"text": shorter}]]
            phrase = dictation.Phrase()
            phrase.recognize(engine, samples)
            self.assertEqual(phrase.recognize(engine, samples, final=True), "первое второе слово")

    def test_final_preserves_quiet_consonant_before_pause(self):
        speech = np.repeat(np.array([0.01, 0.00015], np.float32), [4900, 1800])
        engine = mock.Mock()
        engine.transcribe.return_value = [{"text": "нет"}]
        phrase = dictation.Phrase()
        phrase.recognize(engine, np.pad(speech, (0, 16000)), final=True)
        sent = engine.transcribe.call_args.args[0]
        np.testing.assert_array_equal(sent[:len(speech)], speech)
        self.assertLess(len(sent), len(speech) + 8000)

    def test_short_answer_after_silence_stays_in_one_window(self):
        engine = mock.Mock(name="model")
        engine.name = "gigaam"
        engine.transcribe.return_value = [{"text": "нет", "start": .4, "end": .88, "word": True}]
        word = np.full(7680, .002, np.float32)
        samples = np.pad(word, (round(7.7 * dictation.RATE), 0))
        phrase = dictation.Phrase()
        self.assertEqual(phrase.recognize(engine, samples, final=True), "Нет.")
        engine.transcribe.assert_called_once()
        piece = engine.transcribe.call_args.args[0]
        np.testing.assert_array_equal(piece[piece > 0], word)
        self.assertLess(len(piece), 2 * dictation.RATE)

    def test_first_syllable_survives_empty_window_with_background_noise(self):
        samples = np.full(9 * dictation.RATE, .0001, np.float32)
        samples[0] = .002  # щелчок при открытии микрофона
        samples[round(7.7 * dictation.RATE):round(8.2 * dictation.RATE)] = .01
        for partial in ([], [{"text": "не", "start": 7.8, "end": 7.95, "word": True}]):
            engine = mock.Mock()
            engine.name = "gigaam"
            engine.transcribe.side_effect = [partial, [{"text": "нет", "start": .8, "end": 1.2, "word": True}]]
            phrase = dictation.Phrase()
            self.assertEqual(phrase.recognize(engine, samples, final=True), "Нет.")
            last = engine.transcribe.call_args.args[0]
            self.assertEqual(np.count_nonzero(last > .005), dictation.RATE // 2)

    def test_changing_word_waits_for_context_before_commit(self):
        engine = mock.Mock()
        engine.name = "gigaam"
        engine.transcribe.side_effect = [
            [{"text": word, "start": .1, "end": .6, "word": True}]
            for word in ("самый", "самые", "самое")]
        phrase = dictation.Phrase()
        samples = np.full(dictation.RATE * 2, .01, np.float32)
        for n in (10000, 20800):
            self.assertEqual(phrase.recognize(engine, samples[:n], stable_only=True), "")
        self.assertEqual(phrase.recognize(engine, samples, final=True), "Самое.")

    def test_append_only_field_gets_words_while_speaking_and_keeps_correction(self):
        samples = np.full(dictation.RATE * 2, .01, np.float32)
        engine = mock.Mock()
        engine.name = "gigaam"
        engine.transcribe.side_effect = [
            [{"text": "сегодня", "start": .1, "end": .6, "word": True}],
            [{"text": "сегодня", "start": .1, "end": .6, "word": True},
             {"text": "встреч", "start": .7, "end": 1.1, "word": True}],
            [{"text": "сегодня", "start": .1, "end": .6, "word": True},
             {"text": "встреча", "start": .7, "end": 1.2, "word": True},
             {"text": "здесь", "start": 1.3, "end": 1.8, "word": True}]]
        phrase = dictation.Phrase()
        self.assertEqual(phrase.recognize(engine, samples[:11200], stable_only=True), "")
        first = phrase.recognize(engine, samples[:19200], stable_only=True)
        self.assertEqual(first, "Сегодня")
        text = phrase.recognize(engine, samples, final=True, stable_only=True)
        self.assertEqual(dictation.plan_update(first, text), (0, " встреча здесь."))

    def test_long_speech_overlaps_without_missing_or_repeating_words(self):
        step = dictation.RATE // 2
        samples = np.repeat(np.arange(1, 115, dtype=np.float32), step)
        engine = mock.Mock()
        lengths = []

        def decode(piece, language):
            lengths.append(len(piece) / dictation.RATE)
            self.assertIsNone(language)
            return [{"text": "да" if i in (5, 6, 7) else str(int(i)), "word": True,
                     "start": j / 2, "end": (j + 1) / 2} for j, i in enumerate(piece[::step]) if i]

        engine.transcribe.side_effect = decode
        phrase = dictation.Phrase()
        for n in (9, 13, 17, 26, 42, 87, 111):
            live = phrase.recognize(engine, samples[:n * step], None)
            self.assertEqual(len(live.split()), n)
        result = phrase.recognize(engine, samples, None, final=True)
        self.assertEqual(result.split(), ["да" if i in (5, 6, 7) else str(i) for i in range(1, 115)])
        self.assertLessEqual(max(lengths), dictation.WINDOW_SEC + 0.2)
        self.assertLess(lengths[-1], 5)

    def test_leading_word_from_previous_window_is_not_lost(self):
        engine = mock.Mock()
        engine.name = "gigaam"
        engine.transcribe.side_effect = [
            [{"text": "срочно", "start": 0.1, "end": 0.8, "word": True},
             {"text": "на", "start": 0.9, "end": 1.1, "word": True}],
            [{"text": "завтра", "start": 1.0, "end": 1.65, "word": True}]]
        phrase = dictation.Phrase()
        samples = np.full(dictation.RATE * 2, .01, np.float32)
        # Подтверждено «срочно» до 0,8 с. Новое окно начнётся с 0,2 с,
        # «завтра» в нём начинается на 1,0 с (1,2 с в исходной записи).
        self.assertEqual(phrase.recognize(engine, samples[:27200], stable_only=True), "Срочно")
        self.assertEqual(phrase.recognize(engine, samples, final=True), "Срочно на завтра.")

    def test_drifting_short_preposition_is_not_repeated_but_real_repeat_survives(self):
        engine = mock.Mock()
        engine.name = "gigaam"
        engine.transcribe.side_effect = [
            [{"text": "на", "start": .72, "end": .84, "word": True}],
            [{"text": "на", "start": .72, "end": .84, "word": True},
             {"text": "на", "start": .96, "end": 1.08, "word": True}],
            [{"text": "на", "start": .56, "end": .68, "word": True},  # .80–.92 в исходной фразе
             {"text": "на", "start": .76, "end": .88, "word": True},
             {"text": "завтра", "start": 1.0, "end": 1.5, "word": True}]]
        phrase = dictation.Phrase()
        samples = np.full(dictation.RATE * 2, .01, np.float32)
        phrase.recognize(engine, samples[:16000], stable_only=True)
        self.assertEqual(phrase.recognize(engine, samples[:20800], stable_only=True), "На")
        self.assertEqual(phrase.recognize(engine, samples, final=True), "На на завтра.")

    def test_unconfirmed_short_word_can_shift_by_a_few_frames(self):
        engine = mock.Mock()
        engine.name = "gigaam"
        engine.transcribe.side_effect = [
            [{"text": "на", "start": .72, "end": .8, "word": True},
             {"text": "лишнее", "start": .88, "end": .88, "word": True}],
            [{"text": "на", "start": .8, "end": .92, "word": True},
             {"text": "экране", "start": 1.0, "end": 1.48, "word": True}]]
        phrase = dictation.Phrase()
        samples = np.full(dictation.RATE * 2, .01, np.float32)
        self.assertEqual(phrase.recognize(engine, samples[:14400]), "На")
        self.assertEqual(phrase.recognize(engine, samples, final=True), "На экране.")

    def test_input_target_never_changes_clipboard_or_types_into_another_field(self):
        root = mock.Mock()
        with mock.patch.object(dictation, "_focus", return_value=(1, 2, "web", (1, 4, 5))) as focus, \
                mock.patch.object(dictation, "supported", return_value=False), \
                mock.patch.object(dictation, "modifiers_down", return_value=False), \
                mock.patch.object(dictation, "_send_unicode") as send:
            target = dictation.InputTarget()
            target.replace(root, 0, "привет")
            root.after.call_args.args[1]()
            with self.assertRaises(dictation.DictationError):
                target.replace(root, 6, "мир")
            for other in (None, (2, 2, "web", None), (1, 3, "web", None), (1, 2, "web", (1, 6, 7))):
                focus.return_value = other
                with self.assertRaises(dictation.DictationError):
                    target.replace(root, 0, " мир")
            send.assert_called_once_with("привет")
            root.clipboard_clear.assert_not_called()
            root.clipboard_append.assert_not_called()

    def test_fast_web_inserts_only_accept_last_caret_and_notice_focus_loss(self):
        root = mock.Mock()
        field = (1, 2, "web", (1, 4, 5))
        with mock.patch.object(dictation, "_focus", return_value=field) as focus, \
                mock.patch.object(dictation, "supported", return_value=False), \
                mock.patch.object(dictation, "_send_unicode") as send:
            target = dictation.InputTarget()
            target.replace(root, 0, "первая")
            target.replace(root, 0, " вторая")
            root.after.call_args_list[0].args[1]()
            focus.return_value = (1, 2, "web", (1, 60, 5))
            self.assertFalse(target.moved())
            focus.return_value = None
            root.after.call_args_list[1].args[1]()
            focus.return_value = field
            with self.assertRaises(dictation.DictationError):
                target.replace(root, 0, " третья")
            self.assertEqual(send.call_count, 2)

    @unittest.skipUnless(os.name == "nt", "стандартное поле Windows")
    def test_native_edit_only_modifies_own_field_and_checks_caret(self):
        import ctypes
        from ctypes import wintypes as w
        user = ctypes.windll.user32
        user.CreateWindowExW.restype = w.HWND
        # Невидимое поле в этом же процессе. Системные клавиши не посылаются.
        hwnd = user.CreateWindowExW(0, "Edit", "", 0x80000080, 0, 0, 500, 20, None, None, None, None)
        self.assertTrue(hwnd)
        self.addCleanup(user.DestroyWindow, w.HWND(hwnd))
        with mock.patch.object(dictation, "_focus", return_value=(hwnd, hwnd, "edit", None)):
            target = dictation.InputTarget()
            target.replace(None, 0, "красная книга")
            target.replace(None, 5, "машина")
            user.SendMessageW(w.HWND(hwnd), 0xB1, 2, 2)
            with self.assertRaises(dictation.DictationError):
                target.replace(None, 2, "ша")
            buf = ctypes.create_unicode_buffer(256)
            user.GetWindowTextW(w.HWND(hwnd), buf, len(buf))
            self.assertEqual(buf.value, "красная машина")

    @unittest.skipUnless(os.name == "nt", "стандартное поле Windows")
    def test_native_edit_replaces_utf16_tail_and_reports_truncated_input(self):
        import ctypes
        from ctypes import wintypes as w
        user = ctypes.windll.user32
        user.CreateWindowExW.restype = w.HWND
        hwnd = user.CreateWindowExW(0, "Edit", "", 0x80000080, 0, 0, 500, 20, None, None, None, None)
        self.assertTrue(hwnd)
        self.addCleanup(user.DestroyWindow, w.HWND(hwnd))
        with mock.patch.object(dictation, "_focus", return_value=(hwnd, hwnd, "edit", None)):
            target = dictation.InputTarget()
            target.replace(None, 0, "Рейс 🛫")
            target.replace(None, *dictation.plan_update("Рейс 🛫", "Рейс завтра"))
            buf = ctypes.create_unicode_buffer(256)
            user.GetWindowTextW(w.HWND(hwnd), buf, len(buf))
            self.assertEqual(buf.value, "Рейс завтра")
            user.SendMessageW(w.HWND(hwnd), 0xC5, 14, 0)  # EM_SETLIMITTEXT
            with self.assertRaisesRegex(dictation.DictationError, "не весь текст"):
                target.replace(None, 0, " в десять утра")

    @unittest.skipUnless(os.name == "nt", "Win32")
    def test_windows_partial_delivery_is_an_error(self):
        import ctypes

        def limited(count, events, size):
            units = [v.payload.keyboard.scan for v in events if v.payload.keyboard.flags == 4]
            self.assertEqual(units, [ord(c) for c in "Да"])
            return count - 2

        with mock.patch.object(ctypes.windll.user32, "SendInput", side_effect=limited):
            with self.assertRaisesRegex(dictation.DictationError, "не приняла весь текст"):
                dictation._send_unicode("Да")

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
