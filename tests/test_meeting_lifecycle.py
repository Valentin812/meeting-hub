"""Переходы интерфейса без реестра, сетевых запросов и настоящего микрофона."""
import json
import queue
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

try:
    import app
except ModuleNotFoundError as e:
    if e.name not in ("tkinter", "_tkinter"):
        raise
    app = None


@unittest.skipIf(app is None, "нет Tk")
class Lifecycle(unittest.TestCase):
    def setUp(self):
        a = self.a = app.App.__new__(app.App)
        a.settings = {}
        a.detector = app.MeetingDetector()
        a.recorder = a.app_muter = None
        a.rec_by_meeting = a.analysis_running = False
        a._saving_threads, a._stopping_muters, a._deferred_toasts = [], [], []
        a._ui_calls = queue.Queue()
        for name in ("store", "log", "root", "_enable_dnd", "_restore_dnd", "restore_win_sounds",
                     "refresh_status", "refresh_prompt", "sync_system_theme", "refresh_records", "auto_pause",
                     "record_meetings", "auto_detect", "start_recording", "google_calendar"):
            setattr(a, name, mock.Mock())
        a.record_meetings.get.return_value = a.auto_detect.get.return_value = False

    def test_journal_failure_does_not_block_stop_and_restores(self):
        a = self.a
        a.detector.manual_start()
        a.recorder = rec = mock.Mock()
        a.app_muter = muter = mock.Mock()
        a.rec_by_meeting = True
        a.store.log.side_effect = PermissionError
        a.user_action("manual_end")
        for t in a._saving_threads:
            t.join(2)
        rec.request_stop.assert_called_once()
        rec.stop.assert_called_once()
        muter.stop.assert_called_once_with(wait=False)
        a.restore_win_sounds.assert_called_once()
        a._restore_dnd.assert_called_once()
        self.assertIsNone(a.recorder)

    def test_manual_recording_and_mic_hold_survive_automation(self):
        a = self.a
        a.settings["auto_unmute_mic"] = True
        rec = a.recorder = mock.Mock(mic_muted=False)
        a.user_action("manual_start")
        a.toggle_mic_mute(hold=True)
        rec.mic_muted = rec.muted_speech = True
        a.check_muted_speech()
        rec.set_mic_muted.assert_called_once_with(True)
        a.user_action("manual_end")
        self.assertIs(a.recorder, rec)
        rec.stop.assert_not_called()
        a.restore_win_sounds.assert_called_once()

    def test_quiet_meeting_does_not_queue_stale_record_action(self):
        a = self.a
        indicator = a.dictation_toast = mock.Mock()
        a.user_action("manual_start")
        indicator.destroy.assert_called_once()
        self.assertIn("запись не идёт", a.status_view()[0])
        self.assertEqual(a._deferred_toasts, [])
        self.assertIsNone(a.toast("Говорите…", compact=True))
        self.assertEqual(a._deferred_toasts, [])
        a.toast("Первое")
        a.toast("Второе")
        a.toast = mock.Mock()
        a.user_action("manual_end")
        a.toast.assert_called_once()
        self.assertIsNone(a.toast.call_args.kwargs["action"])

    def test_finishes_active_meeting_even_if_new_detection_disabled(self):
        from meeting_detector import Observation
        a = self.a
        a.detector.manual_start()
        a.detector.seen_active = True
        with mock.patch.object(app.win_signals, "observe",
                               side_effect=[Observation(t, [], set()) for t in (1, 15, 50)]):
            for _ in range(3):
                a.tick()
        self.assertEqual(a.detector.state, app.IDLE)
        a._restore_dnd.assert_called_once()

    def test_calendar_after_save_preserves_confidential_flag_and_manual_title(self):
        a = self.a
        with tempfile.TemporaryDirectory() as d:
            wav = Path(d) / "call.wav"
            wav.touch()
            meta = wav.with_suffix(".json")
            for manual in (False, True):
                meta.write_text(json.dumps({"confidential": True, "title": "Своё", "title_by_user": manual}),
                                encoding="utf-8")
                a.google_calendar.event_near.return_value = {"title": "Календарь"}
                a._sync_google_calendar_title(wav)
                fn, args = a._ui_calls.get(timeout=3)
                fn(*args)
                data = json.loads(meta.read_text(encoding="utf-8"))
                self.assertEqual(data["title"], "Своё" if manual else "Календарь")
                self.assertTrue(data["confidential"])

    def test_broken_metadata_prevents_external_sync_and_reusing_local_chat(self):
        a = self.a
        a.settings["kanban_token"] = "mock"
        a.crm_configured = mock.Mock(return_value=True)
        a.cloud_chat_on = mock.Mock(return_value=True)
        with tempfile.TemporaryDirectory() as d, mock.patch("kanban_sync.push") as kanban, \
                mock.patch("crm_sync.push") as crm:
            wav = a.selected = Path(d) / "call.wav"
            cloud_key = a._chat_key()
            wav.with_suffix(".json").write_text('{"confidential": tr', encoding="utf-8")
            self.assertNotEqual(a._chat_key(), cloud_key)
            a.kanban_push(wav)
            a.crm_push(wav)
            kanban.assert_not_called()
            crm.assert_not_called()


@unittest.skipIf(app is None, "нет Tk")
class DictationFlow(unittest.TestCase):
    def setUp(self):
        a = self.a = app.App.__new__(app.App)
        a.settings = {}
        a._ui_calls = queue.Queue()
        a._dictation_sessions, a._dictation_pending = {}, []
        a._dictation_busy = False
        a._last_dictation = ""
        a.log, a.root, a.toast, a._journal_note = (mock.Mock() for _ in range(4))
        a._dictation_engine = mock.Mock()
        a._warm_dictation_engine = mock.Mock()
        self.enterContext(mock.patch.object(app.dictation, "modifiers_down", return_value=False))
        self.writer = self.enterContext(mock.patch.object(app.dictation, "InputTarget")).return_value
        self.capture = self.enterContext(mock.patch.object(app.dictation, "MicCapture"))
        self.samples = np.full(app.dictation.RATE, 0.1, dtype=np.float32)
        self.text = ""

        def insert(root, backs, text):
            self.text = self.text[:len(self.text) - backs] + text

        self.writer.replace.side_effect = insert

    def start(self):
        self.capture.return_value.start.return_value = mock.Mock(error="", stop=mock.Mock(return_value=self.samples))
        self.a._start_dictation()

    def finish_job(self):
        fn, args = self.a._ui_calls.get(timeout=3)
        fn(*args)

    def test_correct_preview_then_finish_while_recognizing_pause(self):
        a = self.a
        a.detector, a.tq = app.MeetingDetector(), mock.Mock()
        self.start()
        a.tq.set_paused.assert_called_once_with(True)
        a._dictation_engine.transcribe.side_effect = [
            [{"text": "Первая фаза"}], [{"text": "Первая фраза."}], [{"text": "Вторая фраза."}]]
        a._dictation_process(self.samples, 1, "live")
        self.finish_job()
        self.assertEqual(self.text, "Первая фаза")
        a._dictation_process(self.samples, 1, "pause")
        a._finish_dictation()
        a.toast.return_value.label.config.assert_called_once_with(text="Дописываю…")
        a.toast.return_value.destroy.assert_not_called()
        self.finish_job()
        self.finish_job()
        self.assertEqual(self.text, "Первая фраза. Вторая фраза.")
        self.assertEqual(a._last_dictation, self.text)
        self.assertFalse(a._dictation_sessions)
        a.tq.set_paused.assert_called_with(False)
        a.root.clipboard_clear.assert_not_called()
        a.toast.assert_called_once()
        a.toast.return_value.destroy.assert_called_once()

    def test_repeated_fast_sessions_never_overwrite_a_pending_final(self):
        a = self.a
        a._dictation_engine.transcribe.side_effect = [[{"text": text}] for text in ("А", "Б", "В")]
        for _ in range(3):
            self.start()
            a._finish_dictation()
        for _ in range(3):
            self.finish_job()
        self.assertEqual(self.text, "АБВ")
        self.assertFalse(a._dictation_busy or a._dictation_pending or a._dictation_sessions)

    def test_dictating_pauses_queue_even_when_meeting_pause_is_off(self):
        a = self.a
        a.detector, a.tq, a.auto_pause = app.MeetingDetector(), mock.Mock(), mock.Mock()
        a.detector.manual_start()
        a.auto_pause.get.return_value = False
        self.assertFalse(a._pause_transcription())
        self.start()
        a._dictation_engine.transcribe.return_value = [{"text": "Да."}]
        a._finish_dictation()
        self.assertTrue(a._pause_transcription())
        self.finish_job()
        a.tq.set_paused.assert_called_with(False)
        a.auto_pause.get.return_value = True
        self.assertTrue(a._pause_transcription())

    def test_update_prompt_waits_until_last_words_have_been_inserted(self):
        a = self.a
        a.detector, a.recorder = app.MeetingDetector(), None
        a.update_found = ("7.46.0", {}, "")
        a.update_toast = mock.Mock()
        self.start()
        a._dictation_engine.transcribe.return_value = [{"text": "Да."}]
        a._finish_dictation()
        a._offer_update()
        a.update_toast.assert_not_called()
        self.finish_job()
        a._offer_update()
        a.update_toast.assert_called_once_with(a.update_found)

    def test_multiple_pauses_while_busy_and_empty_tail_keep_all_phrases(self):
        a = self.a
        self.start()
        a.dictation_cap.stop.return_value = np.zeros(4000, np.float32)
        a._dictation_engine.transcribe.side_effect = [[{"text": text}] for text in
                                                     ("Первая", "Первая фраза.", "Следующая.", "Последняя.")]
        a._dictation_process(self.samples, 1, "live")
        for _ in range(3):
            a._dictation_process(self.samples, 1, "pause")
        a._finish_dictation()
        for _ in range(5):
            self.finish_job()
        self.assertEqual(self.text.strip(), "Первая фраза. Следующая. Последняя.")
        self.assertEqual(a._last_dictation, self.text.strip())
        self.assertFalse(a._dictation_busy or a._dictation_pending or a._dictation_sessions)

    def test_moving_away_and_back_during_recognition_skips_insert(self):
        a = self.a
        a._closing = False
        self.start()
        self.writer.moved.return_value = True
        a._pump_ui()
        self.writer.moved.return_value = False
        a._dictation_engine.transcribe.return_value = [{"text": "Не потеряй меня."}]
        a._finish_dictation()
        self.finish_job()
        self.writer.replace.assert_not_called()
        a.root.clipboard_append.assert_not_called()
        a.toast.call_args.kwargs["action"][1]()
        a.root.clipboard_append.assert_called_once_with("Не потеряй меня.")

    def test_failed_live_insertion_keeps_complete_dictation_for_explicit_copy(self):
        a = self.a
        self.start()
        self.writer.replace.side_effect = app.dictation.DictationError("окно изменилось")
        a._dictation_engine.transcribe.side_effect = [[{"text": "Фраза."}], [{"text": "Последнее слово."}]]
        a._dictation_process(self.samples, 1, "pause")
        a._finish_dictation()
        self.finish_job()
        self.finish_job()
        self.writer.replace.assert_called_once()
        a.root.clipboard_clear.assert_not_called()
        a.copy_dictation()
        a.root.clipboard_append.assert_called_once_with("Фраза. Последнее слово.")

    def test_engine_failure_on_stop_does_not_erase_live_text(self):
        a = self.a
        self.start()
        a._dictation_engine.name = "gigaam"
        a._dictation_engine.transcribe.side_effect = [[{"text": "новая запись"}], RuntimeError("сбой модели")]
        a._dictation_process(self.samples, 1, "live")
        self.finish_job()
        self.assertEqual(self.text, "Новая запись")
        a._finish_dictation()
        self.finish_job()
        self.assertEqual(self.text, "Новая запись.")
        self.assertEqual(a._last_dictation, self.text)
        self.assertFalse(a._dictation_busy)

    def test_new_engine_after_language_or_model_change(self):
        a = self.a
        del a._warm_dictation_engine
        with tempfile.TemporaryDirectory() as d:
            a.data_dir = Path(d)
            a.settings.update(asr_engine="whisper", whisper_model="tiny")
            a._warm_dictation_engine()
            self.assertEqual(a._dictation_engine.size, "tiny")
            a.settings.update(whisper_model="medium", language="auto")
            a._warm_dictation_engine()
            self.assertEqual(a._dictation_engine.size, "medium")
            self.assertIsNone(a._asr_language())
            self.assertTrue(a._dictation_engine.dictating)
            self.assertFalse(a.make_asr_engine().dictating)
