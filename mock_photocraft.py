"""Mock PhotoCraft control server speaking the real verified protocol.

Used by headless integration tests. Supports both surfaces:

* ``doc.inspect`` / ``edit.copyMerged`` / ``edit.paste`` (desktop GUI style)
* ``engine.execute document.inspect`` with layer bounds in ``[x, y, w, h]``

``edit.copyMerged`` writes the selection pixels to the shared clipboard module,
and ``edit.paste`` reads them back, so the full bridge is exercised without a
real PhotoCraft install.
"""

from __future__ import annotations

import argparse
import io
import json
import socket
import threading
import time
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

DEFAULT_TOKEN = "a" * 64


class MockPhotocraft:
    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 8765,
        token: str = DEFAULT_TOKEN,
        width: int = 1200,
        height: int = 800,
    ) -> None:
        self.host = host
        self.port = port
        self.token = token
        self.width = width
        self.height = height
        self.selection: list[int] | None = None
        self.canvas = Image.new("RGB", (width, height), (28, 34, 46))
        self.layers: list[dict[str, Any]] = [
            {"id": 2, "name": "Background", "bounds": [0, 0, width, height], "kind": "Pixel"}
        ]
        self.active_layer = 2
        self.requests: list[dict[str, Any]] = []
        self.translations: list[dict[str, Any]] = []
        self.renames: list[dict[str, Any]] = []
        self.placed_files: list[dict[str, Any]] = []
        self._server: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._connections: set[socket.socket] = set()
        self._conn_lock = threading.Lock()
        self._next_layer = 3

    def start(self) -> "MockPhotocraft":
        self._server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._server.bind((self.host, self.port))
        self._server.listen(8)
        self._server.settimeout(0.5)
        self._thread = threading.Thread(target=self._accept_loop, name="mock-accept", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._server is not None:
            try:
                self._server.close()
            except OSError:
                pass
        with self._conn_lock:
            connections = list(self._connections)
            self._connections.clear()
        for conn in connections:
            try:
                conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                conn.close()
            except OSError:
                pass
        if self._thread is not None:
            self._thread.join(timeout=2)

    def __enter__(self) -> "MockPhotocraft":
        return self.start()

    def __exit__(self, *_exc: object) -> None:
        self.stop()

    def set_selection(self, x: int, y: int, w: int, h: int) -> None:
        self.selection = [x, y, w, h]

    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _addr = self._server.accept()  # type: ignore[union-attr]
            except socket.timeout:
                continue
            except OSError:
                break
            with self._conn_lock:
                self._connections.add(conn)
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn: socket.socket) -> None:
        buffer = bytearray()
        authed = False
        try:
            while not self._stop.is_set():
                chunk = conn.recv(65536)
                if not chunk:
                    break
                buffer.extend(chunk)
                while b"\n" in buffer:
                    idx = buffer.find(b"\n")
                    line = bytes(buffer[:idx])
                    del buffer[: idx + 1]
                    if not line.strip():
                        continue
                    try:
                        request = json.loads(line)
                    except ValueError:
                        self._send(conn, {"id": None, "ok": False, "error": "parse error"})
                        continue
                    self.requests.append(request)
                    response, authed = self._dispatch(request, authed)
                    self._send(conn, response)
        except OSError:
            pass
        finally:
            with self._conn_lock:
                self._connections.discard(conn)
            try:
                conn.close()
            except OSError:
                pass

    def _send(self, conn: socket.socket, payload: dict[str, Any]) -> None:
        data = (json.dumps(payload) + "\n").encode("utf-8")
        for start in range(0, len(data), 4096):
            conn.sendall(data[start : start + 4096])
            if len(data) > 4096:
                time.sleep(0.001)

    def _inspect(self) -> dict[str, Any]:
        return {
            "name": "mock.pcraft",
            "width": self.width,
            "height": self.height,
            "activeLayer": self.active_layer,
            "hasSelection": self.selection is not None,
            "selectionBounds": list(self.selection) if self.selection else None,
            "layers": [dict(layer) for layer in self.layers],
        }

    def _dispatch(self, request: dict[str, Any], authed: bool) -> tuple[dict[str, Any], bool]:
        rid = request.get("id")
        method = request.get("method", "")
        params = request.get("params") or {}

        def ok(result: Any) -> dict[str, Any]:
            return {"id": rid, "ok": True, "result": result}

        def err(message: str) -> dict[str, Any]:
            return {"id": rid, "ok": False, "error": message}

        if method == "auth":
            if params.get("token") == self.token:
                return ok({"authenticated": True}), True
            return err("invalid control token"), False
        if not authed:
            return err("not authenticated"), False
        if method == "session.list":
            return ok({"active": 0}), authed
        if method == "doc.inspect":
            return ok(self._inspect()), authed
        if method == "edit.copyMerged":
            if not self.selection:
                return err("no active selection"), authed
            x, y, w, h = self.selection
            import clipboard_image

            region = self.canvas.crop((x, y, x + w, y + h))
            clipboard_image.write_image(region)
            return ok({"bounds": [x, y, w, h]}), authed
        if method == "copyMerged":
            # Some desktop builds expose the command at the method level.
            return self._dispatch(
                {**request, "method": "edit.copyMerged"}, authed
            )
        if method == "edit.paste":
            import clipboard_image

            image = clipboard_image.read_image()
            if image is None:
                return ok({"pasted": False}), authed
            layer_id = self._next_layer
            self._next_layer += 1
            # Paste lands centred, as on the real desktop GUI.
            left = (self.width - image.width) // 2
            top = (self.height - image.height) // 2
            self.layers.insert(
                0,
                {
                    "id": layer_id,
                    "name": "Pasted",
                    "bounds": [left, top, image.width, image.height],
                    "kind": "Pixel",
                },
            )
            self.active_layer = layer_id
            return ok({"layer": layer_id, "offset": [left, top], "pasted": True}), authed
        if method == "engine.execute":
            command = params.get("command")
            cparams = params.get("params") or {}
            if command == "document.inspect":
                return ok(self._inspect()), authed
            if command == "file.placeEmbedded":
                from PIL import Image as _Image

                path = cparams.get("path")
                if not path or not Path(path).is_file():
                    return err("file.placeEmbedded: file not found"), authed
                image = _Image.open(path)
                image.load()
                self.placed_files.append(dict(cparams))
                layer_id = self._next_layer
                self._next_layer += 1
                center = cparams.get("center")
                if center:
                    cx, cy = float(center[0]), float(center[1])
                    left = int(round(cx - image.width / 2))
                    top = int(round(cy - image.height / 2))
                else:
                    left = (self.width - image.width) // 2
                    top = (self.height - image.height) // 2
                self.layers.insert(
                    0,
                    {
                        "id": layer_id,
                        "name": Path(path).stem,
                        "bounds": [left, top, image.width, image.height],
                        "kind": "Pixel",
                    },
                )
                self.active_layer = layer_id
                return ok({"layer": layer_id, "name": Path(path).stem}), authed
            if command == "layer.translate":
                target = cparams.get("layer", self.active_layer)
                dx, dy = int(cparams.get("dx", 0)), int(cparams.get("dy", 0))
                self.translations.append({"layer": target, "dx": dx, "dy": dy})
                for layer in self.layers:
                    if layer["id"] == target:
                        layer["bounds"][0] += dx
                        layer["bounds"][1] += dy
                        break
                return ok(None), authed
            if command in ("layer.rename", "layer.setProps"):
                if "name" in cparams:
                    self.renames.append({"layer": cparams.get("layer"), "name": cparams["name"]})
                    for layer in self.layers:
                        if layer["id"] == cparams.get("layer", self.active_layer):
                            layer["name"] = cparams["name"]
                return ok(None), authed
            if command in ("layer.remove", "layer.delete"):
                target = cparams.get("layer")
                self.layers = [l for l in self.layers if l["id"] != target]
                return ok(None), authed
            if command == "layer.setVisibility":
                return ok(None), authed
            if command in ("edit.undo", "undo", "edit.undoLast"):
                return ok(None), authed
            return err(f"unknown command `{command}`"), authed
        return err(f"unknown method `{method}`"), authed


def main() -> None:
    ap = argparse.ArgumentParser(description="Mock PhotoCraft control server")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--token", default=DEFAULT_TOKEN)
    args = ap.parse_args()
    server = MockPhotocraft(args.host, args.port, args.token).start()
    print(f"Mock PhotoCraft on {args.host}:{args.port}")
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        server.stop()


if __name__ == "__main__":
    main()
