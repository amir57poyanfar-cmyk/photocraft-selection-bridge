"""Clean, compact floating toolbar for PhotoCraft Selection & Patch Bridge.

No window is created at import time. ``main()`` builds the Tk UI; all logic is
delegated to :class:`patch_manager.PatchManager` so it can be tested headlessly.

Design notes:

* The root uses a chroma key (``#010101``) with ``-transparentcolor`` so the
  rounded card has no square corner artifacts on Windows.
* The bar is draggable from its grip and empty header space. Once the user
  moves it, the window-tracking loop stops overriding the position; ``⌖``
  re-centers and resumes tracking.
* Win32 drag & drop uses ``DragAcceptFiles`` plus a 64-bit-safe WNDPROC hook;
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


# ------------------------------------------------------------------ palette
CHROMA = "#010101"          # transparent key: never used for visible pixels
BG = "#0D0F17"              # dark obsidian card
SURFACE = "#131622"
SURFACE_HI = "#1D2133"
BORDER = "#1E293B"
TEXT = "#EAF0FF"
MUTED = "#8A93B2"
ACCENT = "#00F5D4"
ACCENT_HOVER = "#00C7AE"
VIOLET = "#7B2CBF"
OK = "#00F5D4"
WARN = "#FFB020"
BAD = "#FF007F"

NEON_CYAN = "#00F5D4"
NEON_VIOLET = "#7B2CBF"
NEON_MAGENTA = "#FF007F"
NEON_STOPS = (NEON_CYAN, NEON_VIOLET, NEON_MAGENTA)
ANIM_MS = 40

TRACK_MS = 220
POLL_MS = 1200
BAR_WIDTH = 276
BAR_HEIGHT = 460
PILL_WIDTH = 176
PILL_HEIGHT = 40
SCREEN_MARGIN = 24

# Sidebar dock offsets: 10px inset from the PhotoCraft right edge, 32px up
# from its bottom. The panel is 276x460, so this lands it below the Layers
# list without covering the central canvas.
DOCK_RIGHT_INSET = 10
DOCK_BOTTOM_INSET = 32


def sidebar_dock_position(rect: Any, width: int = BAR_WIDTH, height: int = BAR_HEIGHT) -> tuple[int, int]:
    """Headless geometry for the lower-right sidebar slot.

    ``rect`` needs ``right``, ``bottom``, ``left`` and ``top`` attributes
    (:class:`winwindow.Rect` supplies them). The result is clamped inside the
    window so it stays visible on smaller screens.
    """
    x = rect.right - (width + DOCK_RIGHT_INSET)
    y = rect.bottom - (height + DOCK_BOTTOM_INSET)
    x = max(rect.left, min(x, rect.right - width))
    y = max(rect.top, min(y, rect.bottom - height))
    return x, y


def _hex_to_rgb(color: str) -> tuple[int, int, int]:
    value = color.lstrip("#")
    return int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16)


def _rgb_to_hex(rgb: tuple[int, int, int]) -> str:
    return "#%02X%02X%02X" % tuple(max(0, min(255, int(c))) for c in rgb)


def _mix(a: str, b: str, t: float) -> str:
    ar, ag, ab = _hex_to_rgb(a)
    br, bg, bb = _hex_to_rgb(b)
    return _rgb_to_hex((ar + (br - ar) * t, ag + (bg - ag) * t, ab + (bb - ab) * t))


def neon_at(phase: float) -> str:
    phase %= 1.0
    scaled = phase * len(NEON_STOPS)
    index = int(scaled)
    return _mix(NEON_STOPS[index % len(NEON_STOPS)], NEON_STOPS[(index + 1) % len(NEON_STOPS)], scaled - index)


def ease_out(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 1.0 - (1.0 - t) ** 3


class NeonBorder:
    """Animates a CTkFrame's border through the neon gradient."""

    def __init__(self, master: Any, speed: float = 0.008) -> None:
        self.master = master
        self.speed = speed
        self.widgets: list[Any] = []
        self._phase = 0.0
        self._running = False
        self._after_id: str | None = None
        try:
            self.master.bind("<Destroy>", lambda _e: self.stop(), add="+")
        except Exception:  # pragma: no cover - fake master
            pass

    def attach(self, widget: Any) -> None:
        if widget not in self.widgets:
            self.widgets.append(widget)

    def _paint(self, color: str) -> None:
        for widget in self.widgets:
            try:
                widget.configure(border_color=color)
            except Exception:  # pragma: no cover - torn down
                pass

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._tick()

    def stop(self) -> None:
        self._running = False
        if self._after_id:
            try:
                self.master.after_cancel(self._after_id)
            except Exception:  # pragma: no cover
                pass
            self._after_id = None

    def _tick(self) -> None:
        if not self._running:
            return
        self._phase = (self._phase + self.speed) % 1.0
        self._paint(neon_at(self._phase))
        self._after_id = self.master.after(ANIM_MS, self._tick)


class PatchBridgeToolbar(ctk.CTk):
    """Floating, borderless, chroma-transparent toolbar."""

    def __init__(self, config: Config | None = None, core_pid: int = 0) -> None:
        super().__init__()
        self.cfg = config or get_config()
        self.core_pid = core_pid
        self.manager = PatchManager(config=self.cfg)
        self.user_expanded = False
        self.mode = winwindow.BAR
        self._destroyed = False
        self._jobs: dict[str, str] = {}
        self._events: queue.Queue[tuple[str, Any]] = queue.Queue()
        self._preview: ImageTk.PhotoImage | None = None
        self._started_at = time.monotonic()  # watchdog grace period
        self._user_moved = False             # drag-position lock
        self._drag: dict[str, Any] = {}
        self._neon = NeonBorder(self)

        self.title("PhotoCraft Selection & Patch Bridge")
        self.overrideredirect(True)
        # Chroma key removes the square corners around the rounded card.
        self.configure(fg_color=CHROMA, bg=CHROMA)
        try:
            self.wm_attributes("-transparentcolor", CHROMA)
        except Exception:  # pragma: no cover - non-Windows / older Tk
            log.debug("transparentcolor unavailable", exc_info=True)
        self.attributes("-topmost", True)
        self.resizable(False, False)

        self._build_bar()
        self._build_pill()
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
        self._neon.start()
        self._schedule("track", TRACK_MS, self._track)
        self._schedule("poll", POLL_MS, self._poll)
        self._schedule("events", 40, self._drain_events)
        self._schedule("position", 120, self._position)

    # ------------------------------------------------------------------ build
    def _card(self, parent: Any) -> Any:
        """A padded surface card with a subtle border."""
        card = ctk.CTkFrame(
            parent, fg_color=SURFACE, corner_radius=10, border_width=1,
            border_color=BORDER,
        )
        card.pack(fill="x", padx=12, pady=(0, 8))
        return card

    def _build_bar(self) -> None:
        self.bar = ctk.CTkFrame(
            self, fg_color=BG, corner_radius=14, border_width=1, border_color=BORDER
        )
        self._neon.attach(self.bar)
        self.bar.pack(fill="both", expand=True, padx=1, pady=1)

        # ------------------------------------------------------------ header
        header = ctk.CTkFrame(self.bar, fg_color="transparent")
        header.pack(fill="x", padx=12, pady=(10, 8))
        grip = ctk.CTkLabel(
            header, text="⋮⋮", text_color=MUTED, font=ctk.CTkFont(size=15),
            cursor="fleur", width=24,
        )
        grip.pack(side="left")
        self._bind_drag(grip)
        ctk.CTkLabel(
            header, text="✂ PATCH BRIDGE", text_color=ACCENT,
            font=ctk.CTkFont(size=12, weight="bold"), anchor="w",
        ).pack(side="left", padx=(4, 0))
        self.snap_btn = ctk.CTkButton(
            header, text="⌖", width=26, height=24, corner_radius=7,
            fg_color="transparent", hover_color=SURFACE_HI, text_color=MUTED,
            font=ctk.CTkFont(size=13), command=self._snap_back,
        )
        self.snap_btn.pack(side="right", padx=(2, 0))
        self.collapse_btn = ctk.CTkButton(
            header, text="–", width=26, height=24, corner_radius=7,
            fg_color="transparent", hover_color=SURFACE_HI, text_color=MUTED,
            font=ctk.CTkFont(size=14), command=self._collapse,
        )
        self.collapse_btn.pack(side="right")
        self._bind_drag(header)

        # ------------------------------------------- card 1: selection/capture
        capture = self._card(self.bar)
        self.sel_badge = ctk.CTkLabel(
            capture, text="No selection", text_color=MUTED,
            font=ctk.CTkFont(size=11), anchor="w", wraplength=236,
        )
        self.sel_badge.pack(fill="x", padx=10, pady=(9, 7))
        self.extract_btn = ctk.CTkButton(
            capture, text="Extract Selection", height=32, corner_radius=8,
            fg_color=ACCENT, hover_color=ACCENT_HOVER, text_color="#04121A",
            font=ctk.CTkFont(size=11, weight="bold"), command=self._extract,
        )
        self.extract_btn.pack(fill="x", padx=10, pady=(0, 8))

        controls = ctk.CTkFrame(capture, fg_color="transparent")
        controls.pack(fill="x", padx=10, pady=(0, 9))
        self.auto_var = ctk.BooleanVar(value=bool(self.cfg.auto_copy_on_select))
        ctk.CTkSwitch(
            controls, text="Auto", variable=self.auto_var, command=self._toggles_changed,
            onvalue=True, offvalue=False, text_color=MUTED,
            fg_color=SURFACE_HI, progress_color=ACCENT,
            font=ctk.CTkFont(size=10), switch_width=30, switch_height=16,
        ).pack(side="left", padx=(0, 6))
        self.format_var = ctk.StringVar(value=self.cfg.export_format)
        self.format_menu = ctk.CTkSegmentedButton(
            controls, values=list(FORMATS), variable=self.format_var, height=24,
            width=132, fg_color=BG, selected_color=VIOLET,
            selected_hover_color=NEON_MAGENTA, unselected_color=SURFACE_HI,
            text_color=MUTED, font=ctk.CTkFont(size=9), command=self._format_changed,
        )
        self.format_menu.pack(side="left")
        self.folder_btn = ctk.CTkButton(
            controls, text="📁", width=28, height=24, corner_radius=7,
            fg_color=SURFACE_HI, hover_color=BORDER, text_color=TEXT,
            font=ctk.CTkFont(size=12), command=self._choose_folder,
        )
        self.folder_btn.pack(side="right")
        self.folder_btn.bind("<Button-3>", self._open_folder, add="+")

        # ------------------------------------------- card 2: locked preview
        preview_card = self._card(self.bar)
        self.preview = ctk.CTkLabel(
            preview_card, text="No patch locked", corner_radius=8,
            fg_color=BG, text_color=MUTED, font=ctk.CTkFont(size=11),
        )
        self.preview.pack(fill="both", padx=10, pady=(9, 4), ipady=28)
        self.coords_label = ctk.CTkLabel(
            preview_card, text="X, Y · W×H", text_color=MUTED,
            font=ctk.CTkFont(size=10), anchor="w",
        )
        self.coords_label.pack(fill="x", padx=10, pady=(0, 9))

        # ------------------------------------------- card 3: drop / paste
        replace_card = self._card(self.bar)
        self.drop_zone = ctk.CTkFrame(
            replace_card, fg_color=BG, corner_radius=8, border_width=2,
            border_color=ACCENT, height=105,
        )
        self.drop_zone.pack(fill="x", padx=10, pady=(9, 8))
        self.drop_label = ctk.CTkLabel(
            self.drop_zone,
            text="Drop Replacement Image Here\nor Ctrl+V / Click to Browse",
            text_color=TEXT, font=ctk.CTkFont(size=10), justify="center",
        )
        self.drop_label.place(relx=0.5, rely=0.5, anchor="center")
        for widget in (self.drop_zone, self.drop_label):
            widget.bind("<Button-1>", lambda _e: self._browse(), add="+")
            widget.bind("<Button-3>", self._show_context_menu, add="+")

        self.paste_btn = ctk.CTkButton(
            replace_card, text="Paste Image", height=30, corner_radius=8,
            fg_color=VIOLET, hover_color=NEON_MAGENTA, text_color="#ffffff",
            font=ctk.CTkFont(size=11, weight="bold"), command=self._paste_image,
        )
        self.paste_btn.pack(fill="x", padx=10, pady=(0, 8))

        actions = ctk.CTkFrame(replace_card, fg_color="transparent")
        actions.pack(fill="x", padx=10, pady=(0, 9))
        for text, command in (
            ("Undo", self._undo),
            ("Re-place", self._replace_again),
            ("Clear", self._clear_slot),
        ):
            ctk.CTkButton(
                actions, text=text, height=26, corner_radius=7,
                fg_color=SURFACE_HI, hover_color=BORDER, text_color=TEXT,
                font=ctk.CTkFont(size=10), command=command,
            ).pack(side="left", fill="x", expand=True, padx=(0, 4))

        # ------------------------------------------------------------ footer
        self.status = ctk.CTkLabel(
            self.bar, text="No selection", text_color=MUTED,
            font=ctk.CTkFont(size=10), anchor="w", wraplength=248, justify="left",
        )
        self.status.pack(fill="x", padx=12, pady=(0, 10))

        # Hidden compatibility vars: existing helpers reference them.
        self.layer_var = ctk.BooleanVar(value=bool(self.cfg.create_extracted_layer))
        self.replace_var = ctk.BooleanVar(value=bool(self.cfg.replace_extracted_layer))
        self.aspect_var = ctk.BooleanVar(value=self.cfg.fit_mode == FIT_ASPECT)

    def _build_pill(self) -> None:
        self.pill = ctk.CTkFrame(
            self, fg_color=BG, corner_radius=14, border_width=1, border_color=ACCENT
        )
        self._neon.attach(self.pill)
        self.pill_btn = ctk.CTkButton(
            self.pill, text="✂ Patch Bridge", width=PILL_WIDTH - 12, height=PILL_HEIGHT - 8,
            corner_radius=12, fg_color="transparent", hover_color=SURFACE_HI,
            text_color=ACCENT, font=ctk.CTkFont(size=11, weight="bold"),
            command=self._expand,
        )
        self.pill_btn.pack(padx=4, pady=4)
        self._bind_drag(self.pill_btn)

    # --------------------------------------------------------------- dragging
    def _bind_drag(self, widget: Any) -> None:
        widget.bind("<ButtonPress-1>", self._on_drag_start, add="+")
        widget.bind("<B1-Motion>", self._on_drag_move, add="+")
        widget.bind("<ButtonRelease-1>", self._on_drag_end, add="+")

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

    def _on_drag_end(self, _event: Any) -> None:
        self._drag = {}

    def _snap_back(self) -> None:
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
        self._neon.stop()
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
        pid = self.core_pid or winwindow.find_pid_by_name(
            ("photocraft.exe", "photocraft_core.exe")
        )
        hwnd = winwindow.find_main_window(pid) if pid else None
        rect = winwindow.get_window_rect(hwnd) if hwnd else None
        if rect is None:
            rect = winwindow.Rect(
                0, 0, int(self.winfo_screenwidth()), int(self.winfo_screenheight())
            )
        width = BAR_WIDTH if self.mode == winwindow.BAR else PILL_WIDTH
        height = BAR_HEIGHT if self.mode == winwindow.BAR else PILL_HEIGHT
        if self.mode == winwindow.BAR:
            # Dock into the empty lower-right sidebar, not the bottom-center
            # of the canvas. Pill keeps its corner anchor.
            x, y = sidebar_dock_position(rect, width, height)
        else:
            x, y = winwindow.anchor_for(self.mode, rect, width, height)
        self.geometry(f"{width}x{height}+{x}+{y}")
        self._schedule("position", 120, self._position)

    # ------------------------------------------------------------------ modes
    def _apply_mode(self, mode: str, *, animate: bool = True) -> None:
        self.mode = mode
        if mode == winwindow.BAR:
            self.pill.pack_forget()
            self.bar.pack(fill="both", expand=True, padx=1, pady=1)
        else:
            self.bar.pack_forget()
            self.pill.pack(padx=4, pady=4)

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

    def _poll(self) -> None:
        if self._destroyed:
            return
        if not self._check_watchdog():
            self.stop()
            return
        self._schedule("poll", POLL_MS, self._poll)

    # ----------------------------------------------------------------- status
    def _set_status(self, text: str, color: str = MUTED) -> None:
        if self._destroyed:
            return
        self.status.configure(text=text, text_color=color, anchor=rtl.anchor_for(text))

    def _show_preview(self, image: Image.Image) -> None:
        thumb = image.copy()
        thumb.thumbnail((236, 100), Image.Resampling.LANCZOS)
        self._preview = ImageTk.PhotoImage(thumb)
        self.preview.configure(image=self._preview, text="")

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
            self._set_status(f"Opened {folder}", MUTED)
        except Exception as exc:  # pragma: no cover
            self._set_status(f"Open failed: {exc}", BAD)
        return "break"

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
            self, tearoff=0, bg=SURFACE, fg=TEXT,
            activebackground=VIOLET, activeforeground="#ffffff", bd=1, relief="flat",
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
            self._set_status(f"✔ Placed patch at {where}", OK)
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
        self.sel_badge.configure(text="No selection")
        self.coords_label.configure(text="X, Y · W×H")
        self._set_status("Slot cleared", MUTED)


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
