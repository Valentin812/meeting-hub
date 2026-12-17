"""Переходы интерфейса без реестра, сетевых запросов и настоящего микрофона."""
import json
import queue
import tempfile
import threading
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
        a._short_prompt, a._short_recordings = None, {}
        a._catchup_tried = set()
        a._dictation_sessions = {}
        a._ui_calls = queue.Queue()
        for name in ("store", "log", "root", "_enable_dnd", "_restore_dnd", "restore_win_sounds",
                     "refresh_status", "refresh_prompt", "sync_system_theme", "refresh_records", "auto_pause",
                     "record_meetings", "auto_detect", "start_recording", "google_calendar"):
            setattr(a, name, mock.Mock())
        a.record_meetings.get.return_value = a.auto_detect.get.return_value = False

    def test_old_search_cannot_override_new_results_or_open_them(self):
        import ui_main
        a = self.a
        a._record_meta, a.rec_folder = {}, Path(self.enterContext(tempfile.TemporaryDirectory()))
        a._search_job = a._search_stop = None
        a._show_records, a._open_result = mock.Mock(), mock.Mock()
        with mock.patch.object(ui_main.daily, "search_hits", side_effect=[{"old": {}}, {"new": {}}]):
            a._load_records("первый")
            old, args = a._ui_calls.get(timeout=3)
            a._cancel_search()
            a._load_records("второй")
            a._open_pending = True
            latest, result = a._ui_calls.get(timeout=3)
            old(*args)
            a._show_records.assert_not_called()
            a._open_result.assert_not_called()
            latest(*result)
        a._show_records.assert_called_once_with([], "второй", {"new": {}})
        a._open_result.assert_called_once()

    def test_catch_up_queues_missing_work_in_one_batch_and_preserves_manual_requests(self):
        a = self.a
        a.rec_folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        a._record_meta = {}
        a.auto_transcribe, a.auto_summary = mock.Mock(), mock.Mock()
        a.auto_transcribe.get.return_value = a.auto_summary.get.return_value = True
        a.transcribe_queue, a._pause_transcription = mock.Mock(), mock.Mock(return_value=False)
        a._journal_note, a.start_analysis = mock.Mock(), mock.Mock()
        paths = [a.rec_folder / f"20261201_10000{i}.wav" for i in range(6)]
        active, manual, first, second, ready, audio = paths
        for wav in paths:
            wav.with_suffix(".json").write_text('{"duration_sec":60}', encoding="utf-8")
            wav.touch()
            if wav != audio:
                wav.with_suffix(".txt").write_text(wav.stem, encoding="utf-8")
                wav.with_suffix(".transcript.json").write_text("{}", encoding="utf-8")
        a.summary_path(ready).write_text("{}", encoding="utf-8")
        a.analysis_running, a.analysis_source = True, active
        a.summary_jobs = [(manual, False)]
        with mock.patch.object(app.tr_mod.LocalWhisper, "available", return_value=(True, "")):
            a.catch_up_transcription()
            a.refresh_records.assert_called_once()
            self.assertEqual(len(a.refresh_records.call_args.kwargs["items"]), len(paths))
            a.catch_up_transcription()
        a.transcribe_queue.return_value.add.assert_called_once_with(audio)
        a.start_analysis.assert_not_called()
        self.assertEqual(a.summary_jobs, [(manual, False), (second, True), (first, True)])
        a.analysis_running, a.analysis_source = False, None
        a._next_summary()
        a.start_analysis.assert_called_once_with(manual.stem, app.DEFAULT_MODEL, automatic=False)
        self.assertEqual(a.analysis_source, manual)

    def prepare_meeting(self):
        a = self.a
        a._protocol_jobs, a._protocol_busy = {}, False
        a._source_cache = {}
        a.open_path, a._journal_note, a.toast = mock.Mock(), mock.Mock(), mock.Mock()
        a.crm_configured = mock.Mock(return_value=False)
        a.selected = Path(self.enterContext(tempfile.TemporaryDirectory())) / "call.wav"
        a.summary_path(a.selected).write_text('{"summary":["Итоги"]}', encoding="utf-8")
        return a.selected

    def test_only_latest_word_report_opens_after_edit_and_double_click(self):
        a, wav = self.a, self.prepare_meeting()
        with mock.patch.object(app.report_mod, "prepare_docx", side_effect=[b"old", b"new"]) as build:
            a.make_protocol(wav, notify="Готово")
            old, args = a._ui_calls.get(timeout=3)
            a.open_protocol()
            a.open_protocol()
            wav.with_suffix(".json").write_text('{"title":"Новое название"}', encoding="utf-8")
            a.make_protocol(wav)
            old(*args)
            a.open_path.assert_not_called()
            path = app.report_mod.docx_path(wav)
            self.assertFalse(path.exists())
            ready, args = a._ui_calls.get(timeout=3)
            ready(*args)
        self.assertEqual(build.call_count, 2)
        self.assertEqual(path.read_bytes(), b"new")
        a.open_path.assert_called_once_with(path)
        a.toast.assert_called_once_with("Готово", path)
        self.assertFalse(a._protocol_jobs or a._protocol_busy)

    def test_deleted_meeting_does_not_get_a_late_word_report(self):
        a, wav = self.a, self.prepare_meeting()
        a.player, a._full_title = None, "Встреча"
        with mock.patch.object(app.report_mod, "prepare_docx", return_value=b"data"), \
                mock.patch.object(app.messagebox, "askyesno", return_value=True):
            a.open_protocol()
            ready, args = a._ui_calls.get(timeout=3)
            a.delete_meeting(wav)
            ready(*args)
        self.assertFalse(list(wav.parent.iterdir()))
        a.open_path.assert_not_called()
        self.assertFalse(a._protocol_jobs or a._protocol_busy)

    def test_word_failure_opens_html_and_runs_next_job(self):
        a, wav = self.a, self.prepare_meeting()
        other = wav.with_name("next.wav")
        a.summary_path(other).write_text('{"summary":["Ещё встреча"]}', encoding="utf-8")
        with mock.patch.object(app.report_mod, "prepare_docx", side_effect=[RuntimeError(), b"ok"]):
            a.open_protocol()
            a.make_protocol(other)
            for _ in range(2):
                fn, args = a._ui_calls.get(timeout=3)
                fn(*args)
        a.open_path.assert_called_once_with(app.report_mod.protocol_paths(wav)[0])
        self.assertEqual(app.report_mod.docx_path(other).read_bytes(), b"ok")

    def test_locked_word_file_keeps_original_and_opens_html(self):
        a, wav = self.a, self.prepare_meeting()
        path = app.report_mod.docx_path(wav)
        with mock.patch.object(app.report_mod, "prepare_docx", return_value=b"replacement"), \
                mock.patch.object(app.report_mod, "save_docx", side_effect=PermissionError):
            a.open_protocol()
            path.write_bytes(b"locked")
            ready, args = a._ui_calls.get(timeout=3)
            ready(*args)
        self.assertEqual(path.read_bytes(), b"locked")
        a.open_path.assert_called_once_with(app.report_mod.protocol_paths(wav)[0])
        self.assertFalse(a._protocol_jobs or a._protocol_busy)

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
        rec = a.recorder = app.rec_mod.AudioRecorder(".", auto_unmute_mic=True)
        rec.stop = mock.Mock()
        a.user_action("manual_start")
        a.toggle_mic_mute(hold=True)
        rec.muted_speech = True
        a.check_muted_speech()
        self.assertTrue(rec.mic_hold and rec.mic_muted)
        a.user_action("manual_end")
        self.assertIs(a.recorder, rec)
        rec.stop.assert_not_called()
        a.restore_win_sounds.assert_called_once()

    def test_speech_resumes_in_quiet_mode_before_ui_tick_and_is_logged_once(self):
        a = self.a
        a.detector.manual_start()
        a.toast, a._journal_note = mock.Mock(), mock.Mock()
        rec = a.recorder = app.rec_mod.AudioRecorder(".", auto_unmute_mic=True, clock=lambda: 10.)
        a.toggle_mic_mute()
        voice = .004 * np.sin(np.arange(rec.block) * 2 * np.pi * 160 / rec.rate)
        rec._capture_mic(app.rec_mod.MicDucker(rec.rate), 10.25, voice)
        self.assertFalse(rec.mic_muted)
        a.check_muted_speech()
        a.check_muted_speech()
        a.toast.assert_not_called()
        self.assertFalse(a._deferred_toasts or rec.mic_muted)
        self.assertEqual(a._journal_note.call_count, 2)
        self.assertEqual(a._journal_note.call_args.args[-1], "auto")

    def test_old_speech_action_cannot_cancel_explicit_mic_hold(self):
        a = self.a
        a.toast = mock.Mock()
        rec = a.recorder = app.rec_mod.AudioRecorder(".", auto_unmute_mic=False)
        a.toggle_mic_mute()
        rec.muted_speech = True
        a.check_muted_speech()
        self.assertTrue(rec.mic_muted)
        action = a.toast.call_args.kwargs["action"][1]
        a.toggle_mic_mute(hold=True)
        action()
        self.assertTrue(rec.mic_hold and rec.mic_muted)

    def test_zoom_without_title_can_wait_for_toolbar(self):
        from meeting_detector import Candidate
        a = self.a
        a.detector.manual_start()
        a.recorder = app.rec_mod.AudioRecorder(".")
        a.detector.candidate = Candidate("app+mic", "zoom.exe", "")
        self.assertIsNotNone(a.meeting_mic_option()[0])
        a.detector.candidate = Candidate("browser_mic", "chrome.exe", "")
        self.assertIsNone(a.meeting_mic_option()[0])

    def test_conference_switch_resumes_while_ui_is_busy_and_quiet(self):
        from meeting_detector import Candidate
        a = self.a
        a.detector.candidate = Candidate("window+mic", "chrome.exe", "Room | MRM meet - Google Chrome")
        a.detector.manual_start()
        a.toast, a._journal_note = mock.Mock(), mock.Mock()
        rec = a.recorder = app.rec_mod.AudioRecorder(".", auto_unmute_mic=True)
        rec.running = True
        opened = threading.Event()

        def observe(proc, title, stop, report, *, since):
            report("off")
            return opened.wait(3)

        with mock.patch.object(app.meeting_mic, "wait_for_unmute", side_effect=observe) as watch:
            a.pause_until_meeting_mic(a.meeting_mic_option()[0])
            fn, args = a._ui_calls.get(timeout=3)
            fn(*args)
            wait = rec.mic_wait
            watch.assert_called_once_with("chrome.exe", a.detector.candidate.title, wait, mock.ANY, since=mock.ANY)
            self.assertIn("Жду включения", a.meeting_mic_option()[1])
            self.assertTrue(rec.mic_hold and rec.mic_muted)
            opened.set()
            fn, args = a._ui_calls.get(timeout=3)
            self.assertFalse(rec.mic_hold or rec.mic_muted or rec.mic_wait)
            fn(*args)
        self.assertIn("во встрече", a._journal_note.call_args.args[1])
        a.toast.assert_not_called()
        self.assertFalse(a._deferred_toasts)

    def test_meeting_end_and_old_menu_cannot_resume_or_mute_manual_recording(self):
        from meeting_detector import Candidate
        a = self.a
        a.detector.candidate = Candidate("window+mic", "chrome.exe", "Meet - abc - Google Chrome")
        a.detector.manual_start()
        rec = a.recorder = app.rec_mod.AudioRecorder(".", auto_unmute_mic=True)
        rec.running = True
        target = a.meeting_mic_option()[0]

        def unavailable(proc, title, stop, report, *, since):
            report("unknown")
            return False

        with mock.patch.object(app.meeting_mic, "wait_for_unmute", side_effect=unavailable):
            a.pause_until_meeting_mic(target)
            fn, args = a._ui_calls.get(timeout=3)
            fn(*args)
            self.assertIn("включите здесь", a.meeting_mic_option()[1])
            wait = rec.mic_wait
            a.user_action("manual_end")
            self.assertTrue(rec.mic_muted and rec.mic_hold and wait.is_set())
            self.assertFalse(rec.finish_mic_wait(wait, resume=True))
            a.toggle_mic_mute(muted=False)
            a.detector.manual_start()
            self.assertIsNone(a.meeting_mic_option()[0])
            a.pause_until_meeting_mic(target)
            self.assertFalse(rec.mic_muted)

    def prepare_recordings(self):
        a = self.a
        a.rec_folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        a._record_meta = {}
        a.auto_transcribe = a.auto_summary = mock.Mock()
        a.auto_transcribe.get.return_value = True
        a.transcribe_queue, a._journal_note, a.toast = mock.Mock(), mock.Mock(), mock.Mock()
        self.enterContext(mock.patch.object(app.tr_mod.LocalWhisper, "available", return_value=(True, "")))
        self.choice = self.enterContext(mock.patch.object(app, "RecordingChoice", side_effect=lambda *args: mock.Mock()))

    def finished(self, duration, name="20261201_101500", **extra):
        wav = self.a.rec_folder / (name + ".wav")
        wav.touch()
        wav.with_suffix(".json").write_text(json.dumps({"duration_sec": duration}), encoding="utf-8")
        result = dict(path=wav, duration=duration, errors=[], trimmed=0)
        self.a._recording_saved({**result, **extra}, "", "Завершена", "auto", None)
        return wav

    def test_short_recording_waits_even_for_catchup_and_is_kept_only_once(self):
        self.prepare_recordings()
        a = self.a
        wav = self.finished(599.9, trimmed=45)
        a.catch_up_transcription()
        a.transcribe_files([wav])
        a.transcribe_queue.assert_not_called()
        win = a._short_prompt
        self.assertEqual(self.choice.call_args.args[1:3], (wav, 599.9))
        answer = self.choice.call_args.args[3]
        answer(win, True)
        answer(win, False)
        a.catch_up_transcription()
        a.transcribe_queue.return_value.add.assert_called_once_with(wav)
        self.assertTrue(wav.exists())
        self.assertFalse(a._short_recordings)
        self.assertIsNone(a._short_prompt)

    def test_ten_minutes_is_saved_immediately_and_missing_audio_never_prompts(self):
        self.prepare_recordings()
        wav = self.finished(600)
        self.finished(2, "20261201_120000", no_audio_sources=True)
        self.choice.assert_not_called()
        self.a.transcribe_queue.return_value.add.assert_called_once_with(wav)

    def test_expired_recording_choice_keeps_without_user_input(self):
        win = app.RecordingChoice.__new__(app.RecordingChoice)
        win.timer, win.later, win.decide = mock.Mock(), mock.Mock(), mock.Mock()
        win.deadline = 100 + app.KEEP_AFTER_SEC
        with mock.patch.object(app.time, "monotonic", side_effect=[100., 129.75, 130.]):
            win._countdown()
            self.assertIn("30", win.timer.configure.call_args.kwargs["text"])
            win.later.call_args.args[1]()
            win.decide.assert_not_called()
            self.assertEqual(win.later.call_args.args[0], 250)
            win.later.call_args.args[1]()
        win.decide.assert_called_once_with(win, True)

    def test_short_recordings_wait_for_quiet_meeting_end_and_each_get_their_own_answer(self):
        self.prepare_recordings()
        a = self.a
        a.detector.manual_start()
        first = self.finished(64)
        second = self.finished(50, "20261201_101700")
        self.choice.assert_not_called()
        a.user_action("manual_end")
        win = a._short_prompt
        answer = self.choice.call_args.args[3]
        with mock.patch.object(app.support, "recycle_recording") as recycle:
            answer(win, False)
            fn, args = a._ui_calls.get(timeout=3)
            fn(*args)
            recycle.assert_called_once_with(first)
            answer(win, True)
            a.transcribe_queue.assert_not_called()
            self.assertEqual(self.choice.call_count, 2)
            self.choice.call_args.args[3](a._short_prompt, True)
        a.transcribe_queue.return_value.add.assert_called_once_with(second)
        self.assertFalse(a._short_recordings)

    def test_failed_dialog_keeps_recording_and_failed_recycle_reports_error(self):
        self.prepare_recordings()
        a = self.a
        with mock.patch.object(app.support, "recycle_recording", side_effect=PermissionError("занято")):
            wav = self.finished(30)
            self.choice.call_args.args[3](a._short_prompt, False)
            fn, args = a._ui_calls.get(timeout=3)
            fn(*args)
        self.assertTrue(wav.exists())
        a.toast.assert_called_once()
        a.catch_up_transcription()
        a.transcribe_queue.assert_not_called()
        self.choice.side_effect = app.tk.TclError("окно недоступно")
        saved = self.finished(31, "20261201_101600")
        a.transcribe_queue.return_value.add.assert_called_once_with(saved)
        self.assertFalse(a._short_recordings)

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

    def test_streamed_answer_follows_the_open_chat_without_disk_reads(self):
        a = self.a
        a.selected = Path("call.wav")
        a.chat_busy, a.chat_histories = False, {}
        a.cloud_chat_on = mock.Mock(return_value=True)
        a.is_confidential = mock.Mock(return_value=True)
        a.chat_log, a.chat_note, a.chat_game = mock.Mock(), mock.Mock(), mock.Mock()
        a._write, a._chat_write = mock.Mock(), mock.Mock()
        a._section_images = {}
        a.render_chat(confidential=False, has_audio=True)
        a._chat_piece(("call.wav", True), "Ответ")
        a.chat_busy = True
        a.render_chat(confidential=True, has_audio=True)
        a._chat_piece(("call.wav", True), "из другого диалога")
        a._chat_write.assert_called_once_with("Ответ")
        a.is_confidential.assert_not_called()
        self.assertEqual(a._chat_key(), ("call.wav", False))
        a.is_confidential.assert_called_once_with(a.selected)

    def test_analysis_and_voice_corrections_share_model_until_idle(self):
        import voices
        a = self.a
        a.data_dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        a._voice_lock = threading.Lock()
        a._embedder = a._voice_idle_job = a.selected = None
        a._voice_users = 0
        a._journal_note = mock.Mock()
        wav = a.data_dir / "call.wav"
        analyzed, fixed = mock.Mock(), mock.Mock()

        def finish():
            fn, args = a._ui_calls.get(timeout=3)
            fn(*args)

        with mock.patch.object(voices, "available", return_value=(True, "")), \
                mock.patch.object(voices, "model_ready", return_value=True), \
                mock.patch.object(voices, "Embedder") as load, \
                mock.patch.object(voices, "analyze", return_value={"clusters": []}) as analyze, \
                mock.patch.object(voices, "reassign_segments", side_effect=[None, RuntimeError("ошибка"), None]) as reassign:
            a.run_voices(wav, then=analyzed)
            a._run_reassign(wav, [0], "Иван", quiet=True, then=fixed)
            finish()
            a.root.after.assert_not_called()
            finish()
            analyzed.assert_called_once()
            fixed.assert_called_once_with("")
            self.assertIs(analyze.call_args.args[1], reassign.call_args.args[3])
            self.assertFalse(a.voice_busy())
            a._run_reassign(wav, [1], "Иван", quiet=True, then=fixed)
            a.root.after_cancel.assert_called_once()
            finish()
            fixed.assert_called_with("ошибка")
            load.assert_called_once()
            a.root.after.call_args.args[1]()
            self.assertIsNone(a._embedder)
            a._run_reassign(wav, [2], "Иван", quiet=True, then=fixed)
            finish()
            self.assertEqual(load.call_count, 2)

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
        a._dictation_idle_job = None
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

    def test_tray_dictation_keeps_original_field_and_waits_for_menu_to_close(self):
        a = self.a
        a._closing = False
        original = mock.Mock()
        original.moved.return_value = False
        self.capture.return_value.start.return_value = mock.Mock(error="", stop=mock.Mock(return_value=self.samples))
        panel = a._tray_panel = mock.Mock(input_target=original)
        panel.close.side_effect = lambda: setattr(a, "_tray_panel", None)
        a.toggle_dictation()
        panel.close.assert_called_once()
        self.assertIs(a._dictation_sessions[1]["writer"], original)
        a._tray_panel = panel
        a._pump_ui()
        original.moved.assert_not_called()
        a._dictation_engine.transcribe.return_value = [{"text": "Первая фраза."}]
        a._dictation_process(self.samples, 1, "pause")
        self.finish_job()
        original.replace.assert_not_called()
        a.dictation_cap.stop.return_value = np.zeros(4000, np.float32)
        a.toggle_dictation()
        panel.after_close()
        self.finish_job()
        original.replace.assert_called_once_with(a.root, 0, "Первая фраза. ")
        self.assertEqual(a._last_dictation, "Первая фраза.")
        self.writer.replace.assert_not_called()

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

    def test_dictation_loads_on_demand_reuses_then_releases_idle_model(self):
        a = self.a
        del a._warm_dictation_engine
        a._dictation_engine = None
        a.make_asr_engine = mock.Mock(side_effect=lambda **kw: mock.Mock())
        with mock.patch.object(app.dictation, "supported", return_value=True), \
                mock.patch.object(app.dictation, "HotkeyListener"):
            a.setup_dictation()
            a.make_asr_engine.assert_not_called()
            for _ in range(2):
                self.start()
                self.assertIsNone(a._dictation_idle_job)
                a._dictation_engine.transcribe.return_value = [{"text": "Да."}]
                a._finish_dictation()
                self.finish_job()
                self.assertIsNotNone(a._dictation_idle_job)
            a.make_asr_engine.assert_called_once_with(dictating=True)
            a.root.after.call_args.args[1]()
            self.assertIsNone(a._dictation_engine)
            a.settings["dictation_prewarm"] = True
            a.setup_dictation()
            self.assertEqual(a.make_asr_engine.call_count, 2)
            a.settings["dictation_enabled"] = False
            a.setup_dictation()
            self.assertIsNone(a._dictation_engine)
