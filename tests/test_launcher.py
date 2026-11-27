"""Headless launcher tests: token persistence and command construction."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import launcher


class TestLauncher(unittest.TestCase):
    def test_token_validation(self):
        self.assertTrue(launcher.is_valid_token("a" * 64))
        self.assertTrue(launcher.is_valid_token("A" * 64))
        self.assertFalse(launcher.is_valid_token(""))
        self.assertFalse(launcher.is_valid_token("abc"))
        self.assertFalse(launcher.is_valid_token("z" * 64))

    def test_load_or_create_token_persists(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            token = launcher.load_or_create_token(path)
            self.assertTrue(launcher.is_valid_token(token))
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data["control_token"], token)
            self.assertEqual(launcher.load_or_create_token(path), token)

    def test_build_core_command(self):
        command = launcher.build_core_command(
            Path(r"E:\PhotoCraft\photocraft_core.exe"),
            "b" * 64,
            Path(r"E:\photocraft-selection-bridge\.tmp"),
            8765,
            ["image.png"],
        )
        self.assertEqual(command[0], r"E:\PhotoCraft\photocraft_core.exe")
        self.assertEqual(command[1:3], ["--control", "8765"])
        self.assertIn("--control-token", command)
        self.assertIn("--automation-read-root", command)
        self.assertEqual(command[-1], "image.png")

    def test_build_ui_command(self):
        command = launcher.build_ui_command(
            Path(r"E:\app\.venv\Scripts\pythonw.exe"),
            Path(r"E:\app\ui.py"),
            1234,
        )
        self.assertEqual(command[2:], ["--core-pid", "1234", "--port", "8765"])

    def test_resolve_paths(self):
        core, wrapper = launcher.resolve_paths(photo_dir=Path(r"E:\PhotoCraft"))
        self.assertEqual(core.name, "photocraft_core.exe")
        self.assertEqual(wrapper.name, "photocraft.exe")


if __name__ == "__main__":
    unittest.main(verbosity=2)
