"""Headless clipboard tests: PNG/DIB round-trip with a fake win32clipboard."""

from __future__ import annotations

import unittest
import unittest.mock
from typing import Any

from PIL import Image

import clipboard_image


class FakeClipboard:
    """In-memory stand-in for win32clipboard with PNG + CF_DIB slots."""

    def __init__(self, open_failures: int = 0) -> None:
        self.data: dict[int, bytes] = {}
        self.open_count = 0
        self.close_count = 0
        self.formats: dict[str, int] = {"PNG": 49374}
        self.open_failures = open_failures
        self._handles: dict[int, bytearray] = {}
        self._next_handle = 1000
        self.locked: set[int] = set()

    def RegisterClipboardFormat(self, name: str) -> int:
        if name not in self.formats:
            self.formats[name] = max(self.formats.values()) + 1
        return self.formats[name]

    def OpenClipboard(self) -> None:
        self.open_count += 1
        if self.open_count <= self.open_failures:
            raise OSError("clipboard locked")

    def CloseClipboard(self) -> None:
        self.close_count += 1

    def EmptyClipboard(self) -> None:
        self.data.clear()

    def GlobalAlloc(self, flags: int, size: int) -> int:
        handle = self._next_handle
        self._next_handle += 1
        self._handles[handle] = bytearray(size)
        return handle

    def GlobalLock(self, handle: int) -> int:
        self.locked.add(handle)
        return handle

    def GlobalUnlock(self, handle: int) -> None:
        self.locked.discard(handle)

    def GlobalFree(self, handle: int) -> None:
        self._handles.pop(handle, None)

    def memmove(self, target: int, value: bytes) -> None:
        buffer = self._handles.get(target)
        if buffer is None:
            raise ValueError("bad handle")
        buffer[: len(value)] = value

    def SetClipboardData(self, fmt: int, value: Any) -> None:
        if isinstance(value, int):  # HGLOBAL from GlobalAlloc
            self.data[fmt] = bytes(self._handles[value])
        else:
            self.data[fmt] = value

    def GetClipboardData(self, fmt: int) -> bytes:
        return self.data[fmt]

    def IsClipboardFormatAvailable(self, fmt: int) -> bool:
        return fmt in self.data


class ClipboardTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = FakeClipboard()
        self.previous = clipboard_image.set_backend(clipboard_image.Win32Backend(self.fake))

    def tearDown(self) -> None:
        clipboard_image.set_backend(self.previous)


class TestClipboardRoundTrip(ClipboardTestCase):
    def test_write_publishes_png_and_cf_dib(self):
        image = Image.new("RGBA", (13, 9), (10, 20, 30, 255))
        status = clipboard_image.write_image(image)
        self.assertIn(clipboard_image.CF_DIB, self.fake.data)
        png_id = self.fake.RegisterClipboardFormat("PNG")
        self.assertIn(png_id, self.fake.data)
        self.assertEqual(self.fake.open_count, self.fake.close_count)
        self.assertTrue(status.ok)
        self.assertTrue(status.dib)
        self.assertTrue(status.png)
        self.assertTrue(status.verified)

    def test_png_roundtrip_preserves_alpha(self):
        image = Image.new("RGBA", (12, 10), (200, 30, 40, 128))
        clipboard_image.write_image(image)
        result = clipboard_image.read_image()
        self.assertIsNotNone(result)
        self.assertEqual(result.size, (12, 10))
        self.assertEqual(result.mode, "RGBA")
        self.assertEqual(result.getpixel((0, 0))[3], 128)

    def test_cf_dib_fallback_roundtrip(self):
        image = Image.new("RGB", (17, 11), (12, 34, 56))
        dib = clipboard_image.image_to_dib(image)
        header_size = int.from_bytes(dib[:4], "little")
        self.assertEqual(header_size, 40)  # real BITMAPINFOHEADER
        restored = clipboard_image.dib_to_image(dib)
        self.assertIsNotNone(restored)
        self.assertEqual(restored.size, (17, 11))
        self.assertEqual(restored.getpixel((0, 0))[:3], (12, 34, 56))

    def test_read_prefers_png_over_dib(self):
        image = Image.new("RGBA", (5, 5), (0, 255, 0, 77))
        clipboard_image.write_image(image)
        result = clipboard_image.read_image()
        self.assertEqual(result.getpixel((0, 0))[3], 77)

    def test_read_empty_clipboard_returns_none(self):
        self.assertIsNone(clipboard_image.read_image())

    def test_clear_releases_clipboard(self):
        clipboard_image.write_image(Image.new("RGB", (2, 2)))
        clipboard_image.clear_clipboard()
        self.assertEqual(self.fake.data, {})
        self.assertEqual(self.fake.open_count, self.fake.close_count)

    def test_dib_to_image_rejects_short_payload(self):
        self.assertIsNone(clipboard_image.dib_to_image(b"\x00" * 12))

    def test_write_none_raises(self):
        with self.assertRaises(clipboard_image.ClipboardError):
            clipboard_image.write_image(None)  # type: ignore[arg-type]

    def test_memory_backend_roundtrip(self):
        previous = clipboard_image.set_backend(clipboard_image.MemoryBackend())
        try:
            image = Image.new("RGBA", (4, 4), (1, 2, 3, 4))
            status = clipboard_image.write_image(image)
            result = clipboard_image.read_image()
            self.assertEqual(result.getpixel((0, 0)), (1, 2, 3, 4))
            self.assertTrue(status.verified)
            clipboard_image.clear_clipboard()
            self.assertIsNone(clipboard_image.read_image())
        finally:
            clipboard_image.set_backend(previous)


class TestBrowserClipboardFormats(ClipboardTestCase):
    def test_imagegrab_fallback_reads_dibv5_style_image(self):
        """Browsers often publish CF_DIBV5 only; ImageGrab handles that."""
        expected = Image.new("RGBA", (9, 7), (5, 100, 200, 255))
        with unittest.mock.patch.object(
            clipboard_image.Win32Backend, "_grab_clipboard", return_value=expected
        ):
            result = clipboard_image.read_image()
        self.assertIsNotNone(result)
        self.assertEqual(result.size, (9, 7))
        self.assertEqual(result.getpixel((0, 0)), (5, 100, 200, 255))

    def test_imagegrab_fallback_reads_hdrop_file_list(self):
        """Copying an image file in Explorer/ChatGPT puts CF_HDROP on the clip."""
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "copied.png"
            Image.new("RGB", (6, 4), (220, 10, 20)).save(path)
            grabbed = clipboard_image.Win32Backend._grab_clipboard
            with unittest.mock.patch(
                "PIL.ImageGrab.grabclipboard", return_value=[str(path)]
            ):
                result = grabbed()
        self.assertIsNotNone(result)
        self.assertEqual(result.size, (6, 4))

    def test_invalid_png_falls_through_to_imagegrab(self):
        png_id = self.fake.RegisterClipboardFormat("PNG")
        self.fake.data[png_id] = b"not a png"
        expected = Image.new("RGB", (3, 3), (1, 2, 3))
        with unittest.mock.patch.object(
            clipboard_image.Win32Backend, "_grab_clipboard", return_value=expected
        ):
            result = clipboard_image.read_image()
        self.assertIsNotNone(result)
        self.assertEqual(result.getpixel((0, 0)), (1, 2, 3))

    def test_image_suffixes_include_webp_and_jpeg(self):
        self.assertTrue({".webp", ".jpeg", ".png"}.issubset(clipboard_image.IMAGE_SUFFIXES))


class TestClipboardRetry(ClipboardTestCase):
    def test_open_retries_until_lock_released(self):
        self.fake.open_failures = 4
        status = clipboard_image.write_image(Image.new("RGB", (3, 3), (1, 2, 3)))
        self.assertTrue(status.ok)
        self.assertEqual(status.retries, 5)
        self.assertEqual(self.fake.open_count, 6)  # 5 writes + 1 verification

    def test_open_gives_up_after_15_retries(self):
        self.fake.open_failures = 99
        with self.assertRaises(clipboard_image.ClipboardError) as ctx:
            clipboard_image.write_image(Image.new("RGB", (3, 3)))
        self.assertIn("15 attempts", str(ctx.exception))
        self.assertEqual(self.fake.open_count, 15)

    def test_retry_constants(self):
        self.assertEqual(clipboard_image.OPEN_RETRIES, 15)
        self.assertEqual(clipboard_image.OPEN_DELAY, 0.025)


if __name__ == "__main__":
    unittest.main(verbosity=2)
