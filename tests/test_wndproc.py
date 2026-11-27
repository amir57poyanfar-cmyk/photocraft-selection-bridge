"""Headless tests for 64-bit-safe WndProc plumbing and watchdog safety."""

from __future__ import annotations

import ctypes
import unittest
from types import SimpleNamespace
from unittest import mock

import drop_zone
import ui


class TestWndProcSignatures(unittest.TestCase):
    def test_configure_signatures_uses_pointer_sized_types(self):
        fake = SimpleNamespace(
            SetWindowLongPtrW=SimpleNamespace(),
            GetWindowLongPtrW=SimpleNamespace(),
            CallWindowProcW=SimpleNamespace(),
        )
        drop_zone.configure_wndproc_signatures(fake)

        self.assertIs(fake.SetWindowLongPtrW.restype, ctypes.c_void_p)
        self.assertIs(fake.GetWindowLongPtrW.restype, ctypes.c_void_p)
        self.assertEqual(len(fake.SetWindowLongPtrW.argtypes), 3)
        self.assertEqual(len(fake.CallWindowProcW.argtypes), 5)

        # WPARAM/LPARAM must be integer types, never c_void_p.
        for argtype in fake.CallWindowProcW.argtypes[3:]:
            self.assertIsNot(argtype, ctypes.c_void_p)
        expected_result = (
            ctypes.c_ssize_t if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_long
        )
        self.assertIs(fake.CallWindowProcW.restype, expected_result)

    def test_call_original_passes_integers_not_c_void_p(self):
        calls = []

        def fake_call(*args):
            calls.append(args)
            return 7

        fake = SimpleNamespace(CallWindowProcW=fake_call)
        result = drop_zone.call_original_wndproc(
            0xDEADBEEF, 0x1234, 0x0201, 0x0005, 0x00FF, user32=fake
        )
        self.assertEqual(result, 7)
        self.assertEqual(len(calls), 1)
        # The last two arguments are plain ints (WPARAM/LPARAM), not c_void_p.
        self.assertIsInstance(calls[0][3], int)
        self.assertIsInstance(calls[0][4], int)

    def test_call_original_with_no_previous_proc(self):
        fake = SimpleNamespace(CallWindowProcW=mock.Mock())
        self.assertEqual(
            drop_zone.call_original_wndproc(0, 1, 2, 3, 4, user32=fake), 0
        )
        fake.CallWindowProcW.assert_not_called()

    def test_wndproc_type_is_a_ctypes_callback(self):
        cb_type = drop_zone.wndproc_type()
        self.assertTrue(hasattr(cb_type, "__call__"))
        self.assertEqual(len(cb_type._argtypes_), 4)


class TestWatchdogSafety(unittest.TestCase):
    def _toolbar(self, core_pid=4242, started_at=0.0):
        obj = ui.PatchBridgeToolbar.__new__(ui.PatchBridgeToolbar)
        obj.core_pid = core_pid
        obj._started_at = started_at
        return obj

    def test_grace_period_prevents_early_exit(self):
        bar = self._toolbar(started_at=ui.time.monotonic())
        with mock.patch.object(bar, "_photo_alive", return_value=False):
            self.assertTrue(bar._check_watchdog())

    def test_dead_core_after_grace_exits(self):
        bar = self._toolbar(started_at=ui.time.monotonic() - 10)
        with mock.patch.object(bar, "_photo_alive", return_value=False):
            self.assertFalse(bar._check_watchdog())

    def test_live_core_keeps_toolbar_open(self):
        bar = self._toolbar(started_at=ui.time.monotonic() - 10)
        with mock.patch.object(bar, "_photo_alive", return_value=True):
            self.assertTrue(bar._check_watchdog())

    def test_no_core_pid_disables_watchdog(self):
        bar = self._toolbar(core_pid=0, started_at=ui.time.monotonic() - 10)
        self.assertTrue(bar._check_watchdog())

    def test_openprocess_failure_falls_back_to_process_name(self):
        """A failed OpenProcess is not proof PhotoCraft is gone."""
        bar = self._toolbar()
        with mock.patch.object(ui.winwindow, "pid_is_alive", side_effect=OSError("denied")), \
             mock.patch.object(ui.winwindow, "find_pid_by_name", return_value=99):
            self.assertTrue(bar._photo_alive())

    def test_unknown_state_never_kills_the_toolbar(self):
        """If both checks error out, the watchdog must stay out of the way."""
        bar = self._toolbar()
        with mock.patch.object(ui.winwindow, "pid_is_alive", side_effect=OSError("denied")), \
             mock.patch.object(ui.winwindow, "find_pid_by_name", side_effect=OSError("tasklist")):
            self.assertTrue(bar._photo_alive())

    def test_definitive_absence_reports_not_alive(self):
        bar = self._toolbar()
        with mock.patch.object(ui.winwindow, "pid_is_alive", return_value=False), \
             mock.patch.object(ui.winwindow, "find_pid_by_name", return_value=None):
            self.assertFalse(bar._photo_alive())

    def test_name_lookup_finds_running_core(self):
        bar = self._toolbar()
        with mock.patch.object(ui.winwindow, "pid_is_alive", return_value=False), \
             mock.patch.object(ui.winwindow, "find_pid_by_name", return_value=99):
            self.assertTrue(bar._photo_alive())


if __name__ == "__main__":
    unittest.main(verbosity=2)
