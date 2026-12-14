import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import dnd  # noqa: E402


class FakeReg:
    """Минимальный двойник winreg для одного значения ToastEnabled."""
    HKEY_CURRENT_USER = "HKCU"
    KEY_SET_VALUE = 2
    REG_DWORD = 4

    class Key:
        def __init__(self, path):
            self.path = path

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def __init__(self, values):
        self.values = dict(values)      # (путь, имя) -> (значение, тип)

    def OpenKey(self, base, path, *a):
        return self.Key(path)

    def QueryValueEx(self, key, name):
        if (key.path, name) not in self.values:
            raise FileNotFoundError(name)
        return self.values[(key.path, name)]

    def SetValueEx(self, key, name, _r, kind, value):
        self.values[(key.path, name)] = (value, kind)

    def DeleteValue(self, key, name):
        self.values.pop((key.path, name), None)


K = (dnd.KEY, dnd.VALUE)


class DndTests(unittest.TestCase):
    def test_denied_restore_keeps_backup_for_retry(self):
        reg = FakeReg({})
        with tempfile.TemporaryDirectory() as d:
            backup = Path(d) / "b.json"
            dnd.enable(backup, reg)
            def denied(*args):
                raise PermissionError
            reg.DeleteValue = denied
            self.assertEqual(dnd.restore(backup, reg), 0)
            self.assertEqual(reg.values[K][0], 0)
            self.assertTrue(backup.exists())
            del reg.DeleteValue
            self.assertEqual(dnd.restore(backup, reg), 1)
            self.assertNotIn(K, reg.values)

    def test_enable_and_restore(self):
        reg = FakeReg({K: (1, 4)})
        with tempfile.TemporaryDirectory() as d:
            backup = Path(d) / "b.json"
            self.assertEqual(dnd.enable(backup, reg), 1)
            self.assertTrue(dnd.is_quiet(backup))
            self.assertEqual(reg.values[K], (0, 4))
            self.assertEqual(dnd.enable(backup, reg), 0)          # повторно — ничего не меняет
            self.assertEqual(dnd.restore(backup, reg), 1)
            self.assertFalse(dnd.is_quiet(backup))
            self.assertEqual(reg.values[K], (1, 4))

    def test_already_off_is_left_alone(self):
        reg = FakeReg({K: (0, 4)})
        with tempfile.TemporaryDirectory() as d:
            backup = Path(d) / "b.json"
            self.assertEqual(dnd.enable(backup, reg), 0)
            self.assertFalse(dnd.is_quiet(backup))                # резерв не создавался
            self.assertEqual(dnd.restore(backup, reg), 0)

    def test_missing_value_roundtrip(self):
        reg = FakeReg({})
        with tempfile.TemporaryDirectory() as d:
            backup = Path(d) / "b.json"
            self.assertEqual(dnd.enable(backup, reg), 1)
            self.assertEqual(reg.values[K], (0, 4))
            self.assertEqual(dnd.restore(backup, reg), 1)
            self.assertNotIn(K, reg.values)                       # значения не было — удалили выставленное


if __name__ == "__main__":
    unittest.main()
