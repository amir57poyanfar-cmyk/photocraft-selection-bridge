"""Headless tests for the vertical sidebar panel layout and docking.

No Tk window is created: widget names are audited from the AST of ui.py and
the dock geometry is tested as a pure function.
"""

from __future__ import annotations

import ast
import unittest
from pathlib import Path
from types import SimpleNamespace

import ui


UI_PATH = Path(ui.__file__).resolve()


def _build_bar_source() -> str:
    tree = ast.parse(UI_PATH.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == "PatchBridgeToolbar":
            for item in node.body:
                if isinstance(item, ast.FunctionDef) and item.name == "_build_bar":
                    return ast.get_source_segment(
                        UI_PATH.read_text(encoding="utf-8"), item
                    ) or ""
    raise AssertionError("_build_bar not found")


class TestSidebarDimensions(unittest.TestCase):
    def test_expanded_panel_is_276_by_460(self):
        self.assertEqual(ui.BAR_WIDTH, 276)
        self.assertEqual(ui.BAR_HEIGHT, 460)

    def test_chroma_key_is_set(self):
        self.assertEqual(ui.CHROMA, "#010101")

    def test_pill_still_compact(self):
        self.assertLess(ui.PILL_WIDTH, ui.BAR_WIDTH)
        self.assertLess(ui.PILL_HEIGHT, ui.BAR_HEIGHT)


class TestSidebarDocking(unittest.TestCase):
    def test_docks_in_lower_right_sidebar(self):
        rect = SimpleNamespace(left=0, top=0, right=1600, bottom=900)
        x, y = ui.sidebar_dock_position(rect)
        self.assertEqual(x, 1600 - 286)
        self.assertEqual(y, 900 - 492)
        self.assertEqual(x + ui.BAR_WIDTH, rect.right - 10)
        self.assertEqual(y + ui.BAR_HEIGHT, rect.bottom - 32)

    def test_clamped_inside_small_window(self):
        # 500x600 can hold the 276x460 panel; the computed dock would put it
        # partly off-screen, so clamping must pull it back inside.
        rect = SimpleNamespace(left=100, top=50, right=600, bottom=650)
        x, y = ui.sidebar_dock_position(rect)
        self.assertGreaterEqual(x, rect.left)
        self.assertGreaterEqual(y, rect.top)
        self.assertLessEqual(x + ui.BAR_WIDTH, rect.right)
        self.assertLessEqual(y + ui.BAR_HEIGHT, rect.bottom)
        self.assertEqual(x, rect.right - ui.BAR_WIDTH - ui.DOCK_RIGHT_INSET)
        self.assertEqual(y, rect.bottom - ui.BAR_HEIGHT - ui.DOCK_BOTTOM_INSET)

    def test_position_uses_sidebar_dock_for_bar(self):
        bar = ui.PatchBridgeToolbar.__new__(ui.PatchBridgeToolbar)
        bar._destroyed = False
        bar._user_moved = False
        bar._jobs = {}
        bar.mode = "bar"
        bar.core_pid = 0
        rect = SimpleNamespace(left=0, top=0, right=1600, bottom=900)
        bar._schedule = lambda *_args: None
        ui.winwindow.find_pid_by_name = lambda *_args: 1
        ui.winwindow.find_main_window = lambda *_args: 1
        ui.winwindow.get_window_rect = lambda *_args: rect
        geometry: list[str] = []
        bar.geometry = lambda value: geometry.append(value)
        bar._position()
        self.assertEqual(geometry, [f"276x460+{1600 - 286}+{900 - 492}"])


class TestCardLayout(unittest.TestCase):
    def test_build_bar_defines_all_cards_and_controls(self):
        source = _build_bar_source()
        for name in (
            "_card(self.bar)", "capture = ", "preview_card = ", "replace_card = ",
            "self.sel_badge", "self.extract_btn", "self.auto_var", "self.format_menu",
            "self.folder_btn", "self.preview", "self.coords_label", "self.drop_zone",
            "self.drop_label", "self.paste_btn", "self.status",
        ):
            self.assertIn(name, source)

    def test_drop_zone_is_tall_and_labelled(self):
        source = _build_bar_source()
        self.assertIn("height=105", source)
        self.assertIn("Drop Replacement Image Here", source)
        self.assertIn("or Ctrl+V / Click to Browse", source)

    def test_status_is_two_line_wrapped(self):
        source = _build_bar_source()
        self.assertIn("wraplength=248", source)


if __name__ == "__main__":
    unittest.main(verbosity=2)
