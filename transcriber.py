# -*- coding: utf-8 -*-
"""Meeting Hub — расшифровка записей встреч.

* Запись — стерео WAV: левый канал «Вы» (микрофон), правый «Собеседники» (звук компьютера).
  Каналы расшифровываются отдельно, поэтому в тексте сразу видно, кто говорит.
* Локальный движок — faster-whisper (CTranslate2) на процессоре: int8, 2 потока,
  пропуск тишины (VAD). Звук не покидает компьютер.
* Во время встречи расшифровка ставится на паузу (не грузит процессор во время звонка)
  и продолжается после неё. Можно отменить.
* Результат рядом с записью: <запись>.txt (читаемый текст) и <запись>.transcript.json (сегменты).

Движок подключается через интерфейс Engine.transcribe(samples, language, should_stop) —
так подключаются и другие движки (GigaAM).
"""
import importlib.util
import json
import os
import queue
import threading
import time
import wave
from pathlib import Path

import numpy as np

RATE = 16000
BLOCK_SAMPLES = 30 * RATE
SPEAKERS = ("Вы", "Собеседники")
MODELS = {
    "tiny": "самая быстрая, низкое качество (~75 МБ)",
    "base": "быстрая, среднее качество (~145 МБ)",
    "small": "рекомендуется: хорошее качество для русского (~465 МБ)",
    "medium": "лучшее качество, медленно на слабом ПК (~1,5 ГБ)",
}
DEFAULT_MODEL = "small"
MODEL_MB = {"tiny": 75, "base": 145, "small": 465, "medium": 1530, "gigaam": 230}
MAX_TURN_CHARS = 280      # длиннее не склеиваем: в протоколе остаются метки времени по ходу речи
SILENCE_RMS = 0.002       # канал тише этого — не расшифровываем вовсе


class TranscriptionError(Exception):
    pass


class Cancelled(Exception):
    pass


# ---------------------------------------------------------------------------
# Звук
# ---------------------------------------------------------------------------
class WavChannel:
    """Одна дорожка WAV как срезы float32, 16 кГц. Для моно обе роли читают единственный канал."""

    def __init__(self, path, channel, should_stop=None):
        self.path, self.should_stop = str(path), should_stop
        with wave.open(self.path, "rb") as w:
            if w.getsampwidth() != 2:
                raise TranscriptionError(f"поддерживается только 16-битный WAV, а здесь {w.getsampwidth() * 8} бит")
            self.channels, self.frames, self.rate = w.getnchannels(), w.getnframes(), w.getframerate()
        self.channel = min(channel, self.channels - 1)
        self.size = round(self.frames * RATE / self.rate)
        self.offset, self.block = 0, np.empty(0, dtype=np.float32)
        self.power = 0.0
        self.rms_frame, self.rms = 0, None

    def __len__(self):
        return self.size

    def __getitem__(self, section):
        start, stop, step = section.indices(self.size)
        if step != 1:
            raise ValueError("Ожидается непрерывный фрагмент звука")
        if stop <= start:
            return np.empty(0, dtype=np.float32)
        if start < self.offset or stop > self.offset + len(self.block):
            # Соседние реплики читаем из одного блока. Во время распознавания
            # файл закрыт — пауза или отмена не блокируют удаление в Windows.
            end = min(self.size, max(stop, start + BLOCK_SAMPLES))
            self.block, = self._read(start, end, [self.channel])
            self.offset = start
        return self.block[start - self.offset:stop - self.offset]

    def _read(self, start, stop, channels):
        if self.should_stop:
            self.should_stop()
        left, right = start, stop
        if self.rate != RATE:
            # Единая сетка для всего файла, без сдвига на стыках блоков.
            pos = np.arange(start, stop, dtype=np.float64) * ((self.frames - 1) / max(1, self.size - 1))
            if stop == self.size and self.size > 1:
                pos[-1] = self.frames - 1
            left, right = int(pos[0]), min(self.frames, int(pos[-1]) + 2)
        with wave.open(self.path, "rb") as w:
            w.setpos(left)
            data = np.frombuffer(w.readframes(right - left), dtype="<i2")
        if len(data) != (right - left) * self.channels:
            raise TranscriptionError("Не удалось прочитать WAV целиком")
        data = data.reshape(-1, self.channels)
        for channel in channels:
            samples = data[:, channel].astype(np.float32)
            samples *= 1 / 32768
            if self.rate != RATE:
                samples = np.interp(pos, np.arange(left, right), samples).astype(np.float32)
            yield samples

    def as_array(self):
        """Для движков, которым нужна дорожка целиком, собираем только её, без копии стерео."""
        if self.size <= BLOCK_SAMPLES:
            return self[:]
        result = np.empty(self.size, dtype=np.float32)
        for i in range(0, self.size, BLOCK_SAMPLES):
            result[i:i + BLOCK_SAMPLES] = self[i:i + BLOCK_SAMPLES]
        return result

    @classmethod
    def scan(cls, path, should_stop, frame):
        """За один проход по WAV проверяем тишину обеих дорожек и находим уровни для нарезки по паузам."""
        mic = cls(path, 0, should_stop)
        tracks = [mic]
        if mic.channels > 1:
            tracks.append(cls(path, 1, should_stop))
        step = BLOCK_SAMPLES
        if frame:
            step = max(1, step // frame) * frame
            for track in tracks:
                track.rms_frame = frame
                track.rms = np.empty(len(track) // frame, dtype=np.float32)
        for i in range(0, len(mic), step):
            blocks = mic._read(i, min(i + step, len(mic)), range(len(tracks)))
            for track, block in zip(tracks, blocks):
                track.offset, track.block = i, block
                track.power += _energy(block)
                if frame:
                    track.rms[i // frame:(i + len(block)) // frame] = frame_rms(block, frame)
        for track in tracks:
            track.power /= max(1, len(track))
        return tracks


def read_channels(path):
    """Прочитать запись Meeting Hub: (вы, собеседники) как float32 16 кГц."""
    mic = WavChannel(path, 0)
    return mic.as_array(), WavChannel(path, 1).as_array() if mic.channels > 1 else np.empty(0, dtype=np.float32)


def frame_rms(block, frame):
    n = len(block) // frame
    return np.sqrt((block[:n * frame].reshape(n, frame) ** 2).mean(axis=1))


def _energy(block):
    # Суммируем в float64 без копии всего звука в двойной точности.
    return float(np.einsum("i,i->", block, block, dtype=np.float64))


def is_silent(samples):
    return not len(samples) or _energy(samples) / len(samples) < SILENCE_RMS ** 2


# ---------------------------------------------------------------------------
# Склейка и текст
# ---------------------------------------------------------------------------
def merge(mine, theirs):
    """Объединить сегменты двух каналов в один разговор по времени."""
    out = [dict(s, speaker=SPEAKERS[0]) for s in mine] + [dict(s, speaker=SPEAKERS[1]) for s in theirs]
    out.sort(key=lambda s: (s["start"], s["end"]))
    # Соседние реплики одного говорящего с паузой меньше 1,5 с склеиваем в одну.
    merged = []
    for s in out:
        if merged and merged[-1]["speaker"] == s["speaker"] and s["start"] - merged[-1]["end"] < 1.5 \
                and len(merged[-1]["text"]) + len(s["text"]) <= MAX_TURN_CHARS:
            merged[-1]["end"] = max(merged[-1]["end"], s["end"])
            merged[-1]["text"] = (merged[-1]["text"] + " " + s["text"]).strip()
            if merged[-1].get("word_starts") and s.get("word_starts"):
                merged[-1]["word_starts"] = merged[-1]["word_starts"] + s["word_starts"]
            else:
                merged[-1].pop("word_starts", None)
        else:
            merged.append(dict(s))
    return merged


def stamp(sec):
    sec = int(sec)
    return f"{sec // 3600:02d}:{sec % 3600 // 60:02d}:{sec % 60:02d}"


def format_text(segments, title=""):
    lines = [title, ""] if title else []
    for s in segments:
        lines.append(f"[{stamp(s['start'])}] {s['speaker']}: {s['text']}")
    return "\n".join(lines).strip() + "\n"


def output_paths(wav):
    wav = Path(wav)
    return wav.with_suffix(".txt"), wav.with_name(wav.stem + ".transcript.json")


def has_transcript(wav):
    txt, js = output_paths(wav)
    return txt.exists() and js.exists()


# ---------------------------------------------------------------------------
# Движки
# ---------------------------------------------------------------------------
class LocalWhisper:
    """faster-whisper на процессоре. Модель скачивается один раз в папку models."""

    name = "local"

    def __init__(self, model_dir, size=DEFAULT_MODEL, threads=2, *, dictating=False):
        self.model_dir = Path(model_dir)
        self.size = size
        self.threads = threads
        self.dictating = dictating
        self.model = None

    @staticmethod
    def available():
        # Эту проверку вызывает и интерфейс, даже когда очередь пуста. Загружать
        # CTranslate2 и остальные зависимости нужно только в рабочем потоке.
        try:
            if importlib.util.find_spec("faster_whisper") is not None:
                return True, ""
        except (ImportError, ValueError) as e:
            return False, f"модуль расшифровки не установлен ({type(e).__name__}: {e})"
        return False, "модуль расшифровки не установлен (faster_whisper)"

    def model_present(self):
        return any(self.model_dir.glob(f"models--Systran--faster-whisper-{self.size}/snapshots/*/model.bin"))

    def downloaded_mb(self):
        """Сколько уже скачано (для индикатора при первой загрузке модели)."""
        root = self.model_dir / f"models--Systran--faster-whisper-{self.size}"
        try:
            return sum(f.stat().st_size for f in root.rglob("*") if f.is_file()) / (1024 * 1024)
        except OSError:
            return 0.0

    def load(self):
        if self.model is not None:
            return
        try:
            from faster_whisper import WhisperModel
        except Exception as e:
            raise TranscriptionError(f"не удалось загрузить модуль расшифровки ({type(e).__name__}: {e})") from e
        self.model_dir.mkdir(parents=True, exist_ok=True)
        try:
            self.model = WhisperModel(self.size, device="cpu", compute_type="int8",
                                      cpu_threads=self.threads, num_workers=1,
                                      download_root=str(self.model_dir))
        except Exception as e:
            raise TranscriptionError(
                f"не удалось загрузить модель «{self.size}»: {type(e).__name__}: {e}. "
                "Нужен интернет при первом запуске (модель скачивается один раз с huggingface.co). "
                "Если сеть закрыта, модель можно положить вручную в папку " + str(self.model_dir)) from e

    def transcribe(self, samples, language="ru", should_stop=None):
        """Вернуть сегменты [{'start','end','text'}]. should_stop() вызывается между сегментами."""
        self.load()
        segments, _info = self.model.transcribe(
            samples, language=language or None, beam_size=1, vad_filter=not self.dictating,
            word_timestamps=self.dictating,
            vad_parameters={"min_silence_duration_ms": 700}, condition_on_previous_text=False)
        out = []
        for seg in segments:          # генератор: следующий сегмент считается только по запросу
            if should_stop is not None:
                should_stop(float(seg.end))      # позиция в секундах — для процента готовности
            text = seg.text.strip()
            if self.dictating and getattr(seg, "words", None):
                out.extend({"text": w.word.strip(), "start": float(w.start), "end": float(w.end), "word": True}
                           for w in seg.words if w.word.strip())
                continue
            if text:
                out.append({"start": round(float(seg.start), 2), "end": round(float(seg.end), 2), "text": text})
        return out


# ---------------------------------------------------------------------------
# Расшифровка одного файла
# ---------------------------------------------------------------------------
def transcribe_file(wav, engine, language="ru", should_stop=None, progress=None, title=""):
    """Расшифровать запись, записать .txt и .transcript.json. Вернуть путь к .txt."""
    wav = Path(wav)
    frame = getattr(engine, "wav_frame", 0)
    tracks = WavChannel.scan(wav, should_stop, frame)
    if not any(track.power for track in tracks):
        raise TranscriptionError("В записи нет звука. Проверьте доступ к микрофону и звуку компьютера.")
    duration = len(tracks[0]) / RATE
    parts = [[], []]
    total = sum(len(track) for track in tracks if track.power >= SILENCE_RMS ** 2)
    done = 0
    started = time.time()
    for channel, samples in enumerate(tracks):
        if samples.power < SILENCE_RMS ** 2:
            continue

        def check(pos=None, base=done, n=len(samples)):
            if should_stop is not None:
                should_stop()
            if progress is not None and total and pos is not None:
                progress(min(0.99, (base + min(n, pos * RATE)) / total))
        parts[channel] = engine.transcribe(samples if frame else samples.as_array(), language, check)
        done += len(samples)
        if progress is not None and total:
            progress(min(0.99, done / total))
    segments = merge(parts[0], parts[1])
    if len(tracks) == 1:
        # Одна дорожка (загруженный файл): кто говорит, неизвестно — не выдаём всё за «Вы».
        import importer
        if importer.is_imported(wav):
            for s in segments:
                s["speaker"] = importer.SPEAKER
    txt, js = output_paths(wav)
    meta = {"file": wav.name, "engine": getattr(engine, "name", "?"), "model": getattr(engine, "size", ""),
            "language": language, "duration_sec": round(duration, 1),
            "processing_sec": round(time.time() - started, 1), "segments": segments}
    if getattr(engine, "fallback_reason", ""):
        meta["fallback_reason"] = engine.fallback_reason
    tmp = js.with_name(js.name + ".tmp")
    tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, js)
    txt.write_text(format_text(segments, title or f"Расшифровка {wav.stem}"), encoding="utf-8")
    if progress is not None:
        progress(1.0)
    return txt


# ---------------------------------------------------------------------------
# Очередь в фоне
# ---------------------------------------------------------------------------
class TranscriptionQueue:
    """Фоновая очередь расшифровки с паузой на время встречи и отменой.

    status: {путь: {'state': queued|downloading|loading|running|paused|done|error|cancelled,
                    'progress': 0..1, 'error': str, 'downloaded_mb': float}}
    """

    IDLE_SECONDS = 5 * 60

    def __init__(self, engine_factory, language="ru", on_done=None, log=None):
        self.engine_factory = engine_factory
        self.language = language
        self.on_done = on_done
        self.log = log
        self.items = queue.Queue()
        self.status = {}
        self.paused = threading.Event()
        self.stop_event = threading.Event()
        self.cancel_current = threading.Event()
        self.current = None
        self.engine = None
        self.thread = threading.Thread(target=self._run, name="transcriber", daemon=True)
        self.thread.start()

    def add(self, wav):
        key = str(wav)
        state = self.status.get(key, {}).get("state")
        if state in ("queued", "downloading", "loading", "running", "paused"):
            return False
        self.status[key] = {"state": "queued", "progress": 0.0, "error": ""}
        self.items.put(key)
        return True

    def set_paused(self, value):
        if value:
            self.paused.set()
        else:
            self.paused.clear()

    def cancel(self, wav=None):
        if wav is None or str(wav) == self.current:
            self.cancel_current.set()
        elif str(wav) in self.status and self.status[str(wav)]["state"] == "queued":
            self.status[str(wav)]["state"] = "cancelled"

    def close(self):
        self.stop_event.set()
        self.cancel_current.set()
        self.items.put(None)

    def busy(self):
        return any(s["state"] in ("queued", "downloading", "loading", "running", "paused")
                   for s in self.status.values())

    def _should_stop(self, key):
        def check(_pos=None):
            while self.paused.is_set() and not self.stop_event.is_set() and not self.cancel_current.is_set():
                self.status[key]["state"] = "paused"
                time.sleep(0.5)
            if self.cancel_current.is_set() or self.stop_event.is_set():
                raise Cancelled()
            self.status[key]["state"] = "running"
        return check

    def _prepare(self, engine, st, check):
        """Загрузить модель заранее; при первой загрузке показывать, сколько скачано."""
        load = getattr(engine, "load", None)
        if load is None or getattr(engine, "model", True) is not None:
            return
        present = getattr(engine, "model_present", lambda: True)()
        total = MODEL_MB.get(getattr(engine, "size", ""), 0)
        st["state"] = "downloading" if not present else "loading"
        st["total_mb"] = total
        done = threading.Event()

        def watch():
            while not done.wait(1.0):
                if total and hasattr(engine, "downloaded_mb"):
                    st["downloaded_mb"] = engine.downloaded_mb()
                    st["progress"] = min(0.99, st["downloaded_mb"] / total)
        if not present:
            threading.Thread(target=watch, daemon=True).start()
        try:
            load()
        finally:
            done.set()
        check()

    def _run(self):
        _lower_priority()
        while not self.stop_event.is_set():
            try:
                # Для серии записей модель загружается один раз. После простоя
                # освобождаем её в том же рабочем потоке и ждём без таймера.
                key = self.items.get(timeout=self.IDLE_SECONDS if self.engine is not None else None)
            except queue.Empty:
                self.engine = None
                continue
            if key is None or self.stop_event.is_set():
                break
            st = self.status.get(key)
            if not st or st["state"] != "queued":
                continue
            self.current = key
            self.cancel_current.clear()
            check = self._should_stop(key)
            try:
                check()                                    # ждём конца встречи до старта
                if self.engine is None:
                    st["state"] = "loading"
                    self.engine = self.engine_factory()
                self._prepare(self.engine, st, check)
                st["state"] = "running"
                st["progress"] = 0.0
                txt = transcribe_file(key, self.engine, self.language, check,
                                      lambda p: st.__setitem__("progress", p))
                st.update(state="done", progress=1.0, result=str(txt))
            except Cancelled:
                st["state"] = "cancelled"
            except Exception as e:
                st.update(state="error", error=f"{type(e).__name__}: {e}" if not isinstance(e, TranscriptionError)
                          else str(e))
                if self.log:
                    self.log.exception("Ошибка расшифровки %s", key)
            finally:
                self.current = None
            if self.on_done:
                try:
                    self.on_done(key, dict(st))
                except Exception:
                    pass


def _lower_priority():
    """Поток расшифровки — с пониженным приоритетом, чтобы не мешать работе."""
    if os.name != "nt":
        return
    try:
        import ctypes
        k = ctypes.windll.kernel32
        k.GetCurrentThread.restype = ctypes.c_void_p
        k.SetThreadPriority(ctypes.c_void_p(k.GetCurrentThread()), -1)   # THREAD_PRIORITY_BELOW_NORMAL
    except Exception:
        pass
