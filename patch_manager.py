"""Selection extraction, pinned slot memory, export and exact replacement.

Everything in this module is headless: it takes a :class:`PhotocraftClient` and
PIL images, never a Tk widget. The floating toolbar in ``ui.py`` is only a view
over these operations.

Workflow
--------
1. ``extract_selection`` reads ``selectionBounds``, copies the exact merged
   pixels with ``edit.copyMerged``, puts them on the Windows clipboard as PNG +
   CF_DIB, optionally creates a dedicated ``Extracted Patch (WxH)`` layer, and
   pins the result as the active slot.
2. ``save_patch`` writes the pinned image as PNG / JPG / WEBP with a
   coordinate-derived filename.
3. ``place_replacement`` resizes an externally edited image to the pinned
   ``(w, h)`` and pastes it back at the exact ``[x, y]`` origin.
"""

from __future__ import annotations

import io
import logging
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps

from config import FIT_ASPECT, FIT_EXACT, Config, get_config
from photocraft_client import NoDocumentError, PhotocraftClient, PhotocraftError, Selection

log = logging.getLogger(__name__)

FORMAT_EXTENSIONS = {"PNG": "png", "JPG": "jpg", "WEBP": "webp"}
FORMAT_PIL = {"PNG": "PNG", "JPG": "JPEG", "WEBP": "WEBP"}
ALLOWED_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}


class PatchError(RuntimeError):
    """A patch operation could not be completed."""


@dataclass
class PatchSlot:
    """The pinned selection target, held until cleared or replaced."""

    selection: Selection
    image: Image.Image
    layer_id: Any = None
    thumbnail: Image.Image | None = None
    source_path: Path | None = None
    history: list[dict[str, Any]] = field(default_factory=list)

    @property
    def bounds(self) -> list[int]:
        return self.selection.bounds

    @property
    def label(self) -> str:
        return f"[{self.selection.x}, {self.selection.y}, {self.selection.width}, {self.selection.height}]"

    @property
    def extracted_name(self) -> str:
        return f"Extracted Patch ({self.selection.label})"

    @property
    def replaced_name(self) -> str:
        return f"Replaced Patch ({self.selection.label})"

    def make_thumbnail(self, size: tuple[int, int] = (96, 72)) -> Image.Image:
        thumb = self.image.convert("RGBA").copy()
        thumb.thumbnail(size, Image.Resampling.LANCZOS)
        self.thumbnail = thumb
        return thumb


@dataclass
class ExtractResult:
    slot: PatchSlot
    clipboard: bool = True
    layer_created: bool = False
    changed: bool = True
    saved_path: Path | None = None
    clipboard_detail: str = ""

    @property
    def summary(self) -> str:
        """One crisp line for the toolbar status bar."""
        w, h = self.slot.selection.width, self.slot.selection.height
        bits: list[str] = []
        if self.clipboard:
            bits.append(f"Copied {w}x{h} to clipboard")
        else:
            bits.append(f"Locked {w}x{h} (clipboard failed)")
        if self.saved_path is not None:
            bits.append(f"Saved {self.saved_path.name}")
        if self.layer_created:
            bits.append("layer")
        return "  ·  ".join(bits)


class PatchManager:
    """Owns the pinned slot and every PhotoCraft patch operation."""

    def __init__(self, client: PhotocraftClient | None = None, config: Config | None = None) -> None:
        self.client = client or PhotocraftClient(config)
        self.config = config or self.client.config or get_config()
        self.slot: PatchSlot | None = None
        self._last_selection: Selection | None = None
        self._lock = threading.RLock()

    # --------------------------------------------------------------- tracking
    def track_selection(self) -> Selection | None:
        """Return the selection when it changed since the last poll, else None."""
        try:
            selection = self.client.get_selection()
        except PhotocraftError as exc:
            log.debug("Selection poll failed: %s", exc)
            return None
        previous = self._last_selection
        self._last_selection = selection
        if selection is None:
            return None
        if previous is not None and previous == selection:
            return None
        return selection

    def clear_slot(self) -> None:
        with self._lock:
            self.slot = None

    # -------------------------------------------------------------- extraction
    def extract_selection(
        self,
        selection: Selection | None = None,
        *,
        copy_clipboard: bool = True,
        create_layer: bool | None = None,
        auto_save: bool | None = None,
    ) -> ExtractResult:
        """Capture the active selection and pin it as the replacement target."""
        with self._lock:
            if selection is None:
                selection = self.client.get_selection()
            if selection is None:
                raise PatchError("No active selection in PhotoCraft.")

            image = self.client.capture_selection(selection)
            if image.size != (selection.width, selection.height):
                raise PatchError(
                    f"Captured {image.width}x{image.height}, expected "
                    f"{selection.width}x{selection.height}."
                )

            clipboard_ok = False
            clipboard_detail = ""
            if copy_clipboard:
                try:
                    import clipboard_image

                    status = clipboard_image.write_image(image)
                    clipboard_ok = bool(getattr(status, "ok", True))
                    clipboard_detail = getattr(status, "message", "")
                except Exception as exc:  # clipboard failure must not lose the slot
                    clipboard_detail = str(exc)
                    log.warning("Clipboard copy failed: %s", exc)

            slot = PatchSlot(selection=selection, image=image)
            slot.make_thumbnail()

            if create_layer is None:
                create_layer = bool(self.config.create_extracted_layer)
            layer_created = False
            if create_layer:
                try:
                    placed = self.client.place_at(
                        image, selection, name=slot.extracted_name
                    )
                    slot.layer_id = placed.get("layer")
                    slot.history.append(
                        {"kind": "extracted", "layer": slot.layer_id, "placed": placed}
                    )
                    layer_created = True
                except PhotocraftError as exc:
                    log.warning("Could not create the extracted layer: %s", exc)

            self.slot = slot
            self._last_selection = selection

            saved_path: Path | None = None
            if auto_save is None:
                auto_save = bool(getattr(self.config, "auto_save_on_extract", True))
            if auto_save:
                try:
                    saved_path = self.save_patch(
                        image, selection, fmt=self.config.export_format,
                        filename=self.timestamped_filename(selection, self.config.export_format),
                    )
                except (PatchError, OSError) as exc:
                    log.warning("Auto-save failed: %s", exc)

            return ExtractResult(
                slot=slot, clipboard=clipboard_ok, layer_created=layer_created,
                saved_path=saved_path, clipboard_detail=clipboard_detail,
            )

    # ------------------------------------------------------------------ export
    @staticmethod
    def normalize_format(fmt: str | None) -> str:
        value = str(fmt or "").strip().upper()
        if value == "JPEG":
            value = "JPG"
        if value not in FORMAT_EXTENSIONS:
            raise PatchError(f"Unsupported format: {fmt!r}. Use PNG, JPG or WEBP.")
        return value

    @staticmethod
    def filename_for(selection: Selection, fmt: str) -> str:
        return f"{selection.filename}.{FORMAT_EXTENSIONS[fmt].lower()}"

    @staticmethod
    def timestamped_filename(selection: Selection, fmt: str) -> str:
        """``patch_{timestamp}_{w}x{h}.{fmt}`` for automatic saves."""
        stamp = time.strftime("%Y%m%d_%H%M%S")
        return (
            f"patch_{stamp}_{selection.width}x{selection.height}."
            f"{FORMAT_EXTENSIONS[PatchManager.normalize_format(fmt)].lower()}"
        )

    def encode(self, image: Image.Image, fmt: str) -> bytes:
        """Encode an image in memory; used by both save paths and tests."""
        fmt = self.normalize_format(fmt)
        buffer = io.BytesIO()
        save_kwargs: dict[str, Any] = {}
        if fmt == "JPG":
            image = image.convert("RGB")
            save_kwargs["quality"] = 95
            save_kwargs["subsampling"] = 0
        image.save(buffer, format=FORMAT_PIL[fmt], **save_kwargs)
        return buffer.getvalue()

    def save_patch(
        self,
        image: Image.Image | None = None,
        selection: Selection | None = None,
        *,
        fmt: str | None = None,
        directory: str | Path | None = None,
        filename: str | None = None,
    ) -> Path:
        """Save a patch to ``directory`` with the coordinate-derived name."""
        slot = self.slot
        if image is None:
            if slot is None:
                raise PatchError("No pinned selection to save.")
            image = slot.image
        if selection is None:
            if slot is None:
                raise PatchError("No pinned selection to save.")
            selection = slot.selection
        fmt = self.normalize_format(fmt or self.config.export_format)
        target_dir = Path(directory).expanduser() if directory else self.config.output_dir
        target_dir.mkdir(parents=True, exist_ok=True)
        name = filename or self.filename_for(selection, fmt)
        target = target_dir / name
        target.write_bytes(self.encode(image, fmt))
        return target

    def quick_save(self, fmt: str | None = None) -> Path:
        return self.save_patch(fmt=fmt)

    def save_as(self, target: str | Path, fmt: str | None = None) -> Path:
        """Save to an explicit path (the UI's file dialog supplies it)."""
        path = Path(target).expanduser()
        fmt = self.normalize_format(fmt or path.suffix.lstrip(".") or self.config.export_format)
        if not path.suffix:
            path = path.with_suffix("." + FORMAT_EXTENSIONS[fmt])
        return self.save_patch(fmt=fmt, directory=path.parent, filename=path.name)

    # ------------------------------------------------------------- replacement
    @staticmethod
    def fit_to_selection(
        image: Image.Image, selection: Selection, mode: str = FIT_EXACT
    ) -> Image.Image:
        """Resize to exactly ``(w, h)``.

        ``exact`` stretches with LANCZOS. ``aspect`` fits inside the rect and
        pads with transparency so the final image still has the exact size and
        lands on the same canvas coordinates.
        """
        if image is None:
            raise PatchError("No replacement image supplied.")
        size = (selection.width, selection.height)
        if mode == FIT_ASPECT:
            fitted = ImageOps.contain(image.convert("RGBA"), size, Image.Resampling.LANCZOS)
            canvas = Image.new("RGBA", size, (0, 0, 0, 0))
            canvas.alpha_composite(fitted, ((size[0] - fitted.width) // 2, (size[1] - fitted.height) // 2))
            return canvas
        return image.convert("RGBA").resize(size, Image.Resampling.LANCZOS)

    @staticmethod
    def load_image(path: str | Path) -> Image.Image:
        source = Path(path).expanduser()
        if source.suffix.lower() not in ALLOWED_IMAGE_SUFFIXES:
            raise PatchError(f"Unsupported image type: {source.suffix or '(none)'}")
        image = Image.open(source)
        image.load()
        return image.convert("RGBA")

    @staticmethod
    def from_clipboard() -> Image.Image:
        """Read a pasted image using ``PIL.ImageGrab.grabclipboard``."""
        try:
            from PIL import ImageGrab
        except ImportError as exc:  # pragma: no cover - Windows PIL ships it
            raise PatchError(f"Clipboard image reading unavailable: {exc}") from exc
        grabbed = ImageGrab.grabclipboard()
        if isinstance(grabbed, Image.Image):
            return grabbed.convert("RGBA")
        if isinstance(grabbed, list):
            for item in grabbed:
                candidate = Path(str(item))
                if candidate.is_file() and candidate.suffix.lower() in ALLOWED_IMAGE_SUFFIXES:
                    return PatchManager.load_image(candidate)
        raise PatchError("The clipboard holds no image.")

    def place_replacement(
        self,
        image: Image.Image,
        *,
        slot: PatchSlot | None = None,
        fit_mode: str | None = None,
        replace_extracted: bool | None = None,
    ) -> dict[str, Any]:
        """Resize and paste a replacement at the pinned ``[x, y]`` coordinates."""
        with self._lock:
            slot = slot or self.slot
            if slot is None:
                raise PatchError("No pinned selection. Extract a selection first.")
            mode = fit_mode or self.config.fit_mode
            fitted = self.fit_to_selection(image, slot.selection, mode)
            if replace_extracted is None:
                replace_extracted = bool(self.config.replace_extracted_layer)
            placed = self.client.place_at(
                fitted,
                slot.selection,
                name=slot.replaced_name,
                remove_layer=slot.layer_id if replace_extracted else None,
            )
            record = {
                "kind": "replacement",
                "layer": placed.get("layer"),
                "image": fitted.copy(),
                "placed": placed,
                "fit_mode": mode,
            }
            slot.history.append(record)
            if replace_extracted and placed.get("removedLayer"):
                slot.layer_id = None
            return placed

    def undo_placement(self, *, slot: PatchSlot | None = None) -> bool:
        """Undo the last replacement, keeping its image for Re-place."""
        slot = slot or self.slot
        if slot is None or not slot.history:
            return False
        record = slot.history[-1]
        if record.get("kind") != "replacement":
            return False
        removed = False
        try:
            removed = self.client.remove_layer(record.get("layer"))
            removed = self.client.undo() or removed
        except PhotocraftError:
            pass
        if removed and record.get("layer") == slot.layer_id:
            slot.layer_id = None
        return removed

    def re_place(self, *, slot: PatchSlot | None = None) -> dict[str, Any]:
        """Re-apply the most recent replacement image after an undo."""
        slot = slot or self.slot
        if slot is None:
            raise PatchError("No pinned selection.")
        for record in reversed(slot.history):
            if record.get("kind") == "replacement" and record.get("image") is not None:
                return self.place_replacement(record["image"], slot=slot, fit_mode=record.get("fit_mode"))
        raise PatchError("No replacement image to re-place.")
