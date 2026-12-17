"""Локальные события настольного Телемоста, без доступа к профилю и к микрофону."""
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

import meeting_mic
import telemost_mic

JOIN = b"50115-100005.000 [-][I] ConferenceSession Starting Goloom session: room_id=demo\r\n"
START = (b"50115-100000.000 [-][I] Core End call\r\n"
         b"50115-100001.000 [-][I] Core onSendAudio false\r\n" + JOIN)
OFF = b"50115-100800.000 [-][I] Core onSendAudio false\r\n"
ON = b"50115-105000.100 [-][I] Core onSendAudio true\r\n"
END = b"50115-105000.150 [-][I] Core End call\r\n"
PAUSE = datetime(2025, 1, 15, 10, 46).timestamp()
NOW = datetime(2025, 1, 15, 10, 50, 0, 150000).timestamp()


class TelemostMic(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch.dict(os.environ, LOCALAPPDATA=root))
        self.path = Path(root) / "Yandex" / "Yandex.Telemost" / "log" / "telemost_core.log"
        self.path.parent.mkdir(parents=True)
        self.path.write_bytes(START + OFF)
        self.clock = self.enterContext(mock.patch.object(telemost_mic, "time"))
        self.clock.time.return_value = NOW
        self.window = mock.Mock(return_value=True)
        self.stop = mock.Mock()
        self.stop.is_set.return_value = False

    def watch(self, *updates, since=PAUSE):
        reports = []
        steps = iter(updates)

        def advance(_):
            change = next(steps, None)
            if change is None:
                return True
            if callable(change):
                change()
            else:
                with self.path.open("ab") as stream:
                    stream.write(change)
            return False

        self.stop.wait.side_effect = advance
        result = telemost_mic.wait_for_unmute(self.window, self.stop, reports.append, since)
        return result, reports

    def test_long_pause_ignores_peer_video_and_incomplete_lines(self):
        self.path.write_bytes(b"x" * 300000 + b"\n" + START + OFF + b"other\r\n" * 2500)
        self.assertEqual(self.watch(b"peer " + ON, ON.replace(b"Audio", b"Screencast"),
                                    ON.replace(b"true", b"truex"), ON[:-1], ON[-1:]), (True, ["off"]))
        self.assertEqual(self.stop.wait.call_count, 5)
        self.stop.wait.assert_called_with(.05)

    def test_initial_mute_before_join_and_fast_unmute_during_worker_start(self):
        self.path.write_bytes(START + ON)
        self.assertEqual(self.watch(), (True, []))
        self.assertEqual(self.watch(since=NOW), (False, ["on"]))

    def test_already_on_needs_new_off_to_on(self):
        self.path.write_bytes(START + ON.replace(b"105000", b"101000"))
        self.assertEqual(self.watch(ON.replace(b"105000", b"104958")), (False, ["on"]))
        self.assertEqual(self.watch(OFF.replace(b"100800", b"104959"), ON), (True, ["on", "off"]))

    def test_unrelated_or_late_data_cannot_resume(self):
        for update in (ON.replace(b"105000", b"104559"), ON.replace(b"105000", b"104955"),
                       ON.replace(b"105000", b"105001"), ON + OFF.replace(b"100800.000", b"105000.120")):
            with self.subTest(update=update):
                self.path.write_bytes(START + OFF)
                self.assertFalse(self.watch(update)[0])

    def test_no_resume_after_window_loss_cancel_or_call_change(self):
        def hide():
            self.window.return_value = False

        self.assertEqual(self.watch(hide, ON), (False, ["off", "unknown"]))
        self.window.return_value = True
        for update in (ON + END, END + START + ON, START + ON, self.path.unlink,
                       lambda: self.path.write_bytes(ON)):
            self.path.write_bytes(START + OFF)
            self.assertEqual(self.watch(update), (False, ["off", "unknown"]))
        self.path.write_bytes(START + OFF)
        self.stop.is_set.return_value = True
        self.assertEqual(self.watch(ON), (False, []))

    def test_replacement_does_not_transfer_pause_to_another_call(self):
        def rotate():
            self.path.rename(self.path.with_suffix(".old"))
            self.path.write_bytes(START + OFF + ON)
        self.assertEqual(self.watch(rotate), (False, ["off", "unknown"]))

    def test_no_history_rescan_while_waiting(self):
        log = telemost_mic._CallLog(self.path, PAUSE)
        self.assertEqual(log.read(), ("off", False))
        self.assertEqual(log.offset, self.path.stat().st_size)
        with mock.patch.object(Path, "open", side_effect=AssertionError):
            for _ in range(10):
                self.assertEqual(log.read(), ("off", False))
        with self.path.open("ab") as stream:
            stream.write(ON)
        self.assertEqual(log.read(), ("on", True))
        self.assertEqual(log.read(), ("on", False))

    def test_fallback_if_no_current_session_or_no_window(self):
        for data in (b"", OFF, START + OFF + END, START + OFF + JOIN, START.replace(b"50115-", b"50113-")):
            self.path.write_bytes(data)
            self.assertEqual(self.watch(), (None, []))
        self.path.unlink()
        self.assertEqual(self.watch(), (None, []))
        self.path.write_bytes(START + ON)
        self.window.return_value = False
        self.assertEqual(self.watch(), (None, []))

    def test_only_desktop_telemost_uses_local_events_before_ui_automation(self):
        self.path.write_bytes(START + OFF + ON)
        self.stop.wait.return_value = True
        with mock.patch.object(meeting_mic, "os") as system, mock.patch.object(meeting_mic, "_MicButton") as button, \
                mock.patch.object(meeting_mic.c, "windll", create=True) as dll:
            system.name = "nt"
            dll.ole32.CoInitializeEx.return_value = 0
            button.return_value._window.return_value = True
            button.return_value.read.return_value = "unknown"
            for proc, expected in (("chrome.exe", False), ("yandextelemost.exe", True)):
                self.assertEqual(meeting_mic.wait_for_unmute(proc, "Яндекс Телемост", self.stop,
                                                             mock.Mock(), since=PAUSE), expected)
            button.return_value.__enter__.assert_called_once()
            self.path.unlink()
            self.assertFalse(meeting_mic.wait_for_unmute("yandextelemost.exe", "Яндекс Телемост",
                                                        self.stop, mock.Mock(), since=PAUSE))
            self.assertEqual(button.return_value.__enter__.call_count, 2)
