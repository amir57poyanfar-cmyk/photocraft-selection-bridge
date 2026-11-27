"""Headless tests: selection locking, extraction, export, exact replacement."""

from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image

import clipboard_image
from config import FIT_ASPECT, FIT_EXACT, Config
from patch_manager import PatchError, PatchManager
from photocraft_client import Selection


class FakeClient:
    """Minimal client stand-in: no socket, no Tk, no clipboard side effects."""

    def __init__(self, selection: Selection | None = None) -> None:
        self.selection = selection
        self.captured: list[Selection] = []
        self.placed: list[dict] = []
        self.removed: list[object] = []
        self.undone = 0
        self.capture_size: tuple[int, int] | None = None

    def get_selection(self) -> Selection | None:
        return self.selection

    def capture_selection(self, selection: Selection | None = None) -> Image.Image:
        sel = selection or self.selection
        assert sel is not None
        self.captured.append(sel)
        size = self.capture_size or (sel.width, sel.height)
        return Image.new("RGBA", size, (10, 20, 30, 255))

    def place_at(self, image: Image.Image, selection: Selection, **kwargs) -> dict:
        record = {
            "image": image.copy(),
            "selection": selection,
            "name": kwargs.get("name"),
            "remove_layer": kwargs.get("remove_layer"),
            "layer": len(self.placed) + 10,
            "finalBounds": [selection.x, selection.y, selection.width, selection.height],
        }
        self.placed.append(record)
        if kwargs.get("remove_layer") is not None:
            self.removed.append(kwargs["remove_layer"])
        return record

    def remove_layer(self, layer_id: object) -> bool:
        self.removed.append(layer_id)
        return True

    def undo(self) -> bool:
        self.undone += 1
        return True


def make_config(root: str) -> Config:
    return Config(
        control_token="a" * 64,
        save_dir=root,
        auto_save_on_extract=False,  # autosave is covered in test_features.py
        temp_dir=str(Path(root) / "tmp"),
        config_path=str(Path(root) / "config.json"),
    )


class TestSelection(unittest.TestCase):
    def test_from_bounds_exact(self):
        selection = Selection.from_bounds([140, 90, 320, 240])
        self.assertEqual(selection.bounds, [140, 90, 320, 240])
        self.assertEqual(selection.label, "320x240")
        self.assertEqual(selection.filename, "patch_140_90_320x240")

    def test_from_bounds_rejects_bad_values(self):
        for bad in (None, [1, 2], [1, 2, 0, 4], [1, 2, 3, -1], ["x", 2, 3, 4]):
            self.assertIsNone(Selection.from_bounds(bad))

    def test_box(self):
        self.assertEqual(Selection(5, 7, 10, 20).box, (5, 7, 15, 27))


class TestExtraction(unittest.TestCase):
    def test_extract_locks_coordinates_and_pins_slot(self):
        selection = Selection(12, 34, 64, 48)
        manager = PatchManager(FakeClient(selection), make_config("."))
        result = manager.extract_selection(copy_clipboard=False, create_layer=False)
        self.assertEqual(result.slot.bounds, [12, 34, 64, 48])
        self.assertEqual(result.slot.image.size, (64, 48))
        self.assertIs(manager.slot, result.slot)
        self.assertIsNotNone(result.slot.thumbnail)
        self.assertLessEqual(result.slot.thumbnail.width, 96)

    def test_extract_clipboard_failure_keeps_slot(self):
        manager = PatchManager(FakeClient(Selection(0, 0, 8, 8)), make_config("."))
        original = clipboard_image.write_image

        def boom(_image):
            raise RuntimeError("clipboard locked")

        clipboard_image.write_image = boom
        try:
            result = manager.extract_selection(copy_clipboard=True, create_layer=False)
            self.assertFalse(result.clipboard)
            self.assertIsNotNone(manager.slot)
        finally:
            clipboard_image.write_image = original

    def test_extract_creates_named_layer_at_origin(self):
        client = FakeClient(Selection(100, 200, 30, 40))
        manager = PatchManager(client, make_config("."))
        result = manager.extract_selection(copy_clipboard=False, create_layer=True)
        self.assertTrue(result.layer_created)
        self.assertEqual(client.placed[0]["name"], "Extracted Patch (30x40)")
        self.assertEqual(client.placed[0]["selection"].bounds, [100, 200, 30, 40])

    def test_extract_rejects_size_mismatch(self):
        client = FakeClient(Selection(0, 0, 10, 10))
        client.capture_size = (12, 10)
        manager = PatchManager(client, make_config("."))
        with self.assertRaises(PatchError):
            manager.extract_selection(copy_clipboard=False, create_layer=False)

    def test_no_selection_raises(self):
        manager = PatchManager(FakeClient(None), make_config("."))
        with self.assertRaises(Exception):
            manager.extract_selection(copy_clipboard=False, create_layer=False)

    def test_track_selection_only_on_change(self):
        client = FakeClient(Selection(1, 2, 3, 4))
        manager = PatchManager(client, make_config("."))
        self.assertIsNotNone(manager.track_selection())
        self.assertIsNone(manager.track_selection())
        client.selection = Selection(5, 6, 7, 8)
        self.assertIsNotNone(manager.track_selection())

    def test_clear_slot(self):
        manager = PatchManager(FakeClient(Selection(1, 2, 3, 4)), make_config("."))
        manager.extract_selection(copy_clipboard=False, create_layer=False)
        manager.clear_slot()
        self.assertIsNone(manager.slot)


class TestExport(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.config = make_config(self.tmp.name)
        self.manager = PatchManager(
            FakeClient(Selection(7, 11, 24, 16)), self.config
        )
        self.manager.extract_selection(copy_clipboard=False, create_layer=False)

    def tearDown(self):
        self.tmp.cleanup()

    def test_png_export_roundtrip_and_filename(self):
        path = self.manager.quick_save("PNG")
        self.assertEqual(path.name, "patch_7_11_24x16.png")
        with Image.open(path) as image:
            self.assertEqual(image.size, (24, 16))
            self.assertEqual(image.format, "PNG")

    def test_jpg_export(self):
        path = self.manager.quick_save("JPG")
        self.assertEqual(path.suffix, ".jpg")
        with Image.open(path) as image:
            self.assertEqual(image.format, "JPEG")
            self.assertEqual(image.size, (24, 16))

    def test_webp_export(self):
        path = self.manager.quick_save("WEBP")
        self.assertEqual(path.suffix, ".webp")
        with Image.open(path) as image:
            self.assertEqual(image.format, "WEBP")

    def test_save_as_explicit_path(self):
        target = Path(self.tmp.name) / "custom.png"
        path = self.manager.save_as(target, "PNG")
        self.assertEqual(path, target)
        self.assertTrue(path.is_file())

    def test_unsupported_format_rejected(self):
        with self.assertRaises(PatchError):
            self.manager.quick_save("GIF")

    def test_format_alias_jpeg(self):
        self.assertEqual(self.manager.normalize_format("jpeg"), "JPG")


class TestReplacement(unittest.TestCase):
    def setUp(self):
        self.client = FakeClient(Selection(50, 60, 40, 20))
        self.manager = PatchManager(self.client, make_config("."))
        self.manager.extract_selection(copy_clipboard=False, create_layer=True)

    def test_exact_fit_resizes_with_lanczos(self):
        source = Image.new("RGB", (400, 200), (200, 100, 50))
        fitted = self.manager.fit_to_selection(source, Selection(0, 0, 40, 20), FIT_EXACT)
        self.assertEqual(fitted.size, (40, 20))
        self.assertEqual(fitted.mode, "RGBA")
        self.assertEqual(fitted.getpixel((0, 0)), (200, 100, 50, 255))

    def test_keep_aspect_pads_to_exact_size(self):
        source = Image.new("RGB", (400, 100), (255, 0, 0))
        fitted = self.manager.fit_to_selection(source, Selection(0, 0, 40, 20), FIT_ASPECT)
        self.assertEqual(fitted.size, (40, 20))
        self.assertEqual(fitted.getpixel((0, 0))[3], 0)  # transparent padding

    def test_replacement_lands_at_locked_coordinates(self):
        source = Image.new("RGB", (123, 77), (9, 9, 9))
        self.manager.place_replacement(source, replace_extracted=False)
        record = self.client.placed[-1]
        self.assertEqual(record["selection"].bounds, [50, 60, 40, 20])
        self.assertEqual(record["image"].size, (40, 20))
        self.assertEqual(record["name"], "Replaced Patch (40x20)")

    def test_replacement_removes_extracted_layer_when_enabled(self):
        extracted_layer = self.client.placed[0]["layer"]
        self.manager.place_replacement(Image.new("RGB", (10, 10)), replace_extracted=True)
        self.assertIn(extracted_layer, self.client.removed)

    def test_replacement_keeps_extracted_layer_when_disabled(self):
        self.manager.place_replacement(Image.new("RGB", (10, 10)), replace_extracted=False)
        self.assertEqual(self.client.removed, [])

    def test_undo_and_re_place(self):
        source = Image.new("RGB", (10, 10), (1, 2, 3))
        self.manager.place_replacement(source, replace_extracted=False)
        self.assertTrue(self.manager.undo_placement())
        self.assertEqual(self.client.undone, 1)
        self.manager.re_place()
        self.assertEqual(self.client.placed[-1]["image"].size, (40, 20))

    def test_place_without_slot_raises(self):
        manager = PatchManager(FakeClient(None), make_config("."))
        with self.assertRaises(PatchError):
            manager.place_replacement(Image.new("RGB", (2, 2)))


if __name__ == "__main__":
    unittest.main(verbosity=2)
