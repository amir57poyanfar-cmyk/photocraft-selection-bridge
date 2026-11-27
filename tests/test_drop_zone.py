"""Headless tests: WM_DROPFILES parsing, file filtering, Ctrl+V keycode."""

from __future__ import annotations

import ctypes
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import drop_zone


class TestFileFiltering(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_accepts_supported_images(self):
        paths = [self.root / name for name in ("a.png", "b.jpg", "c.jpeg", "d.webp")]
        for path in paths:
            path.touch()
        result = drop_zone.filter_image_files(paths)
        self.assertEqual(len(result.paths), 4)
        self.assertEqual(result.rejected, ())
        self.assertEqual(result.first, paths[0])

    def test_rejects_non_images_and_missing_files(self):
        good = self.root / "ok.png"
        good.touch()
        result = drop_zone.filter_image_files([good, self.root / "notes.txt", self.root / "gone.png"])
        self.assertEqual(result.paths, (good,))
        self.assertEqual(len(result.rejected), 2)

    def test_is_image_file_is_case_insensitive(self):
        self.assertTrue(drop_zone.is_image_file("A.PNG"))
        self.assertFalse(drop_zone.is_image_file("a.gif"))

    def test_batch_is_capped(self):
        paths = []
        for index in range(drop_zone.MAX_DROPPED_FILES + 5):
            path = self.root / f"p{index}.png"
            path.touch()
            paths.append(path)
        self.assertEqual(len(drop_zone.filter_image_files(paths).paths), drop_zone.MAX_DROPPED_FILES)


class TestPasteKeycode(unittest.TestCase):
    def test_v_keycode_works_with_persian_keysym(self):
        event = SimpleNamespace(keycode=86, keysym="و")
        self.assertTrue(drop_zone.is_paste_key(event))

    def test_v_keycode_works_with_english_keysym(self):
        event = SimpleNamespace(keycode=86, keysym="v")
        self.assertTrue(drop_zone.is_paste_key(event))

    def test_other_key_is_not_paste(self):
        self.assertFalse(drop_zone.is_paste_key(SimpleNamespace(keycode=67, keysym="c")))

    def test_missing_keycode(self):
        self.assertFalse(drop_zone.is_paste_key(SimpleNamespace()))


class FakeShell32:
    """Minimal DragQueryFileW / DragFinish stand-in."""

    def __init__(self, paths: list[str]) -> None:
        self.paths = paths
        self.finished: list[int] = []

    def DragQueryFileW(self, h_drop, index, buffer, size):
        if index == 0xFFFFFFFF:
            return len(self.paths)
        path = self.paths[index]
        if buffer is not None:
            buffer.value = path
        return len(path)

    def DragFinish(self, h_drop):
        self.finished.append(int(h_drop))


class TestDropfilesParsing(unittest.TestCase):
    def test_zero_handle_returns_empty(self):
        self.assertEqual(drop_zone.parse_dropfiles_lparam(0), [])

    def test_parses_paths_and_always_releases_handle(self):
        paths = [r"C:\images\page1.png", r"C:\images\page2.jpg"]
        shell = FakeShell32(paths)
        parsed = drop_zone.parse_dropfiles_lparam(1234, shell32=shell)
        self.assertEqual(parsed, paths)
        self.assertEqual(shell.finished, [1234])

    def test_respects_max_files(self):
        shell = FakeShell32([f"p{i}.png" for i in range(20)])
        parsed = drop_zone.parse_dropfiles_lparam(99, max_files=3, shell32=shell)
        self.assertEqual(len(parsed), 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
