# -*- coding: utf-8 -*-
import os
import shutil
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import player  # noqa: E402


class FakeOut:
    def __init__(self):
        self.started = 0
        self.pull = None

    def start(self, rate, pull, player=None):
        self.started += 1
        self.pull = pull

    def stop(self):
        self.pull = None

    def close(self):
        pass


def make(path, seconds=2.0, rate=16000):
    n = int(seconds * rate)
    left = np.full(n, 20000, dtype=np.int16)
    right = np.full(n, 20000, dtype=np.int16)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2); w.setsampwidth(2); w.setframerate(rate)
        w.writeframes(np.stack([left, right], axis=1).tobytes())


class PlayerTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.wav = self.dir / "a.wav"
        make(self.wav)
        self.out = FakeOut()
        self.p = player.Player(lambda: self.out)

    def tearDown(self):
        self.p.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_mono_mix_without_clipping(self):
        data, rate = player.load_mono(self.wav)
        self.assertEqual(rate, 16000)
        self.assertEqual(len(data), 32000)
        self.assertLessEqual(int(data.max()), 32767)
        self.assertGreater(int(data.max()), 30000)

    def test_play_pull_seek_end(self):
        self.p.load(self.wav)
        self.assertAlmostEqual(self.p.duration, 2.0)
        self.p.play()
        self.assertTrue(self.p.playing)
        data, more = self.out.pull(1600)
        self.assertEqual(len(data), 3200)
        self.assertTrue(more)
        self.assertAlmostEqual(self.p.position, 0.1)
        self.p.seek(1.95)
        data, more = self.out.pull(1600)
        self.assertEqual(len(data), 3200)              # хвост дополнен тишиной
        self.assertFalse(more)
        self.assertFalse(self.p.playing)
        self.p.play()                                  # с конца — снова с начала
        self.assertAlmostEqual(self.p.position, 0.0)

    def test_pause_toggle_and_bounds(self):
        self.p.load(self.wav)
        self.p.toggle()
        self.assertTrue(self.p.playing)
        self.p.toggle()
        self.assertFalse(self.p.playing)
        self.p.seek(-5)
        self.assertEqual(self.p.position, 0.0)
        self.p.seek(99)
        self.assertAlmostEqual(self.p.position, 2.0)

    def test_resampled_stereo_output(self):
        self.p.load(self.wav)
        data, more = self.p.pull_converted(4800, 48000, 2)       # 0,1 с при 48 кГц стерео
        self.assertEqual(len(data), 4800 * 2 * 2)
        self.assertTrue(more)
        self.assertAlmostEqual(self.p.position, 0.1, places=2)

    def test_jump_reads_only_near_target_and_updates_across_buffer_edges(self):
        rate = 16000
        samples = (np.arange(30 * rate) % 31000).astype("<i2")
        with wave.open(str(self.wav), "wb") as w:
            w.setparams((1, 2, rate, 0, "NONE", "NONE"))
            w.writeframes(samples.tobytes())
        reads = []
        original = wave.Wave_read.readframes

        def read(wav, count):
            reads.append((wav.tell(), count))
            return original(wav, count)

        with mock.patch.object(wave.Wave_read, "readframes", read):
            self.p.load(self.wav)
            self.p.seek(26)
            self.assertFalse(reads)
            data = b"".join(self.p.pull(1024)[0] for _ in range(40))
            self.assertEqual(data, samples[26 * rate:26 * rate + 40960].tobytes())
            self.assertTrue(all(start >= 26 * rate and n <= 3 * rate for start, n in reads))
            self.assertLess(len(reads), 5)
            self.p.seek(1)
            self.assertEqual(self.p.pull(200)[0], samples[rate:rate + 200].tobytes())
        self.wav.rename(self.dir / "moved.wav")  # между чтениями файл не заблокирован

    def test_speed_preserves_pitch_and_uses_the_source_clock(self):
        rate = 16000
        tone = np.sin(np.arange(rate * 4) * (2 * np.pi * 440 / rate))
        with wave.open(str(self.wav), "wb") as w:
            w.setparams((1, 2, rate, 0, "NONE", "NONE"))
            w.writeframes((tone * 10000).astype("<i2").tobytes())
        self.p.load(self.wav)
        self.p.play()
        for speed in (.5, 1.25, 2):
            self.p.set_speed(speed)
            self.p.seek(.5)
            data = b"".join(self.p.pull_converted(1024, 48000, 1)[0] for _ in range(48))
            self.assertAlmostEqual(self.p.position, .5 + speed * 1.024)
            sound = np.frombuffer(data, dtype="<i2")
            self.assertAlmostEqual(np.abs(np.fft.rfft(sound[:48000])).argmax(), 440, delta=2)
        self.p.set_speed(1)
        self.assertAlmostEqual(self.p.position, 2.548)
        self.assertEqual(self.out.started, 1)

    def test_seek_discards_old_audio_and_slow_play_finishes(self):
        self.p.load(self.wav)
        self.p.set_speed(.75)
        self.p.play()
        self.out.pull(333)
        self.p.seek(1.97)
        data, more = self.out.pull(1000)
        self.assertFalse(more)
        self.assertEqual(data[-500:], bytes(500))
        self.assertEqual(self.p.position, 2.0)
        self.assertFalse(self.p.playing)

    def test_falls_back_to_second_backend(self):
        class Broken:
            name = "broken"

            def start(self, *a, **k):
                raise RuntimeError("Kaspersky")

            def close(self):
                pass
        p = player.Player(backends=[Broken, lambda: self.out])
        p.load(self.wav)
        p.play()
        self.assertTrue(p.playing)
        self.assertIs(p.backend, self.out)
        self.assertIn("Kaspersky", p.errors[0])

    def test_all_backends_fail(self):
        class Broken:
            def __init__(self):
                raise RuntimeError("нет динамиков")
        p = player.Player(backends=[Broken])
        p.load(self.wav)
        with self.assertRaises(player.PlayerError):
            p.play()
        self.assertFalse(p.playing)

    def test_nothing_loaded(self):
        with self.assertRaises(player.PlayerError):
            self.p.play()


if __name__ == "__main__":
    unittest.main()
