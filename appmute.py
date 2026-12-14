# -*- coding: utf-8 -*-
"""Заглушить звуки отдельных программ на время записи (мессенджеры, почта и т. п.).

Windows ведёт громкость каждой программы отдельно («микшер громкости»). Пока идёт запись, программа выключает звук
у программ из списка: их «дзынь» не слышно и в записи. Звук самой встречи (браузер, Teams, Zoom) не трогается.
Новые звуковые сеансы появляются, когда программа что-то проиграла, поэтому список проверяется каждые пару секунд.
После записи звук возвращается. Идентификаторы заглушённых сеансов сохраняются в файл: после сбоя звук вернётся при
следующем запуске. Работает через системный интерфейс аудиосеансов (Core Audio); при любой ошибке молча ничего не делает.
"""
import ctypes
import hashlib
import json
import os
import threading
from pathlib import Path

DEFAULT_LIST = "telegram.exe, whatsapp.exe, viber.exe, outlook.exe, olk.exe, thunderbird.exe, max.exe"
# Для режима «всё, кроме…»: звук встречи идёт через эти программы, их не глушим никогда.
SAFE = {"chrome.exe", "msedge.exe", "firefox.exe", "browser.exe", "opera.exe", "brave.exe", "vivaldi.exe",
        "yandex.exe", "teams.exe", "ms-teams.exe", "zoom.exe", "webex.exe", "ciscowebex.exe", "atmgr.exe",
        "skype.exe", "meetinghub.exe", "audiodg.exe", "python.exe", "pythonw.exe"}
PASS_SEC = 1.5


def supported():
    return os.name == "nt"


def parse_names(text):
    out = []
    for part in str(text or "").replace(";", ",").replace("\n", ",").split(","):
        n = part.strip().lower()
        if n and n not in out:
            out.append(n if "." in n else n + ".exe")
    return out


def should_mute(proc, names, all_mode=False, keep=()):
    """Глушить ли программу proc (имя процесса). keep — программа текущей встречи, её не трогаем никогда."""
    proc = (proc or "").lower()
    if not proc or proc in {k.lower() for k in keep if k}:
        return False
    if all_mode:
        return proc not in SAFE
    return proc in set(names)


# ---------------------------------------------------------------------------
# Core Audio через ctypes
# ---------------------------------------------------------------------------
class GUID(ctypes.Structure):
    _fields_ = [("a", ctypes.c_ulong), ("b", ctypes.c_ushort), ("c", ctypes.c_ushort), ("d", ctypes.c_ubyte * 8)]


def _guid(text):
    p = text.split("-")
    return GUID(int(p[0], 16), int(p[1], 16), int(p[2], 16), (ctypes.c_ubyte * 8)(*bytes.fromhex(p[3] + p[4])))


def _call(obj, index, argtypes, *args):
    vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    fn = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *argtypes)(vtbl[index])
    hr = fn(obj, *args)
    if hr < 0:
        raise OSError("COM 0x%08x" % (hr & 0xFFFFFFFF))
    return hr


def _release(obj):
    try:
        if obj:
            _call(obj, 2, ())
    except OSError:
        pass


def _proc_name(pid):
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    handle = kernel32.OpenProcess(0x1000, False, pid)
    if not handle:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(len(buf))
        if kernel32.QueryFullProcessImageNameW(wintypes.HANDLE(handle), 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value).lower()
    finally:
        kernel32.CloseHandle(wintypes.HANDLE(handle))
    return ""


def _identifier(obj, index):
    """Идентификаторы Core Audio могут содержать путь к программе. На диск пишем только хеш."""
    ptr = ctypes.c_void_p()
    _call(obj, index, (ctypes.POINTER(ctypes.c_void_p),), ctypes.byref(ptr))
    if not ptr:
        raise OSError("Нет идентификатора аудиосеанса")
    try:
        return hashlib.sha256(ctypes.wstring_at(ptr).encode("utf-8")).hexdigest()
    finally:
        ctypes.windll.ole32.CoTaskMemFree(ptr)


def _each_session(visit):
    """После смены устройства вернуть звук и на прежнем выходе. Глушим только на основном."""
    void = ctypes.c_void_p
    pvoid = ctypes.POINTER(void)
    ole32 = ctypes.windll.ole32
    initialized = ole32.CoInitializeEx(None, 0) >= 0
    clsid, iid_enum = _guid("BCDE0395-E52F-467C-8E3D-C4579291692E"), _guid("A95664D2-9614-4F35-A746-DE8DB63617E6")
    enumerator, default, outputs = void(), void(), void()
    try:
        hr = ole32.CoCreateInstance(ctypes.byref(clsid), None, 23, ctypes.byref(iid_enum), ctypes.byref(enumerator))
        if hr < 0:
            raise OSError("CoCreateInstance 0x%08x" % (hr & 0xFFFFFFFF))
        _call(enumerator, 4, (ctypes.c_int, ctypes.c_int, pvoid), 0, 1, ctypes.byref(default))
        primary = _identifier(default, 5)       # IMMDevice::GetId
        _call(enumerator, 3, (ctypes.c_int, ctypes.c_ulong, pvoid), 0, 1, ctypes.byref(outputs))
        count = ctypes.c_uint()
        _call(outputs, 3, (ctypes.POINTER(ctypes.c_uint),), ctypes.byref(count))
        for i in range(count.value):
            device = void()
            try:
                _call(outputs, 4, (ctypes.c_uint, pvoid), i, ctypes.byref(device))
                endpoint = _identifier(device, 5)
                _device_sessions(device, endpoint, endpoint == primary, visit)
            except OSError:                     # одна гарнитура пропала — остальные проверяем
                continue
            finally:
                _release(device)
    finally:
        _release(outputs)
        _release(default)
        _release(enumerator)
        if initialized:
            ole32.CoUninitialize()


def _device_sessions(device, endpoint, primary, visit):
    c_void, c_int, c_ulong = ctypes.c_void_p, ctypes.c_int, ctypes.c_ulong
    iid_mgr, iid_ctl2 = _guid("77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F"), _guid("BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D")
    iid_vol = _guid("87CE5498-68D6-44E5-9215-6DA47EF883D8")
    pguid = ctypes.POINTER(GUID)
    pvoid = ctypes.POINTER(c_void)
    mgr, sessions = c_void(), c_void()
    try:
        _call(device, 3, (pguid, c_ulong, c_void, pvoid), ctypes.byref(iid_mgr), 23, None, ctypes.byref(mgr))
        _call(mgr, 5, (pvoid,), ctypes.byref(sessions))                                  # GetSessionEnumerator
        count = c_int()
        _call(sessions, 3, (ctypes.POINTER(c_int),), ctypes.byref(count))
        for i in range(count.value):
            ctl, ctl2, vol = c_void(), c_void(), c_void()
            try:
                _call(sessions, 4, (c_int, pvoid), i, ctypes.byref(ctl))
                _call(ctl, 0, (pguid, pvoid), ctypes.byref(iid_ctl2), ctypes.byref(ctl2))
                _call(ctl, 0, (pguid, pvoid), ctypes.byref(iid_vol), ctypes.byref(vol))
                if _call(ctl2, 15, ()) == 0:                                              # системные звуки Windows
                    continue
                pid = c_ulong()
                _call(ctl2, 14, (ctypes.POINTER(c_ulong),), ctypes.byref(pid))
                # IAudioSessionControl2: постоянная группа и конкретный экземпляр сеанса.
                vol.primary = primary
                vol.session = endpoint + ":" + _identifier(ctl2, 12)
                vol.instance = _identifier(ctl2, 13)
                visit(pid.value, _proc_name(pid.value) if pid.value else "", vol)
            except OSError:
                continue
            finally:
                _release(vol)
                _release(ctl2)
                _release(ctl)
    finally:
        _release(sessions)
        _release(mgr)


def _get_mute(vol):
    m = ctypes.c_int()
    _call(vol, 6, (ctypes.POINTER(ctypes.c_int),), ctypes.byref(m))
    return bool(m.value)


def _set_mute(vol, value):
    _call(vol, 5, (ctypes.c_int, ctypes.c_void_p), 1 if value else 0, None)


_lock = threading.RLock()
_active = {}  # файл → текущая глушилка; старый поток не снимает мьют новой встречи


def _load(backup):
    try:
        rows = json.loads(backup.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    if not isinstance(rows, list):
        raise ValueError("Повреждён список аудиосеансов")
    result = []
    for row in rows:
        if isinstance(row, str):  # до 7.45.18 сохранялись только имена
            row = {"proc": row, "session": "", "changed": ["legacy"], "keep": []}
        if (not isinstance(row, dict) or not isinstance(row.get("proc"), str)
                or not isinstance(row.get("session"), str)
                or not all(isinstance(row.get(k), list) and all(isinstance(v, str) for v in row[k])
                           for k in ("changed", "keep"))):
            raise ValueError("Повреждена запись аудиосеанса")
        result.append(row)
    return result


def _save(backup, rows):
    if not rows:
        backup.unlink(missing_ok=True)
        return
    backup.parent.mkdir(parents=True, exist_ok=True)
    tmp = backup.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(rows), encoding="utf-8")
    os.replace(tmp, backup)


def _key(pid, proc, vol):
    return proc, getattr(vol, "session", proc), getattr(vol, "instance", str(pid))


def pending_names(backup):
    try:
        return sorted({row["proc"] for row in _load(Path(backup))})
    except (ValueError, OSError):
        return ["не удалось прочитать список программ"]


class AppMuter:
    """Во время записи периодически глушит программы из списка; stop() возвращает звук."""

    def __init__(self, backup, names, all_mode=False, keep=(), log=None):
        self.backup, self.names, self.all_mode = Path(backup), list(names), bool(all_mode)
        self.keep, self.log = tuple(keep), log
        self.running = False
        self.muted = {}
        self._stop = threading.Event()
        self._thread = None
        self._warned = False

    def _warn(self, e):
        if not self._warned and self.log:
            self._warned = True
            self.log.warning("Звуки программ не заглушены: %s", e)

    def mute_pass(self):
        try:
            with _lock:
                if self._stop.is_set():
                    return
                if self.running:
                    _active[self.backup] = self
                self._mute_pass()
        except Exception as e:                       # noqa: BLE001 — любая ошибка Windows не должна мешать записи
            self._warn(e)

    def _mute_pass(self):
        rows = _load(self.backup)
        groups = {(r["proc"], r["session"]): r for r in rows}
        targets, muted = set(), {}

        def inspect(pid, proc, vol):
            if not getattr(vol, "primary", True) or not should_mute(proc, self.names, self.all_mode, self.keep):
                return
            key = _key(pid, proc, vol)
            if _get_mute(vol):
                muted.setdefault(key[:2], []).append(key[2])
            else:
                targets.add(key)

        _each_session(inspect)
        if not targets:
            return
        for proc, session, instance in targets:
            group = (proc, session)
            if group not in groups:
                row = {"proc": proc, "session": session, "changed": [], "keep": muted.get(group, [])}
                groups[group] = row
                rows.append(row)
            row = groups[group]
            if instance not in row["changed"]:
                row["changed"].append(instance)
            if instance in row["keep"]:
                row["keep"].remove(instance)
        _save(self.backup, rows)  # без надёжной копии не меняем микшер

        def visit(pid, proc, vol):
            if not self._stop.is_set() and _key(pid, proc, vol) in targets and not _get_mute(vol):
                _set_mute(vol, True)
                self.muted[pid] = proc

        _each_session(visit)

    def _loop(self):
        while not self._stop.is_set():
            self.mute_pass()
            self._stop.wait(PASS_SEC)
        self.unmute()

    def start(self):
        if self.running or not supported():
            return self
        self.running = True
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="app-mute", daemon=True)
        self._thread.start()
        return self

    def unmute(self):
        with _lock:
            if _active.get(self.backup) is self:
                del _active[self.backup]
            restore_backup(self.backup, self.log)
            self.muted.clear()

    def stop(self, wait=True):
        self.running = False
        self._stop.set()
        if wait and self._thread is not None:
            self._thread.join(timeout=6)

    @property
    def stopping(self):
        return self._thread is not None and self._thread.is_alive()


def restore_backup(backup, log=None):
    """Повторяем только неподтверждённые операции, в том числе после перезапуска."""
    backup = Path(backup)
    try:
        with _lock:
            if backup in _active or not backup.exists():
                return 0
            return _restore(backup, _load(backup))
    except Exception as e:                           # noqa: BLE001
        if log:
            log.warning("Звук программ не возвращён: %s", e)
        return 0


def _restore(backup, rows):
    current = {}

    def inspect(pid, proc, vol):
        key = _key(pid, proc, vol)
        current.setdefault(key[:2], []).append(key)
        if getattr(vol, "primary", True):
            current.setdefault((proc, ""), []).append(key)

    _each_session(inspect)
    targets = {}
    for row in rows:
        candidates = current.get((row["proc"], row["session"]), [])
        exact = [key for key in candidates if key[2] in row["changed"]]
        for key in exact:
            targets[key] = (row, key[2])
        # Windows переносит mute на следующий экземпляр. Выбираем его только
        # при однозначном соответствии, без заглушённых пользователем соседей.
        if not exact and len(candidates) == 1 and not row["keep"] and len(row["changed"]) == 1:
            targets[candidates[0]] = (row, row["changed"][0])

    confirmed = set()

    def restore(pid, proc, vol):
        key = _key(pid, proc, vol)
        if key not in targets:
            return
        row, instance = targets[key]
        if _get_mute(vol):
            _set_mute(vol, False)
        if not _get_mute(vol):
            row["changed"].remove(instance)
            row["keep"].append(key[2])
            confirmed.add(key)

    if targets:
        _each_session(restore)
    if confirmed:
        _save(backup, [r for r in rows if r["changed"]])
    return len(confirmed)
