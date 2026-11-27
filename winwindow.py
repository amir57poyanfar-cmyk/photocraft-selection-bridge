"""PhotoCraft window tracking: pure geometry plus thin Win32 bindings.

The floating bar anchors to the PhotoCraft window by process id. Geometry is
kept pure so it can be tested without Windows or Tk.
"""

from __future__ import annotations

import ctypes
import logging
import sys
from dataclasses import dataclass
from typing import Iterable

try:
    import ctypes.wintypes as wintypes
except Exception:  # pragma: no cover - non-Windows
    wintypes = None  # type: ignore[assignment]

log = logging.getLogger(__name__)
IS_WINDOWS = sys.platform == "win32"

HIDDEN = "hidden"
PILL = "pill"
BAR = "bar"


@dataclass(frozen=True)
class Rect:
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return max(0, self.right - self.left)

    @property
    def height(self) -> int:
        return max(0, self.bottom - self.top)

    @property
    def area(self) -> int:
        return self.width * self.height

    @property
    def center_x(self) -> int:
        return self.left + self.width // 2

    def as_tuple(self) -> tuple[int, int, int, int]:
        return (self.left, self.top, self.right, self.bottom)

    @classmethod
    def from_tuple(cls, values: Iterable[int]) -> "Rect | None":
        try:
            left, top, right, bottom = (int(v) for v in values)
        except (TypeError, ValueError):
            return None
        if right <= left or bottom <= top:
            return None
        return cls(left, top, right, bottom)


def _clamp(value: int, low: int, high: int) -> int:
    if high < low:
        return low
    return max(low, min(value, high))


def clamp_inside(window: Rect, width: int, height: int, margin: int = 12) -> tuple[int, int]:
    x = window.left + (window.width - width) // 2
    y = window.bottom - height - margin
    x = _clamp(x, window.left + margin, window.right - width - margin)
    y = _clamp(y, window.top + margin, window.bottom - height - margin)
    return x, y


def bottom_center(window: Rect, width: int, height: int, margin: int = 18) -> tuple[int, int]:
    return clamp_inside(window, width, height, margin)


def corner_pill(window: Rect, width: int, height: int, margin: int = 14) -> tuple[int, int]:
    x = window.right - width - margin
    y = window.bottom - height - margin
    x = _clamp(x, window.left + margin, window.right - width - margin)
    y = _clamp(y, window.top + margin, window.bottom - height - margin)
    return x, y


def anchor_for(mode: str, window: Rect, width: int, height: int) -> tuple[int, int]:
    if mode == PILL:
        return corner_pill(window, width, height)
    return bottom_center(window, width, height)


def decide_mode(
    *,
    photo_running: bool,
    photo_minimized: bool,
    photo_foreground: bool,
    our_foreground: bool,
    user_expanded: bool = False,
    has_slot: bool = False,
) -> str:
    """The bar expands when a slot is pinned or the user opened it by hand."""
    if not photo_running:
        return HIDDEN
    if photo_minimized:
        return HIDDEN
    if not (photo_foreground or our_foreground):
        return HIDDEN
    if user_expanded or has_slot:
        return BAR
    return PILL


if IS_WINDOWS:  # pragma: no cover - exercised only on Windows
    _user32 = ctypes.windll.user32
    _kernel32 = ctypes.windll.kernel32
    _WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    GW_OWNER = 4
    SW_SHOWNOACTIVATE = 4
    SW_HIDE = 0
else:  # pragma: no cover
    _user32 = None
    _kernel32 = None
    _WNDENUMPROC = None
    GW_OWNER = 4
    SW_SHOWNOACTIVATE = 4
    SW_HIDE = 0


def set_dpi_aware() -> None:
    if not IS_WINDOWS:
        return
    try:  # pragma: no cover
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        return
    except Exception:
        pass
    try:  # pragma: no cover
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
        return
    except Exception:
        pass
    try:  # pragma: no cover
        ctypes.windll.user32.SetProcessDpiAware()
    except Exception:
        log.debug("Could not set DPI awareness", exc_info=True)


def get_window_pid(hwnd: int) -> int:
    if not IS_WINDOWS or not hwnd:
        return 0
    pid = ctypes.c_ulong(0)
    try:  # pragma: no cover
        _user32.GetWindowThreadProcessId(ctypes.c_void_p(hwnd), ctypes.byref(pid))
    except Exception:
        return 0
    return int(pid.value)


def get_window_rect(hwnd: int) -> Rect | None:
    if not IS_WINDOWS or not hwnd or wintypes is None:
        return None
    rect = wintypes.RECT()
    try:  # pragma: no cover
        if not _user32.GetWindowRect(ctypes.c_void_p(hwnd), ctypes.byref(rect)):
            return None
    except Exception:
        return None
    return Rect(rect.left, rect.top, rect.right, rect.bottom)


def is_window_visible(hwnd: int) -> bool:
    if not IS_WINDOWS or not hwnd:
        return False
    try:  # pragma: no cover
        return bool(_user32.IsWindowVisible(ctypes.c_void_p(hwnd)))
    except Exception:
        return False


def is_minimized(hwnd: int) -> bool:
    if not IS_WINDOWS or not hwnd:
        return False
    try:  # pragma: no cover
        return bool(_user32.IsIconic(ctypes.c_void_p(hwnd)))
    except Exception:
        return False


def get_foreground_window() -> int:
    if not IS_WINDOWS:
        return 0
    try:  # pragma: no cover
        return int(_user32.GetForegroundWindow() or 0)
    except Exception:
        return 0


def foreground_is_one_of(pids: Iterable[int]) -> bool:
    wanted = {int(p) for p in pids if p}
    if not wanted:
        return False
    hwnd = get_foreground_window()
    return bool(hwnd and get_window_pid(hwnd) in wanted)


def find_main_window(pid: int) -> int | None:
    """Largest visible, unowned top-level window belonging to ``pid``."""
    if not IS_WINDOWS or not pid or _WNDENUMPROC is None:
        return None
    best: int | None = None
    best_area = 0

    def callback(hwnd, _lparam):  # pragma: no cover - called by Windows
        nonlocal best, best_area
        try:
            if not is_window_visible(hwnd):
                return True
            if _user32.GetWindow(ctypes.c_void_p(hwnd), GW_OWNER):
                return True
            if get_window_pid(hwnd) != pid:
                return True
            rect = get_window_rect(hwnd)
            if rect is None or rect.width < 200 or rect.height < 150:
                return True
            if rect.area > best_area:
                best, best_area = int(hwnd), rect.area
        except Exception:
            pass
        return True

    try:  # pragma: no cover
        _user32.EnumWindows(_WNDENUMPROC(callback), 0)
    except Exception:
        log.debug("EnumWindows failed", exc_info=True)
        return None
    return best


def show_without_activating(hwnd: int) -> None:
    if not IS_WINDOWS or not hwnd:
        return
    try:  # pragma: no cover
        _user32.ShowWindow(ctypes.c_void_p(hwnd), SW_SHOWNOACTIVATE)
    except Exception:
        log.debug("ShowWindow failed", exc_info=True)


def hide_window(hwnd: int) -> None:
    if not IS_WINDOWS or not hwnd:
        return
    try:  # pragma: no cover
        _user32.ShowWindow(ctypes.c_void_p(hwnd), SW_HIDE)
    except Exception:
        log.debug("ShowWindow hide failed", exc_info=True)


def pid_is_alive(pid: int) -> bool:
    if not pid:
        return False
    if not IS_WINDOWS:
        try:
            import os

            os.kill(pid, 0)
            return True
        except OSError:
            return False
    STILL_ACTIVE = 259  # pragma: no cover
    handle = _kernel32.OpenProcess(0x1000, False, int(pid))  # pragma: no cover
    if not handle:
        return False
    try:  # pragma: no cover
        code = ctypes.c_ulong(0)
        if not _kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return False
        return code.value == STILL_ACTIVE
    finally:  # pragma: no cover
        _kernel32.CloseHandle(handle)


def find_pid_by_name(names: Iterable[str]) -> int | None:
    if not IS_WINDOWS:
        return None
    import subprocess

    wanted = {n.lower() for n in names}
    try:  # pragma: no cover
        out = subprocess.run(
            ["tasklist", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception:  # pragma: no cover
        return None
    for line in out.stdout.splitlines():
        parts = [p.strip('"') for p in line.split('","')]
        if len(parts) < 2:
            continue
        if parts[0].strip('"').lower() in wanted:
            try:
                return int(parts[1].strip('"'))
            except ValueError:
                continue
    return None


def toplevel_hwnd(widget_id: int) -> int:
    if not IS_WINDOWS or not widget_id:
        return 0
    try:  # pragma: no cover
        return int(_user32.GetParent(ctypes.c_void_p(widget_id)) or widget_id)
    except Exception:
        return int(widget_id)
