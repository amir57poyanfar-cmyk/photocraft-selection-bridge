"""PhotoCraft control-socket client for Selection & Patch Bridge.

Verified protocol (same surface as the proven PhotoCraft bridge):

* Line-delimited JSON over a local TCP socket:
  ``{"id": 1, "method": "auth", "params": {"token": "..."}}`` ->
  ``{"id": 1, "ok": true, "result": {...}}``.
* The desktop GUI answers ``engine.execute`` but no ``doc.*`` methods. State
  comes from ``document.inspect``; pixels move through ``edit.copyMerged`` and
  ``edit.paste``; placement is finished with ``layer.translate``.
* ``edit.paste`` centres the image (and reports an unreliable offset when a
  selection is active), so the real layer bounds are re-read before translating.

No Tk, no window, no network beyond localhost. Safe to import headlessly.
"""

from __future__ import annotations

import base64
import binascii
import io
import itertools
import json
import logging
import socket
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image

from config import Config, get_config

log = logging.getLogger(__name__)

MAX_MESSAGE_BYTES = 512 * 1024 * 1024
RECV_CHUNK = 256 * 1024


class PhotocraftError(RuntimeError):
    """Base class for every failure from this module."""


class ConnectionLost(PhotocraftError):
    """The socket died or was never up."""


class AuthError(PhotocraftError):
    """PhotoCraft rejected the control token."""


class RemoteError(PhotocraftError):
    """PhotoCraft answered ``ok: false``."""

    def __init__(self, method: str, message: str) -> None:
        self.method = method
        self.message = message
        super().__init__(f"{method}: {message}")


class NoDocumentError(RemoteError):
    """No document is open in PhotoCraft."""


class ProtocolError(PhotocraftError):
    """The peer sent something that is not a valid JSON-RPC line."""


def _is_unknown_method(exc: RemoteError) -> bool:
    message = exc.message.lower()
    return "unknown method" in message or "unknown command" in message


def _cleanup_path(path: Path) -> None:
    try:
        if path.exists():
            path.unlink()
    except OSError as exc:  # pragma: no cover - Windows file locks
        log.debug("Could not remove temp path %s: %s", path, exc)


# --------------------------------------------------------------------- state
@dataclass(frozen=True)
class Selection:
    """A rectangular selection in document pixels: ``[x, y, w, h]``."""

    x: int
    y: int
    width: int
    height: int

    @property
    def bounds(self) -> list[int]:
        return [self.x, self.y, self.width, self.height]

    @property
    def box(self) -> tuple[int, int, int, int]:
        return (self.x, self.y, self.x + self.width, self.y + self.height)

    @property
    def label(self) -> str:
        return f"{self.width}x{self.height}"

    @property
    def filename(self) -> str:
        return f"patch_{self.x}_{self.y}_{self.width}x{self.height}"

    @classmethod
    def from_bounds(cls, bounds: Any) -> "Selection | None":
        if not isinstance(bounds, (list, tuple)) or len(bounds) != 4:
            return None
        try:
            x, y, w, h = (int(round(float(v))) for v in bounds)
        except (TypeError, ValueError):
            return None
        if w <= 0 or h <= 0:
            return None
        return cls(x, y, w, h)


@dataclass
class DocumentState:
    width: int
    height: int
    name: str = "Untitled"
    has_selection: bool = False
    selection: Selection | None = None
    active_layer: int | None = None
    layers: list[dict[str, Any]] | None = None
    raw: dict[str, Any] | None = None

    @property
    def canvas(self) -> tuple[int, int]:
        return (self.width, self.height)

    @classmethod
    def from_inspect(cls, data: dict[str, Any]) -> "DocumentState":
        selection = Selection.from_bounds(data.get("selectionBounds"))
        return cls(
            width=int(data.get("width") or 0),
            height=int(data.get("height") or 0),
            name=str(data.get("name") or "Untitled"),
            has_selection=bool(data.get("hasSelection")) and selection is not None,
            selection=selection,
            active_layer=data.get("activeLayer"),
            layers=list(data.get("layers") or []),
            raw=data,
        )


# --------------------------------------------------------------------- client
class PhotocraftClient:
    """Thread-safe, auto-reconnecting client for the PhotoCraft control port."""

    def __init__(self, config: Config | None = None) -> None:
        self.config = config or get_config()
        self._sock: socket.socket | None = None
        self._buffer = bytearray()
        self._lock = threading.RLock()
        self._ids = itertools.count(1)
        self._state: DocumentState | None = None
        self._last_error: str | None = None

    @property
    def connected(self) -> bool:
        return self._sock is not None

    @property
    def last_error(self) -> str | None:
        return self._last_error

    @property
    def state(self) -> DocumentState | None:
        return self._state

    def connect(self, force: bool = False) -> None:
        with self._lock:
            if self._sock is not None and not force:
                return
            self._close_socket()
            host, port = self.config.address
            try:
                sock = socket.create_connection((host, port), timeout=self.config.connect_timeout)
            except OSError as exc:
                self._last_error = f"connect failed: {exc}"
                raise ConnectionLost(f"Cannot reach PhotoCraft at {host}:{port}: {exc}") from exc
            sock.settimeout(self.config.response_timeout)
            try:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:  # pragma: no cover
                pass
            self._sock = sock
            self._buffer.clear()
            try:
                self._handshake()
            except Exception:
                self._close_socket()
                raise
            self._last_error = None

    def disconnect(self) -> None:
        with self._lock:
            self._close_socket()

    def _close_socket(self) -> None:
        sock, self._sock = self._sock, None
        self._buffer.clear()
        if sock is None:
            return
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            sock.close()
        except OSError:
            pass

    def _handshake(self) -> None:
        token = self.config.control_token
        if not token:
            raise AuthError("No control token configured.")
        try:
            result = self._request("auth", {"token": token}, retry=False)
        except RemoteError as exc:
            raise AuthError(f"PhotoCraft rejected the control token: {exc.message}") from exc
        except ConnectionLost as exc:
            raise AuthError(f"Connection dropped during auth: {exc}") from exc
        if isinstance(result, dict) and result.get("authenticated") is False:
            raise AuthError("PhotoCraft refused the control token.")

    def _recv_message(self) -> dict[str, Any]:
        sock = self._sock
        if sock is None:
            raise ConnectionLost("Not connected.")
        while True:
            newline = self._buffer.find(b"\n")
            if newline != -1:
                line = bytes(self._buffer[:newline])
                del self._buffer[: newline + 1]
                if not line.strip():
                    continue
                try:
                    message = json.loads(line.decode("utf-8", errors="replace"))
                except ValueError as exc:
                    raise ProtocolError(f"Malformed JSON from PhotoCraft: {exc}") from exc
                if not isinstance(message, dict):
                    raise ProtocolError("Expected a JSON object from PhotoCraft.")
                return message
            if len(self._buffer) > MAX_MESSAGE_BYTES:
                raise ProtocolError("PhotoCraft response exceeded the maximum message size.")
            try:
                chunk = sock.recv(RECV_CHUNK)
            except socket.timeout as exc:
                raise ConnectionLost(
                    f"Timed out after {self.config.response_timeout:.0f}s waiting for PhotoCraft."
                ) from exc
            except OSError as exc:
                raise ConnectionLost(f"Socket error while reading: {exc}") from exc
            if not chunk:
                raise ConnectionLost("PhotoCraft closed the connection.")
            self._buffer.extend(chunk)

    def _send(self, payload: dict[str, Any]) -> None:
        sock = self._sock
        if sock is None:
            raise ConnectionLost("Not connected.")
        data = (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")
        try:
            sock.sendall(data)
        except OSError as exc:
            raise ConnectionLost(f"Socket error while sending: {exc}") from exc

    def _request(
        self, method: str, params: dict[str, Any] | None = None, *, retry: bool = True
    ) -> Any:
        with self._lock:
            attempt = 0
            while True:
                attempt += 1
                try:
                    if self._sock is None:
                        self.connect()
                    request_id = next(self._ids)
                    self._send({"id": request_id, "method": method, "params": params or {}})
                    return self._await_result(request_id, method)
                except ConnectionLost as exc:
                    self._last_error = str(exc)
                    self._close_socket()
                    if not retry or attempt >= 2:
                        raise
                    log.warning("%s failed (%s); reconnecting", method, exc)
                    time.sleep(0.25)

    def _await_result(self, request_id: int, method: str) -> Any:
        while True:
            message = self._recv_message()
            if message.get("ok") is False:
                error = str(message.get("error") or "unknown error")
                if "no document open" in error.lower():
                    raise NoDocumentError(method, error)
                raise RemoteError(method, error)
            if "id" in message and message["id"] != request_id:
                continue
            if "id" not in message and "result" not in message:
                continue
            return message.get("result")

    def run_command(self, command: str, params: dict[str, Any] | None = None) -> Any:
        return self._request(
            "engine.execute", {"command": command, "params": params or {}}, retry=True
        )

    # ------------------------------------------------------- document state
    def get_document_state(self) -> DocumentState:
        """Read canvas + selection via ``doc.inspect`` or ``document.inspect``."""
        result: Any
        try:
            result = self._request("doc.inspect", {}, retry=True)
        except NoDocumentError:
            raise
        except RemoteError as exc:
            if not _is_unknown_method(exc):
                raise
            result = self.run_command("document.inspect")
        if not isinstance(result, dict):
            raise ProtocolError("document inspect returned an unexpected payload.")
        state = DocumentState.from_inspect(result)
        self._state = state
        return state

    inspect_document = get_document_state

    def get_selection(self) -> Selection | None:
        state = self.get_document_state()
        return state.selection if state.has_selection else None

    # ------------------------------------------------------------- capture
    def capture_selection(self, selection: Selection | None = None) -> Image.Image:
        """Copy the exact merged selection pixels via ``edit.copyMerged``.

        The desktop GUI honours the active selection in ``copyMerged``, so the
        clipboard image is already the crop: no viewport/zoom/DPI math.
        """
        if selection is None:
            selection = self.get_selection()
        if selection is None:
            raise RemoteError("edit.copyMerged", "no active selection on the canvas")

        try:
            import clipboard_image
        except ImportError as exc:  # pragma: no cover - module ships with project
            raise RemoteError("edit.copyMerged", f"clipboard transport unavailable: {exc}") from exc

        try:
            self.run_command("edit.copyMerged")
        except NoDocumentError:
            raise
        except RemoteError as exc:
            # A few desktop builds expose the command directly, not nested.
            if _is_unknown_method(exc):
                try:
                    self._request("edit.copyMerged", {}, retry=False)
                except PhotocraftError as nested:
                    raise RemoteError(
                        "edit.copyMerged",
                        f"this PhotoCraft build cannot copy merged pixels: {nested}",
                    ) from nested
            else:
                raise RemoteError(
                    "edit.copyMerged",
                    f"this PhotoCraft build cannot copy merged pixels: {exc.message}",
                ) from exc

        try:
            image = clipboard_image.read_image()
        except clipboard_image.ClipboardError as exc:
            raise RemoteError("edit.copyMerged", str(exc)) from exc
        if image is None:
            raise RemoteError("edit.copyMerged", "the copy succeeded but the clipboard held no image")

        image = image.convert("RGBA") if image.mode not in ("RGB", "RGBA") else image.copy()
        if image.size != (selection.width, selection.height):
            # Some builds copy the full merged canvas; crop to the locked rect.
            left = max(0, min(selection.x, image.width - 1))
            top = max(0, min(selection.y, image.height - 1))
            right = min(image.width, left + selection.width)
            bottom = min(image.height, top + selection.height)
            if right > left and bottom > top:
                image = image.crop((left, top, right, bottom))
        return image

    # -------------------------------------------------------------- placing
    def _layer_bounds(self, layer_id: Any) -> list[float] | None:
        """Real bounds as ``[left, top, right, bottom]`` for a layer id."""
        if layer_id is None:
            return None
        try:
            payload = self.run_command("document.inspect")
        except PhotocraftError as exc:
            log.debug("Could not inspect pasted layer: %s", exc)
            return None
        if not isinstance(payload, dict):
            return None
        for layer in payload.get("layers") or []:
            if not isinstance(layer, dict) or layer.get("id") != layer_id:
                continue
            box = layer.get("bounds")
            if isinstance(box, (list, tuple)) and len(box) == 4:
                x, y, w, h = (float(v) for v in box)
                # document.inspect reports [x, y, w, h] for layers.
                return [x, y, x + w, y + h]
        return None

    @staticmethod
    def _layer_count(state: DocumentState | None) -> int:
        return len(state.layers or []) if state is not None else 0

    def _place_embedded(
        self, image: Image.Image, selection: Selection
    ) -> dict[str, Any]:
        """Insert pixels through PhotoCraft's own ``file.placeEmbedded``.

        This goes over the control socket, so it never depends on which OS
        window has focus and never depends on the Windows clipboard. PhotoCraft
        documents ``{"path", "center", "smartObject": false, "fit": false}``;
        ``center`` puts the image's middle at the locked selection centre.
        """
        temp_dir = Path(getattr(self.config, "temp_dir", ".")).expanduser()
        temp_dir.mkdir(parents=True, exist_ok=True)
        path = temp_dir / f"bridge_place_{int(time.time() * 1000)}_{threading.get_ident()}.png"
        image.convert("RGBA").save(path, "PNG")
        before = self.get_document_state()
        try:
            placed: Any = None
            last_error: PhotocraftError | None = None
            # ``center`` is a documented option of Place Embedded. Older builds
            # may reject it; retry without it rather than losing the paste.
            attempts = (
                {
                    "path": str(path),
                    "center": [
                        selection.x + selection.width / 2,
                        selection.y + selection.height / 2,
                    ],
                    "smartObject": False,
                    "fit": False,
                },
                {"path": str(path), "smartObject": False, "fit": False},
                {"path": str(path)},
            )
            for params in attempts:
                try:
                    placed = self.run_command("file.placeEmbedded", params)
                    break
                except ConnectionLost:
                    # A dropped socket may have delivered the command already;
                    # retrying could place the image twice.
                    raise
                except PhotocraftError as exc:
                    last_error = exc
                    message = str(exc).lower()
                    if "unknown command" in message or "unknown method" in message:
                        raise
                    # Parameter rejection (e.g. unsupported "center"): try the
                    # simpler form once more, still on the same connection.
            if placed is None:
                raise last_error or RemoteError(
                    "file.placeEmbedded", "PhotoCraft could not place the image"
                )
            after = self.get_document_state()
            if self._layer_count(after) <= self._layer_count(before):
                raise RemoteError(
                    "file.placeEmbedded",
                    "PhotoCraft reported success but no new layer appeared on the canvas",
                )
            layer_id = None
            if isinstance(placed, dict):
                layer_id = placed.get("layer")
            if layer_id is None and after.layers:
                layer_id = after.layers[-1].get("id")
            bounds = self._layer_bounds(layer_id)
            return {
                "layer": layer_id,
                "bounds": bounds,
                "via": "placeEmbedded",
                "verified": True,
                "layerCount": [self._layer_count(before), self._layer_count(after)],
            }
        finally:
            _cleanup_path(path)

    def _paste_image(self, image: Image.Image) -> dict[str, Any]:
        """Insert ``image`` via clipboard + ``edit.paste``."""
        try:
            import clipboard_image
        except ImportError as exc:  # pragma: no cover
            raise RemoteError("edit.paste", f"clipboard transport unavailable: {exc}") from exc

        try:
            clipboard_image.write_image(image)
        except clipboard_image.ClipboardError as exc:
            raise RemoteError("edit.paste", str(exc)) from exc

        try:
            pasted = self.run_command("edit.paste")
        except NoDocumentError:
            raise
        except RemoteError as exc:
            if not _is_unknown_method(exc):
                raise RemoteError(
                    "edit.paste", f"this PhotoCraft build cannot paste: {exc.message}"
                ) from exc
            # Some builds expose edit commands directly, not via engine.execute.
            try:
                pasted = self._request("edit.paste", {}, retry=False)
            except PhotocraftError as nested:
                raise RemoteError(
                    "edit.paste", f"this PhotoCraft build cannot paste: {nested}"
                ) from nested
        finally:
            try:
                clipboard_image.clear_clipboard()
            except clipboard_image.ClipboardError as exc:
                log.debug("Could not clear clipboard: %s", exc)

        if not isinstance(pasted, dict):
            raise ProtocolError("edit.paste returned an unexpected payload.")
        layer_id = pasted.get("layer")
        if layer_id is None and not pasted.get("pasted", True):
            raise RemoteError("edit.paste", "the clipboard held no image, so nothing was pasted")
        bounds = self._layer_bounds(layer_id)
        if bounds is None and isinstance(pasted.get("offset"), (list, tuple)):
            ox, oy = (int(v) for v in pasted["offset"][:2])
            bounds = [ox, oy, ox + image.width, oy + image.height]
        return {"layer": layer_id, "bounds": bounds, "via": "clipboard"}

    def rename_layer(self, layer_id: Any, name: str) -> bool:
        """Rename a layer using ``layer.rename`` or ``layer.setProps``."""
        for command, params in (
            ("layer.rename", {"layer": layer_id, "name": name}),
            ("layer.setProps", {"layer": layer_id, "name": name}),
        ):
            try:
                self.run_command(command, params)
                return True
            except PhotocraftError as exc:
                if "unknown command" not in str(exc).lower():
                    log.debug("Could not rename layer with %s: %s", command, exc)
                    return False
        return False

    def remove_layer(self, layer_id: Any) -> bool:
        """Best-effort removal (or hiding) of a temporary layer."""
        if layer_id is None:
            return False
        for command, params in (
            ("layer.remove", {"layer": layer_id}),
            ("layer.delete", {"layer": layer_id}),
            ("layer.setVisibility", {"layer": layer_id, "visible": False}),
            ("layer.setProps", {"layer": layer_id, "visible": False}),
        ):
            try:
                self.run_command(command, params)
                return True
            except PhotocraftError as exc:
                if "unknown command" not in str(exc).lower():
                    log.debug("Could not remove layer with %s: %s", command, exc)
                    return False
        return False

    def undo(self) -> bool:
        """Best-effort undo of the last placement."""
        for command in ("edit.undo", "undo", "edit.undoLast"):
            try:
                self.run_command(command)
                return True
            except PhotocraftError as exc:
                if "unknown command" not in str(exc).lower():
                    log.debug("Undo failed with %s: %s", command, exc)
                    return False
        return False

    def place_at(
        self,
        image: Image.Image,
        selection: Selection,
        *,
        name: str | None = None,
        remove_layer: Any = None,
    ) -> dict[str, Any]:
        """Paste ``image`` and translate it to the exact ``selection`` origin.

        ``file.placeEmbedded`` is tried first: it moves pixels over the control
        socket, so it does not depend on OS focus or the Windows clipboard. If
        this build does not expose it, ``edit.paste`` is the fallback. The real
        bounds are read back and the delta is applied with ``layer.translate``.
        Placement calls never retry, so a dropped socket cannot double-place.
        """
        try:
            placed = self._place_embedded(image, selection)
        except NoDocumentError:
            raise
        except PhotocraftError as exc:
            log.warning("file.placeEmbedded unavailable (%s); using edit.paste", exc)
            placed = self._paste_image(image)
        layer_id = placed["layer"]
        if layer_id is None:
            raise RemoteError(
                "place_at", "PhotoCraft did not report a layer for the pasted image"
            )
        bounds = placed.get("bounds")
        if bounds is not None and len(bounds) == 4:
            dx = int(round(selection.x - float(bounds[0])))
            dy = int(round(selection.y - float(bounds[1])))
            if dx or dy:
                self._request(
                    "engine.execute",
                    {
                        "command": "layer.translate",
                        "params": {"layer": layer_id, "dx": dx, "dy": dy},
                    },
                    retry=False,
                )
                placed["finalBounds"] = [
                    float(bounds[0]) + dx,
                    float(bounds[1]) + dy,
                    float(bounds[2]) + dx,
                    float(bounds[3]) + dy,
                ]
            else:
                placed["finalBounds"] = list(bounds)
        if placed.get("finalBounds") is None:
            # No bounds from the paste result: read the layer back so callers
            # can still verify the exact origin rather than guessing.
            final = self._layer_bounds(layer_id)
            placed["finalBounds"] = final
        if placed.get("finalBounds") is not None:
            final = placed["finalBounds"]
            placed["verified"] = (
                abs(float(final[0]) - selection.x) <= 1
                and abs(float(final[1]) - selection.y) <= 1
            )
            if not placed["verified"]:
                raise RemoteError(
                    "place_at",
                    f"layer landed at {final[:2]}, expected "
                    f"[{selection.x}, {selection.y}]",
                )
        if name:
            placed["renamed"] = self.rename_layer(layer_id, name)
        if remove_layer is not None:
            placed["removedLayer"] = self.remove_layer(remove_layer)
        return placed

    def activate_panel(self, panel: str = "layers") -> bool:
        """Activate a PhotoCraft panel tab via its own ``window.panel.activate``.

        PhotoCraft is an egui app with a fixed set of panels; this is the only
        supported way to switch tabs from outside the process. Unknown panel
        names are reported as ``False`` rather than raising.
        """
        for params in ({"panel": panel}, {"name": panel}):
            try:
                self.run_command("window.panel.activate", params)
                return True
            except PhotocraftError as exc:
                if "unknown command" in str(exc).lower():
                    return False
                log.debug("Could not activate panel %s: %s", panel, exc)
        return False

    def ping(self) -> bool:
        try:
            self._request("session.list", {}, retry=True)
            return True
        except PhotocraftError:
            return False

    def wait_until_ready(self, timeout: float = 10.0, interval: float = 0.5) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                self.connect()
                return True
            except PhotocraftError:
                time.sleep(interval)
        return False

    def __enter__(self) -> "PhotocraftClient":
        self.connect()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.disconnect()
