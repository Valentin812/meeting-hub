# -*- coding: utf-8 -*-
import os
import sys
import unittest
from datetime import date
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    import ui_main  # noqa: E402
except ImportError:          # нет tkinter (например, в минимальном Linux)
    ui_main = None


@unittest.skipIf(ui_main is None, "tkinter недоступен")
class Helpers(unittest.TestCase):
    def test_tray_menu_fits_monitor_with_taskbar_on_any_edge(self):
        from ui_tray import menu_geometry
        area = (-1280, -180, 0, 620)
        self.assertEqual(menu_geometry((-50, 640), area, 330, 400, 8), "330x400+-388+212")
        self.assertEqual(menu_geometry((-1170, -195), area, 330, 400, 8), "330x400+-1162+-172")
        self.assertEqual(menu_geometry((-1300, 55), area, 330, 400, 8), "330x400+-1272+63")
        self.assertEqual(menu_geometry((20, 520), area, 330, 400, 8), "330x400+-338+112")
        self.assertEqual(menu_geometry((220, 360), (40, 20, 360, 340), 350, 460, 8), "304x304+48+28")

    def test_mic_reminder_yields_to_popups_and_returns_to_clock(self):
        from ui_tray import MicReminder
        area = (0, 0, 1000, 700)
        popup = mock.Mock(spec=ui_main.widgets.CornerPopup, _area=area)
        popup.winfo_rootx.return_value, popup.winfo_rooty.return_value = 660, 540
        popup.winfo_ismapped.return_value = True
        badge = SimpleNamespace(master=SimpleNamespace(children={"popup": popup}), area=area,
                                width=250, height=34, margin=8, position=None, geometry=mock.Mock())
        MicReminder.place_near_clock(badge)
        MicReminder.place_near_clock(badge)
        badge.geometry.assert_called_once_with("250x34+742+498")
        popup.winfo_ismapped.return_value = False
        MicReminder.place_near_clock(badge)
        badge.geometry.assert_called_with("250x34+742+658")
        badge.area = (0, 40, 1000, 700)
        MicReminder.place_near_clock(badge)
        badge.geometry.assert_called_with("250x34+742+48")
        badge.area = (40, 0, 1000, 700)
        MicReminder.place_near_clock(badge)
        badge.geometry.assert_called_with("250x34+48+658")

    def test_day_label(self):
        today = date(2026, 10, 26)
        self.assertEqual(ui_main.day_label("20261026_100500", today), "Сегодня")
        self.assertEqual(ui_main.day_label("20261025_100500", today), "Вчера")
        self.assertEqual(ui_main.day_label("20261001_100500", today), "1 октября")
        self.assertEqual(ui_main.day_label("20251231_100500", today), "31 декабря 2025")
        self.assertEqual(ui_main.day_label("запись", today), "Без даты")
        self.assertEqual(ui_main.day_label("2026-10-08_06-16-27", today), "8 октября")
        self.assertEqual(ui_main.clock("2026-10-08_06-16-27"), "06:16")
        self.assertEqual(ui_main.clock("rec_20261008_061627"), "06:16")
        self.assertEqual(ui_main.clock("запись"), "")

    def test_durations_and_titles(self):
        self.assertEqual(ui_main.dur_text(42), "42 с")
        self.assertEqual(ui_main.dur_text(2520), "42 мин")
        self.assertEqual(ui_main.dur_text(3725), "1 ч 2 мин")
        self.assertEqual(ui_main.clock("20261026_152923"), "15:29")
        self.assertEqual(ui_main.meeting_title({"window": "Планёрка | MRM meet", "meeting": "MRM"}),
                         "Планёрка | MRM meet")
        self.assertEqual(ui_main.meeting_title({}), "Запись без названия")
        self.assertEqual(ui_main.MainWindow.busy_chip("расшифровка 46%"), "46%")
        self.assertEqual(ui_main.MainWindow.busy_chip("готовлю итоги"), "итоги…")

    def test_display_title_keeps_user_text(self):
        data = {"window": "Планёрка | MRM meet", "meeting": "MRM meet"}
        self.assertEqual(ui_main.display_title(data), "Планёрка")
        self.assertEqual(ui_main.display_title(dict(data, title="Замечания | MRM meet")), "Замечания | MRM meet")
        self.assertEqual(ui_main.display_title(dict(data, window="Продукт | Цены")), "Продукт | Цены")
        self.assertEqual(ui_main.display_title({"meeting": "Zoom"}), "Zoom")

    def test_word_cues_use_recognition_times_or_progress_within_the_line(self):
        body = "Да, да. Потом."
        stamps = [2.4, 3.8, 4.1]
        cues = ui_main.word_cues(body, 2, 6, stamps)
        self.assertEqual([(t, body[a:b]) for t, a, b in cues], [(2.4, "Да,"), (3.8, "да."), (4.1, "Потом.")])
        estimated = ui_main.word_cues(body, 2, 6)
        self.assertEqual(estimated[0][0], 2)
        self.assertTrue(2 < estimated[1][0] < estimated[2][0] < 6)
        for invalid in ([2], [4, 2, 3], [None, 3, 5], [2, 3, 10]):
            self.assertEqual(ui_main.word_cues(body, 2, 6, invalid), estimated)

    def test_only_the_final_resize_reflows_the_window(self):
        widgets = ui_main.widgets
        root = mock.Mock()
        body = mock.Mock(master=root)
        jobs = {}

        def schedule(_delay, callback):
            token = object()
            jobs[token] = callback
            return token

        root.after.side_effect = schedule
        root.after_cancel.side_effect = jobs.pop
        with mock.patch.object(widgets, "is_windows", return_value=True), \
                mock.patch.object(widgets, "_limit_window_redraw"), \
                mock.patch.object(widgets, "_sizing_window", return_value=True) as sizing:
            widgets.fill_window(body)
            resize = root.bind.call_args.args[1]
            for widget, width in [(root, 900), (root, 900), (body, 420), (root, 920), (root, 950)]:
                resize(SimpleNamespace(widget=widget, width=width, height=600))
            body.place.assert_called_once_with(x=0, y=0, width=900, height=600)
            self.assertEqual(sizing.call_count, 2)
            self.assertEqual(len(jobs), 1)
            jobs.popitem()[1]()
            body.place.assert_called_with(x=0, y=0, width=950, height=600)
            sizing.return_value = False
            resize(SimpleNamespace(widget=root, width=1200, height=800))
            body.place.assert_called_with(x=0, y=0, width=1200, height=800)
            self.assertFalse(jobs)


if __name__ == "__main__":
    unittest.main()
