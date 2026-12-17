"""Состояние отправки своего звука в настольном Яндекс Телемосте (Windows)."""
import os
import re
import time
from datetime import datetime
from pathlib import Path

# В Телемосте 3.9 микрофон остаётся занят и при выключенной передаче звука.
# В локальном журнале Core есть отдельные события своего микрофона и границ звонка.
_EVENT = re.compile(
    rb"^(\d{5}-\d{6}\.\d{3}) \[-\]\[I\] "
    rb"(?:(Core onSendAudio (?:true|false)|Core End call|AudioControllerInternal (?:start|stop)DeviceMonitoring main)"
    rb"|ConferenceSession Starting Goloom session: [^\r\n]*)\r?\n",
    re.MULTILINE,
)
_LIMIT = 256 * 1024


def _timestamp(stamp, now):
    # Локальное время YMMDD-HHMMSS.mmm, у года только последняя цифра.
    prefix = str(datetime.fromtimestamp(now).year // 10)
    return datetime.strptime(prefix + stamp.decode("ascii"), "%Y%m%d-%H%M%S.%f").timestamp()


class _CallLog:
    """Читаем ограниченный хвост один раз, затем только дописанные полные строки."""

    def __init__(self, path, since):
        self.path, self.since = path, since
        self.stat = self.session = self.state = None
        self.offset = 0

    def _changes(self):
        stat = self.path.stat()
        if self.stat is not None:
            if not os.path.samestat(stat, self.stat) or stat.st_size < self.stat.st_size:
                raise ValueError("Журнал заменён")
            if stat.st_size == self.stat.st_size:
                return ()
            if stat.st_size - self.offset > _LIMIT:
                raise ValueError("Пропущены события")
        else:
            self.offset = max(0, stat.st_size - _LIMIT)
        # Не держим файл открытым между проверками: Телемост может сменить журнал.
        with self.path.open("rb") as stream:
            if not os.path.samestat(stat, os.fstat(stream.fileno())):
                raise ValueError("Журнал заменён")
            stream.seek(self.offset)
            data = stream.read(stat.st_size - self.offset)
            if self.offset + len(data) != stat.st_size:
                raise ValueError("Журнал обрезан")
        start = data.find(b"\n") + 1 if self.stat is None and self.offset else 0
        self.offset += data.rfind(b"\n") + 1
        self.stat = stat
        return _EVENT.findall(data, start)

    def read(self):
        initial = self.stat is None
        opened = None
        for stamp, event in self._changes():
            if event.startswith(b"Core onSendAudio "):
                state = "on" if event.endswith(b"true") else "off"
                if state != self.state:
                    opened = stamp if self.session and self.state == "off" and state == "on" else None
                    self.state = state
            elif not initial:
                raise ValueError("Звонок сменился или завершён")
            elif not event:  # начало сессии, параметры комнаты не извлекаем
                # Начальное onSendAudio приходит ещё перед входом в комнату.
                if self.session:
                    self.state = None  # при пропуске конца звонка не наследуем его микрофон
                self.session, opened = stamp, None
            else:
                self.session = self.state = opened = None
        if initial and (not self.session or not self.state
                        or not 0 <= self.since - _timestamp(self.session, self.since) <= 24 * 3600):
            raise ValueError("Нет текущего звонка")
        if opened:
            # Запоздавшая запись старого события не должна снять новую паузу.
            now = time.time()
            when = _timestamp(opened, now)
            return self.state, self.since < when <= now and now - when <= 3
        return self.state, False


def wait_for_unmute(window, stop, report, since):
    """None — нет подходящего журнала, можно искать кнопку через UI Automation."""
    local = os.environ.get("LOCALAPPDATA")
    if not local or not window():
        return None
    log = _CallLog(Path(local) / "Yandex" / "Yandex.Telemost" / "log" / "telemost_core.log", since)
    previous = None
    while not stop.is_set():
        try:
            state, opened = log.read()
        except (OSError, ValueError):
            if previous is None:
                return None
            report("unknown")
            return False
        if not window():
            state = "unknown"
        elif opened and previous != "unknown":
            return not stop.is_set()
        if state != previous:
            report(state)
            previous = state
        if stop.wait(.05 if state == "off" else .2):
            break
    return False
