"""Подписи кнопок и переходы без реальных окон и COM."""
import unittest
from unittest import mock

import meeting_mic as mic


class MeetingMic(unittest.TestCase):
    def test_action_labels_are_the_inverse_of_current_state(self):
        for off, on in (("Включить микрофон", "ВыклЮчить микрофон"),
                        ("Включить микрофон (Ctrl+D)", "Отключить микрофон (Ctrl+D)"),
                        ("Unmute microphone (M)", "Mute microphone (M)"),
                        ("Turn on microphone (Ctrl + D)", "Turn off microphone")):
            self.assertEqual(mic.button_state(off), "off")
            self.assertEqual(mic.button_state(on), "on")
        for name in ("Вкл/Выкл звук", "Отключить участнику микрофон", "Включить камеру",
                     "Mute everyone", "Unmute", "Включить микрофон у всех", ""):
            self.assertEqual(mic.button_state(name), "unknown")

    def test_zoom_toolbar_sound_labels(self):
        for off, on in (("Включить звук", "Отключить звук"),
                        ("Включить звук (Alt+A)", "Отключить звук (Alt+A)"),
                        ("Unmute", "Mute"), ("Unmute audio", "Mute audio")):
            self.assertEqual(mic.button_state(off, zoom_bar=True), "off")
            self.assertEqual(mic.button_state(on, zoom_bar=True), "on")
        # В браузере так может называться кнопка звука плеера, а не микрофона.
        for name in ("Включить звук", "Mute", "Unmute audio"):
            self.assertEqual(mic.button_state(name), "unknown")
        for name in ("Mute everyone", "Отключить звук участника", "Unmute speaker"):
            self.assertEqual(mic.button_state(name, zoom_bar=True), "unknown")

    def test_zoom_binds_one_toolbar_without_title_and_rechecks_identity(self):
        with mock.patch.object(mic.c, "WinDLL", create=True), mock.patch.object(mic, "_proc_name") as proc:
            probe = mic._MicButton("zoom.exe", "")
            pid = 123
            probe.user.GetWindowThreadProcessId.side_effect = lambda hwnd, out: setattr(out._obj, "value", pid)
            probe.user.GetClassNameW.side_effect = lambda hwnd, buf, size: setattr(buf, "value", mic._ZOOM_BARS[0])
            probe.user.IsWindowVisible.return_value = True
            probe._zoom_bars = mock.Mock(return_value=[1, 2])
            proc.return_value = "zoom.exe"
            self.assertFalse(probe._window())
            probe._zoom_bars.return_value = [1]
            proc.return_value = "other.exe"
            self.assertFalse(probe._window())
            proc.return_value = "zoom.exe"
            self.assertTrue(probe._window())
            self.assertTrue(probe.zoom_bar)
            probe.user.IsWindowVisible.return_value = False
            self.assertFalse(probe._window())
            probe.user.IsWindowVisible.return_value = True
            pid = 456
            self.assertFalse(probe._window())

    def watch(self, states):
        probe, stop, reports = mock.Mock(), mock.Mock(), []
        probe.read.side_effect = states
        stop.is_set.return_value = False
        stop.wait.side_effect = lambda _: probe.read.call_count >= len(states)
        return mic._wait(probe, stop, reports.append), reports

    def test_mrm_waits_for_connection_and_only_reports_changes(self):
        states = [mic.button_state(label, jitsi=True) for label in (
            "Вкл/Выкл звук", "Включить микрофон", "Включить микрофон",
            "Подключение вашего микрофона", "Вкл/Выкл звук")]
        self.assertEqual(self.watch(states), (True, ["on", "off", "pending"]))
        self.assertFalse(self.watch(states[:-1])[0])

    def test_no_resume_on_already_on_lost_tab_or_failed_connection(self):
        for states in (["on", "on"], ["unknown", "on"], ["off", "unknown", "on"], ["off", "away", "on"],
                       ["off", "pending", "off"], ["pending", "on"]):
            self.assertFalse(self.watch(states)[0], states)
        self.assertTrue(self.watch(["off", "unknown", "on", "off", "on"])[0])
