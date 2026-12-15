# -*- coding: utf-8 -*-
"""Расшифровка: каналы, склейка, очередь с паузой и отменой (на фейковом движке)."""
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import transcriber as tr  # noqa: E402


def make_wav(path, mine, theirs, rate=16000):
    n = max(len(mine), len(theirs))
    data = np.zeros((n, 2), dtype=np.int16)
    data[:len(mine), 0] = (mine * 32767).astype(np.int16)
    data[:len(theirs), 1] = (theirs * 32767).astype(np.int16)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2); w.setsampwidth(2); w.setframerate(rate)
        w.writeframes(data.tobytes())


class Fake:
    name = "fake"
    size = "x"

    def __init__(self):
        self.calls = []

    def transcribe(self, samples, language, should_stop=None):
        self.calls.append(len(samples))
        if should_stop:
            should_stop()
        return [{"start": 0.0, "end": 1.0, "text": f"реплика {len(self.calls)}"}]


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp()).resolve()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)


class Pure(Base):
    def test_checking_whisper_does_not_import_engine(self):
        (self.dir / "faster_whisper.py").write_text("raise AssertionError('unexpected import')", encoding="utf-8")
        with mock.patch.object(sys, "path", [str(self.dir), *sys.path]), mock.patch.dict(sys.modules):
            sys.modules.pop("faster_whisper", None)
            self.assertTrue(tr.LocalWhisper.available()[0])
            self.assertNotIn("faster_whisper", sys.modules)
            with self.assertRaisesRegex(tr.TranscriptionError, "unexpected import"):
                tr.LocalWhisper(self.dir).load()

    def test_whisper_returns_word_times_only_for_dictation(self):
        samples = np.full(16000, .0015, dtype=np.float32)
        words = [SimpleNamespace(word=" Да,", start=.1, end=.3), SimpleNamespace(word=" да.", start=.45, end=.7)]
        segment = SimpleNamespace(text=" Да, да.", start=0, end=.9, words=words)
        engine = tr.LocalWhisper(self.dir, dictating=True)
        engine.model = mock.Mock()
        engine.model.transcribe.return_value = ([segment], None)
        result = engine.transcribe(samples, language=None)
        self.assertEqual([(s["text"], s["start"], s["end"]) for s in result],
                         [("Да,", .1, .3), ("да.", .45, .7)])
        self.assertTrue(all(s["word"] for s in result))
        opts = engine.model.transcribe.call_args.kwargs
        self.assertTrue(opts["word_timestamps"])
        self.assertFalse(opts["vad_filter"])
        self.assertIsNone(opts["language"])
        meeting = tr.LocalWhisper(self.dir)
        meeting.model = engine.model
        self.assertEqual(meeting.transcribe(samples), [{"text": "Да, да.", "start": 0., "end": .9}])
        self.assertTrue(meeting.model.transcribe.call_args.kwargs["vad_filter"])

    def test_merge_orders_and_glues(self):
        mine = [{"start": 0, "end": 1, "text": "а"}, {"start": 1.5, "end": 2, "text": "б"}]
        theirs = [{"start": 0.5, "end": 1.2, "text": "в"}]
        m = tr.merge(mine, theirs)
        self.assertEqual([s["speaker"] for s in m], ["Вы", "Собеседники", "Вы"])
        m = tr.merge([{"start": 0, "end": 1, "text": "а"}, {"start": 1.2, "end": 2, "text": "б"}], [])
        self.assertEqual(len(m), 1)
        self.assertEqual(m[0]["text"], "а б")

    def test_long_turn_is_not_glued_into_one_line(self):
        segs = [{"start": i * 3.0, "end": i * 3.0 + 2.5, "text": "слово " * 15} for i in range(10)]
        m = tr.merge(segs, [])
        self.assertGreater(len(m), 3)
        self.assertTrue(all(len(s["text"]) <= tr.MAX_TURN_CHARS + 100 for s in m))

    def test_progress_by_position(self):
        w = self.dir / "p.wav"
        make_wav(w, np.full(16000 * 10, 0.3, dtype=np.float32), np.zeros(10, dtype=np.float32))
        seen = []

        class PosEngine(Fake):
            def transcribe(self, samples, language, should_stop=None):
                for pos in (2.5, 5.0, 7.5):
                    should_stop(pos)
                return []
        tr.transcribe_file(w, PosEngine(), progress=seen.append)
        self.assertEqual([round(x, 2) for x in seen[:3]], [0.25, 0.5, 0.75])
        self.assertEqual(seen[-1], 1.0)

    def test_format(self):
        txt = tr.format_text([{"start": 3725, "end": 3730, "text": "привет", "speaker": "Вы"}], "T")
        self.assertIn("[01:02:05] Вы: привет", txt)

    def test_silence(self):
        self.assertTrue(tr.is_silent(np.zeros(100, dtype=np.float32)))
        self.assertFalse(tr.is_silent(np.full(100, 0.3, dtype=np.float32)))

    def test_read_channels_and_resample(self):
        w = self.dir / "a.wav"
        make_wav(w, np.full(8000, 0.5, dtype=np.float32), np.zeros(8000, dtype=np.float32), rate=8000)
        mine, theirs = tr.read_channels(w)
        self.assertEqual(len(mine), 16000)
        self.assertGreater(float(mine.max()), 0.4)
        self.assertTrue(tr.is_silent(theirs))

    def test_resampling_slices_keeps_the_file_time_grid(self):
        w = self.dir / "stereo.wav"
        n = 44100 * 2 + 19
        signal = np.sin(np.arange(n) * .31)
        make_wav(w, -signal, signal, rate=44100)
        original = (signal * 32767).astype("<i2").astype(np.float32) / 32768
        expected = np.interp(np.linspace(0, n - 1, round(n * 16000 / 44100)), np.arange(n), original)
        with mock.patch.object(tr, "BLOCK_SAMPLES", 12000):
            track = tr.WavChannel(w, 1)
            for a, b in ((20000, 26000), (100, 1600), (11990, 12011), (len(track) - 30, len(track) + 10)):
                np.testing.assert_array_equal(track[a:b], expected[a:b].astype(np.float32))
            np.testing.assert_array_equal(track.as_array(), expected.astype(np.float32))


class File(Base):
    def test_cancel_during_audio_scan_does_not_publish_partial_transcript(self):
        w = self.dir / "cancel.wav"
        make_wav(w, np.full(32000, .2), np.zeros(32000))
        stop = mock.Mock(side_effect=[None, tr.Cancelled()])
        engine = Fake()
        with mock.patch.object(tr, "BLOCK_SAMPLES", 16000), self.assertRaises(tr.Cancelled):
            tr.transcribe_file(w, engine, should_stop=stop)
        self.assertFalse(engine.calls)
        self.assertFalse(any(p.exists() for p in tr.output_paths(w)))

    def test_all_zero_audio_does_not_create_transcript(self):
        w = self.dir / "blocked.wav"
        make_wav(w, np.zeros(16000, dtype=np.float32), np.zeros(16000, dtype=np.float32))
        eng = Fake()
        with self.assertRaisesRegex(tr.TranscriptionError, "нет звука"):
            tr.transcribe_file(w, eng)
        self.assertEqual(eng.calls, [])
        self.assertFalse(tr.has_transcript(w))

    def test_skips_silent_channel_and_writes_outputs(self):
        w = self.dir / "20261023_100000.wav"
        make_wav(w, np.full(16000, 0.3, dtype=np.float32), np.zeros(16000, dtype=np.float32))
        eng = Fake()
        txt = tr.transcribe_file(w, eng)
        self.assertEqual(len(eng.calls), 1)
        self.assertTrue(tr.has_transcript(w))
        self.assertIn("Вы: реплика 1", txt.read_text(encoding="utf-8"))
        meta = json.loads(tr.output_paths(w)[1].read_text(encoding="utf-8"))
        self.assertEqual(meta["engine"], "fake")


class Queue(Base):
    def wav(self, name="a.wav"):
        w = self.dir / name
        make_wav(w, np.full(16000, 0.3, dtype=np.float32), np.full(16000, 0.3, dtype=np.float32))
        return w

    def wait(self, q, key, states, timeout=10):
        end = time.time() + timeout
        while time.time() < end:
            if q.status[str(key)]["state"] in states:
                return
            time.sleep(0.05)
        self.fail(f"{q.status[str(key)]} not in {states}")

    def test_runs_and_notifies(self):
        done = []
        q = tr.TranscriptionQueue(Fake, on_done=lambda k, s: done.append(s["state"]))
        w = self.wav()
        self.assertTrue(q.add(w))
        self.wait(q, w, ("done",))
        time.sleep(0.1)
        self.assertEqual(done, ["done"])
        self.assertTrue(tr.has_transcript(w))
        q.close()

    def test_queue_reuses_model_then_releases_it_while_idle(self):
        released = threading.Event()

        class Engine(Fake):
            def __del__(self):
                released.set()

        factory = mock.Mock(side_effect=Engine)
        q = tr.TranscriptionQueue(factory)
        self.addCleanup(q.close)
        q.IDLE_SECONDS = .1
        first, second = self.wav(), self.wav("b.wav")
        q.set_paused(True)
        q.add(first)
        q.add(second)
        q.set_paused(False)
        self.assertTrue(released.wait(5))
        self.assertTrue(tr.has_transcript(first) and tr.has_transcript(second))
        factory.assert_called_once()
        q.add(first)
        self.wait(q, first, ("done",))
        self.assertEqual(factory.call_count, 2)

    def test_pause_blocks_start_until_resume(self):
        q = tr.TranscriptionQueue(Fake)
        self.addCleanup(q.close)
        q.set_paused(True)
        w = self.wav()
        q.add(w)
        self.wait(q, w, ("paused",))
        self.assertFalse(tr.has_transcript(w))
        q.set_paused(False)
        self.wait(q, w, ("done",))

    def test_cancel_current(self):
        q = tr.TranscriptionQueue(Fake)
        q.set_paused(True)
        w = self.wav()
        q.add(w)
        time.sleep(0.8)
        q.cancel(w)
        self.wait(q, w, ("cancelled",))
        self.assertFalse(tr.has_transcript(w))
        q.close()

    def test_engine_error_is_reported(self):
        def bad():
            raise tr.TranscriptionError("нет модели")
        q = tr.TranscriptionQueue(bad)
        w = self.wav()
        q.add(w)
        self.wait(q, w, ("error",))
        self.assertEqual(q.status[str(w)]["error"], "нет модели")
        # после ошибки можно поставить снова
        self.assertTrue(q.add(w))
        q.close()

    def test_first_download_is_shown(self):
        class Slow(Fake):
            model = None

            def model_present(self):
                return False

            def downloaded_mb(self):
                return 232.5

            def load(self):
                time.sleep(1.5)
                self.model = object()
        eng = Slow()
        eng.size = "small"
        q = tr.TranscriptionQueue(lambda: eng)
        w = self.wav()
        q.add(w)
        self.wait(q, w, ("downloading",))
        time.sleep(1.2)
        self.assertGreater(q.status[str(w)]["progress"], 0.4)
        self.wait(q, w, ("done",))
        q.close()

    def test_no_duplicates(self):
        q = tr.TranscriptionQueue(Fake)
        q.set_paused(True)
        w = self.wav()
        self.assertTrue(q.add(w))
        self.assertFalse(q.add(w))
        q.close()


if __name__ == "__main__":
    unittest.main()
