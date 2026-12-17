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
