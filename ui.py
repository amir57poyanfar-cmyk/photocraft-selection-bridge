"""Native-looking PhotoCraft sidebar tab panel for Selection & Patch Bridge.

No window is created at import time. ``main()`` builds the Tk UI; all logic is
delegated to :class:`patch_manager.PatchManager` so it can be tested headlessly.

The panel is styled to sit alongside PhotoCraft's own ``Layers | Channels |
Paths`` tabs: flat matte gray, square corners, Segoe UI text, no neon, no
glow, no chroma key. It docks flush into the lower-right sidebar column.

Win32 drag & drop uses ``DragAcceptFiles`` plus a 64-bit-safe WNDPROC hook;
Ctrl+V uses physical keycode 86 (works on Persian and English layouts).
"""

from __future__ import annotations

import argparse
import ctypes
import logging
import queue
import subprocess
import sys
import time
import tkinter as tk
from pathlib import Path
from typing import Any

import customtkinter as ctk
from PIL import Image, ImageTk

import drop_zone
import rtl
import winwindow
from config import Config, FIT_ASPECT, FIT_EXACT, FORMATS, get_config
from patch_manager import PatchError, PatchManager
from photocraft_client import PhotocraftError

log = logging.getLogger(__name__)
BRIDGE_LOG = Path(__file__).resolve().parent / "bridge.log"
LOG_MAX_BYTES = 2 * 1024 * 1024  # rotate at 2 MB; a broken WndProc filled 235 MB


def setup_bridge_logging() -> None:
    """Write every startup/import/Tk failure to bridge.log (no console under pythonw)."""
    try:
        from logging.handlers import RotatingFileHandler

        BRIDGE_LOG.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(
            str(BRIDGE_LOG), maxBytes=LOG_MAX_BYTES, backupCount=2, encoding="utf-8"
        )
        handler.setFormatter(logging.Formatter(
            "%(asctime)s %(levelname)-7s %(name)s %(message)s", "%Y-%m-%d %H:%M:%S"
        ))
        root = logging.getLogger()
        root.setLevel(logging.INFO)
        root.addHandler(handler)
        root.info("=== toolbar start (pid=%s) ===", __import__("os").getpid())
    except Exception:
        pass


# --------------------------------------------------------- native PhotoCraft palette
# Flat matte gray, square corners, crisp Segoe UI. No neon, no chroma key.
TAB_BAR = "#383838"        # tab strip background
PANEL = "#535353"          # panel body / active tab fill
TOOLBAR = "#4A4A4A"        # compact toolbar strip
FOOTER = "#474747"         # bottom utility strip
WELL = "#383838"           # recessed thumbnail / drop well
DROP_WELL = "#3E3E3E"      # replacement drop well
DIVIDER = "#424242"        # 1px separators and well borders
OUTER = "#2B2B2B"          # outer 1px panel border
TAB_TOP = "#6E6E6E"        # subtle top highlight on active tab
WELL_BORDER = "#686868"    # recessed well border
TEXT = "#FFFFFF"           # crisp white tab text
TEXT_BODY = "#E0E0E0"      # primary body text
TEXT_SUB = "#A8A8A8"       # secondary body text
TEXT_SECTION = "#BDBDBD"   # section labels / coordinates
TEXT_DROP = "#CCCCCC"      # drop well / status text
TEXT_BUTTON = "#EAEAEA"    # secondary button text
ACCENT = "#1473E6"         # native blue primary / checkbox / drag highlight
ACCENT_HOVER = "#2680EB"
BUTTON = "#424242"
BUTTON_HOVER = "#4E4E4E"
OK = "#1473E6"
WARN = "#FFB020"
BAD = "#FF6B6B"
FONT_FAMILY = "Segoe UI"

TRACK_MS = 220
POLL_MS = 1200

# Expanded panel and collapsed native tab strip.
BAR_WIDTH = 282
BAR_HEIGHT = 488
TAB_WIDTH = 282
TAB_HEIGHT = 28

# Exact PhotoCraft right-sidebar inner bounds, relative to the host rect.
SIDEBAR_WIDTH = 278
SIDEBAR_RIGHT_INSET = 4       # dock_right = pc_right - 4
SIDEBAR_BOTTOM_INSET = 26     # dock_bottom = pc_bottom - 26 (status bar)
SIDEBAR_TOP_OFFSET = 74       # full-tab dock starts under the top options bar
DOCK_MAGNET_DISTANCE = 60     # px proximity that triggers magnetic docking

DOCK_LOWER = "lower"          # default: below the Layers list
DOCK_FULL = "full"            # full-height sidebar tab under the options bar


def sidebar_bounds(rect: Any) -> tuple[int, int, int, int]:
    """Return ``(dock_left, dock_right, dock_bottom, dock_top)`` for the sidebar.

    ``dock_right`` sits 4px inside PhotoCraft's right edge; ``dock_left`` is
    exactly one sidebar column (278px) further in, so the panel never spills
    onto the canvas. ``dock_bottom`` clears the bottom status bar.
    """
    dock_right = rect.right - SIDEBAR_RIGHT_INSET
    dock_left = dock_right - SIDEBAR_WIDTH
    dock_bottom = rect.bottom - SIDEBAR_BOTTOM_INSET
    dock_top = rect.top + SIDEBAR_TOP_OFFSET
    return dock_left, dock_right, dock_bottom, dock_top


def dock_position(
    rect: Any,
    width: int = BAR_WIDTH,
    height: int = BAR_HEIGHT,
    mode: str = DOCK_LOWER,
) -> tuple[int, int]:
    """Exact dock origin for either lower-sidebar or full-sidebar-tab mode."""
    dock_left, _dock_right, dock_bottom, dock_top = sidebar_bounds(rect)
    x = dock_left
    y = dock_bottom - height if mode == DOCK_LOWER else dock_top
    # Clamp inside the host window so small screens never lose the panel.
    x = max(rect.left, min(x, rect.right - width))
    y = max(rect.top, min(y, rect.bottom - height))
    return x, y


def sidebar_dock_position(rect: Any, width: int = BAR_WIDTH, height: int = BAR_HEIGHT) -> tuple[int, int]:
    """Backwards-compatible lower-sidebar dock position."""
    return dock_position(rect, width, height, DOCK_LOWER)


def near_sidebar(
    rect: Any,
    x: int,
    y: int,
    width: int = BAR_WIDTH,
    height: int = BAR_HEIGHT,
    distance: int = DOCK_MAGNET_DISTANCE,
) -> bool:
    """True when a dragged panel at ``(x, y)`` is inside/near the sidebar.

    Uses the *panel* rectangle against the sidebar column rectangle. The
    sidebar's top is the full-tab dock top, so both dock modes are covered.
    """
    dock_left, dock_right, dock_bottom, dock_top = sidebar_bounds(rect)
    return not (
        x + width < dock_left - distance
        or x > dock_right + distance
        or y + height < dock_top - distance
        or y > dock_bottom + distance
    )


def snap_dock_mode(
    rect: Any, y: int, height: int = BAR_HEIGHT
) -> str:
    """Upper half of the sidebar selects full-tab dock; lower half, lower dock."""
    _left, _right, dock_bottom, dock_top = sidebar_bounds(rect)
    midpoint = (dock_top + dock_bottom) // 2
    return DOCK_FULL if (y + height // 2) < midpoint else DOCK_LOWER


def snap_dock_position(
    rect: Any,
    x: int,
    y: int,
    width: int = BAR_WIDTH,
    height: int = BAR_HEIGHT,
    mode: str | None = None,
) -> tuple[int, int] | None:
    """Return the dock origin when a release should snap, else ``None``.

    Dragging into the upper half of the sidebar selects full-tab mode; the
    lower half selects the default lower dock. An explicit ``mode`` overrides
    that choice (used by the ``◫`` toggle button).
    """
    if not near_sidebar(rect, x, y, width, height):
        return None
    if mode is None:
        mode = snap_dock_mode(rect, y, height)
    return dock_position(rect, width, height, mode)


class PatchBridgeToolbar(ctk.CTk):
    """Floating native-style sidebar panel; no chroma key, no rounded corners."""

    def __init__(self, config: Config | None = None, core_pid: int = 0) -> None:
        super().__init__()
        self.cfg = config or get_config()
        self.core_pid = core_pid
        self.manager = PatchManager(config=self.cfg)
        self.user_expanded = True
        self.mode = winwindow.BAR
        self._destroyed = False
        self._jobs: dict[str, str] = {}
        self._events: queue.Queue[tuple[str, Any]] = queue.Queue()
        self._preview: ImageTk.PhotoImage | None = None
        self._started_at = time.monotonic()  # watchdog grace period
        self._user_moved = False             # drag-position lock
        self._drag: dict[str, Any] = {}
        self._dock_mode = DOCK_LOWER          # lower-sidebar / full-sidebar tab
        self._dock_highlight = False

        self.title("PhotoCraft Selection & Patch Bridge")
        self.overrideredirect(True)
        self.configure(fg_color=PANEL)
        self.attributes("-topmost", True)
        self.resizable(False, False)

        self._build_bar()
        self._build_tab()
        self._install_drop_target()
        self._apply_mode(winwindow.BAR, animate=False)
        self._position()
        self.deiconify()
        self.lift()
        self.attributes("-topmost", True)
        self.protocol("WM_DELETE_WINDOW", self.stop)
        self.bind("<Destroy>", lambda _e: self.stop(), add="+")
        self.bind("<Control-KeyPress>", self._on_ctrl_key, add="+")
        self.bind_all("<Control-KeyPress>", self._on_ctrl_key, add="+")
        self.bind("<Button-3>", self._show_context_menu, add="+")
        self._schedule("track", TRACK_MS, self._track)
        self._schedule("poll", POLL_MS, self._poll)
        self._schedule("events", 40, self._drain_events)
        self._schedule("position", 120, self._position)

    # ------------------------------------------------------------------ build
    @staticmethod
    def _font(size: int, weight: str | None = None) -> ctk.CTkFont:
        return ctk.CTkFont(family=FONT_FAMILY, size=size, weight=weight)

    def _section_label(self, parent: Any, text: str) -> None:
        ctk.CTkLabel(
            parent, text=text, text_color=TEXT_SECTION,
            font=self._font(11), anchor="w",
        ).pack(fill="x", padx=10, pady=(7, 4))

    @staticmethod
    def _separator(parent: Any) -> None:
        ctk.CTkFrame(parent, fg_color=DIVIDER, height=1).pack(fill="x", padx=10)

    def _build_bar(self) -> None:
        # 1px outer border, square corners, flat matte gray body.
        self.bar = ctk.CTkFrame(
            self, fg_color=PANEL, corner_radius=0, border_width=1, border_color=OUTER
        )
        self.bar.pack(fill="both", expand=True)

        # ------------------------------------------------------- tab strip
        tab_strip = ctk.CTkFrame(self.bar, fg_color=TAB_BAR, corner_radius=0, height=28)
        tab_strip.pack(fill="x")
        tab_strip.pack_propagate(False)

        active = ctk.CTkFrame(tab_strip, fg_color=PANEL, corner_radius=0)
        active.pack(side="left", fill="y", padx=(0, 2))
        ctk.CTkFrame(active, fg_color=TAB_TOP, height=2).pack(fill="x", side="top")
        ctk.CTkLabel(
            active, text="Patch Bridge", text_color=TEXT,
            font=self._font(11), anchor="w",
        ).pack(side="left", padx=(10, 10), fill="y")
        self._bind_drag(active)

        self.snap_btn = ctk.CTkButton(
            tab_strip, text="⌖", width=24, height=22, corner_radius=0,
            fg_color="transparent", hover_color=PANEL, text_color=TEXT_SUB,
            font=self._font(12), command=self._snap_back,
        )
        self.snap_btn.pack(side="right", padx=(0, 1))
        self.dock_btn = ctk.CTkButton(
            tab_strip, text="◫", width=24, height=22, corner_radius=0,
            fg_color="transparent", hover_color=PANEL, text_color=TEXT_SUB,
            font=self._font(12), command=self._toggle_dock_mode,
        )
        self.dock_btn.pack(side="right")
        self.collapse_btn = ctk.CTkButton(
            tab_strip, text="–", width=24, height=22, corner_radius=0,
            fg_color="transparent", hover_color=PANEL, text_color=TEXT_SUB,
            font=self._font(12), command=self._collapse,
        )
        self.collapse_btn.pack(side="right")
        self.menu_btn = ctk.CTkButton(
            tab_strip, text="≡", width=24, height=22, corner_radius=0,
            fg_color="transparent", hover_color=PANEL, text_color=TEXT_SUB,
            font=self._font(12), command=self._show_panel_menu,
        )
        self.menu_btn.pack(side="right")
        self._bind_drag(tab_strip)
        tab_strip.bind("<Double-Button-1>", lambda _e: self._collapse(), add="+")

        # ------------------------------------------- section 1: select/extract
        self.sel_badge = ctk.CTkLabel(
            self.bar, text="Selection: None", text_color=TEXT_BODY,
            font=self._font(11), anchor="w",
        )
        self.sel_badge.pack(fill="x", padx=10, pady=(9, 5))

        self.extract_btn = ctk.CTkButton(
            self.bar, text="Extract Selection", height=28, corner_radius=3,
            fg_color=ACCENT, hover_color=ACCENT_HOVER, text_color=TEXT,
            font=self._font(11), command=self._extract,
        )
        self.extract_btn.pack(fill="x", padx=10, pady=(0, 7))

        strip = ctk.CTkFrame(self.bar, fg_color=TOOLBAR, corner_radius=0, height=28)
        strip.pack(fill="x")
        strip.pack_propagate(False)
        ctk.CTkFrame(strip, fg_color=DIVIDER, height=1).pack(fill="x", side="top")
        self.auto_var = ctk.BooleanVar(value=bool(self.cfg.auto_copy_on_select))
        ctk.CTkCheckBox(
            strip, text="Auto", variable=self.auto_var, command=self._toggles_changed,
            onvalue=True, offvalue=False, text_color=TEXT_BODY,
            fg_color=TAB_BAR, hover_color=TAB_BAR, border_color=WELL_BORDER,
            checkmark_color=TEXT, font=self._font(10),
            checkbox_width=14, checkbox_height=14, corner_radius=2,
        ).pack(side="left", padx=(10, 6))
        self.format_var = ctk.StringVar(value=self.cfg.export_format)
        self.format_menu = ctk.CTkSegmentedButton(
            strip, values=list(FORMATS), variable=self.format_var, height=20,
            width=132, corner_radius=2, fg_color=TAB_BAR,
            selected_color="#666666", selected_hover_color="#707070",
            unselected_color=TAB_BAR, unselected_hover_color="#4A4A4A",
            text_color=TEXT_SUB, font=self._font(9), command=self._format_changed,
        )
        self.format_menu.pack(side="left")
        self.folder_btn = ctk.CTkButton(
            strip, text="📁", width=26, height=20, corner_radius=2,
            fg_color=TAB_BAR, hover_color="#666666", text_color=TEXT_BODY,
            font=self._font(11), command=self._choose_folder,
        )
        self.folder_btn.pack(side="right", padx=(0, 8))
        self.folder_btn.bind("<Button-3>", self._open_folder, add="+")
        ctk.CTkFrame(strip, fg_color=DIVIDER, height=1).pack(fill="x", side="bottom")

        # ------------------------------------------- section 2: locked preview
        self._separator(self.bar)
        self._section_label(self.bar, "Locked Patch")
        self.preview = ctk.CTkLabel(
            self.bar, text="No patch locked", corner_radius=2,
            fg_color=WELL, text_color=TEXT_SUB, font=self._font(10),
            border_width=1, border_color=WELL_BORDER,
        )
        self.preview.pack(fill="x", padx=10, ipady=26)  # ~82px well incl. text
        self.coords_label = ctk.CTkLabel(
            self.bar, text="X, Y · W×H", text_color=TEXT_SECTION,
            font=self._font(10), anchor="w",
        )
        self.coords_label.pack(fill="x", padx=10, pady=(3, 4))

        # ------------------------------------------- section 3: replacement
        self._separator(self.bar)
        self._section_label(self.bar, "Replacement Input")
        self.drop_zone = ctk.CTkFrame(
            self.bar, fg_color=DROP_WELL, corner_radius=2, border_width=1,
            border_color=WELL_BORDER, height=74,
        )
        self.drop_zone.pack(fill="x", padx=10)
        self.drop_zone.pack_propagate(False)
        self.drop_label = ctk.CTkLabel(
            self.drop_zone, text="Drop Image Here\nor Ctrl+V / Click to Browse",
            text_color=TEXT_DROP, font=self._font(10), justify="center",
        )
        self.drop_label.place(relx=0.5, rely=0.5, anchor="center")
        for widget in (self.drop_zone, self.drop_label):
            widget.bind("<Button-1>", lambda _e: self._browse(), add="+")
            widget.bind("<Button-3>", self._show_context_menu, add="+")
            widget.bind("<Enter>", self._drop_hover, add="+")
            widget.bind("<Leave>", self._drop_leave, add="+")

        self.paste_btn = ctk.CTkButton(
            self.bar, text="Paste from Clipboard", height=26, corner_radius=3,
            fg_color=BUTTON, hover_color=BUTTON_HOVER, text_color=TEXT_BUTTON,
            border_width=1, border_color=WELL_BORDER,
            font=self._font(10), command=self._paste_image,
        )
        self.paste_btn.pack(fill="x", padx=10, pady=(5, 5))

        # ------------------------------------------------------------ footer
        footer = ctk.CTkFrame(self.bar, fg_color=FOOTER, corner_radius=0, height=30)
        footer.pack(fill="x", side="bottom")
        ctk.CTkFrame(footer, fg_color="#3A3A3A", height=1).pack(fill="x", side="top")
        for text, command in (
            ("Undo", self._undo),
            ("Re-place", self._replace_again),
            ("Clear", self._clear_slot),
        ):
            ctk.CTkButton(
                footer, text=text, height=22, corner_radius=2,
                fg_color=BUTTON, hover_color=BUTTON_HOVER, text_color=TEXT_BUTTON,
                font=self._font(9), command=command,
            ).pack(side="left", padx=(6, 0))
        self.status = ctk.CTkLabel(
            footer, text="No selection", text_color=TEXT_DROP,
            font=self._font(9), anchor="w", wraplength=248,
        )
        self.status.pack(side="left", fill="x", expand=True, padx=(8, 6))

        # Hidden compatibility vars: existing helpers reference them.
        self.layer_var = ctk.BooleanVar(value=bool(self.cfg.create_extracted_layer))
        self.replace_var = ctk.BooleanVar(value=bool(self.cfg.replace_extracted_layer))
        self.aspect_var = ctk.BooleanVar(value=self.cfg.fit_mode == FIT_ASPECT)

    def _build_tab(self) -> None:
        """Collapsed 282x28 native tab strip with an expand button."""
        self.tab = ctk.CTkFrame(
            self, fg_color=TAB_BAR, corner_radius=0, border_width=1, border_color=OUTER
        )
        active = ctk.CTkFrame(self.tab, fg_color=PANEL, corner_radius=0)
        active.pack(side="left", fill="y", padx=(0, 2))
        ctk.CTkFrame(active, fg_color=TAB_TOP, height=2).pack(fill="x", side="top")
        ctk.CTkLabel(
            active, text="Patch Bridge", text_color=TEXT,
            font=self._font(11), anchor="w",
        ).pack(side="left", padx=(10, 10), fill="y")
        self.expand_btn = ctk.CTkButton(
            self.tab, text="▴", width=24, height=22, corner_radius=0,
            fg_color="transparent", hover_color=PANEL, text_color=TEXT_SUB,
            font=self._font(12), command=self._expand,
        )
        self.expand_btn.pack(side="right", padx=(0, 2))
        self._bind_drag(self.tab)
        self.tab.bind("<Double-Button-1>", lambda _e: self._expand(), add="+")

    # --------------------------------------------------------------- dragging
    def _bind_drag(self, widget: Any) -> None:
        widget.bind("<ButtonPress-1>", self._on_drag_start, add="+")
        widget.bind("<B1-Motion>", self._on_drag_move, add="+")
        widget.bind("<ButtonRelease-1>", self._on_drag_end, add="+")

    def _host_rect(self) -> Any:
        """PhotoCraft window rect, falling back to the screen work area."""
        pid = self.core_pid or winwindow.find_pid_by_name(
            ("photocraft.exe", "photocraft_core.exe")
        )
        hwnd = winwindow.find_main_window(pid) if pid else None
        rect = winwindow.get_window_rect(hwnd) if hwnd else None
        if rect is None:
            rect = winwindow.Rect(
                0, 0, int(self.winfo_screenwidth()), int(self.winfo_screenheight())
            )
        return rect

    def _panel_size(self) -> tuple[int, int]:
        return (
            (BAR_WIDTH, BAR_HEIGHT)
            if self.mode == winwindow.BAR
            else (TAB_WIDTH, TAB_HEIGHT)
        )

    def _set_dock_highlight(self, active: bool) -> None:
        if active == self._dock_highlight:
            return
        self._dock_highlight = active
        try:
            self.bar.configure(
                border_width=2 if active else 1,
                border_color=ACCENT if active else OUTER,
            )
            self.tab.configure(
                border_width=2 if active else 1,
                border_color=ACCENT if active else OUTER,
            )
        except Exception:  # pragma: no cover - torn down
            pass
        self._set_status(
            "Release to Dock in Sidebar" if active else "No selection",
            ACCENT if active else TEXT_SUB,
        )

    def _on_drag_start(self, event: Any) -> None:
        try:
            self._drag = {"x": event.x_root, "y": event.y_root,
                          "wx": self.winfo_x(), "wy": self.winfo_y()}
        except Exception:  # pragma: no cover
            self._drag = {}

    def _on_drag_move(self, event: Any) -> None:
        if not self._drag:
            return
        x = self._drag["wx"] + (event.x_root - self._drag["x"])
        y = self._drag["wy"] + (event.y_root - self._drag["y"])
        self.geometry(f"+{int(x)}+{int(y)}")
        self._user_moved = True
        width, height = self._panel_size()
        self._set_dock_highlight(
            near_sidebar(self._host_rect(), int(x), int(y), width, height)
        )

    def _on_drag_end(self, _event: Any) -> None:
        if self._drag:
            x, y = self.winfo_x(), self.winfo_y()
            width, height = self._panel_size()
            target = snap_dock_position(
                self._host_rect(), int(x), int(y), width, height
            )
            if target is not None:
                # Use the exact same half-decision snap_dock_position used.
                self._dock_mode = snap_dock_mode(self._host_rect(), int(y), height)
                self.geometry(f"{width}x{height}+{target[0]}+{target[1]}")
                self._user_moved = False  # locked into the sidebar again
        self._drag = {}
        self._set_dock_highlight(False)

    def _snap_back(self) -> None:
        self._user_moved = False
        self._position()

    def _toggle_dock_mode(self) -> None:
        self._dock_mode = DOCK_FULL if self._dock_mode == DOCK_LOWER else DOCK_LOWER
        self._user_moved = False
        self._position()

    # --------------------------------------------------------------- lifecycle
    def _schedule(self, key: str, delay: int, callback: Any) -> None:
        self._cancel(key)
        self._jobs[key] = self.after(delay, callback)

    def _cancel(self, key: str) -> None:
        job = self._jobs.pop(key, None)
        if job and not self._destroyed:
            try:
                self.after_cancel(job)
            except Exception:  # pragma: no cover
                pass

    def stop(self) -> None:
        if self._destroyed:
            return
        self._destroyed = True
        for key in list(self._jobs):
            self._cancel(key)
        drop_zone.reject_files(self._hwnd())
        try:
            if getattr(self, "_old_wndproc", 0) and getattr(self, "_hook_hwnd", 0):
                ctypes.windll.user32.SetWindowLongPtrW(
                    ctypes.c_void_p(self._hook_hwnd), drop_zone.GWL_WNDPROC,
                    ctypes.c_void_p(self._old_wndproc),
                )
                self._old_wndproc = 0
        except Exception:  # pragma: no cover
            pass
        try:
            self.unbind_all("<Control-KeyPress>")
        except Exception:  # pragma: no cover
            pass
        try:
            self.destroy()
        except Exception:  # pragma: no cover
            pass

    # ---------------------------------------------------------------- geometry
    def _hwnd(self) -> int:
        try:
            return winwindow.toplevel_hwnd(int(self.winfo_id()))
        except Exception:  # pragma: no cover
            return 0

    def _install_drop_target(self) -> None:
        try:
            self.update_idletasks()
        except Exception:  # pragma: no cover - torn down
            pass
        hwnd = self._hwnd()
        if not hwnd:
            log.info("HWND not ready; retrying drop target registration")
            self.after(120, self._install_drop_target)
            return
        drop_zone.accept_files(hwnd)
        try:
            user32 = drop_zone.configure_wndproc_signatures()
            self._wndproc_type = drop_zone.wndproc_type()
            self._wndproc_callback = self._wndproc_type(self._on_wndproc)
            previous = user32.SetWindowLongPtrW(
                ctypes.c_void_p(hwnd), drop_zone.GWL_WNDPROC,
                ctypes.cast(self._wndproc_callback, ctypes.c_void_p),
            )
            self._old_wndproc = int(previous or 0)
            self._hook_hwnd = hwnd
            log.info("WM_DROPFILES hook installed on hwnd=%s", hwnd)
        except Exception as exc:  # pragma: no cover - non-Windows / older Tk
            self._old_wndproc = 0
            self._hook_hwnd = 0
            log.warning("Could not hook WM_DROPFILES; continuing without it: %s", exc, exc_info=True)

    def _on_wndproc(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        """Forward every message to Tk's original WNDPROC, without ever raising."""
        try:
            if msg == drop_zone.WM_DROPFILES:
                self._events.put(("dropfiles", int(lparam)))
                return 0
            return drop_zone.call_original_wndproc(
                self._old_wndproc, int(hwnd), int(msg), int(wparam), int(lparam)
            )
        except Exception as exc:
            if not getattr(self, "_wndproc_failed", False):
                self._wndproc_failed = True
                log.error("WndProc forwarding failed; disabling hook: %s", exc, exc_info=True)
            return 0

    def _drain_events(self) -> None:
        while True:
            try:
                kind, payload = self._events.get_nowait()
            except queue.Empty:
                break
            if kind == "dropfiles":
                self._handle_drop(payload)
            elif kind == "image":
                self._ingest_image(payload)
        self._schedule("events", 40, self._drain_events)

    def _handle_drop(self, h_drop: int) -> None:
        try:
            paths = drop_zone.parse_dropfiles_lparam(h_drop)
            result = drop_zone.filter_image_files(paths)
            if result.first is None:
                self._set_status("No supported image dropped", BAD)
                return
            self._ingest_image(result.first)
        except Exception as exc:
            self._set_status(f"Drop failed: {exc}", BAD)

    def _position(self) -> None:
        if self._destroyed or self._user_moved:
            if not self._destroyed:
                self._schedule("position", 120, self._position)
            return
        rect = self._host_rect()
        width, height = self._panel_size()
        x, y = dock_position(rect, width, height, self._dock_mode)
        self.geometry(f"{width}x{height}+{x}+{y}")
        self._schedule("position", 120, self._position)

    # ------------------------------------------------------------------ modes
    def _apply_mode(self, mode: str, *, animate: bool = True) -> None:
        self.mode = mode
        if mode == winwindow.BAR:
            self.tab.pack_forget()
            self.bar.pack(fill="both", expand=True)
        else:
            self.bar.pack_forget()
            self.tab.pack(fill="both", expand=True)
        self._position()

    def _expand(self) -> None:
        self.user_expanded = True
        self._apply_mode(winwindow.BAR)

    def _collapse(self) -> None:
        self.user_expanded = False
        self._apply_mode(winwindow.PILL)

    def _track(self) -> None:
        if self._destroyed:
            return
        selection = self.manager.track_selection()
        if selection is not None:
            self.sel_badge.configure(text=f"Selection: {selection.width} × {selection.height} px")
            self._set_status(f"Selection [{selection.bounds}]", ACCENT)
            if self.cfg.auto_copy_on_select:
                self._extract()
        self._schedule("track", TRACK_MS, self._track)

    def _photo_alive(self) -> bool:
        """True if PhotoCraft is running, by PID or by process name."""
        names = ("photocraft.exe", "photocraft_core.exe")
        if self.core_pid:
            try:
                if winwindow.pid_is_alive(self.core_pid):
                    return True
            except Exception as exc:  # pragma: no cover - defensive
                log.debug("core pid %s liveness check failed: %s", self.core_pid, exc)
        try:
            return winwindow.find_pid_by_name(names) is not None
        except Exception as exc:  # pragma: no cover - defensive
            log.debug("process-name lookup failed: %s", exc)
            return True  # unknown state: never kill the toolbar

    def _check_watchdog(self) -> bool:
        """Return False once the toolbar should exit, logging the reason."""
        if not self.core_pid:
            return True
        if time.monotonic() - self._started_at < 5.0:
            return True
        if self._photo_alive():
            return True
        log.info("Watchdog: PhotoCraft (pid=%s) is gone; closing toolbar", self.core_pid)
        return False

    def _follow_photocraft(self) -> None:
        """Mirror PhotoCraft's visibility so the panel behaves like its tab.

        egui has no child-window hierarchy, so the panel stays a top-level
        window but hides/restores with PhotoCraft and never floats above other
        apps while PhotoCraft itself is hidden or minimized.
        """
        if self._user_moved:
            return
        try:
            pid = self.core_pid or winwindow.find_pid_by_name(
                ("photocraft.exe", "photocraft_core.exe")
            )
            hwnd = winwindow.find_main_window(pid) if pid else None
            if not hwnd:
                return
            visible = bool(winwindow.is_window_visible(hwnd))
            if visible:
                if not self.winfo_viewable():
                    self.deiconify()
                self.lift()
            elif self.winfo_viewable():
                self.withdraw()
        except Exception as exc:  # pragma: no cover - defensive
            log.debug("Could not follow PhotoCraft visibility: %s", exc)

    def _poll(self) -> None:
        if self._destroyed:
            return
        if not self._check_watchdog():
            self.stop()
            return
        self._follow_photocraft()
        self._schedule("poll", POLL_MS, self._poll)

    # ----------------------------------------------------------------- status
    def _set_status(self, text: str, color: str = TEXT_SUB) -> None:
        if self._destroyed:
            return
        self.status.configure(text=text, text_color=color, anchor=rtl.anchor_for(text))

    def _show_preview(self, image: Image.Image) -> None:
        thumb = image.copy()
        thumb.thumbnail((236, 100), Image.Resampling.LANCZOS)
        self._preview = ImageTk.PhotoImage(thumb)
        self.preview.configure(image=self._preview, text="")

    def _drop_hover(self, _event: Any) -> None:
        self.drop_zone.configure(border_color=ACCENT)

    def _drop_leave(self, _event: Any) -> None:
        self.drop_zone.configure(border_color=WELL_BORDER)

    # --------------------------------------------------------------- commands
    def _extract(self) -> None:
        try:
            result = self.manager.extract_selection()
            slot = result.slot
            self._show_preview(slot.image)
            self.sel_badge.configure(
                text=f"Selection: {slot.selection.width} × {slot.selection.height} px"
            )
            self.coords_label.configure(text=f"{slot.selection.x}, {slot.selection.y} · {slot.selection.label}")
            self._set_status(result.summary, OK if result.clipboard else WARN)
        except (PatchError, PhotocraftError) as exc:
            self._set_status(f"Extract failed: {exc}", BAD)

    def _format_changed(self, value: str) -> None:
        try:
            self.cfg.update(export_format=value)
        except Exception as exc:  # pragma: no cover - read-only config
            log.debug("Could not persist format: %s", exc)

    def _toggles_changed(self) -> None:
        try:
            self.cfg.update(auto_copy_on_select=bool(self.auto_var.get()))
        except Exception as exc:  # pragma: no cover - read-only config
            log.debug("Could not persist toggles: %s", exc)

    def _choose_folder(self) -> None:
        from tkinter import filedialog

        chosen = filedialog.askdirectory(title="Patch save folder", initialdir=str(self.cfg.output_dir))
        if not chosen:
            return
        try:
            self.cfg.update(save_dir=chosen)
            self._set_status(f"Folder: {chosen}", OK)
        except Exception as exc:  # pragma: no cover - read-only config
            self._set_status(f"Folder failed: {exc}", BAD)

    def _open_folder(self, _event: Any = None) -> str | None:
        folder = self.cfg.output_dir
        try:
            if sys.platform == "win32":
                subprocess.Popen(["explorer", str(folder)])
            self._set_status(f"Opened {folder}", TEXT_SUB)
        except Exception as exc:  # pragma: no cover
            self._set_status(f"Open failed: {exc}", BAD)
        return "break"

    def _show_panel_menu(self) -> None:
        """Native dark menu mirroring PhotoCraft's own panel menus."""
        menu = tk.Menu(
            self, tearoff=0, bg=TAB_BAR, fg=TEXT_BODY,
            activebackground=ACCENT, activeforeground=TEXT,
            bd=1, relief="flat",
        )
        menu.add_command(label="Choose Default Save Folder...", command=self._choose_folder)
        menu.add_command(label="Open Save Folder in Explorer", command=self._open_folder)
        menu.add_separator()
        menu.add_checkbutton(
            label="Auto-Copy on Select", variable=self.auto_var,
            command=self._toggles_changed,
        )
        menu.add_separator()
        menu.add_command(label="Reset Dock Position", command=self._snap_back)
        try:
            menu.tk_popup(self.menu_btn.winfo_rootx(), self.menu_btn.winfo_rooty() + 22)
        finally:
            try:
                menu.grab_release()
            except Exception:  # pragma: no cover
                pass

    def _save_as(self) -> None:
        if self.manager.slot is None:
            self._set_status("Extract a selection first", WARN)
            return
        from tkinter import filedialog

        fmt = self.manager.normalize_format(self.format_var.get())
        target = filedialog.asksaveasfilename(
            title="Save patch", defaultextension=f".{fmt.lower()}",
            initialdir=str(self.cfg.output_dir),
            initialfile=self.manager.filename_for(self.manager.slot.selection, fmt),
            filetypes=[("PNG", "*.png"), ("JPG", "*.jpg"), ("WEBP", "*.webp")],
        )
        if not target:
            return
        try:
            path = self.manager.save_as(target, fmt)
            self._set_status(f"Saved {path.name}", OK)
        except (PatchError, OSError) as exc:
            self._set_status(f"Save failed: {exc}", BAD)

    def _quick_save(self) -> None:
        try:
            path = self.manager.quick_save(self.format_var.get())
            self._set_status(f"Saved {path}", OK)
        except (PatchError, OSError) as exc:
            self._set_status(f"Save failed: {exc}", BAD)

    def _browse(self) -> None:
        from tkinter import filedialog

        path = filedialog.askopenfilename(
            title="Choose replacement image", initialdir=str(self.cfg.output_dir),
            filetypes=[("Images", "*.png *.jpg *.jpeg *.webp")],
        )
        if path:
            self._ingest_image(Path(path))

    def _paste_image(self) -> None:
        try:
            self._ingest_image(self.manager.from_clipboard())
        except PatchError as exc:
            self._set_status(str(exc), WARN)

    def _on_ctrl_key(self, event: Any) -> str | None:
        if drop_zone.is_paste_key(event):
            self._paste_image()
            return "break"
        return None

    def _show_context_menu(self, event: Any) -> None:
        menu = tk.Menu(
            self, tearoff=0, bg=TAB_BAR, fg=TEXT_BODY,
            activebackground=ACCENT, activeforeground=TEXT, bd=1, relief="flat",
        )
        menu.add_command(label="Paste Image", command=self._paste_image)
        menu.add_command(label="Browse Image...", command=self._browse)
        menu.add_separator()
        menu.add_command(label="Extract Selection", command=self._extract)
        menu.add_command(label="Quick Save", command=self._quick_save)
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            try:
                menu.grab_release()
            except Exception:  # pragma: no cover
                pass

    def _ingest_image(self, source: Image.Image | Path) -> None:
        try:
            image = (
                self.manager.load_image(source)
                if isinstance(source, Path)
                else source
            )
            placed = self.manager.place_replacement(image)
            final = placed.get("finalBounds")
            where = f"({int(final[0])}, {int(final[1])})" if final else "origin"
            self._set_status(f"Placed patch at {where}", OK)
        except (PatchError, PhotocraftError) as exc:
            self._set_status(f"Placement failed: {exc}", BAD)

    def _undo(self) -> None:
        self._set_status("Undone" if self.manager.undo_placement() else "Nothing to undo", WARN)

    def _replace_again(self) -> None:
        try:
            self.manager.re_place()
            self._set_status("Patch re-placed", OK)
        except PatchError as exc:
            self._set_status(str(exc), WARN)

    def _clear_slot(self) -> None:
        self.manager.clear_slot()
        self.preview.configure(image="", text="No patch locked")
        self._preview = None
        self.sel_badge.configure(text="Selection: None")
        self.coords_label.configure(text="X, Y · W×H")
        self._set_status("Slot cleared", TEXT_SUB)


def main(argv: list[str] | None = None) -> int:
    setup_bridge_logging()
    try:
        parser = argparse.ArgumentParser(description="PhotoCraft Selection & Patch Bridge")
        parser.add_argument("--core-pid", type=int, default=0)
        parser.add_argument("--port", type=int, default=0)
        args = parser.parse_args(argv)

        log.info("Toolbar main: core-pid=%s port=%s", args.core_pid, args.port)
        winwindow.set_dpi_aware()
        config = get_config()
        if args.port:
            config.photocraft_port = args.port
        log.info("Creating toolbar window")
        app = PatchBridgeToolbar(config=config, core_pid=args.core_pid)
        log.info("Toolbar window created; entering mainloop")
        app.mainloop()
        log.info("Toolbar mainloop exited")
        return 0
    except BaseException as exc:
        log.error("Toolbar startup failed: %s", exc, exc_info=True)
        raise


if __name__ == "__main__":
    sys.exit(main())
