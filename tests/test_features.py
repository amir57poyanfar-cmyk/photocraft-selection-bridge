"""Headless tests for autosave defaults, timestamped names and drag-position lock."""

from __future__ import annotations

import json
import re
import unittest
import unittest.mock
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from PIL import Image

import clipboard_image
import ui
from config import Config
from patch_manager import PatchManager
from photocraft_client import Selection

from test_patch_manager import FakeClient


class TestPhotoCraftTabBehavior(unittest.TestCase):
    def test_follow_hides_panel_when_photocraft_hidden(self):
        bar = ui.PatchBridgeToolbar.__new__(ui.PatchBridgeToolbar)
        bar._destroyed = False
        bar._user_moved = False
        bar.core_pid = 7
        events: list[str] = []
        bar.winfo_viewable = lambda: True
        bar.withdraw = lambda: events.append("withdraw")
        bar.deiconify = lambda: events.append("deiconify")
        bar.lift = lambda: events.append("lift")
        with unittest.mock.patch.object(ui.winwindow, "find_main_window", return_value=99), \
             unittest.mock.patch.object(ui.winwindow, "is_window_visible", return_value=False):
            bar._follow_photocraft()
        self.assertEqual(events, ["withdraw"])

    def test_follow_restores_panel_when_photocraft_visible(self):
        bar = ui.PatchBridgeToolbar.__new__(ui.PatchBridgeToolbar)
        bar._destroyed = False
        bar._user_moved = False
        bar.core_pid = 7
        events: list[str] = []
        bar.winfo_viewable = lambda: False
        bar.withdraw = lambda: events.append("withdraw")
        bar.deiconify = lambda: events.append("deiconify")
        bar.lift = lambda: events.append("lift")
        with unittest.mock.patch.object(ui.winwindow, "find_main_window", return_value=99), \
             unittest.mock.patch.object(ui.winwindow, "is_window_visible", return_value=True):
            bar._follow_photocraft()
        self.assertEqual(events, ["deiconify", "lift"])

    def test_follow_skips_user_moved_panel(self):
        bar = ui.PatchBridgeToolbar.__new__(ui.PatchBridgeToolbar)
        bar._user_moved = True
        bar.winfo_viewable = lambda: True
        bar.withdraw = lambda: self.fail("must not move a user-positioned panel")
        bar._follow_photocraft()

    def test_activate_panel_uses_native_command(self):
        from photocraft_client import PhotocraftClient

        client = PhotocraftClient.__new__(PhotocraftClient)
        calls: list[tuple[str, dict]] = []
        client.run_command = lambda cmd, params=None: calls.append((cmd, params))
        self.assertTrue(client.activate_panel("layers"))
        self.assertEqual(calls, [("window.panel.activate", {"panel": "layers"})])


class TestConfigDefaults(unittest.TestCase):
    def test_default_save_dir_is_pictures_patch_folder(self):
        with TemporaryDirectory() as tmp:
            cfg = Config(control_token="a" * 64, config_path=str(Path(tmp) / "config.json"))
            self.assertEqual(cfg.output_dir, Path.home() / "Pictures" / "PhotoCraft_Patches")
            self.assertTrue(cfg.output_dir.is_dir())

    def test_auto_save_defaults_true_and_persists(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            cfg = Config.load(path)
            self.assertTrue(cfg.auto_save_on_extract)
            self.assertIn("auto_save_on_extract", json.loads(path.read_text(encoding="utf-8")))
            cfg.update(auto_save_on_extract=False, save_dir=str(Path(tmp) / "patches"))
            reloaded = Config.load(path)
            self.assertFalse(reloaded.auto_save_on_extract)
            self.assertEqual(reloaded.save_dir, str(Path(tmp) / "patches"))

    def test_custom_save_dir_created_on_demand(self):
        with TemporaryDirectory() as tmp:
            target = Path(tmp) / "nested" / "patches"
            cfg = Config(control_token="a" * 64, save_dir=str(target))
            self.assertEqual(cfg.output_dir, target)
            self.assertTrue(target.is_dir())


class TestAutoSaveOnExtract(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.previous = clipboard_image.set_backend(clipboard_image.MemoryBackend())

    def tearDown(self) -> None:
        clipboard_image.set_backend(self.previous)
        self.tmp.cleanup()

    def _config(self, auto_save: bool = True) -> Config:
        return Config(
            control_token="a" * 64,
            save_dir=str(self.root),
            auto_save_on_extract=auto_save,
            export_format="PNG",
            config_path=str(self.root / "config.json"),
        )

    def test_extract_auto_saves_timestamped_file(self):
        client = FakeClient(Selection(12, 34, 64, 48))
        manager = PatchManager(client, self._config())
        result = manager.extract_selection(create_layer=False)
        self.assertIsNotNone(result.saved_path)
        self.assertTrue(result.saved_path.is_file())
        self.assertRegex(result.saved_path.name, r"^patch_\d{8}_\d{6}_64x48\.png$")
        self.assertIn("Copied 64x48 to clipboard", result.summary)
        self.assertIn("Saved", result.summary)

    def test_extract_respects_auto_save_false(self):
        manager = PatchManager(FakeClient(Selection(0, 0, 8, 8)), self._config(False))
        result = manager.extract_selection(create_layer=False)
        self.assertIsNone(result.saved_path)
        self.assertEqual(list(self.root.glob("patch_*.png")), [])

    def test_timestamped_filename_formats(self):
        name = PatchManager.timestamped_filename(Selection(1, 2, 30, 20), "JPG")
        self.assertRegex(name, r"^patch_\d{8}_\d{6}_30x20\.jpg$")

    def test_clipboard_failure_still_auto_saves_and_reports(self):
        manager = PatchManager(FakeClient(Selection(0, 0, 6, 6)), self._config())
        original = clipboard_image.write_image

        def boom(_image):
            raise RuntimeError("clipboard locked")

        clipboard_image.write_image = boom
        try:
            result = manager.extract_selection(create_layer=False)
        finally:
            clipboard_image.write_image = original
        self.assertFalse(result.clipboard)
        self.assertIsNotNone(result.saved_path)
        self.assertIn("clipboard failed", result.summary)


class TestDragPositionLock(unittest.TestCase):
    def test_drag_sets_user_moved_flag(self):
        bar = ui.PatchBridgeToolbar.__new__(ui.PatchBridgeToolbar)
        bar._drag = {"x": 100, "y": 100, "wx": 10, "wy": 20}
        bar._user_moved = False
        bar.mode = "bar"
        bar.winfo_x = lambda: 10
        bar.winfo_y = lambda: 20
        bar._host_rect = lambda: SimpleNamespace(left=0, top=0, right=1600, bottom=900)
        bar._set_dock_highlight = lambda active: None
        geometry: list[str] = []
        bar.geometry = lambda value: geometry.append(value)
        event = SimpleNamespace(x_root=140, y_root=130)
        bar._on_drag_move(event)
        self.assertTrue(bar._user_moved)
        self.assertEqual(geometry, ["+50+50"])

    def test_position_skips_when_user_moved(self):
        bar = ui.PatchBridgeToolbar.__new__(ui.PatchBridgeToolbar)
        bar._destroyed = False
        bar._user_moved = True
        bar._jobs = {}
        scheduled: list[str] = []
        bar._schedule = lambda key, delay, cb: scheduled.append(key)
        geometry: list[str] = []
        bar.geometry = lambda value: geometry.append(value)
        bar._position()
        self.assertEqual(geometry, [])
        self.assertEqual(scheduled, ["position"])

    def test_snap_back_resumes_tracking(self):
        bar = ui.PatchBridgeToolbar.__new__(ui.PatchBridgeToolbar)
        bar._user_moved = True
        calls: list[str] = []
        bar._position = lambda: calls.append("position")
        bar._snap_back()
        self.assertFalse(bar._user_moved)
        self.assertEqual(calls, ["position"])

    def test_drag_end_clears_state(self):
        bar = ui.PatchBridgeToolbar.__new__(ui.PatchBridgeToolbar)
        bar._drag = {"x": 1}
        bar.mode = "bar"
        bar._user_moved = False
        bar.winfo_x = lambda: 10
        bar.winfo_y = lambda: 10
        bar._host_rect = lambda: SimpleNamespace(left=0, top=0, right=1600, bottom=900)
        bar._set_dock_highlight = lambda active: None
        bar.geometry = lambda value: None
        bar._on_drag_end(SimpleNamespace())
        self.assertEqual(bar._drag, {})


if __name__ == "__main__":
    unittest.main(verbosity=2)
