"""Headless UI-helper tests: no Tk window is ever created."""

from __future__ import annotations

import unittest
from types import SimpleNamespace

import ui
from config import FIT_ASPECT, FIT_EXACT
from patch_manager import PatchManager
from photocraft_client import Selection


class TestNativePalette(unittest.TestCase):
    def test_native_gray_palette(self):
        self.assertEqual(ui.TAB_BAR, "#383838")
        self.assertEqual(ui.PANEL, "#535353")
        self.assertEqual(ui.TOOLBAR, "#4A4A4A")
        self.assertEqual(ui.FOOTER, "#474747")
        self.assertEqual(ui.OUTER, "#2B2B2B")

    def test_native_blue_accent(self):
        self.assertEqual(ui.ACCENT, "#1473E6")
        self.assertEqual(ui.ACCENT_HOVER, "#2680EB")

    def test_no_neon_helpers_remain(self):
        self.assertFalse(hasattr(ui, "neon_at"))
        self.assertFalse(hasattr(ui, "ease_out"))
        self.assertFalse(hasattr(ui, "NeonBorder"))


class TestRTLStatus(unittest.TestCase):
    def test_persian_is_rtl_dominant(self):
        self.assertTrue(ui.rtl.is_rtl_dominant("انتخاب قفل شد"))
        self.assertEqual(ui.rtl.anchor_for("انتخاب قفل شد"), "e")

    def test_english_is_left(self):
        self.assertFalse(ui.rtl.is_rtl_dominant("Selection locked"))
        self.assertEqual(ui.rtl.anchor_for("Selection locked"), "w")

    def test_logical_string_is_unchanged(self):
        text = "انتخاب 320x240"
        self.assertEqual(ui.rtl.to_visual_rtl(text), text)


class TestPasteDispatch(unittest.TestCase):
    def test_ctrl_v_keycode_dispatches_paste(self):
        calls: list[str] = []
        toolbar = SimpleNamespace(_paste_image=lambda: calls.append("paste"))
        event = SimpleNamespace(keycode=86, keysym="و")
        self.assertEqual(ui.PatchBridgeToolbar._on_ctrl_key(toolbar, event), "break")
        self.assertEqual(calls, ["paste"])

    def test_other_key_ignored(self):
        toolbar = SimpleNamespace(_paste_image=lambda: None)
        event = SimpleNamespace(keycode=67, keysym="c")
        self.assertIsNone(ui.PatchBridgeToolbar._on_ctrl_key(toolbar, event))


class TestFitToggle(unittest.TestCase):
    def test_fit_modes_match_config(self):
        source = ui.Image.new("RGB", (200, 100), (1, 2, 3))
        selection = Selection(0, 0, 50, 50)
        exact = PatchManager.fit_to_selection(source, selection, FIT_EXACT)
        aspect = PatchManager.fit_to_selection(source, selection, FIT_ASPECT)
        self.assertEqual(exact.size, (50, 50))
        self.assertEqual(aspect.size, (50, 50))
        self.assertEqual(aspect.getpixel((0, 0))[3], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
