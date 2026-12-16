"""Hybrid Unicode/Chinese text typing: paced UTF-16LE `KEYEVENTF_UNICODE` + atomic clipboard paste.

- `method="auto"`:
  - Short single-line pure-ASCII (`len(text) <= 16`, ASCII, no newlines): paced per-character
    `KEYEVENTF_UNICODE` (zero clipboard touch).
  - Any non-ASCII/CJK/emoji string, multiline string, or `len(text) > 16`: atomic Win32
    `CF_UNICODETEXT` clipboard paste (`backup -> set -> Ctrl+V -> 60ms -> restore`),
    immune to Windows 11 WinUI3/TSF `VK_PACKET` buffer coalescing/corruption.
- `method="unicode"`: sends 1 character per `SendInput` call (2 events for BMP, 4 events for
  UTF-16 surrogate pairs) with interruptible 12ms pacing so Win11 TSF apps never drop/corrupt chars.
- `dry_run=True`: validates & builds all `INPUT` structs with ZERO clipboard, sleep, or `SendInput`.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import sys
import threading
import time
from typing import Any

from .win32_input import (
    INPUT,
    INPUT_KEYBOARD,
    KEYBDINPUT,
    KEYEVENTF_KEYUP,
    KEYEVENTF_UNICODE,
    _check_abort,
    _send_inputs,
    _sleep_interruptible,
    hotkey,
    key_press,
)

UNICODE_DIRECT_MAX_LEN = 16
UNICODE_CHAR_DELAY_S = 0.012  # 12ms pacing prevents Win11 WinUI3/TSF VK_PACKET coalescing
CLIPBOARD_SETTLE_WAIT_S = 0.010  # 10ms settle after SetClipboardData before staged Ctrl+V
CLIPBOARD_PASTE_WAIT_S = 0.060  # 60ms dwell so target app reads CF_UNICODETEXT before restore
CLEAR_STEP_DELAY_S = 0.015

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002

if sys.platform == "win32":
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _user32.OpenClipboard.argtypes = [wt.HWND]
    _user32.OpenClipboard.restype = wt.BOOL
    _user32.CloseClipboard.argtypes = []
    _user32.CloseClipboard.restype = wt.BOOL
    _user32.EmptyClipboard.argtypes = []
    _user32.EmptyClipboard.restype = wt.BOOL
    _user32.IsClipboardFormatAvailable.argtypes = [wt.UINT]
    _user32.IsClipboardFormatAvailable.restype = wt.BOOL
    _user32.GetClipboardData.argtypes = [wt.UINT]
    _user32.GetClipboardData.restype = wt.HANDLE
    _user32.SetClipboardData.argtypes = [wt.UINT, wt.HANDLE]
    _user32.SetClipboardData.restype = wt.HANDLE

    _kernel32.GlobalAlloc.argtypes = [wt.UINT, ctypes.c_size_t]
    _kernel32.GlobalAlloc.restype = wt.HGLOBAL
    _kernel32.GlobalLock.argtypes = [wt.HGLOBAL]
    _kernel32.GlobalLock.restype = wt.LPVOID
    _kernel32.GlobalUnlock.argtypes = [wt.HGLOBAL]
    _kernel32.GlobalUnlock.restype = wt.BOOL
    _kernel32.GlobalFree.argtypes = [wt.HGLOBAL]
    _kernel32.GlobalFree.restype = wt.HGLOBAL
else:
    _user32 = None  # type: ignore[assignment]
    _kernel32 = None  # type: ignore[assignment]


def build_unicode_inputs(text: str) -> list[INPUT]:
    """Encode `text` as UTF-16LE code units into `KEYEVENTF_UNICODE` keydown+keyup pairs.

    Handles ASCII, CJK/Chinese BMP characters (1 code unit = 2 events), and non-BMP
    surrogate-pair emoji (2 UTF-16LE code units = 4 events).
    """
    if not text:
        return []
    utf16 = text.encode("utf-16-le")
    items: list[INPUT] = []
    for offset in range(0, len(utf16), 2):
        code_unit = int.from_bytes(utf16[offset : offset + 2], "little")
        down = INPUT(type=INPUT_KEYBOARD)
        down.ki = KEYBDINPUT(
            wVk=0,
            wScan=code_unit,
            dwFlags=KEYEVENTF_UNICODE,
            time=0,
            dwExtraInfo=0,
        )
        up = INPUT(type=INPUT_KEYBOARD)
        up.ki = KEYBDINPUT(
            wVk=0,
            wScan=code_unit,
            dwFlags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP,
            time=0,
            dwExtraInfo=0,
        )
        items.append(down)
        items.append(up)
    return items


def _open_clipboard_retry(retries: int = 5, delay_s: float = 0.01) -> bool:
    if sys.platform != "win32" or _user32 is None:
        return False
    for attempt in range(retries):
        if _user32.OpenClipboard(None):
            return True
        if attempt < retries - 1:
            time.sleep(delay_s)
    return False


def _clipboard_get_unicode_text() -> tuple[bool, str | None]:
    """Read current `CF_UNICODETEXT` clipboard content safely. Returns `(had_text, text)`."""
    if not _open_clipboard_retry():
        return False, None
    try:
        if not _user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
            return False, None
        handle = _user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return False, None
        ptr = _kernel32.GlobalLock(handle)
        if not ptr:
            return False, None
        try:
            return True, ctypes.wstring_at(ptr)
        finally:
            _kernel32.GlobalUnlock(handle)
    finally:
        _user32.CloseClipboard()


def _clipboard_set_unicode_text(text: str) -> bool:
    """Write `text` as null-terminated UTF-16LE `CF_UNICODETEXT` to the Win32 clipboard."""
    if sys.platform != "win32" or _user32 is None or _kernel32 is None:
        return False
    raw = (text + "\x00").encode("utf-16-le")
    hmem = _kernel32.GlobalAlloc(GMEM_MOVEABLE, len(raw))
    if not hmem:
        return False

    ptr = _kernel32.GlobalLock(hmem)
    if not ptr:
        _kernel32.GlobalFree(hmem)
        return False
    try:
        ctypes.memmove(ptr, raw, len(raw))
    finally:
        _kernel32.GlobalUnlock(hmem)

    if not _open_clipboard_retry():
        _kernel32.GlobalFree(hmem)
        return False

    try:
        _user32.EmptyClipboard()
        placed = _user32.SetClipboardData(CF_UNICODETEXT, hmem)
        if not placed:
            _kernel32.GlobalFree(hmem)
            return False
        # Ownership of `hmem` transfers to Windows upon successful SetClipboardData.
        return True
    finally:
        _user32.CloseClipboard()


def _select_effective_method(text: str, method: str) -> str:
    norm_method = method.strip().lower()
    if norm_method not in ("auto", "unicode", "paste"):
        raise ValueError(f"Unsupported typing method: {method!r}")
    if norm_method != "auto":
        return norm_method
    if not text:
        return "unicode"
    # Route non-ASCII/CJK/emoji, multiline, or >16-char strings via atomic clipboard paste
    # to prevent Windows 11 WinUI3/TSF VK_PACKET queue corruption and keep latency ~60ms.
    if len(text) <= UNICODE_DIRECT_MAX_LEN and text.isascii() and "\n" not in text and "\r" not in text:
        return "unicode"
    return "paste"


def type_text(
    text: str,
    method: str = "auto",
    clear_first: bool = False,
    press_enter: bool = False,
    dry_run: bool = False,
    abort_flag: threading.Event | None = None,
) -> dict[str, Any]:
    """Type `text` via paced per-character `KEYEVENTF_UNICODE` or atomic Win32 clipboard paste.

    In `dry_run=True` mode, validates and constructs `INPUT` buffers without EVER
    touching the system clipboard, sleeping, or calling `user32.SendInput`.
    """
    effective_method = _select_effective_method(text, method)

    _check_abort(abort_flag)
    total_events = 0

    if clear_first:
        total_events += len(hotkey(["ctrl", "a"], dry_run=dry_run, abort_flag=abort_flag))
        _sleep_interruptible(CLEAR_STEP_DELAY_S, abort_flag, dry_run=dry_run)
        total_events += len(key_press("backspace", dry_run=dry_run, abort_flag=abort_flag))
        _sleep_interruptible(CLEAR_STEP_DELAY_S, abort_flag, dry_run=dry_run)

    _check_abort(abort_flag)

    if text:
        if effective_method == "unicode":
            char_count = len(text)
            for idx, ch in enumerate(text):
                _check_abort(abort_flag)
                char_inputs = build_unicode_inputs(ch)
                total_events += len(char_inputs)
                if not dry_run:
                    _send_inputs(char_inputs, dry_run=False)
                    if idx < char_count - 1:
                        _sleep_interruptible(UNICODE_CHAR_DELAY_S, abort_flag, dry_run=False)
            if press_enter and not dry_run:
                _sleep_interruptible(UNICODE_CHAR_DELAY_S, abort_flag, dry_run=False)
        else:
            if dry_run:
                total_events += len(hotkey(["ctrl", "v"], dry_run=True, abort_flag=abort_flag))
            else:
                had_prev, prev_text = _clipboard_get_unicode_text()
                if not _clipboard_set_unicode_text(text):
                    raise OSError("Failed to write CF_UNICODETEXT to Win32 clipboard.")
                try:
                    _sleep_interruptible(CLIPBOARD_SETTLE_WAIT_S, abort_flag, dry_run=False)
                    total_events += len(hotkey(["ctrl", "v"], dry_run=False, abort_flag=abort_flag))
                    _sleep_interruptible(CLIPBOARD_PASTE_WAIT_S, abort_flag, dry_run=False)
                finally:
                    if had_prev and prev_text is not None:
                        _clipboard_set_unicode_text(prev_text)

    if press_enter:
        _check_abort(abort_flag)
        total_events += len(key_press("enter", dry_run=dry_run, abort_flag=abort_flag))

    return {
        "method": effective_method,
        "chars": len(text),
        "events": total_events,
        "clear_first": clear_first,
        "press_enter": press_enter,
        "dry_run": dry_run,
    }
