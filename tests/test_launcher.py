"""Headless launcher tests: token persistence and command construction."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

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

    def test_resolve_python_prefers_venv_pythonw(self):
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            scripts = base / ".venv" / "Scripts"
            scripts.mkdir(parents=True)
            (scripts / "pythonw.exe").touch()
            (scripts / "python.exe").touch()
            path, label = launcher.resolve_python(app_dir=base)
            self.assertEqual(path, scripts / "pythonw.exe")
            self.assertEqual(label, "venv pythonw")

    def test_resolve_python_falls_back(self):
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            scripts = base / ".venv" / "Scripts"
            scripts.mkdir(parents=True)
            (scripts / "python.exe").touch()
            path, label = launcher.resolve_python(app_dir=base)
            self.assertEqual(path, scripts / "python.exe")
            self.assertEqual(label, "venv python")

    def test_attach_mode_starts_detached_toolbar_and_does_not_terminate_it(self):
        """Regression: the old launcher killed the toolbar on attach."""
        fake_process = mock.MagicMock()
        with mock.patch.object(launcher, "resolve_paths", return_value=(Path("core.exe"), Path("x.exe"))), \
             mock.patch.object(launcher, "find_running_core", return_value=4242), \
             mock.patch.object(launcher, "load_or_create_token", return_value="a" * 64), \
             mock.patch.object(launcher, "ensure_patch_dir", return_value=Path(".tmp")), \
             mock.patch.object(launcher, "start_toolbar", return_value=fake_process) as start:
            with mock.patch.object(Path, "is_file", return_value=True):
                result = launcher.main(["--attach"])
        self.assertEqual(result, 0)
        start.assert_called_once_with(4242)
        fake_process.terminate.assert_not_called()
        fake_process.kill.assert_not_called()

    def test_fresh_launch_does_not_terminate_toolbar(self):
        fake_core = mock.MagicMock()
        fake_core.pid = 999
        fake_core.returncode = 0
        fake_toolbar = mock.MagicMock()
        with mock.patch.object(launcher, "resolve_paths", return_value=(Path("core.exe"), Path("x.exe"))), \
             mock.patch.object(launcher, "find_running_core", return_value=None), \
             mock.patch.object(launcher, "load_or_create_token", return_value="a" * 64), \
             mock.patch.object(launcher, "ensure_patch_dir", return_value=Path(".tmp")), \
             mock.patch.object(launcher, "wait_for_port", return_value=True), \
             mock.patch.object(launcher.subprocess, "Popen", return_value=fake_core), \
             mock.patch.object(launcher, "start_toolbar", return_value=fake_toolbar):
            with mock.patch.object(Path, "is_file", return_value=True):
                result = launcher.main([])
        self.assertEqual(result, 0)
        fake_toolbar.terminate.assert_not_called()
        fake_toolbar.kill.assert_not_called()

    def test_start_toolbar_uses_detached_flags(self):
        with mock.patch.object(launcher, "resolve_python", return_value=(Path("pythonw.exe"), "venv pythonw")), \
             mock.patch.object(launcher, "show_error"), \
             mock.patch.object(launcher.subprocess, "Popen") as popen:
            with mock.patch.object(Path, "is_file", return_value=True):
                launcher.start_toolbar(1234)
        kwargs = popen.call_args.kwargs
        self.assertIn("creationflags", kwargs)
        self.assertTrue(kwargs["creationflags"] & 0x00000008)  # DETACHED_PROCESS
        self.assertTrue(kwargs["creationflags"] & 0x00000200)  # CREATE_NEW_PROCESS_GROUP
        self.assertIsNotNone(kwargs["stdout"])  # bridge.log, not DEVNULL


if __name__ == "__main__":
    unittest.main(verbosity=2)
