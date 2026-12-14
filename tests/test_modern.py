import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import modern  # noqa: E402
import theme  # noqa: E402


class ModernTests(unittest.TestCase):
    def test_rounded_corners_and_fill(self):
        rows = modern.rounded_rows(40, 30, 9, "#ffffff", "#000000", "#808080")
        self.assertEqual(rows[0][0], "#808080")              # угол — цвет фона
        self.assertEqual(rows[15][20], "#ffffff")            # середина — заливка
        self.assertNotEqual(rows[15][0], "#808080")          # край — рамка
        self.assertEqual((len(rows), len(rows[0])), (30, 40))

    def test_check_has_mark(self):
        rows = modern.check_rows(18, True, "#3b5bdb", "#3b5bdb", "#e8ecf2", "#ffffff")
        self.assertTrue(any(c == "#ffffff" for row in rows for c in row))
        plain = modern.check_rows(18, False, "#ffffff", "#888888", "#e8ecf2", "#3b5bdb")
        self.assertFalse(any(c == "#3b5bdb" for row in plain for c in row))

    def test_all_flat_themes_build_rows(self):
        for name, p in theme.THEMES.items():
            if p["relief"] != "flat":
                continue
            rows = modern.thumb_rows(14, 28, 4, p["border"], p["bg"])
            self.assertEqual(len(rows[0]), 14)
            self.assertEqual(rows[5][0], p["bg"])
            self.assertIn("{", modern.to_data(modern.underline_tab_rows(10, 8, p["bg"], p["border"], p["accent"])))

    @unittest.skipUnless(sys.platform == "win32", "требуется окно Tk")
    def test_preview_keeps_and_reuses_images(self):
        import gc
        import tkinter as tk
        from tkinter import ttk

        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        st = ttk.Style(root)
        initial = set(root.image_names())
        self.assertTrue(theme.apply(root, "light")["modern"])
        light = set(root.image_names()) - initial
        self.assertTrue(light)
        buttons = st.layout("Accent.TButton")
        self.assertTrue(theme.apply(root, "pixel")["modern"])
        self.assertNotEqual(st.layout("Accent.TButton"), buttons)
        theme.apply(root, "win95")
        gc.collect()
        images = set(root.image_names())
        self.assertTrue(light <= images)
        self.assertTrue(theme.apply(root, "light")["modern"])
        self.assertEqual(st.layout("Accent.TButton"), buttons)
        self.assertEqual(set(root.image_names()), images)
        root.update_idletasks()

    def test_originals_taken_before_any_change(self):
        class FakeStyle:
            def __init__(self):
                self.layouts = {"TButton": ["orig-button"]}

            def layout(self, name, spec=None):
                if spec is None:
                    return self.layouts.get(name, self.layouts["TButton"])   # как в Tk: без своей — от TButton
                self.layouts[name] = spec
        st = FakeStyle()
        modern._ORIG.clear()
        modern.reset(st)
        st.layout("TButton", ["modern"])
        st.layout("Accent.TButton", ["modern-accent"])
        modern.reset(st)                                # смена темы на Windows 95
        self.assertEqual(st.layouts["Accent.TButton"], ["orig-button"])
        self.assertEqual(st.layouts["TButton"], ["orig-button"])
        modern._ORIG.clear()

    def test_retro_themes_untouched(self):
        class Boom:
            def __getattr__(self, _n):
                raise AssertionError("не должно вызываться")
        self.assertEqual(modern.install(Boom(), Boom(), {"relief": "win95"}), [])


if __name__ == "__main__":
    unittest.main()
