# -*- coding: utf-8 -*-
"""Системные уведомления Windows на время встречи («Не беспокоить»).

Всплывающие уведомления других программ во время встречи мешают и попадают
на общий экран при демонстрации. На время встречи программа выключает главный
переключатель уведомлений Windows (ToastEnabled в PushNotifications) и после
встречи возвращает его как было. Исходное значение сначала сохраняется
в резервный файл рядом с настройками, поэтому после сбоя или аварийного
закрытия уведомления восстанавливаются при следующем запуске — как звуки
в winsounds.py.
"""
import json
import os
from pathlib import Path

KEY = r"Software\Microsoft\Windows\CurrentVersion\PushNotifications"
VALUE = "ToastEnabled"


def supported():
    return os.name == "nt"


def _winreg(reg):
    if reg is not None:
        return reg
    import winreg
    return winreg


def is_quiet(backup):
    return Path(backup).exists()


def enable(backup, reg=None):
    """Выключить уведомления Windows. Возвращает 1, если выключил; повторный вызов ничего не меняет."""
    backup = Path(backup)
    if backup.exists():
        return 0
    reg = _winreg(reg)
    try:
        with reg.OpenKey(reg.HKEY_CURRENT_USER, KEY) as key:
            prev, kind = reg.QueryValueEx(key, VALUE)
    except FileNotFoundError:
        prev, kind = None, reg.REG_DWORD
    if prev == 0:
        return 0
    backup.parent.mkdir(parents=True, exist_ok=True)
    tmp = backup.with_name(backup.name + ".tmp")
    tmp.write_text(json.dumps([prev, kind], ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, backup)                       # сначала резервная копия, потом отключение
    try:
        with reg.OpenKey(reg.HKEY_CURRENT_USER, KEY, 0, reg.KEY_SET_VALUE) as key:
            reg.SetValueEx(key, VALUE, 0, reg.REG_DWORD, 0)
    except OSError:
        backup.unlink(missing_ok=True)
        return 0
    return 1


def restore(backup, reg=None):
    """Вернуть уведомления Windows как были. Возвращает 1, если вернул."""
    backup = Path(backup)
    if not backup.exists():
        return 0
    reg = _winreg(reg)
    try:
        prev, kind = json.loads(backup.read_text(encoding="utf-8"))
        if not isinstance(kind, int) or prev is not None and not isinstance(prev, int):
            return 0
    except (OSError, ValueError, TypeError):
        return 0
    try:
        with reg.OpenKey(reg.HKEY_CURRENT_USER, KEY, 0, reg.KEY_SET_VALUE) as key:
            if prev is None:
                try:
                    reg.DeleteValue(key, VALUE)
                except FileNotFoundError:
                    pass
            else:
                reg.SetValueEx(key, VALUE, 0, kind, prev)
        with reg.OpenKey(reg.HKEY_CURRENT_USER, KEY) as key:
            try:
                if reg.QueryValueEx(key, VALUE) != (prev, kind):
                    return 0
            except FileNotFoundError:
                if prev is not None:
                    return 0
    except OSError:
        return 0
    try:
        backup.unlink()
    except OSError:
        pass
    return 1
