# -*- coding: utf-8 -*-
"""Meeting Hub — запись встречи: микрофон (вы) и системный звук (собеседники).

Устройство записи:
  * два источника читаются в отдельных потоках и складываются в очередь;
  * один поток-писатель сразу пишет их на диск в два моно-файла *.part.wav
    (заголовок WAV обновляется после каждой записи, поэтому сбой программы
    теряет не больше последних долей секунды);
  * источники выравниваются по часам: если источник молчал и не отдавал данных
    (системный звук без воспроизведения так и делает), пропуск заполняется тишиной;
  * при остановке оба файла сводятся в один стерео-WAV:
    левый канал — микрофон, правый — системный звук.

Формат 16 кГц / 16 бит: достаточно для речи и сразу подходит для распознавания.
Час встречи ≈ 230 МБ.
"""
import json
import os
import queue
import shutil
import threading
import time
import wave
from datetime import datetime
from pathlib import Path

import numpy as np
import privacy

RATE = 16000
BLOCK_SEC = 0.25
SOURCES = ("mic", "system")
SOURCE_LABELS = {"mic": "микрофон", "system": "звук компьютера"}
MIN_FREE_BYTES = 300 * 1024 * 1024
GAP_TOLERANCE_SEC = 0.3
MIC_PREROLL_SEC = 0.4        # начало слова до обнаружения голоса, только в ОЗУ при паузе до речи
MUTED_SPEECH_SEC = 0.1       # две гласные части по 50 мс; одиночного всплеска недостаточно
MAX_GAP_SEC = 12 * 3600


class RecorderError(Exception):
    pass


class ExclusiveUse:
    """Запись и восстановление одного файла не должны идти одновременно.
    В Windows именованный объект освобождается системой и при аварийном выходе.
    """
    _local = set()
    _guard = threading.Lock()

    def __init__(self, path):
        self.key = str(Path(path).resolve()).casefold()
        self.handle = None

    def acquire(self):
        if os.name == "nt":
            import ctypes
            import hashlib
            self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            create = self.kernel.CreateMutexW
            create.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
            create.restype = ctypes.c_void_p
            self.kernel.CloseHandle.argtypes = [ctypes.c_void_p]
            name = "Local\\MeetingHub-" + hashlib.sha256(self.key.encode()).hexdigest()
            ctypes.set_last_error(0)
            self.handle = create(None, False, name)
            if not self.handle:
                raise ctypes.WinError(ctypes.get_last_error())
            if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
                self.close()
                return False
        else:
            with self._guard:
                if self.key in self._local:
                    return False
                self._local.add(self.key)
                self.handle = True
        return True

    def close(self):
        if self.handle:
            if os.name == "nt":
                self.kernel.CloseHandle(self.handle)
            else:
                with self._guard:
                    self._local.discard(self.key)
            self.handle = None


def minutes_available(folder, elapsed=0, rate=RATE):
    """Оценка с запасом на сведение: две временные дорожки плюс готовый стереофайл."""
    path = Path(folder)
    free = shutil.disk_usage(path if path.is_dir() else path.parent).free
    stereo_per_sec = rate * 4
    return max(0, free - MIN_FREE_BYTES - int(elapsed * stereo_per_sec)) / (2 * stereo_per_sec * 60)


# ---------------------------------------------------------------------------
# Источники звука
# ---------------------------------------------------------------------------
class SoundcardBackend:
    """Микрофон и loopback устройства вывода через пакет soundcard (WASAPI).

    Важно для Windows: каждый поток, работающий со звуком, должен сам подключиться
    к COM (CoInitializeEx). Главный поток Tkinter работает в однопоточном режиме COM,
    поэтому потоки записи без собственной инициализации получают ошибку.
    """

    def __init__(self):
        try:
            import soundcard  # noqa: F401
        except Exception as e:  # пакет не установлен или не загрузился
            raise RecorderError(f"модуль записи не установлен ({e}). Запустите setup.bat") from e

    @staticmethod
    def thread_enter():
        if os.name != "nt":
            return False
        import ctypes
        hr = ctypes.windll.ole32.CoInitializeEx(None, 0x0)  # COINIT_MULTITHREADED
        return hr in (0, 1)   # S_OK / S_FALSE — нужно парное CoUninitialize

    @staticmethod
    def thread_exit(token):
        if token:
            import ctypes
            ctypes.windll.ole32.CoUninitialize()

    # Варианты открытия устройства: если Windows отвергает формат (например «invalid argument»),
    # пробуем следующий. Первым — то, что работало в 1.2.0.
    CONFIGS = [(48000, 1, None), (48000, 2, None), (44100, 1, None), (44100, 2, None),
               (48000, 1, 4800), (48000, 2, 4800), (16000, 1, None), (96000, 2, None)]

    def device(self, name):
        import soundcard as sc
        if name == "mic":
            return sc.default_microphone()
        speaker = sc.default_speaker()
        return sc.get_microphone(id=str(speaker.id), include_loopback=True)

    def open(self, name, rate):
        dev = self.device(name)
        errors = []
        # 1) Родной формат устройства без преобразований Windows: его WASAPI в общем режиме
        #    принимает всегда. Нужен для Windows 10, где запрос «48 кГц моно» с автоконвертацией
        #    у некоторых USB-устройств отклоняется с «invalid argument».
        for buffer_hns in (2_000_000, 0):
            try:
                rec = native_recorder(dev, buffer_hns)
                rec.__enter__()
            except Exception as e:
                errors.append(f"родной формат, буфер {buffer_hns // 10000} мс: {describe_error(e)}")
                continue
            src = _SoundcardSource(rec, getattr(dev, "name", name), rec.samplerate, rate)
            src.config = f"родной формат устройства: {rec.samplerate} Гц, каналов {len(rec.channelmap)}"
            src.tried = errors
            return src
        # 2) Запасной путь — форматы с автоконвертацией внутри Windows (так работала 1.2.0).
        for dev_rate, channels, blocksize in self.CONFIGS:
            try:
                rec = dev.recorder(samplerate=dev_rate, channels=channels, blocksize=blocksize)
                rec.__enter__()
            except Exception as e:
                errors.append(f"{dev_rate}/{channels}/{blocksize}: {describe_error(e)}")
                continue
            src = _SoundcardSource(rec, getattr(dev, "name", name), dev_rate, rate)
            src.config = f"{dev_rate} Гц, каналов {channels}, блок {blocksize or 'по умолчанию'}"
            src.tried = errors
            return src
        reasons = {e.split(": ", 1)[1] for e in errors}
        if len(reasons) == 1:   # одна и та же причина для всех форматов — формат ни при чём
            raise RecorderError(f"{getattr(dev, 'name', name)}: {reasons.pop()}")
        raise RecorderError(f"{getattr(dev, 'name', name)}: ни один формат не подошёл — " + " | ".join(errors[:3]))


def native_recorder(dev, buffer_hns=2_000_000):
    """Рекордер soundcard, инициализированный родным форматом устройства (GetMixFormat без изменений)."""
    from soundcard import mediafoundation as mf

    class NativeRecorder(mf._Recorder):
        def __init__(self, ptr, isloopback):
            self._ptr = ptr
            pp = mf._ffi.new("WAVEFORMATEXTENSIBLE**")
            hr = ptr[0][0].lpVtbl.GetMixFormat(ptr[0], pp)
            mf._com.check_error(hr)
            try:
                fmt = pp[0][0].Format
                if fmt.wBitsPerSample != 32:
                    raise RecorderError(f"родной формат {fmt.wBitsPerSample} бит не поддерживается")
                self.samplerate = int(fmt.nSamplesPerSec)
                self.channelmap = list(range(int(fmt.nChannels)))
                flags = 0x00020000 if isloopback else 0   # AUDCLNT_STREAMFLAGS_LOOPBACK
                hr = ptr[0][0].lpVtbl.Initialize(ptr[0], mf._ole32.AUDCLNT_SHAREMODE_SHARED, flags,
                                                 buffer_hns, 0, pp[0], mf._ffi.NULL)
                mf._com.check_error(hr)
            finally:
                mf._ole32.CoTaskMemFree(pp[0])
            self._idle_start_time = None

    return NativeRecorder(dev._audio_client(), getattr(dev, "isloopback", False))


class _SoundcardSource:
    def __init__(self, rec, device, dev_rate, rate):
        self.rec = rec
        self.device = device
        self.dev_rate = dev_rate
        self.rate = rate

    def read(self, frames):
        need = int(round(frames * self.dev_rate / self.rate))
        data = np.asarray(self.rec.record(numframes=need), dtype=np.float32)
        data = data.mean(axis=1) if data.ndim == 2 else data
        return resample(data, self.dev_rate, self.rate)

    def close(self):
        try:
            self.rec.__exit__(None, None, None)
        except Exception:
            pass


def resample(samples, src_rate, dst_rate):
    """Перевести блок в нужную частоту: целое отношение — усреднением, иначе — линейной интерполяцией."""
    if src_rate == dst_rate or not len(samples):
        return samples.astype(np.float32, copy=False)
    if src_rate % dst_rate == 0:
        return downsample(samples, src_rate // dst_rate)
    n = int(round(len(samples) * dst_rate / src_rate))
    x_new = np.linspace(0, len(samples) - 1, n)
    return np.interp(x_new, np.arange(len(samples)), samples).astype(np.float32)


def downsample(samples, factor):
    """Понизить частоту в целое число раз усреднением (для речи достаточно)."""
    if factor <= 1:
        return samples
    usable = len(samples) - len(samples) % factor
    return samples[:usable].reshape(-1, factor).mean(axis=1).astype(np.float32)


def describe_error(e):
    """Понятный текст ошибки soundcard/Windows."""
    text = f"{type(e).__name__}: {e}".strip()
    hints = {
        "0x800401f0": "COM не инициализирован в потоке записи",
        "0x80070490": "устройство не найдено — проверьте устройства по умолчанию в «Параметры → Звук»",
        "0x88890004": "устройство отключено или занято",
        "0x8889000a": "устройство занято другим приложением в монопольном режиме",
        "0x88890008": "формат записи не поддерживается устройством",
        "0x80070005": "доступ к микрофону запрещён — «Параметры → Конфиденциальность → Микрофон»",
    }
    low = text.lower()
    for code, hint in hints.items():
        if code in low:
            return f"{hint} ({text})"
    return text


class PortAudioBackend:
    """Запись через PyAudioWPatch (PortAudio): микрофон через WASAPI/MME/DirectSound,
    звук компьютера — WASAPI loopback. Работает в режиме обратного вызова, чтение никогда не зависает.
    """

    def __init__(self):
        try:
            import pyaudiowpatch as pyaudio
        except Exception as e:
            raise RecorderError(f"PyAudioWPatch не установлен ({e}). Запустите setup.bat") from e
        self.pyaudio = pyaudio
        self.pa = pyaudio.PyAudio()
        self.lock = threading.Lock()

    def _mic_candidates(self):
        pa, p = self.pyaudio, self.pa
        seen = set()
        for api_type, api_name in ((pa.paWASAPI, "WASAPI"), (pa.paMME, "MME"), (pa.paDirectSound, "DirectSound")):
            try:
                api = p.get_host_api_info_by_type(api_type)
                info = p.get_device_info_by_index(api["defaultInputDevice"])
            except Exception:
                continue
            if info["index"] not in seen and info.get("maxInputChannels", 0) > 0:
                seen.add(info["index"])
                yield api_name, info

    def _loopback_candidates(self):
        try:
            yield "WASAPI loopback", self.pa.get_default_wasapi_loopback()
        except Exception:
            pass

    def open(self, name, rate):
        errors = []
        cands = list(self._mic_candidates() if name == "mic" else self._loopback_candidates())
        if not cands:
            raise RecorderError("устройство по умолчанию не найдено" if name == "mic"
                                else "не найден loopback для динамиков по умолчанию")
        for api, info in cands:
            try:
                with self.lock:
                    src = _PortAudioSource(self, info, rate)
                src.config = f"PortAudio {api}: {src.dev_rate} Гц, каналов {src.channels}"
                src.tried = errors
                return src
            except Exception as e:
                errors.append(f"{api}: {describe_error(e)}")
        raise RecorderError(f"{cands[0][1].get('name', name)}: " + " | ".join(errors))

    def close(self):
        try:
            self.pa.terminate()
        except Exception:
            pass


class _PortAudioSource:
    def __init__(self, backend, info, rate):
        pa = backend.pyaudio
        self.device = info.get("name", "")
        self.channels = max(1, min(int(info.get("maxInputChannels", 1)), 2))
        self.dev_rate = int(info.get("defaultSampleRate", 48000))
        self.rate = rate
        self.q = queue.Queue(maxsize=600)

        def callback(in_data, frame_count, time_info, status):
            try:
                self.q.put_nowait(in_data)
            except queue.Full:
                pass
            return (None, pa.paContinue)

        self.stream = backend.pa.open(format=pa.paFloat32, channels=self.channels, rate=self.dev_rate,
                                      input=True, input_device_index=info["index"],
                                      frames_per_buffer=max(256, self.dev_rate // 20),
                                      stream_callback=callback)
        self.stream.start_stream()

    def read(self, frames):
        try:
            data = self.q.get(timeout=0.5)
        except queue.Empty:
            if not self.stream.is_active():
                raise RecorderError("аудиоустройство отключено")
            return None          # тишина в loopback: данных нет — заполнит выравнивание по часам
        return self._convert(data)

    def drain(self):
        """Забрать уже полученные к моменту остановки блоки, не ожидая новых."""
        for _ in range(self.q.qsize()):
            yield self._convert(self.q.get_nowait())

    def _convert(self, data):
        arr = np.frombuffer(data, dtype=np.float32)
        if self.channels > 1:
            arr = arr.reshape(-1, self.channels).mean(axis=1)
        return resample(arr, self.dev_rate, self.rate)

    def close(self):
        try:
            self.stream.stop_stream()
            self.stream.close()
        except Exception:
            pass


class AutoBackend:
    """Пробует PortAudio, затем soundcard — для каждого источника отдельно."""

    def __init__(self):
        self.backends = []
        self.init_errors = []
        for cls in (PortAudioBackend, SoundcardBackend):
            try:
                self.backends.append(cls())
            except RecorderError as e:
                self.init_errors.append(str(e))
        if not self.backends:
            raise RecorderError("; ".join(self.init_errors))

    def thread_enter(self):
        return SoundcardBackend.thread_enter()

    def thread_exit(self, token):
        SoundcardBackend.thread_exit(token)

    def open(self, name, rate):
        errors = []
        for b in self.backends:
            try:
                return b.open(name, rate)
            except Exception as e:
                errors.append(f"[{type(b).__name__.replace('Backend', '')}] "
                              + (str(e) if isinstance(e, RecorderError) else describe_error(e)))
        raise RecorderError(" ; ".join(errors))

    def close(self):
        for b in self.backends:
            close = getattr(b, "close", None)
            if close:
                close()


KASPERSKY_HINT = ("Запись блокирует Kaspersky Endpoint Security (защита аудиопотока). Добавьте MeetingHub.exe "
                  "в доверенные программы Kaspersky или попросите администратора разрешить ему доступ "
                  "к микрофону и звуку. Подробности — в README.txt, раздел «Kaspersky».")


def blocker_hint():
    """Подсказка, если звук, вероятно, блокирует защитная программа, встроившаяся в наш процесс."""
    if os.name != "nt":
        return ""
    import ctypes
    try:
        get = ctypes.windll.kernel32.GetModuleHandleW
        get.restype = ctypes.c_void_p
        if get("com_antivirus.dll"):
            return KASPERSKY_HINT
    except Exception:
        pass
    return ""


def available():
    """(True, '') если запись возможна, иначе (False, причина)."""
    try:
        AutoBackend().close()
        return True, ""
    except RecorderError as e:
        return False, str(e)


# ---------------------------------------------------------------------------
# Дорожка (один моно-файл)
# ---------------------------------------------------------------------------
class _Track:
    def __init__(self, path, rate):
        self.path = Path(path)
        self.rate = rate
        self.w = wave.open(str(self.path), "wb")
        self.w.setnchannels(1)
        self.w.setsampwidth(2)
        self.w.setframerate(rate)
        self.frames = 0
        self.level = 0.0
        self.device = ""
        self.error = ""
        self.started = False
        self.ended = False
        self.disk_error = ""
        self.interruption = ""
        self.last_data = None

    def write_samples(self, samples):
        pcm = (np.clip(samples, -1.0, 1.0) * 32767.0).astype("<i2")
        self.w.writeframes(pcm.tobytes())
        self.frames += len(pcm)

    def write_silence(self, frames):
        chunk = self.rate * 10
        while frames > 0:
            n = min(frames, chunk)
            self.w.writeframes(b"\x00\x00" * n)
            self.frames += n
            frames -= n

    def close(self):
        try:
            self.w.close()
        except Exception as e:
            self.disk_error = f"ошибка закрытия дорожки: {e}"


# ---------------------------------------------------------------------------
# Запись
# ---------------------------------------------------------------------------
class MicDucker:
    """Мягко ослабить дыхание в паузах. До первой гласной сохраняем начало слова."""

    def __init__(self, rate):
        self.rate = rate
        self.pending = []
        self.buffered = self.hold = 0
        self.gain = 1.0

    def voiced(self, samples, *, strict=False):
        # У гласных есть повторяющийся период, у дыхания — обычно нет, даже
        # когда оно громкое. Короткие окна нужны и для тихой, быстрой речи.
        n = max(1, self.rate // 20)
        for i in range(0, len(samples), n):
            x = samples[i:i + n]
            if len(x) < n // 2 or np.dot(x, x) < len(x) * 0.001 ** 2:
                continue
            corr = np.correlate(x, x, "full")[len(x) - 1:]
            first = max(1, self.rate // 420)
            peaks = corr[first:self.rate // 75]
            if not len(peaks) or peaks.max() <= 0.48 * corr[0]:
                continue
            # У низкого гула от выдоха корреляция медленно убывает, у голоса
            # после провала снова вырастает почти до исходной. Громкий звук бережём.
            if not strict and corr[0] > len(x) * 0.12 ** 2:
                return True
            if strict:
                # У высокого писка повтор начинается раньше голосового диапазона.
                dip = corr[:first].argmin()
                if corr[dip] < 0 and corr[dip:first].max() > .9 * corr[0]:
                    continue
            period = first + peaks.argmax()
            if corr[:period].min() < 0.15 * corr[0] and corr[period] > 0.75 * corr[first // 4]:
                return True
        return False

    def _emit(self, active):
        t, block = self.pending.pop(0)
        self.buffered -= len(block)
        # Около −18 дБ вместо полной тишины. Быстрый подъём, плавный спад без щелчка.
        target = 1.0 if active else 0.125
        if self.gain != target:
            step = 1 / max(1, self.rate * (0.005 if active else 0.15))
            change = np.arange(1, len(block) + 1, dtype=np.float32) * step
            curve = np.minimum(target, self.gain + change) if active else np.maximum(target, self.gain - change)
            self.gain = float(curve[-1])
            block = block * curve
        elif target != 1:
            block = block * target
        return "mic", t, block

    def feed(self, t, block, opened=False):
        self.pending.append((t, block))
        self.buffered += len(block)
        if opened or self.voiced(block):
            self.hold = len(block) + int(0.22 * self.rate)
        active = self.hold > 0
        self.hold = max(0, self.hold - len(block))
        # Задерживаем последние 150 мс паузы на случай, если это начало фразы.
        # Исходные метки времени сохраняют синхронность дорожек.
        while self.pending and (active or self.buffered - len(self.pending[0][1]) >= 0.15 * self.rate):
            yield self._emit(active)

    def finish(self):
        while self.pending:
            yield self._emit(False)


class AudioRecorder:
    def __init__(self, folder, backend=None, clock=time.time, rate=RATE, block_sec=BLOCK_SEC, *,
                 soften_mic=True, auto_unmute_mic=False):
        self.folder = Path(folder)
        self.backend = backend
        self.clock = clock
        self.rate = rate
        self.block = max(1, int(rate * block_sec))
        self.running = False
        self.mic_muted = False          # «выключить мой голос в записи»: пока включено, дорожка микрофона тихая
        self.soften_mic = soften_mic
        self.auto_unmute_mic = auto_unmute_mic
        self.mic_hold = False
        self.mic_wait = None            # сигнал отмены конкретной паузы до включения во встрече
        self._mic_lock = threading.Lock()
        self._mic_pending = []
        self._muted_talk = 0
        self._mic_boundary = None
        self._mic_opened = False
        self.system_muted = False       # «не писать звук компьютера»: дорожка собеседников и системных звуков тихая
        self.muted_sec = {"mic": 0.0, "system": 0.0}
        self.muted_speech = False       # при выключенном микрофоне в записи слышна речь
        self._muted_since = {"mic": None, "system": None}
        self.t0 = None
        self.stem = ""
        self.meta = {}
        self.tracks = {}
        self._queue = queue.Queue()
        self._capture = []
        self._writer = None
        self._writer_stop = threading.Event()
        self._stop_requested = threading.Event()
        self._stopped_at = None
        self._lock = threading.Lock()

    # ---------- запуск ----------
    def start(self, meta=None):
        if self.running or self._stopped_at is not None:
            raise RecorderError("запись уже идёт")
        self.folder.mkdir(parents=True, exist_ok=True)
        free = shutil.disk_usage(self.folder).free
        if free < MIN_FREE_BYTES:
            raise RecorderError(f"мало места на диске: свободно {free // (1024 * 1024)} МБ")
        if self.backend is None:
            self.backend = AutoBackend()
        base = datetime.now().strftime("%Y%m%d_%H%M%S")
        n = 0
        while True:
            self.stem = base if not n else f"{base}_{n}"
            n += 1
            self._lease = ExclusiveUse(self.folder / (self.stem + ".wav"))
            if self._lease.acquire():
                if not any(self.folder.glob(self.stem + ".*")):
                    break
                self._lease.close()
        try:
            return self._start_tracks(meta)
        except Exception:
            self.request_stop()
            self._writer_stop.set()
            for track in self.tracks.values():
                track.close()
            self._close_backend()
            self._lease.close()
            raise

    def _start_tracks(self, meta):
        self.t0 = self.clock()
        self.tracks = {}
        for name in SOURCES:
            self.tracks[name] = _Track(self.folder / f"{self.stem}.{name}.part.wav", self.rate)
        self.meta = dict(meta or {})
        self.meta.update({"started": datetime.now().isoformat(timespec="seconds"), "rate": self.rate,
                          "channels": {"left": "микрофон (вы)", "right": "звук компьютера (собеседники)"},
                          "status": "recording"})
        self._write_meta()
        self.running = True
        self._stop_requested.clear()
        self._writer_stop.clear()
        self._writer = threading.Thread(target=self._write_loop, name="rec-writer", daemon=True)
        self._writer.start()
        self._capture = []
        for name in SOURCES:
            th = threading.Thread(target=self._capture_loop, args=(name,), name=f"rec-{name}", daemon=True)
            th.start()
            self._capture.append(th)
        return self.stem

    def _set_muted(self, name, value, now=None):
        value = bool(value)
        if value == getattr(self, name + "_muted"):
            return
        if now is None:
            now = self.clock()
        if value:
            self._muted_since[name] = now
        elif self._muted_since[name] is not None:
            self.muted_sec[name] += max(0.0, now - self._muted_since[name])
            self._muted_since[name] = None
        setattr(self, name + "_muted", value)

    def _discard_mic_pause(self):
        # При ручном включении, смене режима, обрыве источника и остановке
        # отложенный звук не должен попасть ни в WAV, ни во временную дорожку.
        for t, block in self._mic_pending:
            self._queue.put(("mic", t, np.zeros_like(block)))
        self._mic_pending.clear()
        self._muted_talk = 0

    def set_mic_muted(self, value, *, hold=False, until_meeting=False):
        """Для обеих ручных пауз голос и буфер до начала фразы отключены."""
        with self._mic_lock:
            if self.mic_wait is not None:
                self.mic_wait.set()
            self.mic_wait = threading.Event() if value and until_meeting else None
            self._switch_mic(value, hold or until_meeting)
            return self.mic_wait

    def finish_mic_wait(self, wait, *, resume=False):
        """Старое событие из окна встречи не может снять следующую ручную паузу."""
        with self._mic_lock:
            if wait is None or self.mic_wait is not wait:
                return False
            wait.set()
            self.mic_wait = None
            if resume and self.running:
                self._switch_mic(False, False)
                return True
            return False

    def _switch_mic(self, value, hold):
        if self.mic_muted == value and self.mic_hold == bool(value and hold):
            return
        self._discard_mic_pause()
        self._mic_opened = self.mic_muted and not value
        now = self.clock()
        # Не отрезать конец слова перед паузой. Если за один блок режим
        # сменился дважды, до последнего нажатия гарантируем тишину.
        self._mic_boundary = now, not self.mic_muted and self._mic_boundary is None
        self._set_muted("mic", value, now)
        self.mic_hold = bool(value and hold)
        self.muted_speech = False

    def set_auto_unmute(self, enabled):
        with self._mic_lock:
            if self.auto_unmute_mic != enabled:
                self.auto_unmute_mic = enabled
                self._discard_mic_pause()
                if self.mic_muted:
                    self._mic_boundary = self.clock(), False
                    self.muted_speech = False

    def _voice_onset(self, ducker, block):
        """Конец окна, подтвердившего речь. Щелчок быстро забываем, паузу между слогами допускаем."""
        n = max(1, self.rate // 20)
        for i in range(0, len(block), n):
            frame = block[i:i + n]
            if ducker.voiced(frame, strict=self.auto_unmute_mic):
                self._muted_talk += len(frame)
            else:
                self._muted_talk = max(0, self._muted_talk - len(frame) * .5)
            if self._muted_talk >= MUTED_SPEECH_SEC * self.rate:
                return i + len(frame)
        return 0

    def _buffer_mic(self, t, block, onset):
        """Пишем тишину до последних 400 мс. Когда голос подтверждён, возвращаем только этот отрезок."""
        self._mic_pending.append((t, block))
        excess = sum(len(x) for _, x in self._mic_pending) - round(MIC_PREROLL_SEC * self.rate)
        if onset:
            excess -= len(block) - onset
        while excess > 0:
            stamp, old = self._mic_pending[0]
            frames = min(excess, len(old))
            self._queue.put(("mic", stamp - (len(old) - frames) / self.rate, np.zeros(frames, np.float32)))
            if frames == len(old):
                self._mic_pending.pop(0)
            else:
                self._mic_pending[0] = (stamp, old[frames:])
            excess -= frames
        if onset:
            # Исходные метки времени сохраняют синхронность со звуком ПК.
            first, start = self._mic_pending[0]
            self._set_muted("mic", False, first - len(start) / self.rate)
            for stamp, samples in self._mic_pending:
                self._queue.put(("mic", stamp, samples))
            self._mic_pending.clear()
            self._mic_opened = True

    def _capture_mic(self, ducker, t, block):
        """Решение принимаем в потоке звука: даже занятый интерфейс не обрежет первую фразу."""
        with self._mic_lock:
            if self._mic_boundary is not None:
                when, was_on = self._mic_boundary
                before = min(len(block), len(block) - round((t - when) * self.rate))
                if t >= when:
                    self._mic_boundary = None
                if before > 0:
                    # Один блок может захватить обе стороны ручного переключения.
                    stamp = t - (len(block) - before) / self.rate
                    if was_on:
                        for item in ducker.feed(stamp, block[:before], not self.soften_mic):
                            self._queue.put(item)
                    else:
                        for item in ducker.finish():
                            self._queue.put(item)
                        self._queue.put(("mic", stamp, np.zeros(before, np.float32)))
                    block = block[before:]
                    if not len(block):
                        return
            if not self.mic_muted:
                for item in ducker.feed(t, block, self._mic_opened or not self.soften_mic):
                    self._queue.put(item)
                self._mic_opened = False
                return

            for item in ducker.finish():
                self._queue.put(item)
            # При отключённой автоматике достаточно одного предупреждения за паузу.
            if self.mic_hold or (not self.auto_unmute_mic and self._muted_talk >= MUTED_SPEECH_SEC * self.rate):
                self._queue.put(("mic", t, np.zeros_like(block)))
                return

            onset = self._voice_onset(ducker, block)
            if self.auto_unmute_mic:
                self._buffer_mic(t, block, onset)
            else:
                self._queue.put(("mic", t, np.zeros_like(block)))
            if onset:
                self.muted_speech = True

    def set_system_muted(self, value):
        """Звук компьютера в записи: True — тишина вместо собеседников и системных звуков."""
        self._set_muted("system", value)

    def _capture_loop(self, name):
        token = None
        enter = getattr(self.backend, "thread_enter", None)
        if enter is not None:
            try:
                token = enter()
            except Exception:
                token = None
        try:
            # После потери гарнитуры заново запрашиваем устройства по умолчанию.
            track = self.tracks[name]
            for delay in (0, 0.4, 1.0):
                if self._stop_requested.wait(delay):
                    break
                self._capture_source(name)
                if not self.running or not track.started or not track.error:
                    break
        finally:
            self.tracks[name].ended = True
            leave = getattr(self.backend, "thread_exit", None)
            if leave is not None:
                try:
                    leave(token)
                except Exception:
                    pass

    def _capture_source(self, name):
        track = self.tracks[name]
        try:
            source = self.backend.open(name, self.rate)
        except Exception as e:
            text = str(e) if isinstance(e, RecorderError) else describe_error(e)
            track.error = f"не удалось открыть {SOURCE_LABELS[name]}: {text}"
            return
        track.device = getattr(source, "device", "")
        track.started = True
        ducker = MicDucker(self.rate) if name == "mic" else None
        try:
            while self.running:
                block = source.read(self.block)
                t = self.clock()
                if not self.running:
                    break
                if block is not None and len(block):
                    track.error = ""
                    if ducker is not None:
                        self._capture_mic(ducker, t, block)
                    else:
                        self._queue.put((name, t, np.zeros_like(block) if self.system_muted else block))
        except Exception as e:
            if self.running:
                track.interruption = track.error = f"{SOURCE_LABELS[name]}: запись прервалась ({describe_error(e)})"
        finally:
            if ducker is not None:
                with self._mic_lock:
                    for item in ducker.finish():
                        self._queue.put(item)
                    self._discard_mic_pause()
            source.close()

    def _write_loop(self):
        while not (self._writer_stop.is_set() and self._queue.empty()):
            try:
                name, t, block = self._queue.get(timeout=0.2)
            except queue.Empty:
                continue
            try:
                self.write_block(name, t, block)
            except Exception as e:
                self.tracks[name].disk_error = f"ошибка записи на диск: {e}"

    def write_block(self, name, t, block):
        """Записать блок, при необходимости заполнив пропуск тишиной. t — время конца блока."""
        track = self.tracks[name]
        with self._lock:
            expected_start = int(round((t - self.t0) * self.rate)) - len(block)
            gap = expected_start - track.frames
            if gap > self.rate * GAP_TOLERANCE_SEC:
                track.write_silence(min(gap, self.rate * MAX_GAP_SEC))
            track.write_samples(block)
            rms = float(np.sqrt(np.mean(np.square(block, dtype=np.float64)))) if len(block) else 0.0
            track.level = min(1.0, rms * 6.0)
            track.last_data = t

    # ---------- состояние ----------
    def elapsed(self):
        return 0.0 if not self.running or self.t0 is None else max(0.0, self.clock() - self.t0)

    def health(self):
        """Состояние источников для интерфейса: {name: {'level', 'error', 'started'}}."""
        now = self.clock()
        out = {}
        for name, tr in self.tracks.items():
            level = tr.level if tr.last_data and now - tr.last_data < 1.5 else 0.0
            out[name] = {"level": level, "error": tr.disk_error or tr.error, "started": tr.started,
                         "ended": tr.ended, "received": tr.last_data is not None, "device": tr.device,
                         "disk_error": tr.disk_error}
        return out

    # ---------- остановка ----------
    def request_stop(self):
        """Сразу прекратить приём звука; сведение можно выполнить позже в другом потоке."""
        if self.running:
            self._stopped_at = self.clock()
            self.running = False
            self._stop_requested.set()
            if self.mic_wait is not None:
                self.finish_mic_wait(self.mic_wait)

    def stop(self, cut_at=None):
        """Остановить и сохранить запись. cut_at — время, после которого звук не нужен.

        Возвращает словарь с путём к файлу, длительностью и ошибками.
        """
        self.request_stop()
        if self._stopped_at is None:
            return None
        t_stop, self._stopped_at = self._stopped_at, None
        try:
            return self._finish(t_stop, cut_at)
        finally:
            self._close_backend()
            if self._writer is not None and self._writer.is_alive():
                # Не закрывать файл и не отдавать его восстановлению из-под зависшего писателя.
                threading.Thread(target=self._release_tracks, daemon=True).start()
            else:
                self._release_tracks()

    def _release_tracks(self):
        if self._writer is not None:
            self._writer.join()
        for tr in self.tracks.values():
            tr.close()
        self._lease.close()

    def _close_backend(self):
        close = getattr(self.backend, "close", None)
        if close is not None:
            try:
                close()
            except Exception:
                pass

    def _finish(self, t_stop, cut_at):
        for th in self._capture:
            th.join(timeout=2.0)
        self._writer_stop.set()
        if self._writer is not None:
            self._writer.join(timeout=15.0)
            if self._writer.is_alive():
                raise RecorderError("Запись на диск не завершилась. Дорожки сохранены для восстановления.")
        end = t_stop if cut_at is None else max(self.t0, min(t_stop, cut_at))
        target = max(1, int(round((end - self.t0) * self.rate)))
        with self._lock:
            for tr in self.tracks.values():
                if tr.frames < target:
                    tr.write_silence(target - tr.frames)
                tr.close()
        out = self.folder / f"{self.stem}.wav"
        if any(tr.disk_error for tr in self.tracks.values()):
            raise RecorderError("Ошибка записи на диск. Исходные дорожки сохранены.")
        errors = [tr.error or tr.interruption for tr in self.tracks.values() if tr.error or tr.interruption]
        no_audio_sources = all(tr.last_data is None for tr in self.tracks.values())
        self.meta.update({
            "ended": datetime.now().isoformat(timespec="seconds"),
            "duration_sec": round(target / self.rate, 1),
            "trimmed_sec": round(max(0.0, t_stop - end), 1),
            "file": out.name,
            "devices": {name: tr.device for name, tr in self.tracks.items()},
            "errors": errors,
            "no_audio_sources": no_audio_sources,
            "status": "failed" if no_audio_sources else ("partial" if errors else "saved"),
        })
        for name in ("mic", "system"):
            since = self._muted_since[name]
            muted = self.muted_sec[name] + (max(0.0, t_stop - since) if since else 0.0)
            if muted > 0:
                self.meta[name + "_muted_sec"] = round(muted, 1)
        merge_tracks(self.tracks["mic"].path, self.tracks["system"].path, out, target, self.rate,
                     before_publish=self._write_meta)
        _remove_tracks(tr.path for tr in self.tracks.values())
        return {"path": out, "duration": target / self.rate, "errors": errors,
                "no_audio_sources": no_audio_sources, "trimmed": max(0.0, t_stop - end)}

    @property
    def confidential(self):
        return bool(self.meta.get("confidential"))

    def set_confidential(self, value):
        """Пометить идущую запись конфиденциальной: метка сразу пишется в .json рядом с записью."""
        self.meta["confidential"] = bool(value)
        if self.running:
            self._write_meta()

    def _write_meta(self):
        path = self.folder / f"{self.stem}.json"
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(self.meta, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)


# ---------------------------------------------------------------------------
# Сведение и восстановление
# ---------------------------------------------------------------------------
def _remove_tracks(paths):
    for path in paths:
        try:
            path.unlink()
        except OSError:
            pass


def merge_tracks(mic_path, system_path, out_path, frames=None, rate=RATE, before_publish=None):
    """Свести два моно-файла в стерео (L — микрофон, R — системный звук) кусками по 10 с."""
    readers = []
    tmp = Path(str(out_path) + ".tmp")
    try:
        for path in (mic_path, system_path):
            try:
                r = wave.open(str(path), "rb")
            except FileNotFoundError:
                if frames is not None:
                    raise
                readers.append(None)  # после сбоя могла сохраниться только одна дорожка
                continue
            readers.append(r)
            if (r.getnchannels(), r.getsampwidth(), r.getframerate()) != (1, 2, rate):
                raise RecorderError("Неверный формат дорожки")
            if frames is None and Path(path).stat().st_size != 44 + r.getnframes() * 2:
                raise RecorderError("Размер сохранённой дорожки не совпадает с заголовком")
        if frames is None:
            frames = max((r.getnframes() for r in readers if r), default=0)
        if not frames:
            raise RecorderError("В дорожках нет звука для восстановления")
        with wave.open(str(tmp), "wb") as w:
            w.setparams((2, 2, rate, 0, "NONE", "not compressed"))
            chunk = rate * 10
            for done in range(0, frames, chunk):
                n = min(chunk, frames - done)
                data = np.zeros((n, 2), dtype="<i2")
                for channel, r in enumerate(readers):
                    if r is None:
                        continue
                    expected = min(n, max(0, r.getnframes() - done))
                    block = r.readframes(expected)
                    if len(block) != expected * 2:
                        raise RecorderError("Дорожка прочитана не полностью")
                    data[:expected, channel] = np.frombuffer(block, dtype="<i2")
                w.writeframes(data.tobytes())
        with wave.open(str(tmp), "rb") as check:
            if check.getnframes() != frames or tmp.stat().st_size != 44 + frames * 4:
                raise RecorderError("Не удалось проверить сведённую запись")
        if before_publish is not None:
            before_publish()
        os.replace(tmp, out_path)
        return frames
    finally:
        for r in readers:
            if r:
                r.close()
        tmp.unlink(missing_ok=True)


def recover_unfinished(folder, rate=RATE):
    """Свести записи, оставшиеся после сбоя (есть *.part.wav, нет итогового файла)."""
    folder = Path(folder)
    if not folder.exists():
        return []
    stems = sorted({p.name[:-len(suffix)] for suffix in (".mic.part.wav", ".system.part.wav")
                    for p in folder.glob("*" + suffix)})
    recovered = []
    for stem in stems:
        out = folder / f"{stem}.wav"
        mic = folder / f"{stem}.mic.part.wav"
        system = folder / f"{stem}.system.part.wav"
        lease = ExclusiveUse(out)
        if not lease.acquire():
            continue
        try:
            if out.exists():
                continue
            meta_path = out.with_suffix(".json")
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                meta = {}
            if not isinstance(meta, dict):
                continue
            def save_meta():
                with wave.open(str(out) + ".tmp", "rb") as result:
                    duration = result.getnframes() / rate
                meta.update(status="recovered", file=out.name, duration_sec=round(duration, 1),
                            note="Запись восстановлена после неожиданного закрытия программы")
                tmp = meta_path.with_suffix(".json.tmp")
                tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
                os.replace(tmp, meta_path)
            merge_tracks(mic, system, out, rate=rate, before_publish=save_meta)
            _remove_tracks((mic, system))
            recovered.append(out)
        except (OSError, ValueError, EOFError, wave.Error, RecorderError):
            continue
        finally:
            lease.close()
    return recovered


def file_signature(entry):
    """Версия документа по Path или уже полученной записи scandir."""
    try:
        st = entry.stat()
        return st.st_mtime_ns, st.st_size
    except OSError:
        return None


def display_meta(wav, cache, signature):
    """Общий кэш списка и карточки. Перед отправкой в облако описание читается заново."""
    if cache is None:
        return privacy.read_meta(wav)
    old, cached = cache.get(wav, (None, None))
    if signature and old == signature:
        return cached
    meta = privacy.read_meta(wav)
    if signature and not meta.get("metadata_error"):
        cache[wav] = (signature, meta)
    else:
        cache.pop(wav, None)
    return meta


def list_recordings(folder, *, meta_cache=None):
    """Список сохранённых записей (новые первыми) с данными из JSON рядом с файлом."""
    folder = Path(folder)
    items = []
    # В Windows scandir уже получает размер и время записи. Не открываем каждый
    # WAV и его соседей повторно, чтобы выяснить, какие документы готовы.
    try:
        with os.scandir(folder) as entries:
            files = {Path(e.path): e for e in entries}
    except FileNotFoundError:
        return items
    wavs = {p for p in files if p.suffix.lower() == ".wav" and not p.name.lower().endswith(".part.wav")}
    # Аудио удалено по сроку хранения, а расшифровка осталась — встреча остаётся в списке.
    wavs.update(p.with_suffix("").with_suffix(".wav") for p in files if p.name.lower().endswith(".transcript.json"))
    if meta_cache is not None:
        for gone in meta_cache.keys() - wavs:
            del meta_cache[gone]
    for wav in wavs:
        entry = files.get(wav.with_suffix(".json")) if meta_cache is not None else None
        meta = display_meta(wav, meta_cache, file_signature(entry) if entry else None)
        item = {**meta, "path": wav, "has_summary": wav.with_suffix(".summary.json") in files,
                "has_transcript": wav.with_suffix(".txt") in files and wav.with_suffix(".transcript.json") in files}
        try:
            item["size"] = files[wav].stat().st_size
        except (KeyError, OSError):
            item.update(size=0, audio_deleted=True)
            item.setdefault("duration_sec", 0)
        if "duration_sec" not in item:
            try:
                with wave.open(str(wav), "rb") as r:
                    item["duration_sec"] = round(r.getnframes() / r.getframerate(), 1)
            except (OSError, EOFError, wave.Error):
                item["duration_sec"] = 0
        items.append(item)
    items.sort(key=lambda m: m["path"].name, reverse=True)
    return items


def self_test(seconds=3.0, backend=None):
    """Короткая пробная запись в памяти: что слышно с каждого источника. Для кнопки «Проверить запись»."""
    backend = backend or AutoBackend()
    results = {}

    def run(name):
        token = None
        enter = getattr(backend, "thread_enter", None)
        if enter:
            try:
                token = enter()
            except Exception:
                pass
        info = {"device": "", "error": "", "seconds": 0.0, "peak": 0.0, "rms": 0.0}
        try:
            src = backend.open(name, RATE)
            info["device"] = getattr(src, "device", "")
            info["config"] = getattr(src, "config", "")
            got, sq, peak = 0, 0.0, 0.0
            deadline = time.time() + seconds
            while time.time() < deadline:
                block = src.read(int(RATE * 0.25))
                if block is None or not len(block):
                    continue
                got += len(block)
                sq += float(np.sum(np.square(block, dtype=np.float64)))
                peak = max(peak, float(np.max(np.abs(block))))
            src.close()
            info.update(seconds=got / RATE, peak=peak, rms=(sq / got) ** 0.5 if got else 0.0)
        except Exception as e:
            info["error"] = str(e) if isinstance(e, RecorderError) else describe_error(e)
        finally:
            leave = getattr(backend, "thread_exit", None)
            if leave:
                try:
                    leave(token)
                except Exception:
                    pass
        results[name] = info

    threads = [threading.Thread(target=run, args=(n,), daemon=True) for n in SOURCES]
    for th in threads:
        th.start()
    for th in threads:
        th.join(timeout=seconds + 8)
    close = getattr(backend, "close", None)
    if close is not None:
        try:
            close()
        except Exception:
            pass
    for n in SOURCES:
        results.setdefault(n, {"device": "", "error": "данных нет — во время проверки на компьютере ничего не звучало?",
                               "seconds": 0.0, "peak": 0.0, "rms": 0.0})
    return results
