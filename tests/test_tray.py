import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import tray  # noqa: E402

try:
    from PIL import Image  # noqa: F401
    HAVE_PIL = True
except ImportError:
    HAVE_PIL = False


class TrayTests(unittest.TestCase):
    @unittest.skipUnless(HAVE_PIL, "нет Pillow")
    def test_recording_icon_is_red(self):
        idle = tray.make_image(False, 32).getpixel((16, 4))
        rec = tray.make_image(True, 32).getpixel((16, 4))
        paused = tray.make_image(True, 32, muted=True).getpixel((16, 4))
        self.assertGreater(idle[2], idle[0])        # синий
        self.assertGreater(rec[0], rec[2] + 100)    # красный
        self.assertGreater(paused[1], rec[1] + 100)

    def test_label(self):
        self.assertEqual(tray.Tray.rec_label(0), "● Запись · 0 мин")
        self.assertEqual(tray.Tray.rec_label(12 * 60 + 5), "● Запись · 12 мин")
        self.assertEqual(tray.Tray.rec_label(3725), "● Запись · 1:02")

    @unittest.skipUnless(os.name == "nt" and tray.available(), "нет меню Windows")
    def test_actions_follow_dictation_and_mic_without_reversing_auto_resume(self):
        commands = []
        t = tray.Tray(lambda: None, lambda: None, lambda: None, on_mute=commands.append,
                      on_dictate=lambda: None, on_copy_dictation=lambda: None,
                      on_settings=lambda: commands.append("settings"))
        menu = t._menu()
        before = {item.text: item for item in menu}
        self.assertFalse(any("Скопировать" in text for text in before))
        before["Настройки…"](None)
        t.is_recording = t.is_muted = t.auto_mic = t.is_confidential = lambda: True
        t.dictation_state = lambda: (True, True, "Ctrl+F10")
        t.on_hold_mic = lambda: commands.append("hold")
        during = {item.text: item for item in menu}
        self.assertTrue(during["Конфиденциально"].checked)
        self.assertIn("Завершить диктовку\tCtrl+F10", during)
        self.assertIn("Скопировать диктовку", during)
        t.is_muted = lambda: False
        during["Включить микрофон"](None)
        during["Выключить до ручного включения"](None)
        self.assertEqual(commands, ["settings", False, "hold"])

    @unittest.skipUnless(HAVE_PIL, "нет Pillow")
    def test_menu_updates_only_on_state_change(self):
        t = tray.Tray(lambda: None, lambda: None, lambda: None, is_recording=lambda: True)
        t.icon = mock.Mock()
        t.update("Запись 0:00:01")
        t.update("Запись 0:00:02")
        t.icon.update_menu.assert_called_once()
        t.is_muted = lambda: True
        t.update("Запись 0:00:03")
        self.assertIn("Микрофон выключен", t.icon.title)
        t.dictation_state = lambda: (False, True, "")
        t.update("Запись 0:00:04")
        self.assertEqual(t.icon.update_menu.call_count, 3)


class MuteLabelTests(unittest.TestCase):
    def test_labels(self):
        self.assertIn("Выключить", tray.Tray.mute_label(False))
        self.assertIn("Включить", tray.Tray.mute_label(True))
        self.assertIn("Не писать", tray.Tray.system_label(False))
        self.assertIn("Снова писать", tray.Tray.system_label(True))
        self.assertIn("Вернуть звуки", tray.Tray.sounds_label(True))
        self.assertIn("Заглушить звуки", tray.Tray.sounds_label(False))
        self.assertIn("до речи", tray.Tray.mute_label(False, auto=True))


class LeftClickTests(unittest.TestCase):
    def test_falls_back_safely(self):
        class Fake:
            pass
        self.assertFalse(tray.Tray.left_click_opens_menu(Fake()))     # без pystray/Windows — обычное поведение


if __name__ == "__main__":
    unittest.main()
