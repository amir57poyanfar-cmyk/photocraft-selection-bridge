"""Headless socket integration: real client protocol against the mock server."""

from __future__ import annotations

import socket
import threading
import unittest

from PIL import Image

import clipboard_image
from config import Config
from unittest.mock import patch
from mock_photocraft import MockPhotocraft
from patch_manager import PatchManager
from photocraft_client import PhotocraftClient, Selection


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class TestClientIntegration(unittest.TestCase):
    def setUp(self):
        self.port = free_port()
        self.server = MockPhotocraft(port=self.port).start()
        self.cfg = Config(
            photocraft_host="127.0.0.1",
            photocraft_port=self.port,
            control_token="a" * 64,
            config_path="unused.json",
        )
        self.client = PhotocraftClient(self.cfg)
        # The mock server and the client share one in-memory clipboard, so the
        # suite never touches the real Windows clipboard.
        self._backend_patch = patch.object(
            clipboard_image, "get_backend", return_value=clipboard_image.MemoryBackend()
        )
        self._backend_patch.start()

    def tearDown(self):
        self._backend_patch.stop()
        self.client.disconnect()
        self.server.stop()

    def test_inspect_selection(self):
        self.server.set_selection(10, 20, 30, 40)
        state = self.client.get_document_state()
        self.assertEqual(state.selection.bounds, [10, 20, 30, 40])
        self.assertEqual(state.canvas, (1200, 800))

    def test_capture_selection_via_copy_merged(self):
        self.server.set_selection(5, 6, 8, 9)
        image = self.client.capture_selection()
        self.assertEqual(image.size, (8, 9))

    def test_place_at_translates_to_exact_origin(self):
        self.server.set_selection(111, 222, 40, 30)
        patch = Image.new("RGBA", (40, 30), (200, 100, 50, 255))
        placed = self.client.place_at(patch, Selection(111, 222, 40, 30), name="Replaced Patch (40x30)")
        self.assertEqual(placed["finalBounds"][:2], [111, 222])
        self.assertEqual(self.server.translations[-1]["dx"], 111 - (1200 - 40) // 2)
        self.assertEqual(self.server.translations[-1]["dy"], 222 - (800 - 30) // 2)
        self.assertIn({"layer": placed["layer"], "name": "Replaced Patch (40x30)"}, self.server.renames)

    def test_full_round_trip_through_patch_manager(self):
        """Extract -> save -> replace with a resized image -> exact bounds."""
        self.server.set_selection(64, 48, 32, 24)
        manager = PatchManager(self.client, self.cfg)
        result = manager.extract_selection(copy_clipboard=False, create_layer=True)
        self.assertEqual(result.slot.bounds, [64, 48, 32, 24])

        replacement = Image.new("RGB", (320, 240), (255, 0, 0))
        placed = manager.place_replacement(replacement, replace_extracted=True)
        self.assertEqual(placed["finalBounds"][:2], [64, 48])

        layers = self.client.run_command("document.inspect")["layers"]
        named = [layer for layer in layers if layer["name"] == "Replaced Patch (32x24)"]
        self.assertEqual(len(named), 1)
        self.assertEqual(named[0]["bounds"][:2], [64, 48])
        self.assertEqual(named[0]["bounds"][2:], [32, 24])

    def test_auth_failure_is_reported(self):
        self.cfg.control_token = "b" * 64
        with self.assertRaises(Exception):
            self.client.connect()


if __name__ == "__main__":
    unittest.main(verbosity=2)
