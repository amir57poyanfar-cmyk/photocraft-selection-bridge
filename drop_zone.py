"""Headless logic for native drag & drop and clipboard image ingestion.

The Win32 message plumbing lives in ``ui.py``; this module holds the pure,
testable parts: file filtering, ``WM_DROPFILES`` parsing, the physical Ctrl+V
keycode check, and the single source of truth for 64-bit Win32 signatures.

Getting the ctypes signatures right matters: on 64-bit Windows the default
``c_int``/``c_long`` conversions silently truncate HWND/WPARAM/LPARAM pointers,
which turns a harmless window message into an access violation or a
``ctypes.ArgumentError`` on every paint.
"""

from __future__ import annotations

import ctypes
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from patch_manager import ALLOWED_IMAGE_SUFFIXES, PatchError

WM_DROPFILES = 0x0233
VK_V = 86  # physical V key, layout-independent (Persian keysym is "و")

CF_HDROP = 15
DROPFILESTRUCT_SIZE = 20
MAX_DROPPED_FILES = 16

GWL_WNDPROC = -4


@dataclass(frozen=True)
class DropResult:
    paths: tuple[Path, ...]
    rejected: tuple[str, ...] = ()

    @property
    def first(self) -> Path | None:
        return self.paths[0] if self.paths else None


def is_image_file(path: str | Path) -> bool:
    return Path(path).suffix.lower() in ALLOWED_IMAGE_SUFFIXES


def filter_image_files(paths: Iterable[str | Path]) -> DropResult:
    """Keep supported image files, ignore the rest, cap the batch."""
    accepted: list[Path] = []
    rejected: list[str] = []
    for raw in paths:
        path = Path(str(raw)).expanduser()
        if is_image_file(path) and path.is_file():
            if len(accepted) < MAX_DROPPED_FILES:
                accepted.append(path)
        else:
            rejected.append(str(raw))
    return DropResult(tuple(accepted), tuple(rejected))


def parse_dropfiles_lparam(
    h_drop: int, *, max_files: int = MAX_DROPPED_FILES, shell32: Any = None
) -> list[str]:
    """Read a ``WM_DROPFILES`` HDROP handle into a list of file paths.

    Uses ``DragQueryFileW`` from shell32. The handle is always released with
    ``DragFinish``. ``shell32`` can be injected in headless tests.
    """
    if not h_drop:
        return []
    if shell32 is None:  # pragma: no cover - Windows only
        shell32 = ctypes.windll.shell32
    query = shell32.DragQueryFileW
    if hasattr(query, "argtypes"):
        query.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_wchar_p, ctypes.c_uint]
        query.restype = ctypes.c_uint

    count = query(ctypes.c_void_p(h_drop), 0xFFFFFFFF, None, 0)
    paths: list[str] = []
    try:
        for index in range(min(int(count), max_files)):
            length = query(ctypes.c_void_p(h_drop), index, None, 0)
            buffer = ctypes.create_unicode_buffer(int(length) + 1)
            query(ctypes.c_void_p(h_drop), index, buffer, int(length) + 1)
            paths.append(buffer.value)
    finally:
        shell32.DragFinish(h_drop)
    return paths


def is_paste_key(event: Any) -> bool:
    """True for Ctrl+V regardless of the keyboard layout's keysym."""
    return int(getattr(event, "keycode", 0) or 0) == VK_V


def accept_files(hwnd: int) -> bool:
    """Register the top-level window as a native drop target."""
    if not hwnd:
        return False
    try:
        return bool(ctypes.windll.shell32.DragAcceptFiles(ctypes.c_void_p(hwnd), True))
    except Exception:  # pragma: no cover - non-Windows
        return False


def reject_files(hwnd: int) -> bool:
    """Unregister native drop acceptance on exit."""
    if not hwnd:
        return False
    try:
        return bool(ctypes.windll.shell32.DragAcceptFiles(ctypes.c_void_p(hwnd), False))
    except Exception:  # pragma: no cover - non-Windows
        return False


# ---------------------------------------------------------------------------
# 64-bit-safe window procedure plumbing
# ---------------------------------------------------------------------------
def win32_types() -> tuple[Any, Any, Any, Any]:
    """Return (HWND, UINT, WPARAM, LPARAM) from ctypes.wintypes."""
    from ctypes import wintypes

    return wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM


def configure_wndproc_signatures(user32: Any = None) -> Any:
    """Set explicit 64-bit signatures on the Win32 window-proc functions.

    Call once before subclassing. ``CallWindowProcW`` takes *integers* for
    wParam/lParam (WPARAM/LPARAM are pointer-sized integers), NOT ``c_void_p``
    instances. Passing c_void_p there raises ``ctypes.ArgumentError`` on every
    forwarded message. Idempotent and safe to call repeatedly.
    """
    if user32 is None:  # pragma: no cover - Windows only
        user32 = ctypes.windll.user32
    hwnd_t, uint_t, wparam_t, lparam_t = win32_types()

    set_ptr = user32.SetWindowLongPtrW
    set_ptr.restype = ctypes.c_void_p
    set_ptr.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]

    get_ptr = user32.GetWindowLongPtrW
    get_ptr.restype = ctypes.c_void_p
    get_ptr.argtypes = [ctypes.c_void_p, ctypes.c_int]

    call = user32.CallWindowProcW
    # LRESULT is signed pointer-sized: c_ssize_t on 64-bit, c_long on 32-bit.
    call.restype = ctypes.c_ssize_t if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_long
    call.argtypes = [ctypes.c_void_p, hwnd_t, uint_t, wparam_t, lparam_t]
    return user32


def wndproc_type() -> Any:
    """The ctypes callback signature for a 64-bit-safe WNDPROC."""
    hwnd_t, uint_t, wparam_t, lparam_t = win32_types()
    result = ctypes.c_ssize_t if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_long
    return ctypes.WINFUNCTYPE(result, hwnd_t, uint_t, wparam_t, lparam_t)


def call_original_wndproc(
    old_wndproc: int, hwnd: int, msg: int, wparam: int, lparam: int, user32: Any = None
) -> int:
    """Forward a message to the previous WNDPROC with correct integer types."""
    if not old_wndproc:
        return 0
    if user32 is None:  # pragma: no cover - Windows only
        user32 = ctypes.windll.user32
    return int(user32.CallWindowProcW(
        ctypes.c_void_p(old_wndproc), ctypes.c_void_p(hwnd),
        int(msg), int(wparam), int(lparam),
    ))
