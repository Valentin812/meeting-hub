# -*- coding: utf-8 -*-
"""Запись встречи на поддельных источниках звука (без реальных устройств)."""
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
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import recorder as rec_mod  # noqa: E402
from recorder import AudioRecorder, merge_tracks, recover_unfinished, list_recordings, RecorderError  # noqa: E402

RATE = 8000


class ToneSource:
    """Отдаёт блоки в реальном времени с постоянным уровнем."""

    def __init__(self, value, device="fake"):
        self.value = value
        self.device = device
        self.closed = False

    def read(self, frames):
        time.sleep(frames / RATE)
        return np.full(frames, self.value, dtype=np.float32)

    def close(self):
        self.closed = True


class SilentLoopback:
    """Как loopback Windows без воспроизведения: данных нет, чтение висит."""

    def __init__(self):
        self.device = "loopback"
        self.release = threading.Event()

    def read(self, frames):
        self.release.wait(10)
        return None

    def close(self):
        pass


class Backend:
    def __init__(self, sources, fail=()):
        self.sources = sources
        self.fail = set(fail)

    def open(self, name, rate):
        if name in self.fail:
            raise OSError("устройство не найдено")
        return self.sources[name]


def read_stereo(path):
    with wave.open(str(path), "rb") as r:
        assert r.getnchannels() == 2 and r.getsampwidth() == 2
        data = np.frombuffer(r.readframes(r.getnframes()), dtype="<i2").reshape(-1, 2)
        return data, r.getframerate()


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)


class MicDucking(unittest.TestCase):
    def test_quiet_voice_keeps_initial_consonant_and_noise_fades_back(self):
        rate = rec_mod.RATE
        noise = np.random.default_rng(42).normal(0, .03, rate * 3)
        noise = np.convolve(noise, np.hanning(12) / np.hanning(12).sum(), "same").astype(np.float32)
        # Тихий голос после 100 мс «ш» на границе блоков.
        source = noise.copy()
        source[rate:2 * rate] = .006 * np.sin(np.arange(rate) * 2 * np.pi * 165 / rate)
        duck = rec_mod.MicDucker(rate)
        out = []
        for start in range(0, len(source), 800):
            out.extend(duck.feed(start, source[start:start + 800]))
        out.extend(duck.finish())
        self.assertEqual([t for name, t, _ in out if name == "mic"], list(range(0, len(source), 800)))
        result = np.concatenate([block for _, _, block in out])
        self.assertEqual(len(result), len(source))
        np.testing.assert_array_equal(result[rate - 1600:2 * rate], source[rate - 1600:2 * rate])
        for part in (slice(4000, 9000), slice(-4000, None)):
            self.assertLess(result[part].std(), noise[part].std() * .15)

    def test_explicit_unmute_restores_even_quiet_audio(self):
        duck = rec_mod.MicDucker(RATE)
        for t in range(10):
            list(duck.feed(t, np.zeros(400, np.float32)))
        quiet = np.full(400, .0003, dtype=np.float32)
        out = list(duck.feed(10, quiet, opened=True))
        self.assertTrue(all(not block.any() for _, _, block in out[:-1]))
        np.testing.assert_array_equal(out[-1][2], quiet)

    def test_low_wind_noise_only_softened_on_mic_when_enabled(self):
        rng = np.random.default_rng(42)
        rate = rec_mod.RATE
        wind = np.convolve(rng.normal(size=rate), np.hanning(120), "same")
        wind = (wind * (.013 / wind.std())).astype(np.float32)
        for name, enabled in (("mic", True), ("mic", False), ("system", True)):
            blocks = iter(np.split(wind, 20))
            source = mock.Mock()
            rec = AudioRecorder(".", Backend({name: source}), soften_mic=enabled)
            rec.tracks[name] = mock.Mock()
            rec.running = True

            def read(_frames):
                block = next(blocks, None)
                rec.running = block is not None
                return block

            source.read.side_effect = read
            rec._capture_source(name)
            self.assertEqual(rec._queue.qsize(), 20)
            result = np.concatenate([rec._queue.get_nowait()[2] for _ in range(20)])
            if name == "mic" and enabled:
                self.assertLess(result[rate // 2:].std(), wind.std() * .15)
            else:
                np.testing.assert_array_equal(result, wind)


class MicPause(Base):
    """Реальные потоки, сведение WAV и управляемое время без ожидания по таймеру."""

    def record(self, samples, *, auto=True, actions=None, soften=True):
        now = [100.]
        source = mock.Mock(device="test mic")
        rec = AudioRecorder(self.dir, Backend({"mic": source}, fail={"system"}), clock=lambda: now[0],
                            rate=RATE, auto_unmute_mic=auto, soften_mic=soften)
        done = threading.Event()
        blocks = iter(enumerate(range(0, len(samples), rec.block)))

        def read(frames):
            entry = next(blocks, None)
            if entry is None:
                done.set()
                rec._stop_requested.wait(3)
                return None
            i, start = entry
            if i in (actions or {}):
                actions[i](rec)
            block = samples[start:start + frames]
            now[0] += len(block) / RATE
            return block

        source.read.side_effect = read
        rec.set_mic_muted(True)
        rec.start()
        try:
            self.assertTrue(done.wait(3))
            rec.write_block("system", now[0], np.full(len(samples), -.25))
        finally:
            result = rec.stop()
        data, _ = read_stereo(result["path"])
        self.assertEqual(len(data), len(samples))
        self.assertTrue(np.all(data[:, 1] == int(-.25 * 32767)))
        return rec, data[:, 0]

    def test_quiet_short_answer_restores_consonant_across_blocks_without_ui(self):
        for soften in (True, False):
            with self.subTest(soften=soften):
                rng = np.random.default_rng(42)
                x = rng.normal(0, .002, RATE * 2).astype("f")
                # Перед гласной — 100 мс «ш» и граница блока; сама гласная много тише старого порога.
                x[RATE:RATE + 1200] = .004 * np.sin(np.arange(1200) * 2 * np.pi * 163 / RATE)
                rec, mic = self.record(x, soften=soften)
                self.assertFalse(rec.mic_muted)
                self.assertTrue(rec.muted_speech)
                self.assertFalse(mic[:int(.7 * RATE)].any())
                first = slice(int(.9 * RATE), RATE + 1200)
                np.testing.assert_array_equal(mic[first], (x[first] * 32767).astype("<i2"))
                self.assertAlmostEqual(rec.meta["mic_muted_sec"], .7, places=1)

    def test_wind_keyboard_beep_and_single_voiced_frame_do_not_unlock_or_leak_on_stop(self):
        rng = np.random.default_rng(63)
        x = rng.normal(0, .07, RATE * 5).astype("f")
        x[RATE:2 * RATE] = np.convolve(x[RATE:2 * RATE], np.hanning(55), "same") * .06
        x[2 * RATE] = .95
        x[3 * RATE:4 * RATE] = .2 * np.sin(np.arange(RATE) * 2 * np.pi * 1000 / RATE)
        x[-400:] = .06 * np.sin(np.arange(400) * 2 * np.pi * 180 / RATE)
        rec, mic = self.record(x)
        self.assertTrue(rec.mic_muted)
        self.assertFalse(rec.muted_speech or mic.any())

    def test_manual_mute_and_opt_out_never_replay_buffered_audio(self):
        x = np.full(RATE * 2, .002, dtype="f")
        x[RATE:] = .05 * np.sin(np.arange(RATE) * 2 * np.pi * 190 / RATE)
        for auto, action in ((True, lambda rec: rec.set_mic_muted(True, hold=True)),
                             (True, lambda rec: rec.set_auto_unmute(False)),
                             (False, lambda rec: None)):
            rec, mic = self.record(x, auto=auto, actions={4: action, 6: lambda rec: rec.set_mic_muted(False)})
            self.assertFalse(mic[:RATE * 3 // 2].any())
            self.assertTrue(mic[RATE * 3 // 2:].any())
            self.assertFalse(rec.mic_muted or rec.mic_hold or rec.muted_speech)

    def test_manual_mute_and_return_inside_blocks_preserve_exact_audio_boundaries(self):
        x = .02 * np.sin(np.arange(RATE) * 2 * np.pi * 140 / RATE)
        rec = AudioRecorder(self.dir, rate=RATE, auto_unmute_mic=True, soften_mic=False,
                            clock=mock.Mock(side_effect=[.125, .625]))
        duck = rec_mod.MicDucker(RATE)
        rec.set_mic_muted(True, hold=True)
        for i, block in enumerate(np.split(x, 4)):
            if i == 2:
                rec.set_mic_muted(False)
            rec._capture_mic(duck, (i + 1) * .25, block)
        mic = np.concatenate([rec._queue.get_nowait()[2] for _ in range(rec._queue.qsize())])
        expected = x.copy()
        expected[RATE // 8:5 * RATE // 8] = 0
        np.testing.assert_array_equal(mic, expected)

    def test_meeting_switch_writes_voice_only_after_confirmed_unmute(self):
        voice = (.02 * np.sin(np.arange(RATE * 3) * 2 * np.pi * 160 / RATE)).astype("f")

        def watch(rec):
            waits.append(rec.set_mic_muted(True, until_meeting=True))

        def stale(rec):
            self.assertTrue(waits[0].is_set())
            self.assertFalse(rec.finish_mic_wait(waits[0], resume=True))

        def open_mic(rec):
            self.assertFalse(rec.muted_speech or rec._mic_pending)
            self.assertTrue(rec.finish_mic_wait(waits[1], resume=True))

        for auto in (True, False):
            waits = []
            rec, mic = self.record(voice, auto=auto, actions={
                0: watch, 2: lambda r: r.set_mic_muted(True, hold=True), 3: stale,
                4: watch, 5: stale, 6: open_mic, 9: watch})
            expected = np.zeros_like(mic)
            audible = slice(RATE * 6 // 4, RATE * 9 // 4)
            expected[audible] = (voice[audible] * 32767).astype("<i2")
            np.testing.assert_array_equal(mic, expected)
            self.assertTrue(waits[2].is_set())
            self.assertFalse(rec.finish_mic_wait(waits[2], resume=True))
            self.assertAlmostEqual(rec.meta["mic_muted_sec"], 2.25, delta=.06)

    def test_long_pause_is_bounded_and_opt_in_cannot_restore_previous_speech(self):
        now = [0.]
        rec = AudioRecorder(self.dir, clock=lambda: now[0], rate=RATE, auto_unmute_mic=False)
        duck = rec_mod.MicDucker(RATE)
        voice = .02 * np.sin(np.arange(rec.block) * 2 * np.pi * 160 / RATE)
        rec.set_mic_muted(True)
        rec._capture_mic(duck, .25, voice)
        now[0] = .5
        rec.set_auto_unmute(True)
        rec._capture_mic(duck, .5, voice)
        for i in range(120):
            now[0] += .25
            rec._capture_mic(duck, now[0], np.zeros_like(voice))
            while not rec._queue.empty():
                self.assertFalse(rec._queue.get_nowait()[2].any())
            self.assertLessEqual(sum(len(x) for _, x in rec._mic_pending), .4 * RATE)
        self.assertTrue(rec.mic_muted)
        rec._capture_mic(duck, now[0] + .25, voice)
        self.assertFalse(rec.mic_muted)
        self.assertFalse(rec._mic_pending)


class Realtime(Base):
    def test_disconnect_after_open_retries_and_marks_failed(self):
        source = mock.Mock(device="устройство")
        source.read.side_effect = OSError("отключено")
        rec = AudioRecorder(self.dir, Backend(dict.fromkeys(rec_mod.SOURCES, source)), rate=RATE)
        rec.start()
        for thread in rec._capture:
            thread.join(4)
        self.assertTrue(all(info["ended"] and info["error"] and not info["received"]
                            for info in rec.health().values()))
        result = rec.stop()
        self.assertGreater(source.read.call_count, 2)
        self.assertTrue(result["no_audio_sources"])
        self.assertEqual(json.loads(result["path"].with_suffix(".json").read_text(encoding="utf-8"))["status"],
                         "failed")

    def test_stop_boundary_and_active_recording_protection(self):
        now = [100.0]
        rec = AudioRecorder(self.dir, Backend({}, fail=rec_mod.SOURCES), rate=RATE, clock=lambda: now[0])
        rec.start()
        rec.write_block("mic", 101.0, np.full(RATE, 0.3))
        now[0] = 101.0
        rec.request_stop()
        self.assertEqual(recover_unfinished(self.dir, RATE), [])
        now[0] += 5.5
        result = rec.stop()
        self.assertEqual(result["duration"], 1.0)
        self.assertEqual(len(read_stereo(result["path"])[0]), RATE)

    def test_both_sources_recorded_to_stereo(self):
        rec = AudioRecorder(self.dir, Backend({"mic": ToneSource(0.5), "system": ToneSource(-0.25)}),
                            rate=RATE, block_sec=0.1)
        rec.start({"meeting": "Google Meet"})
        time.sleep(1.2)
        health = rec.health()
        self.assertTrue(health["mic"]["started"] and health["system"]["started"])
        self.assertGreater(health["mic"]["level"], 0)
        result = rec.stop()
        data, rate = read_stereo(result["path"])
        self.assertEqual(rate, RATE)
        self.assertAlmostEqual(len(data) / RATE, result["duration"], delta=0.01)
        self.assertGreater(result["duration"], 1.0)
        mid = data[len(data) // 4: len(data) * 3 // 4]
        self.assertTrue(np.all(mid[:, 0] > 15000))      # левый — микрофон
        self.assertTrue(np.all(mid[:, 1] < -7000))      # правый — системный звук
        self.assertEqual(list(self.dir.glob("*.part.wav")), [])
        meta = json.loads(result["path"].with_suffix(".json").read_text(encoding="utf-8"))
        self.assertEqual(meta["status"], "saved")
        self.assertEqual(meta["meeting"], "Google Meet")

    def test_mic_mute_records_silence_only_in_mic_track(self):
        rec = AudioRecorder(self.dir, Backend({"mic": ToneSource(0.5), "system": ToneSource(-0.25)}),
                            rate=RATE, block_sec=0.1)
        rec.start({})
        time.sleep(0.8)
        rec.set_mic_muted(True)
        time.sleep(1.2)
        rec.set_mic_muted(False)
        time.sleep(0.8)
        result = rec.stop()
        data, _ = read_stereo(result["path"])
        mic = np.abs(data[:, 0].astype(np.int32))
        self.assertGreater(mic[: int(0.5 * RATE)].max(), 10000)            # до мьюта голос есть
        mid = slice(int(1.1 * RATE), int(1.9 * RATE))
        self.assertEqual(int(mic[mid].max()), 0)                           # во время мьюта тишина
        self.assertTrue(np.all(data[mid, 1] < -7000))                      # звук собеседников записан
        self.assertGreater(mic[-int(0.4 * RATE):].max(), 10000)            # после — снова голос
        meta = json.loads(result["path"].with_suffix(".json").read_text(encoding="utf-8"))
        self.assertGreater(meta["mic_muted_sec"], 0.8)

    def test_speech_while_mic_muted_raises_flag(self):
        rec = AudioRecorder(self.dir, Backend({"mic": ToneSource(0.5), "system": ToneSource(-0.25)}),
                            rate=RATE, block_sec=0.1)
        rec.start({})
        rec.set_mic_muted(True)
        self.assertFalse(rec.muted_speech)
        time.sleep(2.2)                                        # «говорим» в выключенный микрофон
        self.assertTrue(rec.muted_speech)
        rec.set_mic_muted(False)
        self.assertFalse(rec.muted_speech)
        rec.stop()

    def test_silence_while_mic_muted_keeps_quiet(self):
        rec = AudioRecorder(self.dir, Backend({"mic": ToneSource(0.001), "system": ToneSource(-0.25)}),
                            rate=RATE, block_sec=0.1)
        rec.start({})
        rec.set_mic_muted(True)
        time.sleep(2.2)
        self.assertFalse(rec.muted_speech)
        rec.stop()

    def test_confidential_mark_during_recording(self):
        rec = AudioRecorder(self.dir, Backend({"mic": ToneSource(0.5), "system": ToneSource(-0.25)}),
                            rate=RATE, block_sec=0.1)
        rec.start({})
        time.sleep(0.3)
        rec.set_confidential(True)
        live = json.loads((self.dir / f"{rec.stem}.json").read_text(encoding="utf-8"))
        self.assertTrue(live["confidential"])                              # метка на диске сразу
        result = rec.stop()
        meta = json.loads(result["path"].with_suffix(".json").read_text(encoding="utf-8"))
        self.assertTrue(meta["confidential"])                              # и после остановки

    def test_system_mute_silences_only_system_track(self):
        rec = AudioRecorder(self.dir, Backend({"mic": ToneSource(0.5), "system": ToneSource(-0.25)}),
                            rate=RATE, block_sec=0.1)
        rec.start({})
        rec.set_system_muted(True)
        time.sleep(1.2)
        result = rec.stop()
        data, _ = read_stereo(result["path"])
        mid = slice(int(0.4 * RATE), int(0.9 * RATE))
        self.assertEqual(int(np.abs(data[mid, 1].astype(np.int32)).max()), 0)
        self.assertTrue(np.all(data[mid, 0] > 15000))
        meta = json.loads(result["path"].with_suffix(".json").read_text(encoding="utf-8"))
        self.assertGreater(meta["system_muted_sec"], 0.8)
        self.assertNotIn("mic_muted_sec", meta)

    def test_silent_loopback_is_padded_and_stop_is_prompt(self):
        loop = SilentLoopback()
        rec = AudioRecorder(self.dir, Backend({"mic": ToneSource(0.3), "system": loop}), rate=RATE, block_sec=0.1)
        rec.start()
        time.sleep(1.0)
        started = time.time()
        result = rec.stop()
        self.assertLess(time.time() - started, 5)
        loop.release.set()
        data, _ = read_stereo(result["path"])
        self.assertGreater(len(data), RATE * 0.9)
        self.assertTrue(np.all(data[:, 1] == 0))
        self.assertGreater(np.abs(data[:, 0]).mean(), 5000)

    def test_both_devices_missing_is_not_a_saved_recording(self):
        rec = AudioRecorder(self.dir, Backend({}, fail={"mic", "system"}), rate=RATE, block_sec=0.1)
        rec.start()
        time.sleep(0.2)
        result = rec.stop()
        self.assertTrue(result["no_audio_sources"])
        self.assertEqual(json.loads(result["path"].with_suffix(".json").read_text(encoding="utf-8"))["status"],
                         "failed")

    def test_one_device_missing_still_records_other(self):
        rec = AudioRecorder(self.dir, Backend({"mic": ToneSource(0.3), "system": None}, fail={"system"}),
                            rate=RATE, block_sec=0.1)
        rec.start()
        time.sleep(0.6)
        self.assertIn("звук компьютера", rec.health()["system"]["error"])
        result = rec.stop()
        self.assertTrue(result["errors"])
        data, _ = read_stereo(result["path"])
        self.assertGreater(np.abs(data[:, 0]).mean(), 5000)

    def test_cut_at_trims_tail_after_meeting(self):
        rec = AudioRecorder(self.dir, Backend({"mic": ToneSource(0.3), "system": ToneSource(0.1)}),
                            rate=RATE, block_sec=0.1)
        rec.start()
        time.sleep(1.5)
        result = rec.stop(cut_at=rec.t0 + 0.5)
        self.assertAlmostEqual(result["duration"], 0.5, delta=0.01)
        self.assertGreater(result["trimmed"], 0.8)

    def test_double_start_refused(self):
        rec = AudioRecorder(self.dir, Backend({"mic": ToneSource(0.1), "system": ToneSource(0.1)}),
                            rate=RATE, block_sec=0.1)
        rec.start()
        with self.assertRaises(RecorderError):
            rec.start()
        rec.stop()
        self.assertIsNone(rec.stop())


class GapFilling(Base):
    def test_gap_is_filled_with_silence_by_clock(self):
        clock = [100.0]
        rec = AudioRecorder(self.dir, Backend({}), clock=lambda: clock[0], rate=RATE, block_sec=0.1)
        rec.t0 = 100.0
        rec.tracks = {n: rec_mod._Track(self.dir / f"x.{n}.part.wav", RATE) for n in rec_mod.SOURCES}
        block = np.full(800, 0.5, dtype=np.float32)
        rec.write_block("system", 100.1, block)           # 0.0–0.1 с
        rec.write_block("system", 102.1, block)           # пропуск 1.9 с без данных
        self.assertEqual(rec.tracks["system"].frames, int(2.1 * RATE))
        rec.write_block("system", 102.15, block)          # небольшое опоздание — без вставки тишины
        self.assertEqual(rec.tracks["system"].frames, int(2.2 * RATE))
        for t in rec.tracks.values():
            t.close()


class MergeAndRecovery(Base):
    def _mono(self, path, frames, value):
        with wave.open(str(path), "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(RATE)
            w.writeframes(np.full(frames, value, dtype="<i2").tobytes())

    def test_merge_pads_shorter_track(self):
        self._mono(self.dir / "a.wav", RATE * 3, 1000)
        self._mono(self.dir / "b.wav", RATE, -1000)
        frames = merge_tracks(self.dir / "a.wav", self.dir / "b.wav", self.dir / "out.wav", None, RATE)
        self.assertEqual(frames, RATE * 3)
        data, _ = read_stereo(self.dir / "out.wav")
        self.assertTrue(np.all(data[:, 0] == 1000))
        self.assertTrue(np.all(data[:RATE, 1] == -1000))
        self.assertTrue(np.all(data[RATE:, 1] == 0))

    def test_recover_after_crash(self):
        stem = "20261023_101500"
        self._mono(self.dir / f"{stem}.mic.part.wav", RATE * 2, 500)
        self._mono(self.dir / f"{stem}.system.part.wav", RATE * 2, 700)
        (self.dir / f"{stem}.json").write_text(json.dumps({"meeting": "Телемост", "status": "recording"}),
                                               encoding="utf-8")
        recovered = recover_unfinished(self.dir, RATE)
        self.assertEqual([p.name for p in recovered], [f"{stem}.wav"])
        self.assertEqual(list(self.dir.glob("*.part.wav")), [])
        items = list_recordings(self.dir)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["status"], "recovered")
        self.assertEqual(items[0]["meeting"], "Телемост")
        self.assertAlmostEqual(items[0]["duration_sec"], 2.0, delta=0.01)

    def test_recover_with_only_one_track(self):
        stem = "20261023_101600"
        self._mono(self.dir / f"{stem}.mic.part.wav", RATE, 500)
        self.assertEqual(len(recover_unfinished(self.dir, RATE)), 1)

    def test_failed_read_keeps_both_tracks_for_retry(self):
        paths = [self.dir / f"call.{n}.part.wav" for n in rec_mod.SOURCES]
        for path in paths:
            self._mono(path, RATE, 400)
        real_open = wave.open

        def denied(path, mode):
            if Path(path) == paths[1] and mode == "rb":
                raise PermissionError
            return real_open(path, mode)

        with mock.patch.object(wave, "open", side_effect=denied):
            self.assertEqual(recover_unfinished(self.dir, RATE), [])
        self.assertTrue(all(p.exists() for p in paths))
        self.assertFalse((self.dir / "call.wav").exists())
        self.assertEqual(len(recover_unfinished(self.dir, RATE)), 1)

    def test_empty_truncated_or_unwritable_recording_keeps_sources(self):
        path = self.dir / "call.mic.part.wav"
        for frames, trim in [(0, 0), (RATE, 1), (RATE, 0)]:
            self._mono(path, frames, 500)
            if trim:
                path.write_bytes(path.read_bytes()[:-trim])
            with mock.patch.object(Path, "write_text", side_effect=PermissionError) as write:
                self.assertEqual(recover_unfinished(self.dir, RATE), [])
                self.assertEqual(write.called, bool(frames and not trim))
            self.assertTrue(path.exists())
            self.assertFalse((self.dir / "call.wav").exists())
        self.assertEqual(len(recover_unfinished(self.dir, RATE)), 1)


class Guards(Base):
    def test_minutes_reserve_space_for_final_mix(self):
        free = rec_mod.MIN_FREE_BYTES + RATE * 4 * (120 + 60)
        with mock.patch.object(shutil, "disk_usage", return_value=mock.Mock(free=free)):
            self.assertEqual(rec_mod.minutes_available(self.dir, 60, RATE), 1)

    def test_low_disk_space_refused(self):
        old = rec_mod.MIN_FREE_BYTES
        rec_mod.MIN_FREE_BYTES = 10 ** 18
        try:
            rec = AudioRecorder(self.dir, Backend({}), rate=RATE)
            with self.assertRaises(RecorderError):
                rec.start()
            self.assertEqual(list(self.dir.iterdir()), [])
        finally:
            rec_mod.MIN_FREE_BYTES = old


class Helpers(Base):
    def test_downsample_by_three(self):
        x = np.array([0, 3, 6, 9, 12, 15, 1], dtype=np.float32)
        self.assertEqual(rec_mod.downsample(x, 3).tolist(), [3.0, 12.0])
        self.assertIs(rec_mod.downsample(x, 1), x)

    def test_describe_error_hints(self):
        text = rec_mod.describe_error(RuntimeError("Error 0x800401f0"))
        self.assertIn("COM", text)
        self.assertIn("устройство не найдено", rec_mod.describe_error(RuntimeError("Error 0x80070490")))

    def test_thread_hooks_are_called_in_each_capture_thread(self):
        calls = []

        class HookBackend(Backend):
            def thread_enter(self):
                calls.append(("enter", threading.current_thread().name))
                return "token"

            def thread_exit(self, token):
                calls.append(("exit", token))

        rec = AudioRecorder(self.dir, HookBackend({"mic": ToneSource(0.1), "system": ToneSource(0.1)}),
                            rate=RATE, block_sec=0.1)
        rec.start()
        time.sleep(0.3)
        rec.stop()
        self.assertEqual(sorted(c[1] for c in calls if c[0] == "enter"), ["rec-mic", "rec-system"])
        self.assertEqual([c[1] for c in calls if c[0] == "exit"], ["token", "token"])

    def test_self_test_reports_levels_and_errors(self):
        backend = Backend({"mic": ToneSource(0.5), "system": None}, fail={"system"})
        old = rec_mod.RATE
        rec_mod.RATE = RATE
        try:
            res = rec_mod.self_test(0.6, backend)
        finally:
            rec_mod.RATE = old
        self.assertGreater(res["mic"]["peak"], 0.4)
        self.assertGreater(res["mic"]["seconds"], 0.3)
        self.assertIn("не найдено", res["system"]["error"])


class FormatFallback(Base):
    def setUp(self):
        super().setUp()
        self._native = rec_mod.native_recorder

        def no_native(dev, buffer_hns=0):
            raise RuntimeError("invalid argument")
        rec_mod.native_recorder = no_native

    def tearDown(self):
        rec_mod.native_recorder = self._native
        super().tearDown()

    def test_native_format_is_tried_first(self):
        class NativeRec:
            samplerate = 44100
            channelmap = [0, 1]

            def __enter__(self):
                return self

            def __exit__(self, *a):
                pass

            def record(self, numframes):
                return np.full((numframes, 2), 0.25, dtype=np.float32)

        rec_mod.native_recorder = lambda dev, buffer_hns=0: NativeRec()
        backend = rec_mod.SoundcardBackend.__new__(rec_mod.SoundcardBackend)
        backend.device = lambda name: type("D", (), {"name": "USB PnP"})()
        src = backend.open("mic", 16000)
        self.assertIn("родной формат", src.config)
        block = src.read(1600)
        self.assertEqual(len(block), 1600)
        self.assertAlmostEqual(float(block.mean()), 0.25, places=4)
    def test_resample_non_integer_ratio(self):
        x = np.sin(np.linspace(0, 20, 4410)).astype(np.float32)
        y = rec_mod.resample(x, 44100, 16000)
        self.assertEqual(len(y), 1600)
        self.assertEqual(y.dtype, np.float32)

    def test_backend_tries_next_format_when_windows_rejects(self):
        attempts = []

        class FakeRec:
            def __init__(self, rate, channels):
                self.rate, self.channels = rate, channels

            def __enter__(self):
                attempts.append((self.rate, self.channels))
                if self.channels == 1:
                    raise RuntimeError("invalid argument")
                return self

            def __exit__(self, *a):
                pass

            def record(self, numframes):
                return np.full((numframes, self.channels), 0.5, dtype=np.float32)

        class FakeDev:
            name = "Микрофон (тест)"

            def recorder(self, samplerate, channels, blocksize=None):
                return FakeRec(samplerate, channels)

        backend = rec_mod.SoundcardBackend.__new__(rec_mod.SoundcardBackend)
        backend.device = lambda name: FakeDev()
        src = backend.open("mic", 16000)
        self.assertEqual(attempts[:2], [(48000, 1), (48000, 2)])
        self.assertIn("48000", src.config)
        self.assertEqual(len(src.tried), 3)   # два варианта родного формата + 48 кГц моно
        block = src.read(4000)
        self.assertEqual(len(block), 4000)
        self.assertAlmostEqual(float(block.mean()), 0.5, places=4)

    def test_backend_reports_all_failures(self):
        class BadDev:
            name = "Сломанный"

            def recorder(self, samplerate, channels, blocksize=None):
                raise RuntimeError("invalid argument")

        backend = rec_mod.SoundcardBackend.__new__(rec_mod.SoundcardBackend)
        backend.device = lambda name: BadDev()
        with self.assertRaises(RecorderError) as ctx:
            backend.open("mic", 16000)
        # одна причина для всех форматов — показываем её один раз
        self.assertEqual(str(ctx.exception), "Сломанный: RuntimeError: invalid argument")
        # родной формат и форматы с конвертацией дали одну и ту же ошибку

    def test_backend_lists_different_failures(self):
        class PickyDev:
            name = "Капризный"

            def recorder(self, samplerate, channels, blocksize=None):
                raise RuntimeError(f"bad {samplerate}")

        backend = rec_mod.SoundcardBackend.__new__(rec_mod.SoundcardBackend)
        backend.device = lambda name: PickyDev()
        with self.assertRaises(RecorderError) as ctx:
            backend.open("mic", 16000)
        self.assertIn("ни один формат", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
