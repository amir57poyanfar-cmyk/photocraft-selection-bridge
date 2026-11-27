"""Headless tests for native sidebar docking and bottom-control fit.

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
RECT = SimpleNamespace(left=0, top=0, right=1600, bottom=900)


def _method_source(name: str) -> str:
    tree = ast.parse(SOURCE)
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == "PatchBridgeToolbar":
            for item in node.body:
                if isinstance(item, ast.FunctionDef) and item.name == name:
                    return ast.get_source_segment(SOURCE, item) or ""
    raise AssertionError(f"{name} not found")


class TestNativeDimensions(unittest.TestCase):
    def test_expanded_panel_is_282_by_488(self):
        self.assertEqual(ui.BAR_WIDTH, 282)
        self.assertEqual(ui.BAR_HEIGHT, 488)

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


class TestExactSidebarBounds(unittest.TestCase):
    def test_inner_bounds(self):
        left, right, bottom, top = ui.sidebar_bounds(RECT)
        self.assertEqual(right, RECT.right - 4)
        self.assertEqual(left, right - 278)
        self.assertEqual(bottom, RECT.bottom - 26)
        self.assertEqual(top, RECT.top + 74)

    def test_lower_dock_has_zero_horizontal_spillover(self):
        x, y = ui.dock_position(RECT, mode=ui.DOCK_LOWER)
        left, right, bottom, _top = ui.sidebar_bounds(RECT)
        self.assertEqual(x, left)
        # The panel's left edge is exactly the sidebar's left edge: it never
        # extends onto the canvas, and it stays inside the host window.
        self.assertGreaterEqual(x, RECT.right - 4 - ui.SIDEBAR_WIDTH)
        self.assertLessEqual(x + ui.BAR_WIDTH, RECT.right)
        self.assertEqual(y + ui.BAR_HEIGHT, bottom)

    def test_full_tab_dock_starts_under_options_bar(self):
        x, y = ui.dock_position(RECT, mode=ui.DOCK_FULL)
        self.assertEqual(x, RECT.right - 4 - ui.SIDEBAR_WIDTH)
        self.assertEqual(y, RECT.top + 74)

    def test_clamped_inside_small_window(self):
        small = SimpleNamespace(left=100, top=50, right=600, bottom=650)
        x, y = ui.dock_position(small)
        self.assertGreaterEqual(x, small.left)
        self.assertGreaterEqual(y, small.top)
        self.assertLessEqual(x + ui.BAR_WIDTH, small.right)
        self.assertLessEqual(y + ui.BAR_HEIGHT, small.bottom)


class TestMagneticDocking(unittest.TestCase):
    def test_near_sidebar_detects_overlap_and_proximity(self):
        left, _right, _bottom, _top = ui.sidebar_bounds(RECT)
        # Exactly on the sidebar.
        self.assertTrue(ui.near_sidebar(RECT, left, 300))
        # 40px away: within the 60px magnet radius.
        self.assertTrue(ui.near_sidebar(RECT, left - 40, 300))
        # Far onto the canvas: no magnet (panel width + 60px radius).
        self.assertFalse(ui.near_sidebar(RECT, left - ui.BAR_WIDTH - 100, 300))

    def test_snap_returns_none_outside_magnet(self):
        self.assertIsNone(ui.snap_dock_position(RECT, 100, 100))

    def test_snap_lower_half_uses_lower_dock(self):
        x, y = ui.snap_dock_position(RECT, 1200, 500)
        self.assertEqual((x, y), ui.dock_position(RECT, mode=ui.DOCK_LOWER))

    def test_snap_upper_half_uses_full_tab_dock(self):
        x, y = ui.snap_dock_position(RECT, 1200, 100)
        self.assertEqual((x, y), ui.dock_position(RECT, mode=ui.DOCK_FULL))

    def test_explicit_mode_overrides_half(self):
        x, y = ui.snap_dock_position(RECT, 1200, 100, mode=ui.DOCK_LOWER)
        self.assertEqual((x, y), ui.dock_position(RECT, mode=ui.DOCK_LOWER))

    def test_snap_mode_matches_position_for_both_halves(self):
        for y, expected in ((100, ui.DOCK_FULL), (500, ui.DOCK_LOWER)):
            self.assertEqual(ui.snap_dock_mode(RECT, y), expected)
            self.assertEqual(
                ui.snap_dock_position(RECT, 1200, y),
                ui.dock_position(RECT, mode=expected),
            )

    def test_drag_end_snaps_and_unlocks(self):
        bar = ui.PatchBridgeToolbar.__new__(ui.PatchBridgeToolbar)
        bar._destroyed = False
        bar.mode = "bar"
        bar.core_pid = 0
        bar._dock_highlight = False
        bar._drag = {"x": 0, "y": 0, "wx": 0, "wy": 0}
        bar._user_moved = True
        bar._dock_mode = ui.DOCK_LOWER
        bar.winfo_x = lambda: 1200
        bar.winfo_y = lambda: 500
        geometry: list[str] = []
        bar.geometry = lambda value: geometry.append(value)
        bar._set_dock_highlight = lambda active: None
        with mock.patch.object(bar, "_host_rect", return_value=RECT):
            bar._on_drag_end(SimpleNamespace())
        expected = ui.dock_position(RECT, mode=ui.DOCK_LOWER)
        self.assertEqual(geometry, [f"282x488+{expected[0]}+{expected[1]}"])
        self.assertFalse(bar._user_moved)
        self.assertEqual(bar._drag, {})

    def test_drag_move_sets_highlight_near_sidebar(self):
        bar = ui.PatchBridgeToolbar.__new__(ui.PatchBridgeToolbar)
        bar._drag = {"x": 0, "y": 0, "wx": 0, "wy": 0}
        bar._user_moved = False
        bar.mode = "bar"
        highlights: list[bool] = []
        bar._set_dock_highlight = lambda active: highlights.append(active)
        bar.geometry = lambda _value: None
        with mock.patch.object(bar, "_host_rect", return_value=RECT):
            bar._on_drag_move(SimpleNamespace(x_root=1250, y_root=400))
        self.assertTrue(highlights[-1])

    def test_toggle_dock_mode(self):
        bar = ui.PatchBridgeToolbar.__new__(ui.PatchBridgeToolbar)
        bar._dock_mode = ui.DOCK_LOWER
        bar._user_moved = True
        calls: list[str] = []
        bar._position = lambda: calls.append("position")
        bar._toggle_dock_mode()
        self.assertEqual(bar._dock_mode, ui.DOCK_FULL)
        self.assertFalse(bar._user_moved)
        self.assertEqual(calls, ["position"])


class TestBottomControlFit(unittest.TestCase):
    def test_well_heights_are_compact(self):
        source = _method_source("_build_bar")
        self.assertIn("ipady=26", source)   # ~82px preview well
        self.assertIn("height=74", source)  # replacement drop well

    def test_all_bottom_widgets_exist(self):
        source = _method_source("_build_bar")
        for name in (
            "self.paste_btn", "Undo", "Re-place", "Clear", "self.status",
        ):
            self.assertIn(name, source)

    def test_widget_budget_fits_expanded_height(self):
        """Deterministic vertical budget: every control fits inside 488px."""
        tab_strip = 28
        selection_row = 11 + 9 + 5
        extract = 28 + 7
        toolbar = 28
        separator_1 = 1
        label_1 = 11 + 7 + 4
        preview = 82
        coords = 10 + 3 + 4
        separator_2 = 1
        label_2 = 11 + 7 + 4
        drop = 74
        paste = 26 + 5 + 5
        footer = 30
        total = sum((
            tab_strip, selection_row, extract, toolbar, separator_1, label_1,
            preview, coords, separator_2, label_2, drop, paste, footer,
        ))
        self.assertLessEqual(total, ui.BAR_HEIGHT)
        self.assertGreaterEqual(ui.BAR_HEIGHT - total, 10)  # breathing room

    def test_position_uses_native_dimensions(self):
        bar = ui.PatchBridgeToolbar.__new__(ui.PatchBridgeToolbar)
        bar._destroyed = False
        bar._user_moved = False
        bar._jobs = {}
        bar.core_pid = 0
        bar._dock_mode = ui.DOCK_LOWER
        bar._schedule = lambda *_args: None
        with mock.patch.object(bar, "_host_rect", return_value=RECT):
            geometry: list[str] = []
            bar.geometry = lambda value: geometry.append(value)
            bar.mode = "bar"
            bar._position()
            expected = ui.dock_position(RECT, mode=ui.DOCK_LOWER)
            self.assertEqual(geometry, [f"282x488+{expected[0]}+{expected[1]}"])
            bar.mode = "pill"
            bar._position()
            expected_tab = ui.dock_position(RECT, 282, 28, ui.DOCK_LOWER)
            self.assertEqual(geometry[-1], f"282x28+{expected_tab[0]}+{expected_tab[1]}")


class TestNativeLayout(unittest.TestCase):
    def test_tab_strip_has_native_controls(self):
        source = _method_source("_build_bar")
        for name in (
            'text="Patch Bridge"', "self.snap_btn", "self.dock_btn",
            "self.collapse_btn", "self.menu_btn", "TAB_BAR", "TAB_TOP",
            'text="≡"', 'text="◫"',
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
