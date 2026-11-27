"""Windows clipboard image transport for the selection/patch bridge.

PhotoCraft's desktop GUI exposes ``edit.copyMerged`` and ``edit.paste``, both of
which move pixels through the Windows clipboard. This module owns that boundary.

Details that matter:

* ``OpenClipboard()`` frequently fails for a few milliseconds right after
  ``edit.copyMerged`` because PhotoCraft or Clipboard History holds the lock.
  We retry 15 times at 25 ms instead of dropping the image on the floor.
* We publish BOTH formats: ``CF_DIB`` with a real 40-byte ``BITMAPINFOHEADER``
  and bottom-up BGR rows (accepted by Windows, Photoshop, PhotoCraft, etc.),
  and a registered ``PNG`` format for browsers and AI web interfaces.
* The Win32 path uses ``GlobalAlloc(GMEM_MOVEABLE)`` / ``GlobalLock`` /
  ``GlobalUnlock`` so the clipboard owns its own copy of the bytes.
* After writing we read back and verify an image is present, and return a
  clear status object instead of silently succeeding.

The transport is a swappable backend so headless tests (and the mock server)
can run the whole bridge without touching the user's real clipboard.
"""

from __future__ import annotations

import io
import struct
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image

__all__ = [
    "ClipboardError",
    "ClipboardStatus",
    "MemoryBackend",
    "Win32Backend",
    "clear_clipboard",
    "dib_to_image",
    "get_backend",
    "image_to_dib",
    "read_image",
    "set_backend",
    "verify_image",
    "write_image",
]

CF_DIB = 8
PNG_FORMAT = "PNG"
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tif", ".tiff"}
OPEN_RETRIES = 15
OPEN_DELAY = 0.025
GMEM_MOVEABLE = 0x0002


class ClipboardError(RuntimeError):
    """The clipboard could not be opened, read or written."""


@dataclass(frozen=True)
class ClipboardStatus:
    """Result of a clipboard write, with honest per-format feedback."""

    ok: bool
    dib: bool = False
    png: bool = False
    verified: bool = False
    retries: int = 0
    detail: str = ""

    @property
    def message(self) -> str:
        if not self.ok:
            return f"Clipboard failed: {self.detail}"
        parts = []
        if self.dib:
            parts.append("DIB")
        if self.png:
            parts.append("PNG")
        if self.verified:
            parts.append("verified")
        return "Clipboard: " + "+".join(parts) if parts else "Clipboard written"


# --------------------------------------------------------------- conversions
def dib_to_image(data: bytes) -> Image.Image | None:
    """Turn raw ``CF_DIB`` bytes into a PIL image, preserving the DIB header."""
    if len(data) < 40:
        return None
    header_size = struct.unpack("<I", data[0:4])[0]
    if header_size < 40 or header_size > len(data):
        return None
    file_header = struct.pack("<2sIHHI", b"BM", 14 + len(data), 0, 0, 14 + header_size)
    try:
        image = Image.open(io.BytesIO(file_header + data))
        image.load()
    except Exception:
        return None
    return image


def image_to_dib(image: Image.Image) -> bytes:
    """Encode as raw CF_DIB: 40-byte BITMAPINFOHEADER + bottom-up BGR pixels.

    No BITMAPFILEHEADER. PIL writes BMP with a 14-byte file header followed by
    the DIB, so stripping the first 14 bytes yields exactly what CF_DIB wants.
    """
    rgb = image.convert("RGB")
    buffer = io.BytesIO()
    rgb.save(buffer, "BMP")
    raw = buffer.getvalue()
    header_size = struct.unpack("<I", raw[14:18])[0]
    if header_size < 40:
        raise ClipboardError("PIL produced an unexpected BMP header")
    return raw[14:]


def image_to_png(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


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

    def _open(self, retries: int = OPEN_RETRIES, delay: float = OPEN_DELAY):
        """Open the clipboard with retries; return (module, attempts)."""
        win32clipboard = self._clip()
        last: Exception | None = None
        for attempt in range(1, max(1, retries) + 1):
            try:
                win32clipboard.OpenClipboard()
                return win32clipboard, attempt
            except Exception as exc:
                last = exc
                if attempt < retries:
                    time.sleep(delay)
        raise ClipboardError(
            f"Could not open the clipboard after {retries} attempts: {last}"
        )

    def read(self) -> Image.Image | None:
        """Read any image format the clipboard currently holds.

        Browsers publish different formats when you right-click "Copy image":
        Chrome/Edge usually offer a registered ``PNG``, sometimes ``CF_DIBV5``,
        and copying a file puts ``CF_HDROP`` on the clipboard. We try, in order:
        registered PNG, ``PIL.ImageGrab`` (which understands CF_DIBV5, CF_DIB
        and CF_HDROP file lists), then raw ``CF_DIB``.
        """
        win32clipboard, _ = self._open()
        try:
            png_id = win32clipboard.RegisterClipboardFormat(PNG_FORMAT)
            if win32clipboard.IsClipboardFormatAvailable(png_id):
                data = win32clipboard.GetClipboardData(png_id)
                if isinstance(data, bytes):
                    try:
                        image = Image.open(io.BytesIO(data))
                        image.load()
                        return image
                    except Exception:
                        pass  # fall through to the other formats
            grabbed = self._grab_clipboard()
            if grabbed is not None:
                return grabbed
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

    @staticmethod
    def _grab_clipboard() -> Image.Image | None:
        """``PIL.ImageGrab`` fallback: CF_DIBV5, CF_DIB and CF_HDROP file lists."""
        try:
            from PIL import ImageGrab
        except ImportError:  # pragma: no cover - Windows PIL ships it
            return None
        try:
            grabbed = ImageGrab.grabclipboard()
        except Exception:
            return None
        if isinstance(grabbed, Image.Image):
            return grabbed
        if isinstance(grabbed, list):
            for item in grabbed:
                candidate = Path(str(item))
                if candidate.is_file() and candidate.suffix.lower() in IMAGE_SUFFIXES:
                    try:
                        image = Image.open(candidate)
                        image.load()
                        return image
                    except Exception:
                        continue
        return None

    def write(self, image: Image.Image) -> ClipboardStatus:
        """Publish CF_DIB + PNG with retries, then verify the result."""
        png_bytes = image_to_png(image)
        dib_bytes = image_to_dib(image)

        win32clipboard, attempts = self._open()
        try:
            win32clipboard.EmptyClipboard()

            # CF_DIB via GlobalAlloc(GMEM_MOVEABLE) so Windows owns the buffer.
            try:
                import win32con  # type: ignore[import-not-found]

                flags = getattr(win32con, "GMEM_MOVEABLE", GMEM_MOVEABLE)
            except Exception:
                flags = GMEM_MOVEABLE
            handle = win32clipboard.GlobalAlloc(flags, len(dib_bytes))
            if not handle:
                raise ClipboardError("GlobalAlloc failed for CF_DIB")
            try:
                target = win32clipboard.GlobalLock(handle)
                if not target:
                    raise ClipboardError("GlobalLock failed for CF_DIB")
                try:
                    win32clipboard.memmove(target, dib_bytes)
                finally:
                    win32clipboard.GlobalUnlock(handle)
                win32clipboard.SetClipboardData(CF_DIB, handle)
                handle = None  # clipboard owns it now
            finally:
                if handle:
                    try:
                        win32clipboard.GlobalFree(handle)
                    except Exception:
                        pass

            png_id = win32clipboard.RegisterClipboardFormat(PNG_FORMAT)
            win32clipboard.SetClipboardData(png_id, png_bytes)
        except ClipboardError:
            raise
        except Exception as exc:
            raise ClipboardError(f"Could not write the clipboard image: {exc}") from exc
        finally:
            try:
                win32clipboard.CloseClipboard()
            except Exception:  # pragma: no cover - already closed
                pass

        verified = self.read() is not None
        return ClipboardStatus(
            ok=True, dib=True, png=True, verified=verified, retries=attempts
        )

    def clear(self) -> None:
        win32clipboard, _ = self._open()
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
        self.last_status: ClipboardStatus | None = None

    def read(self) -> Image.Image | None:
        return self.image.copy() if self.image is not None else None

    def write(self, image: Image.Image) -> ClipboardStatus:
        self.image = image.copy()
        self.writes += 1
        self.last_status = ClipboardStatus(
            ok=True, dib=True, png=True, verified=True, retries=1
        )
        return self.last_status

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


def verify_image() -> bool:
    """True when the clipboard currently holds a decodable image."""
    return read_image() is not None


def write_image(image: Image.Image) -> ClipboardStatus:
    """Put ``image`` on the clipboard as CF_DIB + PNG and verify it."""
    if image is None:
        raise ClipboardError("No image to write.")
    result = get_backend().write(image)
    if isinstance(result, ClipboardStatus):
        return result
    # Backwards compatibility with simple/custom backends.
    ok = verify_image()
    return ClipboardStatus(ok=ok, dib=ok, png=ok, verified=ok, retries=1)


def clear_clipboard() -> None:
    """Empty the clipboard, releasing any large image it was holding."""
    get_backend().clear()
