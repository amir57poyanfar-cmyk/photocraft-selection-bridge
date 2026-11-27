"""Headless tests for the native PhotoCraft sidebar panel layout and docking.

No Tk window is created: widget names are audited from the AST of ui.py and
the dock geometry is tested as a pure function.
"""

from __future__ import annotations

import ast
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import ui


UI_PATH = Path(ui.__file__).resolve()
SOURCE = UI_PATH.read_text(encoding="utf-8")


def _method_source(name: str) -> str:
    tree = ast.parse(SOURCE)
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == "PatchBridgeToolbar":
            for item in node.body:
                if isinstance(item, ast.FunctionDef) and item.name == name:
                    return ast.get_source_segment(SOURCE, item) or ""
    raise AssertionError(f"{name} not found")


class TestNativeDimensions(unittest.TestCase):
    def test_expanded_panel_is_282_by_456(self):
        self.assertEqual(ui.BAR_WIDTH, 282)
        self.assertEqual(ui.BAR_HEIGHT, 456)

    def test_collapsed_tab_is_282_by_28(self):
        self.assertEqual(ui.TAB_WIDTH, 282)
        self.assertEqual(ui.TAB_HEIGHT, 28)

    def test_no_chroma_or_neon_palette(self):
        self.assertFalse(hasattr(ui, "CHROMA"))
        self.assertFalse(hasattr(ui, "NeonBorder"))
        for color in ("#00F5D4", "#7B2CBF", "#0D0F17", "#131622"):
            self.assertNotIn(color, SOURCE)

    def test_native_palette(self):
        self.assertEqual(ui.TAB_BAR, "#383838")
        self.assertEqual(ui.PANEL, "#535353")
        self.assertEqual(ui.TOOLBAR, "#4A4A4A")
        self.assertEqual(ui.FOOTER, "#474747")
        self.assertEqual(ui.OUTER, "#2B2B2B")
        self.assertEqual(ui.ACCENT, "#1473E6")
        self.assertEqual(ui.FONT_FAMILY, "Segoe UI")


class TestSidebarDocking(unittest.TestCase):
    def test_docks_flush_in_lower_right_sidebar(self):
        rect = SimpleNamespace(left=0, top=0, right=1600, bottom=900)
        x, y = ui.sidebar_dock_position(rect)
        self.assertEqual(x, 1600 - 284)
        self.assertEqual(y, 900 - 486)
        self.assertEqual(x + ui.BAR_WIDTH, rect.right - 2)
        self.assertEqual(y + ui.BAR_HEIGHT, rect.bottom - 30)

    def test_collapsed_tab_docks_at_sidebar_bottom(self):
        rect = SimpleNamespace(left=0, top=0, right=1600, bottom=900)
        x, y = ui.sidebar_dock_position(rect, ui.TAB_WIDTH, ui.TAB_HEIGHT)
        self.assertEqual(x, 1600 - 284)
        self.assertEqual(y + ui.TAB_HEIGHT, rect.bottom - 30)

    def test_clamped_inside_small_window(self):
        rect = SimpleNamespace(left=100, top=50, right=600, bottom=650)
        x, y = ui.sidebar_dock_position(rect)
        self.assertGreaterEqual(x, rect.left)
        self.assertGreaterEqual(y, rect.top)
        self.assertLessEqual(x + ui.BAR_WIDTH, rect.right)
        self.assertLessEqual(y + ui.BAR_HEIGHT, rect.bottom)

    def test_position_uses_native_dimensions(self):
        bar = ui.PatchBridgeToolbar.__new__(ui.PatchBridgeToolbar)
        bar._destroyed = False
        bar._user_moved = False
        bar._jobs = {}
        bar.core_pid = 0
        rect = SimpleNamespace(left=0, top=0, right=1600, bottom=900)
        bar._schedule = lambda *_args: None
        with mock.patch.object(ui.winwindow, "find_pid_by_name", return_value=1), \
             mock.patch.object(ui.winwindow, "find_main_window", return_value=1), \
             mock.patch.object(ui.winwindow, "get_window_rect", return_value=rect):
            geometry: list[str] = []
            bar.geometry = lambda value: geometry.append(value)
            bar.mode = "bar"
            bar._position()
            self.assertEqual(geometry, ["282x456+1316+414"])
            bar.mode = "pill"
            bar._position()
            self.assertEqual(geometry[-1], "282x28+1316+842")

    def test_collapse_and_expand_switch_modes(self):
        bar = ui.PatchBridgeToolbar.__new__(ui.PatchBridgeToolbar)
        bar._apply_mode = lambda mode: setattr(bar, "mode", mode)
        bar._collapse()
        self.assertEqual(bar.mode, "pill")
        bar._expand()
        self.assertEqual(bar.mode, "bar")


class TestNativeLayout(unittest.TestCase):
    def test_tab_strip_has_native_controls(self):
        source = _method_source("_build_bar")
        for name in (
            'text="Patch Bridge"', "self.snap_btn", "self.collapse_btn",
            "self.menu_btn", "TAB_BAR", "TAB_TOP", 'text="≡"',
        ):
            self.assertIn(name, source)

    def test_three_sections_and_controls(self):
        source = _method_source("_build_bar")
        for name in (
            'text="Selection: None"', "self.extract_btn", "self.auto_var",
            "self.format_menu", "self.folder_btn", '"Locked Patch"',
            "self.preview", "self.coords_label", '"Replacement Input"',
            "self.drop_zone", "self.drop_label", "self.paste_btn",
            "self.status", "_separator",
        ):
            self.assertIn(name, source)

    def test_native_button_and_well_styling(self):
        source = _method_source("_build_bar")
        self.assertIn("height=96", source)          # recessed drop well
        self.assertIn("corner_radius=2", source)    # square-ish native corners
        self.assertIn("corner_radius=3", source)    # flat native buttons
        self.assertIn('text="Paste from Clipboard"', source)
        self.assertIn('text="Drop Image Here\\nor Ctrl+V / Click to Browse"', source)

    def test_collapsed_tab_has_expand_button(self):
        source = _method_source("_build_tab")
        self.assertIn('text="Patch Bridge"', source)
        self.assertIn('text="▴"', source)
        self.assertIn("self.expand_btn", source)

    def test_panel_menu_has_native_items(self):
        source = _method_source("_show_panel_menu")
        for label in (
            "Choose Default Save Folder...", "Open Save Folder in Explorer",
            "Auto-Copy on Select", "Reset Dock Position",
        ):
            self.assertIn(label, source)


if __name__ == "__main__":
    unittest.main(verbosity=2)
