import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import appmute  # noqa: E402


class AppMuteTests(unittest.TestCase):
    def test_parse_names(self):
        self.assertEqual(appmute.parse_names("Telegram.exe, WhatsApp;viber\nSlack.exe,telegram.exe"),
                         ["telegram.exe", "whatsapp.exe", "viber.exe", "slack.exe"])
        self.assertEqual(appmute.parse_names(""), [])

    def test_should_mute(self):
        names = appmute.parse_names(appmute.DEFAULT_LIST)
        self.assertTrue(appmute.should_mute("telegram.exe", names))
        self.assertFalse(appmute.should_mute("chrome.exe", names))
        self.assertFalse(appmute.should_mute("telegram.exe", names, keep=("Telegram.exe",)))   # приложение встречи
        self.assertFalse(appmute.should_mute("", names))
        self.assertTrue(appmute.should_mute("spotify.exe", names, all_mode=True))
        self.assertFalse(appmute.should_mute("chrome.exe", names, all_mode=True))                # звук встречи не трогаем
        self.assertFalse(appmute.should_mute("teams.exe", names, all_mode=True))

    def test_mute_pass_and_unmute(self):
        state = {1: ("telegram.exe", False), 2: ("chrome.exe", False), 3: ("outlook.exe", True)}   # pid → (имя, mute)

        def fake_each(visit):
            for pid, (proc, _m) in list(state.items()):
                visit(pid, proc, pid)

        def get_mute(pid):
            return state[pid][1]

        def set_mute(pid, value):
            state[pid] = (state[pid][0], value)

        with tempfile.TemporaryDirectory() as d, mock.patch.object(appmute, "_each_session", fake_each), \
                mock.patch.object(appmute, "_get_mute", get_mute), mock.patch.object(appmute, "_set_mute", set_mute):
            m = appmute.AppMuter(Path(d) / "b.json", appmute.parse_names(appmute.DEFAULT_LIST))
            m.mute_pass()
            self.assertTrue(state[1][1])            # мессенджер заглушён
            self.assertFalse(state[2][1])           # браузер — нет
            self.assertEqual(m.muted, {1: "telegram.exe"})      # outlook уже был выключен пользователем
            self.assertTrue((Path(d) / "b.json").exists())
            state[4] = ("telegram.exe", False)      # новый сеанс после звука уведомления
            m.mute_pass()
            self.assertTrue(state[4][1])
            m.unmute()
            self.assertFalse(state[1][1])
            self.assertTrue(state[3][1])            # то, что выключил пользователь, остаётся выключенным
            self.assertFalse((Path(d) / "b.json").exists())

    def test_unmute_after_session_recreated(self):
        # Сеанс, который заглушили, закончился; следующий стартовал уже заглушённым
        # (Windows сохраняет состояние) и с другим PID — вернуть обязаны по имени.
        state = {1: ("telegram.exe", False), 3: ("outlook.exe", True)}

        def fake_each(visit):
            for pid, (proc, _m) in list(state.items()):
                visit(pid, proc, pid)

        def get_mute(pid):
            return state[pid][1]

        def set_mute(pid, value):
            state[pid] = (state[pid][0], value)

        with tempfile.TemporaryDirectory() as d, mock.patch.object(appmute, "_each_session", fake_each), \
                mock.patch.object(appmute, "_get_mute", get_mute), mock.patch.object(appmute, "_set_mute", set_mute):
            m = appmute.AppMuter(Path(d) / "b.json", appmute.parse_names(appmute.DEFAULT_LIST))
            m.mute_pass()
            self.assertTrue(state[1][1])
            del state[1]                                   # старый сеанс Telegram закончился
            state[5] = ("telegram.exe", True)              # новый стартовал заглушённым (сохранённое состояние)
            m.unmute()
            self.assertFalse(state[5][1])                  # новый сеанс возвращён
            self.assertTrue(state[3][1])                   # пользовательский mute Outlook не тронут

    def test_restore_backup_without_windows(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(appmute.restore_backup(Path(d) / "none.json"), 0)


class RestoreTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.backup = Path(folder.name) / "backup.json"
        self.active = []
        self.muter = appmute.AppMuter(self.backup, ["telegram.exe"])

        def each(visit):
            for vol in self.active:
                visit(42, "telegram.exe", vol)

        self.enterContext(mock.patch.object(appmute, "_each_session", each))
        self.enterContext(mock.patch.object(appmute, "_get_mute", lambda v: v.muted))
        self.enterContext(mock.patch.object(appmute, "_set_mute", lambda v, m: setattr(v, "muted", m)))

    def session(self, instance, muted=False, device="колонки"):
        vol = SimpleNamespace(session=device, instance=instance, muted=muted, primary=True)
        self.active.append(vol)
        return vol

    def test_device_missing_then_returns_as_secondary(self):
        old = self.session("первый")
        self.muter.mute_pass()
        self.active.clear()
        self.muter.unmute()
        self.assertTrue(old.muted)
        self.assertEqual(appmute.pending_names(self.backup), ["telegram.exe"])
        other = self.session("другой", True, "гарнитура")
        self.assertEqual(appmute.restore_backup(self.backup), 0)
        self.assertTrue(self.backup.exists())
        old.primary = False
        self.active.append(old)
        self.assertEqual(appmute.restore_backup(self.backup), 1)
        self.assertFalse(old.muted)
        self.assertTrue(other.muted)
        self.assertFalse(self.backup.exists())

    def test_preexisting_mute_survives_same_process_and_device(self):
        ours = self.session("первый")
        manual = self.session("второй", True)
        self.muter.mute_pass()
        self.active.remove(ours)
        self.muter.unmute()
        self.assertTrue(manual.muted)
        self.active.append(ours)
        appmute.restore_backup(self.backup)
        self.assertTrue(manual.muted)
        self.assertFalse(ours.muted)

    def test_keep_backup_on_core_audio_error_and_unconfirmed_change(self):
        vol = self.session("первый")
        self.muter.mute_pass()
        with mock.patch.object(appmute, "_each_session", side_effect=OSError):
            self.muter.unmute()
        self.assertTrue(self.backup.exists())
        with mock.patch.object(appmute, "_set_mute"):
            self.assertEqual(appmute.restore_backup(self.backup), 0)
        self.assertTrue(self.backup.exists())
        self.assertEqual(appmute.restore_backup(self.backup), 1)
        self.assertFalse(vol.muted)

    def test_no_muting_if_backup_cannot_be_saved(self):
        vol = self.session("первый")
        with mock.patch.object(appmute, "_save", side_effect=PermissionError):
            self.muter.mute_pass()
        self.assertFalse(vol.muted)

    def test_legacy_and_pending_survive_next_recording(self):
        self.backup.write_text('["telegram.exe"]', encoding="utf-8")
        self.assertEqual(appmute.restore_backup(self.backup), 0)
        self.assertTrue(self.backup.exists())
        vol = self.session("новый", True)
        self.assertEqual(appmute.restore_backup(self.backup), 1)
        self.assertFalse(vol.muted)
        self.muter.mute_pass()
        self.active.clear()
        self.muter.unmute()
        other = self.session("другой", False, "наушники")
        next_muter = appmute.AppMuter(self.backup, ["telegram.exe"])
        next_muter.mute_pass()
        self.active.append(vol)
        next_muter.unmute()
        self.assertFalse(vol.muted or other.muted)


if __name__ == "__main__":
    unittest.main()
