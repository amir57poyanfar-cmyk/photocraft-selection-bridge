"""Headless audit of every ``ctk.CTk*`` instantiation in the UI sources.

Parses ``ui.py`` and ``drop_zone.py`` with :mod:`ast` and checks each keyword
argument against the *installed* customtkinter class signature. No ``CTk()``
window is ever created, so this is safe to run in a headless test suite.

The point is to catch exactly the class of bug that ``selected_text_color``
was: a keyword that looks plausible but does not exist in the pinned version
of customtkinter, which only explodes at runtime when the widget is built.
"""

from __future__ import annotations

import ast
import inspect
import unittest
from pathlib import Path

import customtkinter as ctk

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SOURCES = ("ui.py", "drop_zone.py")


def _ctk_calls(path: Path) -> list[tuple[int, str, list[str]]]:
    """Return (lineno, class_name, keyword_names) for every ctk.CTk*() call."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: list[tuple[int, str, list[str]]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not isinstance(func, ast.Attribute) or not func.attr.startswith("CTk"):
            continue
        owner = func.value
        if not isinstance(owner, ast.Name) or owner.id != "ctk":
            continue
        keywords = [kw.arg for kw in node.keywords if kw.arg is not None]
        found.append((node.lineno, func.attr, keywords))
    return found


def _accepted_keywords(cls_name: str) -> tuple[set[str], bool]:
    """Return (valid parameter names, accepts_arbitrary_kwargs)."""
    cls = getattr(ctk, cls_name)
    params = inspect.signature(cls.__init__).parameters.values()
    names = {p.name for p in params if p.kind not in (p.VAR_POSITIONAL, p.VAR_KEYWORD)}
    has_var_kw = any(p.kind is p.VAR_KEYWORD for p in params)
    return names, has_var_kw


class TestWidgetKwargs(unittest.TestCase):
    def test_sources_are_parsed_and_contain_widgets(self):
        for name in SOURCES:
            calls = _ctk_calls(PROJECT_ROOT / name)
            self.assertIsInstance(calls, list)
        ui_calls = _ctk_calls(PROJECT_ROOT / "ui.py")
        self.assertTrue(ui_calls, "ui.py should contain ctk.CTk* widget calls")

    def test_every_widget_keyword_exists_in_installed_customtkinter(self):
        failures: list[str] = []
        checked = 0
        for name in SOURCES:
            path = PROJECT_ROOT / name
            for lineno, cls_name, keywords in _ctk_calls(path):
                cls = getattr(ctk, cls_name, None)
                self.assertIsNotNone(cls, f"{name}:{lineno}: unknown class ctk.{cls_name}")
                valid, has_var_kw = _accepted_keywords(cls_name)
                for kw in keywords:
                    checked += 1
                    if kw not in valid and not has_var_kw:
                        failures.append(
                            f"{name}:{lineno}: ctk.{cls_name}() got unexpected "
                            f"keyword argument {kw!r}"
                        )
        self.assertEqual(failures, [], "\n".join(failures))
        self.assertGreater(checked, 0, "no widget keywords were audited")

    def test_segmented_button_has_no_selected_text_color(self):
        """Regression for the crash recorded in bridge.log."""
        valid, has_var_kw = _accepted_keywords("CTkSegmentedButton")
        self.assertNotIn("selected_text_color", valid)
        self.assertFalse(has_var_kw, "CTkSegmentedButton must be checked strictly")
        for name in SOURCES:
            for lineno, cls_name, keywords in _ctk_calls(PROJECT_ROOT / name):
                if cls_name == "CTkSegmentedButton":
                    self.assertNotIn(
                        "selected_text_color", keywords,
                        f"{name}:{lineno}: selected_text_color is unsupported",
                    )

    def test_audit_is_version_aware(self):
        """The audit reads the real installed signature, not a hardcoded list."""
        valid, _ = _accepted_keywords("CTkSegmentedButton")
        self.assertIn("selected_color", valid)
        self.assertIn("text_color", valid)


if __name__ == "__main__":
    unittest.main(verbosity=2)
