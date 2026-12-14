# -*- coding: utf-8 -*-
"""Прослушивание записи внутри программы: пауза, перемотка, переход к реплике.

Запись — стерео (слева вы, справа собеседники); для PortAudio (PyAudioWPatch)
каналы сводятся в один, чтобы обе стороны разговора звучали в обоих ушах.
"""
import threading
import wave
from pathlib import Path

import numpy as np

SPEEDS = (0.5, 0.75, 1.0, 1.25, 1.5, 1.75, 2.0)


class PlayerError(Exception):
    pass


def load_mono(path, start=0, frames=None):
    """Прочитать участок WAV с указанного отсчёта и свести в моно int16."""
    with wave.open(str(path), "rb") as w:
        rate, ch, width = w.getframerate(), w.getnchannels(), w.getsampwidth()
        if width != 2:
            raise PlayerError(f"неподдерживаемый формат ({width * 8} бит)")
        w.setpos(start)
        data = np.frombuffer(w.readframes(w.getnframes() if frames is None else frames), dtype="<i2")
    if ch > 1:
        data = data.reshape(-1, ch).sum(axis=1, dtype=np.int32)
        peak = int(np.abs(data).max()) if len(data) else 0
        if peak > 32767:                              # без перегруза при громких обоих каналах
            data = data * (32767 / peak)
        data = data.astype(np.int16)
    return np.ascontiguousarray(data), rate


class PortAudioOut:
    """Вывод через PortAudio. Перебирает устройства и форматы: не все динамики принимают 16 кГц моно."""

    name = "PortAudio"

    def __init__(self):
        try:
            import pyaudiowpatch as pyaudio
        except ImportError:
            try:
                import pyaudio  # type: ignore
            except ImportError as e:
                raise PlayerError("нет модуля вывода звука (PyAudioWPatch)") from e
        self.pa = pyaudio
        self.p = pyaudio.PyAudio()
        self.stream = None
        self.config = None

    def candidates(self, rate):
        """(индекс устройства, частота, каналы) — сначала устройство по умолчанию в его родном формате."""
        out, seen = [], set()
        devices = []
        try:
            devices.append(self.p.get_default_output_device_info())
        except Exception:
            pass
        for api in ("paWASAPI", "paMME", "paDirectSound"):
            try:
                info = self.p.get_host_api_info_by_type(getattr(self.pa, api))
                if info.get("defaultOutputDevice", -1) >= 0:
                    devices.append(self.p.get_device_info_by_index(info["defaultOutputDevice"]))
            except Exception:
                pass
        for dev in devices:
            idx = dev["index"]
            native = int(dev.get("defaultSampleRate") or 48000)
            chans = max(1, min(2, int(dev.get("maxOutputChannels") or 2)))
            for r, c in ((native, chans), (native, 2), (48000, 2), (44100, 2), (rate, 1), (rate, 2)):
                key = (idx, r, c)
                if key not in seen:
                    seen.add(key)
                    out.append(key)
        return out

    def start(self, rate, pull, player=None):
        self.stop()
        errors = []
        for idx, r, c in self.candidates(rate):
            def cb(_in, frames, _time, _status, r=r, c=c):
                data, more = player.pull_converted(frames, r, c) if player is not None else pull(frames)
                return data, (self.pa.paContinue if more else self.pa.paComplete)
            try:
                self.stream = self.p.open(format=self.pa.paInt16, channels=c, rate=r, output=True,
                                          output_device_index=idx, frames_per_buffer=1024, stream_callback=cb)
                self.stream.start_stream()
                self.config = (idx, r, c)
                return
            except Exception as e:
                self.stream = None
                errors.append(f"{r} Гц/{c} к: {e}")
        raise PlayerError("динамики не открылись (" + "; ".join(errors[:3]) + ")")

    def stop(self):
        if self.stream is not None:
            s, self.stream = self.stream, None
            try:
                s.stop_stream()
                s.close()
            except Exception:
                pass

    def close(self):
        self.stop()
        try:
            self.p.terminate()
        except Exception:
            pass


class WindowsOut:
    """Запасной вывод Windows: MCI играет прямо из файла, в том числе с середины.
    winsound не поддерживает асинхронное воспроизведение из памяти."""

    name = "Windows"

    def __init__(self):
        import ctypes
        self.winmm = ctypes.windll.winmm
        self.reply = ctypes.create_unicode_buffer(256)
        self.alias = f"mh{id(self)}"
        self.opened = False

    def _send(self, command):
        error = self.winmm.mciSendStringW(command, self.reply, len(self.reply), None)
        if error:
            self.winmm.mciGetErrorStringW(error, self.reply, len(self.reply))
            raise PlayerError(f"Windows ({error}): {self.reply.value}")
        return self.reply.value

    def start(self, rate, pull, player=None):
        self.stop()
        self.rate = rate
        # У waveaudio нет команды speed. DirectShow принимает позиции в миллисекундах.
        driver = "waveaudio" if player.speed == 1 else "mpegvideo"
        self._send(f'open "{player.path}" type {driver} alias {self.alias}')
        self.opened = True
        try:
            self._send(f"set {self.alias} time format milliseconds")
            if player.speed != 1:
                self._send(f"set {self.alias} speed {round(player.speed * 1000)}")
            self._send(f"play {self.alias} from {round(player.pos * 1000 / rate)}")
        except PlayerError:
            self.stop()
            raise

    def seek(self, pos):
        self._send(f"stop {self.alias}")
        self._send(f"play {self.alias} from {round(pos * 1000 / self.rate)}")

    def current_pos(self):
        return round(int(self._send(f"status {self.alias} position")) * self.rate / 1000)

    def stop(self):
        if self.opened:
            self.winmm.mciSendStringW(f"close {self.alias}", None, 0, None)
            self.opened = False

    def close(self):
        self.stop()


def default_backends():
    """Сначала PortAudio (точная позиция), если не вышло — системный вывод Windows."""
    return [PortAudioOut, WindowsOut]


class _Tempo:
    """Меняем темп речи без изменения высоты голоса (WSOLA).
    Каждые 20 мс склеиваем похожие участки волны; храним только стык и остаток блока."""

    def __init__(self, rate, speed, origin):
        self.speed, self.origin = speed, origin
        self.hop = max(1, round(rate * .020))
        self.fade = np.linspace(0, 1, max(1, round(rate * .010)), dtype=np.float32)
        self.radius = round(rate * .007)
        self.tail = None
        self.offset = 0
        self.ready = np.empty(0, dtype=np.int16)

    def _grain(self, read, target):
        overlap = len(self.fade)
        radius = min(target, self.radius) if self.tail is not None else 0
        length = self.hop + overlap + 2 * radius
        data = read(target - radius, length).astype(np.float32)
        if len(data) < length:
            data = np.pad(data, (0, length - len(data)))
        if self.tail is not None:
            # Ищем максимум нормированной корреляции вблизи расчётного времени.
            region = data[:2 * radius + overlap]
            power = np.cumsum(np.r_[0., region * region], dtype=np.float64)
            scores = np.correlate(region, self.tail) / np.sqrt(1 + power[overlap:] - power[:-overlap])
            data = data[scores.argmax():]
            data[:overlap] = self.tail * (1 - self.fade) + data[:overlap] * self.fade
        self.tail = data[self.hop:self.hop + overlap]
        return data[:self.hop].astype(np.int16)

    def window(self, read, pos, size):
        at = (pos - self.origin) / self.speed
        self.ready = self.ready[int(at) - self.offset:]
        self.offset = int(at)
        while len(self.ready) < size:
            target = round(self.origin + (self.offset + len(self.ready)) * self.speed)
            self.ready = np.concatenate((self.ready, self._grain(read, target)))
        return self.ready, at - self.offset


class Player:
    """Состояние проигрывателя; звук выводит backend (start(rate, pull) / stop() / close())."""

    def __init__(self, backend_factory=None, backends=None):
        self.backends = list(backends or ([backend_factory] if backend_factory else default_backends()))
        self.backend = None
        self.errors = []
        self.path = None
        self.frames = 0
        self._block = np.empty(0, dtype=np.int16)
        self._start = 0
        self.rate = 16000
        self.pos = 0
        self.speed = 1.0
        self._tempo = None
        self.playing = False
        self.lock = threading.Lock()

    # --- данные
    def load(self, path):
        path = Path(path)
        if self.path == path:
            return
        self.stop()
        # При выборе позиции достаточно заголовка, даже для многочасовой записи.
        with wave.open(str(path), "rb") as w:
            if w.getsampwidth() != 2:
                raise PlayerError(f"неподдерживаемый формат ({w.getsampwidth() * 8} бит)")
            self.frames, self.rate = w.getnframes(), w.getframerate()
        self.path = path

    @property
    def duration(self):
        return self.frames / self.rate if self.rate else 0.0

    @property
    def position(self):
        cur = getattr(self.backend, "current_pos", None)
        if self.playing and cur is not None:
            try:
                self.pos = min(cur(), self.frames)
            except PlayerError as e:
                self.errors.append(str(e))
                self.playing = False
            if not self.playing or self.frames - self.pos <= self.rate / 1000:
                if self.playing:
                    self.pos = self.frames
                self.playing = False
                self.backend.stop()
        return self.pos / self.rate if self.rate else 0.0

    def seek(self, sec):
        with self.lock:
            self.pos = max(0, min(round(sec * self.rate), self.frames))
            self._tempo = None
        if self.playing and hasattr(self.backend, "seek"):
            if self.pos == self.frames:
                self.backend.stop()
                self.playing = False
            else:
                self.backend.seek(self.pos)

    def set_speed(self, speed):
        if speed not in SPEEDS:
            raise PlayerError("неподдерживаемая скорость")
        if self.speed == speed:
            return
        restart = self.playing and isinstance(self.backend, WindowsOut)
        if restart:
            self.pause()
        with self.lock:
            self.speed = speed
            self._tempo = None
        if restart:
            self.play()

    def _read(self, start, frames):
        """Небольшое окно моно вместо копии всей встречи. Между чтениями файл закрыт."""
        size = min(frames, self.frames - start)
        if size <= 0:
            return self._block[:0]
        offset = start - self._start
        if offset < 0 or offset + size > len(self._block):
            self._block, _ = load_mono(self.path, start, max(size, 2 * self.rate))
            self._start, offset = start, 0
            if len(self._block) < size:
                raise PlayerError("запись обрывается раньше указанной длительности")
        return self._block[offset:offset + size]

    def pull(self, frames):
        """Следующие frames отсчётов (байты) и есть ли продолжение. Вызывается из потока звука."""
        return self.pull_converted(frames, self.rate, 1)

    def _render(self, frames, out_rate):
        step = self.rate / out_rate
        if self.speed == 1 and self.rate == out_rate and self.pos == int(self.pos):
            return self._read(int(self.pos), frames)
        need = int(np.ceil(frames * step)) + 2
        if self.speed == 1:
            data, fraction = self._read(int(self.pos), need), self.pos - int(self.pos)
        else:
            if self._tempo is None:
                self._tempo = _Tempo(self.rate, self.speed, self.pos)
            data, fraction = self._tempo.window(self._read, self.pos, need)
        if not len(data):
            return np.zeros(frames, dtype=np.int16)
        x = fraction + np.arange(frames) * step
        return np.interp(x, np.arange(len(data)), data, right=0).astype(np.int16)

    def pull_converted(self, frames, out_rate, channels):
        """Как pull, но для устройства с другой частотой и числом каналов (простая интерполяция)."""
        with self.lock:
            # Часы, перемотка и расшифровка всегда относятся к исходному WAV.
            step = self.rate / out_rate * self.speed
            take = min(frames, int(np.ceil((self.frames - self.pos) / step)))
            try:
                mono = self._render(take, out_rate) if take else np.empty(0, dtype=np.int16)
                self.pos = min(self.frames, self.pos + take * step)
                more = self.pos < self.frames
            except (OSError, EOFError, ValueError, wave.Error, PlayerError) as e:
                # Не выпускаем ошибку чтения файла из callback PortAudio.
                self.errors.append(str(e))
                mono, more = np.empty(0, dtype=np.int16), False
            if not more:
                self.playing = False
        if len(mono) < frames:
            mono = np.pad(mono, (0, frames - len(mono)))
        if channels > 1:
            mono = np.repeat(mono, channels)
        return mono.tobytes(), more

    # --- управление
    def play(self):
        if self.path is None or not self.frames:
            raise PlayerError("нечего проигрывать")
        if self.pos >= self.frames:
            self.pos = 0
            self._tempo = None
        self.playing = True
        if self.backend is not None:
            try:
                self.backend.start(self.rate, self.pull, player=self)
                return
            except Exception as e:
                self.errors.append(f"{getattr(self.backend, 'name', '?')}: {e}")
                self._drop_backend()
        for factory in self.backends:                     # первый способ вывода, который заработает
            try:
                backend = factory()
                backend.start(self.rate, self.pull, player=self)
                self.backend = backend
                return
            except Exception as e:
                self.errors.append(f"{getattr(factory, 'name', getattr(factory, '__name__', '?'))}: {e}")
        self.playing = False
        raise PlayerError("не удалось воспроизвести звук. " + " | ".join(self.errors[-2:]))

    def _drop_backend(self):
        try:
            self.backend.close()
        except Exception:
            pass
        self.backend = None

    def pause(self):
        if self.backend is not None:
            if self.playing and hasattr(self.backend, "current_pos"):
                self.position  # сохранить позицию Windows до закрытия файла
            self.backend.stop()
        self.playing = False

    def toggle(self):
        if self.playing:
            self.pause()
        else:
            self.play()

    def stop(self):
        self.pause()
        self.pos = 0
        self._tempo = None
        self._block = np.empty(0, dtype=np.int16)

    def close(self):
        self.stop()
        if self.backend is not None:
            self.backend.close()
            self.backend = None
