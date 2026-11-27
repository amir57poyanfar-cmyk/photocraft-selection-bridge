"""Headless UI-helper tests: no Tk window is ever created."""

from __future__ import annotations

import unittest
from types import SimpleNamespace

import ui
from config import FIT_ASPECT, FIT_EXACT
from patch_manager import PatchManager
from photocraft_client import Selection


class TestNeonHelpers(unittest.TestCase):
    def test_neon_at_is_deterministic(self):
        self.assertEqual(ui.neon_at(0.0), ui.NEON_CYAN)
        self.assertEqual(ui.neon_at(1.0), ui.NEON_CYAN)
        # 0.5 is halfway through the cyan->violet stop, not the violet stop itself.
        self.assertEqual(ui.neon_at(1 / 3), ui.NEON_VIOLET)

    def test_ease_out(self):
        self.assertEqual(ui.ease_out(0), 0)
        self.assertEqual(ui.ease_out(1), 1)
        self.assertGreater(ui.ease_out(0.5), 0.5)

    def test_palette(self):
        self.assertEqual(ui.BG, "#0D0F17")
        self.assertEqual(ui.ACCENT, "#00F5D4")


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
