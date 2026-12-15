import os
import re
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import theme  # noqa: E402

HEX = re.compile(r"^#[0-9a-f]{6}$")


def lum(c):
    r, g, b = (int(c[i:i + 2], 16) / 255 for i in (1, 3, 5))
    f = lambda v: v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b)


def contrast(a, b):
    la, lb = sorted((lum(a), lum(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


class ThemeTests(unittest.TestCase):
    def test_corner_popup_respects_taskbar_and_negative_monitor_coordinates(self):
        self.assertEqual(theme.corner_geometry((40, 0, 1920, 1000), 300, 120, 12), "300x120+1608+868")
        self.assertEqual(theme.corner_geometry((-1024, -180, 0, 500), 300, 120, 12), "300x120+-312+368")
        self.assertEqual(theme.corner_geometry((50, -640, 690, -10), 900, 920, 20), "600x590+70+-620")

    def test_all_colors_valid(self):
        for name, p in theme.THEMES.items():
            for key, val in p.items():
                if key == "pill":
                    for bg, fg in val.values():
                        self.assertRegex(bg, HEX, name); self.assertRegex(fg, HEX, name)
                elif key in ("bg", "surface", "sidebar", "text", "muted", "faint", "border", "accent", "accent_fg",
                             "accent_hover", "select", "select_fg", "hover", "card", "btn", "me", "they"):
                    self.assertRegex(val, HEX, f"{name}.{key}")
        self.assertEqual(set(theme.ORDER), set(theme.THEMES))

    def test_text_is_readable(self):
        for name, p in theme.THEMES.items():
            pairs = [("text", "bg"), ("text", "surface"), ("muted", "bg"), ("muted", "surface"),
                     ("select_fg", "select"), ("accent_fg", "accent"), ("text", "btn"), ("text", "hover"),
                     ("me", "surface"), ("they", "surface"), ("muted", "hover"), ("accent_fg", "accent_hover")]
            if name in ("office", "graphite", "light", "dark", "latte", "cappuccino"):
                pairs.append(("accent", "bg"))             # подпись выбранной вкладки
            for fg, bg in pairs:
                self.assertGreaterEqual(contrast(p[fg], p[bg]), 4.5, f"{name}: {fg} на {bg}")
            for kind, (bg, fg) in p["pill"].items():
                self.assertGreaterEqual(contrast(fg, bg), 4.5, f"{name}: метка {kind}")

    def test_sidebar_contrast(self):
        for name, p in theme.THEMES.items():
            nav = theme.sidebar_colors(p)
            for bg in (p.get("sidebar", p["bg"]), nav["hover"]):
                for fg in ("text", "muted"):
                    self.assertGreaterEqual(contrast(nav[fg], bg), 4.5, f"{name}: {fg} на панели")
            if p["relief"] == "flat":
                # Статусы плоских карточек — цветной текст без собственной подложки.
                for bg in (p["sidebar"], nav["hover"], nav["select"]):
                    for kind, (_, fg) in nav["pill"].items():
                        if bg == nav["select"] == nav["accent"]:
                            fg = nav["select_fg"]
                        self.assertGreaterEqual(contrast(fg, bg), 4.5, f"{name}: {kind} на {bg}")

    def test_light_not_glaring_dark_not_black(self):
        self.assertLess(lum(theme.THEMES["light"]["bg"]), 0.84)         # заметно мягче белого
        self.assertLess(lum(theme.THEMES["light"]["surface"]), 0.93)
        self.assertGreater(lum(theme.THEMES["dark"]["bg"]), 0.025)       # не почти чёрный
        self.assertLess(lum(theme.THEMES["cappuccino"]["bg"]), 0.045)    # кофейная, заметно темнее
        cap = theme.THEMES["cappuccino"]
        self.assertTrue(int(cap["bg"][1:3], 16) > int(cap["bg"][5:7], 16) + 20, "капучино должно быть тёплым")

    def test_mac_themes_differ_from_plain(self):
        for name in ("mac", "mac_dark"):
            p = theme.THEMES[name]
            self.assertIn("sidebar", p)
            self.assertNotEqual(p["sidebar"], p["bg"])
            self.assertEqual(p["select_fg"], "#ffffff")                  # синее выделение с белым текстом
        self.assertLess(lum(theme.THEMES["mac"]["sidebar"]), 0.75)

    def test_reading_size_from_settings(self):
        for value in (None, 0, -100, 999, "large", [], {}):
            self.assertEqual(theme.reading_size(value), theme.DEFAULT_READING_SIZE)
        for value in (10, 11, 13):
            self.assertEqual(theme.reading_size(value), value)

    def test_system_theme_follows_windows(self):
        for dark, name in ((False, "office"), (True, "graphite")):
            with self.subTest(dark=dark), patch.object(theme, "windows_dark", return_value=dark):
                for mode in ("system", "нет такой", [], None):
                    self.assertEqual(theme.resolve(mode), name)
                self.assertEqual(theme.THEMES[name]["dark"], dark)

    def test_manual_themes_do_not_depend_on_windows(self):
        with patch.object(theme, "windows_dark") as windows_dark:
            for name in theme.ORDER:
                self.assertEqual(theme.resolve(name), name)
            windows_dark.assert_not_called()


if __name__ == "__main__":
    unittest.main()
