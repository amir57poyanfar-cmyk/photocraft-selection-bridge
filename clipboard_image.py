"""Windows clipboard image transport for the selection/patch bridge.

PhotoCraft's desktop GUI exposes ``edit.copyMerged`` and ``edit.paste``, both of
which move pixels through the Windows clipboard. This module owns that boundary.

Details that matter:

* PhotoCraft publishes images under the registered ``PNG`` format as well as
  ``CF_DIB``. PNG is lossless and avoids hand-building a DIB header.
* ``CF_DIB`` has no ``BITMAPFILEHEADER``. Prepend only the 14-byte file header;
  keep the DIB's own header untouched.
* The clipboard is opened and closed inside one function, with ``CloseClipboard``
  in ``finally`` so a failure cannot lock the clipboard for the session.

The transport is a swappable backend so headless tests (and the mock server) can
run the whole bridge without touching the user's real clipboard.
"""

from __future__ import annotations

import io
import struct
import time
from typing import Any

from PIL import Image

__all__ = [
    "ClipboardError",
    "MemoryBackend",
    "Win32Backend",
    "clear_clipboard",
    "dib_to_image",
    "get_backend",
    "image_to_dib",
    "read_image",
    "set_backend",
    "write_image",
]

CF_DIB = 8
PNG_FORMAT = "PNG"


class ClipboardError(RuntimeError):
    """The clipboard could not be opened, read or written."""


# --------------------------------------------------------------- conversions
def dib_to_image(data: bytes) -> Image.Image | None:
    """Turn raw ``CF_DIB`` bytes into a PIL image, preserving the DIB header."""
    if len(data) < 40:
        return None
    header_size = struct.unpack("<I", data[0:4])[0]
    if header_size < 40 or header_size > len(data):
        return None
    file_header = struct.pack("<2sIHHI", b"BM", 14 + len(data), 0, 0, 14 + header_size)
    image = Image.open(io.BytesIO(file_header + data))
    image.load()
    return image


def image_to_dib(image: Image.Image) -> bytes:
    """Encode ``image`` as raw ``CF_DIB`` bytes (no BITMAPFILEHEADER)."""
    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, "BMP")
    return buffer.getvalue()[14:]


# ------------------------------------------------------------------ backends
class Win32Backend:
    """Real Windows clipboard via pywin32."""

    def __init__(self, module: Any = None) -> None:
        self._module = module

    def _clip(self):
        if self._module is not None:
            return self._module
        try:
            import win32clipboard
        except ImportError as exc:  # pragma: no cover - dependency declared
            raise ClipboardError(
                "pywin32 is required for clipboard transport. Install it with: pip install pywin32"
            ) from exc
        return win32clipboard

    def _open(self, retries: int = 6, delay: float = 0.05):
        win32clipboard = self._clip()
        last: Exception | None = None
        for _ in range(max(1, retries)):
            try:
                win32clipboard.OpenClipboard()
                return win32clipboard
            except Exception as exc:
                last = exc
                time.sleep(delay)
        raise ClipboardError(f"Could not open the clipboard: {last}")

    def read(self) -> Image.Image | None:
        win32clipboard = self._open()
        try:
            png_id = win32clipboard.RegisterClipboardFormat(PNG_FORMAT)
            if win32clipboard.IsClipboardFormatAvailable(png_id):
                data = win32clipboard.GetClipboardData(png_id)
                image = Image.open(io.BytesIO(data))
                image.load()
                return image
            if win32clipboard.IsClipboardFormatAvailable(CF_DIB):
                return dib_to_image(win32clipboard.GetClipboardData(CF_DIB))
            return None
        except ClipboardError:
            raise
        except Exception as exc:
            raise ClipboardError(f"Could not read the clipboard image: {exc}") from exc
        finally:
            try:
                win32clipboard.CloseClipboard()
            except Exception:  # pragma: no cover - already closed
                pass

    def write(self, image: Image.Image) -> None:
        png_buffer = io.BytesIO()
        image.save(png_buffer, "PNG")
        png_bytes = png_buffer.getvalue()
        dib_bytes = image_to_dib(image)

        win32clipboard = self._open()
        try:
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardData(CF_DIB, dib_bytes)
            try:
                png_id = win32clipboard.RegisterClipboardFormat(PNG_FORMAT)
                win32clipboard.SetClipboardData(png_id, png_bytes)
            except Exception:
                # CF_DIB alone is enough for most pastes; PNG preserves alpha.
                pass
        except ClipboardError:
            raise
        except Exception as exc:
            raise ClipboardError(f"Could not write the clipboard image: {exc}") from exc
        finally:
            try:
                win32clipboard.CloseClipboard()
            except Exception:  # pragma: no cover - already closed
                pass

    def clear(self) -> None:
        win32clipboard = self._open()
        try:
            win32clipboard.EmptyClipboard()
        except Exception as exc:
            raise ClipboardError(f"Could not clear the clipboard: {exc}") from exc
        finally:
            try:
                win32clipboard.CloseClipboard()
            except Exception:  # pragma: no cover - already closed
                pass


class MemoryBackend:
    """In-process clipboard: used by tests and the mock PhotoCraft server."""

    def __init__(self) -> None:
        self.image: Image.Image | None = None
        self.writes = 0

    def read(self) -> Image.Image | None:
        return self.image.copy() if self.image is not None else None

    def write(self, image: Image.Image) -> None:
        self.image = image.copy()
        self.writes += 1

    def clear(self) -> None:
        self.image = None


_backend: Any = None


def get_backend() -> Any:
    global _backend
    if _backend is None:
        _backend = Win32Backend()
    return _backend


def set_backend(backend: Any) -> Any:
    """Swap the transport; returns the previous backend so callers can restore."""
    global _backend
    previous = _backend
    _backend = backend
    return previous


# -------------------------------------------------------------- public surface
def read_image() -> Image.Image | None:
    """Current clipboard image, or None. PNG is preferred over CF_DIB."""
    return get_backend().read()


def write_image(image: Image.Image) -> None:
    """Put ``image`` on the clipboard as both CF_DIB and registered PNG."""
    if image is None:
        raise ClipboardError("No image to write.")
    get_backend().write(image)


def clear_clipboard() -> None:
    """Empty the clipboard, releasing any large image it was holding."""
    get_backend().clear()
