"""Persian/English status handling.

Tk on Windows already shapes and reorders RTL text. Keep logical strings and
let the widget handle display; only the alignment decision is made here.
"""

from __future__ import annotations

import re

RTL_CHARS = re.compile(
    r"[\u0590-\u05FF\u0600-\u06FF\u0700-\u074F\u0750-\u077F\u08A0-\u08FF\uFB50-\uFDFF\uFE70-\uFEFF]"
)
LTR_CHARS = re.compile(r"[A-Za-z0-9]")


def has_rtl(text: str | None) -> bool:
    return bool(text) and RTL_CHARS.search(text) is not None


def is_rtl_dominant(text: str | None) -> bool:
    if not text:
        return False
    rtl = len(RTL_CHARS.findall(text))
    if not rtl:
        return False
    return rtl >= len(LTR_CHARS.findall(text))


def anchor_for(text: str | None) -> str:
    """Tk anchor for a status badge: right for RTL, left otherwise."""
    return "e" if is_rtl_dominant(text) else "w"


def to_visual_rtl(text: str) -> str:
    """Identity: Tk does BiDi itself; reversing here breaks the display."""
    return text


def status(en: str, fa: str, rtl: bool = False) -> str:
    """Compose a bilingual status string without reordering either half."""
    if rtl:
        return f"{fa}  ·  {en}"
    return f"{en}  ·  {fa}"
