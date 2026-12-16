"""100% non-intrusive unit & dry-run verification tests for `try_ds_fast_cu.actuator`.

STRICT SAFETY GUARANTEE:
- NEVER calls real `user32.SendInput` (guarded with explicit spy assertions in dry_run tests).
- NEVER moves the user's real cursor, changes foreground focus, touches the clipboard,
  opens visible windows, or installs `WH_KEYBOARD_LL` / `WH_MOUSE_LL` hooks.
"""

from __future__ import annotations

import ctypes
import sys
import threading
from typing import Any

import pytest

from try_ds_fast_cu.actuator import (
    EXTENDED_VKS,
    INPUT,
    INPUT_KEYBOARD,
    INPUT_MOUSE,
    KEYEVENTF_EXTENDEDKEY,
    KEYEVENTF_KEYUP,
    KEYEVENTF_UNICODE,
    LLKHF_INJECTED,
    LLMHF_INJECTED,
    MOD_ALT,
    MOD_CONTROL,
    MOD_NOREPEAT,
    MOD_SHIFT,
    MOUSEEVENTF_ABSOLUTE,
    MOUSEEVENTF_HWHEEL,
    MOUSEEVENTF_LEFTDOWN,
    MOUSEEVENTF_LEFTUP,
    MOUSEEVENTF_MOVE,
    MOUSEEVENTF_RIGHTDOWN,
    MOUSEEVENTF_RIGHTUP,
    MOUSEEVENTF_WHEEL,
    UNICODE_DIRECT_MAX_LEN,
    VK_MAP,
    ActionAbortedError,
    ActionExecutor,
    LocalSafetyGuard,
    SafetyMonitor,
    build_hotkey_inputs,
    build_key_input,
    build_mouse_abs_input,
    build_mouse_button_inputs,
    build_unicode_inputs,
    build_wheel_input,
    compute_glide_points,
    drag,
    get_foreground_hwnd,
    get_primary_monitor_spec,
    get_window_title,
    init_dpi_awareness,
    is_current_process_elevated,
    is_foreground_window_elevated,
    move_smooth,
    norm_to_phys,
    parse_hotkey_spec,
    phys_to_abs,
    resolve_vk,
    set_window_exclude_from_capture,
    type_text,
    vk_to_scancode,
    win32_input,
    windows,
)
from try_ds_fast_cu.actuator import safety as safety_mod
from try_ds_fast_cu.actuator import typing as typing_mod
from try_ds_fast_cu.core.config import SafetyConfig
from try_ds_fast_cu.core.interfaces import ActionExecutorProtocol, SafetyMonitorProtocol
from try_ds_fast_cu.core.models import ALL_ACTION_OPS, ActionSpec, MonitorSpec, OverlayItem


@pytest.fixture
def block_live_win32_side_effects(monkeypatch: pytest.MonkeyPatch) -> None:
    """Guard fixture ensuring no test accidentally invokes live input, clipboard, or focus APIs."""

    def _forbid(*_args: Any, **_kwargs: Any) -> int:
        raise AssertionError("Live Win32 mutating API was unexpectedly invoked during dry-run test!")

    if sys.platform == "win32":
        monkeypatch.setattr(win32_input._user32, "SendInput", _forbid)
        monkeypatch.setattr(typing_mod._user32, "OpenClipboard", _forbid)
        monkeypatch.setattr(windows._user32, "SetForegroundWindow", _forbid)
        monkeypatch.setattr(windows._user32, "ShowWindow", _forbid)


# ---------------------------------------------------------------------------
# 1. Win64 INPUT Struct ABI & Coordinate Precision
# ---------------------------------------------------------------------------


def test_input_struct_size_win64() -> None:
    is_64 = ctypes.sizeof(ctypes.c_void_p) == 8
    assert ctypes.sizeof(INPUT) == (40 if is_64 else 28)
    assert ctypes.sizeof(safety_mod.KBDLLHOOKSTRUCT) == (24 if is_64 else 20)
    assert ctypes.sizeof(safety_mod.MSLLHOOKSTRUCT) == (32 if is_64 else 24)


@pytest.mark.parametrize(
    ("width", "height"),
    [
        (2560, 1600),
        (1920, 1080),
        (3840, 2160),
    ],
)
def test_coordinate_roundtrip_zero_px_error(width: int, height: int) -> None:
    spec = MonitorSpec(width=width, height=height, dpi_scale=1.5)

    # Every physical coordinate must round-trip through 0..65535 with 0px error
    max_err_x = 0
    for px in range(0, width, 3):
        ax, _ = phys_to_abs(px, 0, spec)
        rec_px = int(round(ax * (width - 1) / 65535.0))
        max_err_x = max(max_err_x, abs(rec_px - px))
    assert max_err_x == 0

    max_err_y = 0
    for py in range(0, height, 3):
        _, ay = phys_to_abs(0, py, spec)
        rec_py = int(round(ay * (height - 1) / 65535.0))
        max_err_y = max(max_err_y, abs(rec_py - py))
    assert max_err_y == 0

    # Exact endpoints: 0 -> 0 -> 0, 1000 -> (w-1, h-1) -> (65535, 65535)
    assert norm_to_phys(0, 0, spec) == (0, 0)
    assert phys_to_abs(0, 0, spec) == (0, 0)
    assert norm_to_phys(1000, 1000, spec) == (width - 1, height - 1)
    assert phys_to_abs(width - 1, height - 1, spec) == (65535, 65535)


def test_coordinate_boundary_clamping_and_origin() -> None:
    spec = MonitorSpec(width=2560, height=1600, dpi_scale=1.5)
    assert norm_to_phys(-120, -1, spec) == (0, 0)
    assert norm_to_phys(1500, 9999, spec) == (2559, 1599)
    assert phys_to_abs(-50, -50, spec) == (0, 0)
    assert phys_to_abs(9999, 9999, spec) == (65535, 65535)

    # Secondary monitor with non-zero origin
    offset_spec = MonitorSpec(width=1920, height=1080, origin_x=2560, origin_y=100)
    assert norm_to_phys(0, 0, offset_spec) == (2560, 100)
    assert norm_to_phys(1000, 1000, offset_spec) == (2560 + 1919, 100 + 1079)
    assert phys_to_abs(2560, 100, offset_spec) == (0, 0)
    assert phys_to_abs(2560 + 1919, 100 + 1079, offset_spec) == (65535, 65535)


def test_compute_glide_points_cubic_easing() -> None:
    pts = compute_glide_points(100, 200, 600, 800, steps=5)
    assert len(pts) == 5
    assert pts[-1] == (600, 800)
    # Monotonic progression along both axes
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    assert xs == sorted(xs)
    assert ys == sorted(ys)


# ---------------------------------------------------------------------------
# 2. Pure Win32 INPUT Builders, Scancodes, Extended Keys, & UTF-16LE Unicode
# ---------------------------------------------------------------------------


def test_mouse_and_wheel_builders() -> None:
    mv = build_mouse_abs_input(32768, 16384)
    assert mv.type == INPUT_MOUSE
    assert mv.mi.dx == 32768
    assert mv.mi.dy == 16384
    assert mv.mi.dwFlags == (MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE)

    left = build_mouse_button_inputs("left")
    assert len(left) == 2
    assert left[0].mi.dwFlags == MOUSEEVENTF_LEFTDOWN
    assert left[1].mi.dwFlags == MOUSEEVENTF_LEFTUP

    right_down = build_mouse_button_inputs("right", down=True, up=False)
    assert len(right_down) == 1
    assert right_down[0].mi.dwFlags == MOUSEEVENTF_RIGHTDOWN

    right_up = build_mouse_button_inputs("right", down=False, up=True)
    assert len(right_up) == 1
    assert right_up[0].mi.dwFlags == MOUSEEVENTF_RIGHTUP

    with pytest.raises(ValueError):
        build_mouse_button_inputs("invalid_button")

    v_down = build_wheel_input(-120, horizontal=False)
    assert v_down.type == INPUT_MOUSE
    assert v_down.mi.dwFlags == MOUSEEVENTF_WHEEL
    assert ctypes.c_int32(v_down.mi.mouseData).value == -120

    h_right = build_wheel_input(240, horizontal=True)
    assert h_right.mi.dwFlags == MOUSEEVENTF_HWHEEL
    assert h_right.mi.mouseData == 240


def test_hotkey_scancodes_and_extended_flags() -> None:
    # Win+R: LWin must have KEYEVENTF_EXTENDEDKEY, R must NOT
    win_r = build_hotkey_inputs(["win", "r"])
    assert len(win_r) == 4
    # Forward press order: win down, r down; reverse release order: r up, win up
    assert win_r[0].ki.wVk == VK_MAP["win"]
    assert win_r[1].ki.wVk == VK_MAP["r"]
    assert win_r[2].ki.wVk == VK_MAP["r"]
    assert win_r[3].ki.wVk == VK_MAP["win"]

    assert bool(win_r[0].ki.dwFlags & KEYEVENTF_EXTENDEDKEY) is True
    assert bool(win_r[0].ki.dwFlags & KEYEVENTF_KEYUP) is False
    assert bool(win_r[1].ki.dwFlags & KEYEVENTF_EXTENDEDKEY) is False
    assert bool(win_r[2].ki.dwFlags & KEYEVENTF_KEYUP) is True
    assert bool(win_r[3].ki.dwFlags & (KEYEVENTF_EXTENDEDKEY | KEYEVENTF_KEYUP)) is True

    if sys.platform == "win32":
        assert win_r[0].ki.wScan == vk_to_scancode(VK_MAP["win"])
        assert win_r[1].ki.wScan > 0  # Hardware scancode populated

    # Verify all Arrow/Nav/Win keys receive KEYEVENTF_EXTENDEDKEY
    for nav_key in ("win", "rwin", "left", "right", "up", "down", "insert", "delete", "home", "end", "pageup", "pagedown"):
        vk = resolve_vk(nav_key)
        assert vk in EXTENDED_VKS
        inp = build_key_input(nav_key)
        assert inp.type == INPUT_KEYBOARD
        assert bool(inp.ki.dwFlags & KEYEVENTF_EXTENDEDKEY) is True

    # Regular keys must NOT set KEYEVENTF_EXTENDEDKEY
    for reg_key in ("ctrl", "alt", "shift", "tab", "enter", "a", "c", "v", "f12"):
        inp = build_key_input(reg_key)
        assert bool(inp.ki.dwFlags & KEYEVENTF_EXTENDEDKEY) is False


def test_build_unicode_inputs_chinese_ascii_and_surrogate_emoji() -> None:
    sample = "你好 DeepSeek! 🚀✨123"
    events = build_unicode_inputs(sample)

    utf16 = sample.encode("utf-16-le")
    expected_code_units = len(utf16) // 2
    # Rocket emoji (U+1F680) is a UTF-16 surrogate pair -> 2 code units!
    assert expected_code_units == len(sample) + 1
    assert len(events) == expected_code_units * 2

    # Reconstruct UTF-16LE bytes from keydown scan codes and verify lossless round-trip
    reconstructed = bytearray()
    for i in range(0, len(events), 2):
        down, up = events[i], events[i + 1]
        assert down.type == INPUT_KEYBOARD
        assert up.type == INPUT_KEYBOARD
        assert down.ki.wVk == 0
        assert up.ki.wVk == 0
        assert down.ki.dwFlags == KEYEVENTF_UNICODE
        assert up.ki.dwFlags == (KEYEVENTF_UNICODE | KEYEVENTF_KEYUP)
        assert down.ki.wScan == up.ki.wScan
        reconstructed.extend(int(down.ki.wScan).to_bytes(2, "little"))

    assert reconstructed.decode("utf-16-le") == sample
    assert build_unicode_inputs("") == []


def test_type_text_dry_run_auto_threshold_and_zero_side_effects(
    block_live_win32_side_effects: None,
) -> None:
    # Short pure-ASCII (<= 16 chars) uses paced unicode
    short_ascii = "DeepSeek 2026"
    assert len(short_ascii) <= UNICODE_DIRECT_MAX_LEN
    res_short = type_text(
        short_ascii, method="auto", clear_first=True, press_enter=True, dry_run=True
    )
    assert res_short["method"] == "unicode"
    assert res_short["dry_run"] is True
    assert res_short["chars"] == len(short_ascii)
    # 4 (Ctrl+A) + 2 (Backspace) + 2*len (unicode) + 2 (Enter)
    assert res_short["events"] == 4 + 2 + len(short_ascii) * 2 + 2

    # Non-ASCII / CJK / emoji ALWAYS routes to atomic clipboard paste in auto mode
    cjk_short = "快控测试"
    assert len(cjk_short) <= UNICODE_DIRECT_MAX_LEN
    res_cjk = type_text(cjk_short, method="auto", dry_run=True)
    assert res_cjk["method"] == "paste"
    assert res_cjk["dry_run"] is True
    assert res_cjk["events"] == 4  # Ctrl+V down/up pair

    mixed_win11 = "Hello DeepSeek 快控测试成功"
    res_mixed = type_text(mixed_win11, method="auto", dry_run=True)
    assert res_mixed["method"] == "paste"
    assert res_mixed["events"] == 4

    # Pure ASCII > 16 chars also routes to atomic clipboard paste in auto mode
    long_ascii = "Hello DeepSeek Fast Computer Use"
    assert len(long_ascii) > UNICODE_DIRECT_MAX_LEN
    res_long = type_text(long_ascii, method="auto", dry_run=True)
    assert res_long["method"] == "paste"
    assert res_long["events"] == 4

    # Multiline ASCII routes to paste so newlines survive cleanly
    res_multiline = type_text("line1\nline2", method="auto", dry_run=True)
    assert res_multiline["method"] == "paste"

    # Explicit unicode & explicit paste still honored
    res_explicit_unicode = type_text("你好🚀", method="unicode", dry_run=True)
    assert res_explicit_unicode["method"] == "unicode"
    assert res_explicit_unicode["events"] == 8  # 2 + 2 + 4 (surrogate pair)

    res_explicit_paste = type_text("abc", method="paste", dry_run=True)
    assert res_explicit_paste["method"] == "paste"

    with pytest.raises(ValueError):
        type_text("abc", method="unknown", dry_run=True)


def test_type_text_unicode_per_char_pacing_and_abort(
    monkeypatch: pytest.MonkeyPatch,
    block_live_win32_side_effects: None,
) -> None:
    """Verify explicit `method='unicode'` sends 1 char per SendInput batch with pacing & abort."""
    sent_batches: list[list[INPUT]] = []
    sleeps: list[float] = []

    def _spy_send(inputs: list[INPUT], *, dry_run: bool = False) -> int:
        sent_batches.append(list(inputs))
        return len(inputs)

    def _spy_sleep(
        seconds: float, abort_flag: threading.Event | None, *, dry_run: bool = False
    ) -> None:
        if abort_flag is not None and abort_flag.is_set():
            raise ActionAbortedError("aborted")
        sleeps.append(seconds)

    monkeypatch.setattr(typing_mod, "_send_inputs", _spy_send)
    monkeypatch.setattr(typing_mod, "_sleep_interruptible", _spy_sleep)

    # BMP ('A', '快') -> 2 events each; non-BMP ('🚀') -> 4 events in 1 batch
    res = type_text("A快🚀", method="unicode", dry_run=False)
    assert res["method"] == "unicode"
    assert res["events"] == 8
    assert [len(b) for b in sent_batches] == [2, 2, 4]
    assert len(sleeps) == 2  # Paced between characters (N-1 sleeps)
    assert all(0.010 <= s <= 0.015 for s in sleeps)

    # Verify abort_flag interrupts mid-string immediately
    sent_batches.clear()
    sleeps.clear()
    abort_evt = threading.Event()

    def _abort_on_second(inputs: list[INPUT], *, dry_run: bool = False) -> int:
        sent_batches.append(list(inputs))
        if len(sent_batches) == 2:
            abort_evt.set()
        return len(inputs)

    monkeypatch.setattr(typing_mod, "_send_inputs", _abort_on_second)
    with pytest.raises(ActionAbortedError):
        type_text("ABCDE", method="unicode", dry_run=False, abort_flag=abort_evt)
    assert len(sent_batches) == 2


def test_hotkey_staged_timing_and_guaranteed_modifier_release(
    monkeypatch: pytest.MonkeyPatch,
    block_live_win32_side_effects: None,
) -> None:
    """Verify live `hotkey()` stages modifier hold -> main key -> release, and never sticks modifiers on abort."""
    trace: list[tuple[str, Any]] = []

    def _spy_send(inputs: list[INPUT], *, dry_run: bool = False) -> int:
        trace.append(
            (
                "send",
                [(int(i.ki.wVk), bool(i.ki.dwFlags & KEYEVENTF_KEYUP)) for i in inputs],
            )
        )
        return len(inputs)

    def _spy_sleep(
        seconds: float, abort_flag: threading.Event | None, *, dry_run: bool = False
    ) -> None:
        if abort_flag is not None and abort_flag.is_set():
            raise ActionAbortedError("aborted")
        trace.append(("sleep", seconds))

    monkeypatch.setattr(win32_input, "_send_inputs", _spy_send)
    monkeypatch.setattr(win32_input, "_sleep_interruptible", _spy_sleep)

    out = win32_input.hotkey(["ctrl", "v"], dry_run=False)
    assert len(out) == 4
    vk_ctrl = VK_MAP["ctrl"]
    vk_v = VK_MAP["v"]
    assert trace == [
        ("send", [(vk_ctrl, False)]),
        ("sleep", win32_input.HOTKEY_STAGE_DELAY_S),
        ("send", [(vk_v, False)]),
        ("sleep", win32_input.HOTKEY_STAGE_DELAY_S),
        ("send", [(vk_v, True)]),
        ("sleep", win32_input.HOTKEY_STAGE_DELAY_S),
        ("send", [(vk_ctrl, True)]),
    ]

    # Abort during main-key hold on Ctrl+Shift+S -> MUST still release S, Shift, Ctrl in reverse order!
    trace.clear()
    abort_evt = threading.Event()
    sleep_calls = 0

    def _abort_on_second_sleep(
        seconds: float, abort_flag: threading.Event | None, *, dry_run: bool = False
    ) -> None:
        nonlocal sleep_calls
        sleep_calls += 1
        trace.append(("sleep", seconds))
        if sleep_calls == 2:
            abort_evt.set()
            raise ActionAbortedError("aborted mid-chord")

    monkeypatch.setattr(win32_input, "_sleep_interruptible", _abort_on_second_sleep)
    with pytest.raises(ActionAbortedError):
        win32_input.hotkey(["ctrl", "shift", "s"], dry_run=False, abort_flag=abort_evt)

    vk_shift = VK_MAP["shift"]
    vk_s = VK_MAP["s"]
    assert trace[-1] == ("send", [(vk_s, True), (vk_shift, True), (vk_ctrl, True)])


def test_type_text_paste_uses_staged_hotkey_and_clipboard_settle(
    monkeypatch: pytest.MonkeyPatch,
    block_live_win32_side_effects: None,
) -> None:
    """Verify paste path backs up clipboard, waits 10ms settle, calls staged hotkey, waits 60ms, and restores."""
    ops: list[tuple[str, Any]] = []

    monkeypatch.setattr(typing_mod, "_clipboard_get_unicode_text", lambda: (True, "OLD_CLIP"))

    def _fake_set_clip(val: str) -> bool:
        ops.append(("set_clip", val))
        return True

    def _fake_sleep(
        seconds: float, abort_flag: threading.Event | None, *, dry_run: bool = False
    ) -> None:
        ops.append(("sleep", seconds))

    def _fake_hotkey(
        keys: list[str], *, dry_run: bool = False, abort_flag: threading.Event | None = None
    ) -> list[INPUT]:
        ops.append(("hotkey", list(keys), dry_run))
        return build_hotkey_inputs(keys)

    monkeypatch.setattr(typing_mod, "_clipboard_set_unicode_text", _fake_set_clip)
    monkeypatch.setattr(typing_mod, "_sleep_interruptible", _fake_sleep)
    monkeypatch.setattr(typing_mod, "hotkey", _fake_hotkey)

    res = type_text("第二轮KV缓存命中验证", method="auto", dry_run=False)
    assert res["method"] == "paste"
    assert res["events"] == 4
    assert ops == [
        ("set_clip", "第二轮KV缓存命中验证"),
        ("sleep", typing_mod.CLIPBOARD_SETTLE_WAIT_S),
        ("hotkey", ["ctrl", "v"], False),
        ("sleep", typing_mod.CLIPBOARD_PASTE_WAIT_S),
        ("set_clip", "OLD_CLIP"),
    ]


# ---------------------------------------------------------------------------
# 3. LocalSafetyGuard Risk Classification
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("action", "expected_risk"),
    [
        # Destructive hotkeys
        (ActionSpec(op="hotkey", params={"keys": ["shift", "delete"]}), "destructive"),
        (ActionSpec(op="hotkey", params={"keys": ["Shift", "Del"]}), "destructive"),
        (ActionSpec(op="hotkey", params={"keys": ["alt", "f4"]}), "destructive"),
        (ActionSpec(op="hotkey", params={"keys": ["ctrl", "alt", "del"]}), "destructive"),
        (ActionSpec(op="hotkey", params={"keys": ["Control", "Alt", "Delete"]}), "destructive"),
        (ActionSpec(op="hotkey", params={"keys": ["win", "l"]}), "destructive"),
        (ActionSpec(op="hotkey", params={"keys": ["LWin", "L"]}), "destructive"),
        # Destructive shell/file commands
        (ActionSpec(op="type_text", params={"text": "rm -rf /tmp/data"}), "destructive"),
        (ActionSpec(op="type_text", params={"text": "rm -fr ./build"}), "destructive"),
        (ActionSpec(op="type_text", params={"text": "del /f C:\\important.txt"}), "destructive"),
        (ActionSpec(op="type_text", params={"text": "del /s /q /f *.docx"}), "destructive"),
        (ActionSpec(op="type_text", params={"text": "format D: /q"}), "destructive"),
        (ActionSpec(op="type_text", params={"text": "shutdown /s /t 0"}), "destructive"),
        (ActionSpec(op="type_text", params={"text": "rd /s /q C:\\temp"}), "destructive"),
        (ActionSpec(op="type_text", params={"text": "rmdir /s foo"}), "destructive"),
        # Model-declared destructive
        (ActionSpec(op="click", params={"x": 500, "y": 500}, risk="destructive"), "destructive"),
        # Caution patterns
        (ActionSpec(op="hotkey", params={"keys": ["ctrl", "w"]}), "caution"),
        (ActionSpec(op="hotkey", params={"keys": ["alt", "tab"]}, risk="caution"), "caution"),
        (ActionSpec(op="click", params={"x": 100, "y": 100}, risk="caution"), "caution"),
        # Safe actions (including untagged Alt+Tab and regular typing/hotkeys)
        (ActionSpec(op="hotkey", params={"keys": ["alt", "tab"]}, risk="safe"), "safe"),
        (ActionSpec(op="hotkey", params={"keys": ["ctrl", "c"]}), "safe"),
        (ActionSpec(op="click", params={"x": 320, "y": 480}), "safe"),
        (ActionSpec(op="type_text", params={"text": "帮我打开浏览器搜索今天的天气"}), "safe"),
        (ActionSpec(op="annotate_box", params={"x": 100, "y": 100, "w": 200, "h": 80}), "safe"),
        (ActionSpec(op="wait", params={"ms": 300}), "safe"),
        (ActionSpec(op="done", params={"summary": "完成"}), "safe"),
    ],
)
def test_local_safety_guard_classify_risk(action: ActionSpec, expected_risk: str) -> None:
    guard = LocalSafetyGuard()
    assert guard.classify_risk(action) == expected_risk


# ---------------------------------------------------------------------------
# 4. ActionExecutor(dry_run=True) across ALL 17 ALL_ACTION_OPS + Abort Flag
# ---------------------------------------------------------------------------


def test_action_executor_all_17_ops_dry_run(block_live_win32_side_effects: None) -> None:
    spec = MonitorSpec(width=2560, height=1600, dpi_scale=1.5)
    overlay_events: list[OverlayItem | None] = []

    executor = ActionExecutor(
        spec,
        on_overlay_command=overlay_events.append,
        dry_run=True,
    )
    assert isinstance(executor, ActionExecutorProtocol)
    assert executor.dry_run is True

    test_actions: list[ActionSpec] = [
        ActionSpec(op="click", params={"x": 500, "y": 500, "button": "left"}),
        ActionSpec(op="double_click", params={"x": 250, "y": 750}),
        ActionSpec(op="move", params={"x": 1000, "y": 0}),
        ActionSpec(op="drag", params={"x": 100, "y": 200, "to_x": 800, "to_y": 600, "duration_ms": 110}),
        ActionSpec(op="scroll", params={"x": 500, "y": 500, "dx": 0, "dy": -3}),
        ActionSpec(op="type_text", params={"text": "你好 DeepSeek 🚀", "clear_first": True, "press_enter": True}),
        ActionSpec(op="hotkey", params={"keys": ["ctrl", "c"]}),
        ActionSpec(op="key_press", params={"key": "enter", "repeat": 2}),
        ActionSpec(op="focus_window", params={"title": "Notepad"}),
        ActionSpec(op="wait", params={"ms": 5000}),  # Must NOT sleep 5s in dry_run!
        ActionSpec(op="ask_user", params={"question": "要继续吗？"}),
        ActionSpec(op="done", params={"summary": "任务完成"}),
        ActionSpec(op="annotate_box", params={"x": 100, "y": 100, "w": 200, "h": 120, "text": "搜索框"}),
        ActionSpec(op="annotate_circle", params={"x": 500, "y": 500, "rx": 40, "ry": 40}),
        ActionSpec(op="annotate_arrow", params={"x": 200, "y": 200, "to_x": 450, "to_y": 350}),
        ActionSpec(op="annotate_callout", params={"x": 300, "y": 300, "text": "点击这里"}),
        ActionSpec(op="annotate_clear", params={}),
    ]

    # Verify exact coverage of ALL 17 core action ops
    assert {a.op for a in test_actions} == set(ALL_ACTION_OPS)
    assert len(test_actions) == 17

    results = {a.op: executor.execute(a) for a in test_actions}
    for op, res in results.items():
        assert res.ok is True, f"op={op} failed: {res.error}"
        assert res.dry_run is True
        assert res.error == ""

    # Verify exact physical coordinate mapping on spatial results
    assert results["click"].physical_pos == norm_to_phys(500, 500, spec)
    assert results["move"].physical_pos == (2559, 0)
    assert results["drag"].physical_pos == norm_to_phys(800, 600, spec)
    assert results["wait"].duration_ms < 200.0  # No blocking sleep in dry_run

    # Scroll without x/y leaves physical_pos as None and still succeeds
    scroll_here = executor.execute(ActionSpec(op="scroll", params={"dx": 2, "dy": -3}))
    assert scroll_here.ok is True
    assert scroll_here.physical_pos is None

    # Executor delegates classify_risk cleanly
    assert executor.classify_risk(ActionSpec(op="hotkey", params={"keys": ["alt", "f4"]})) == "destructive"
    assert executor.classify_risk(ActionSpec(op="click", params={"x": 10, "y": 10})) == "safe"

    # Verify overlay callback received 4 OverlayItems + 1 None clear
    assert len(overlay_events) == 5
    assert [item.kind for item in overlay_events[:4] if item is not None] == [
        "box",
        "circle",
        "arrow",
        "callout",
    ]
    assert overlay_events[4] is None


def test_action_executor_validation_errors_and_abort(block_live_win32_side_effects: None) -> None:
    spec = MonitorSpec(width=1920, height=1080)
    overlay_events: list[OverlayItem | None] = []
    executor = ActionExecutor(spec, on_overlay_command=overlay_events.append, dry_run=True)

    # Pre-set abort_flag must cancel immediately before any action or overlay callback
    abort_evt = threading.Event()
    abort_evt.set()
    aborted = executor.execute(ActionSpec(op="annotate_box", params={"x": 10, "y": 10, "w": 20, "h": 20}), abort_flag=abort_evt)
    assert aborted.ok is False
    assert aborted.error == "aborted"
    assert overlay_events == []

    # Invalid/missing params return ActionResult(ok=False) cleanly
    bad_cases = [
        ActionSpec(op="unknown_op", params={}),
        ActionSpec(op="click", params={"x": 100}),  # missing y
        ActionSpec(op="drag", params={"x": 10, "y": 10}),  # missing to_x/to_y
        ActionSpec(op="hotkey", params={"keys": []}),
        ActionSpec(op="key_press", params={"key": ""}),
        ActionSpec(op="focus_window", params={"title": "   "}),
    ]
    for bad in bad_cases:
        res = executor.execute(bad)
        assert res.ok is False
        assert res.error != ""


def test_mid_glide_abort_and_drag_guaranteed_button_release(
    monkeypatch: pytest.MonkeyPatch,
    block_live_win32_side_effects: None,
) -> None:
    spec = MonitorSpec(width=1920, height=1080)
    abort_flag = threading.Event()
    sent_batches: list[list[INPUT]] = []

    def _spy_send(inputs: list[INPUT], *, dry_run: bool = False) -> int:
        assert dry_run is True
        sent_batches.append(list(inputs))
        # Trigger abort on step 2 of move_smooth
        if len(sent_batches) == 2:
            abort_flag.set()
        return len(inputs)

    monkeypatch.setattr(win32_input, "_send_inputs", _spy_send)

    with pytest.raises(ActionAbortedError):
        move_smooth(800, 800, spec, steps=5, dry_run=True, abort_flag=abort_flag)
    # Stopped right after step 2 instead of completing all 5 steps
    assert len(sent_batches) == 2

    # Now verify drag ALWAYS releases mouse button in `finally` when aborted mid-drag
    abort_flag.clear()
    drag_batches: list[list[INPUT]] = []

    def _spy_drag_send(inputs: list[INPUT], *, dry_run: bool = False) -> int:
        assert dry_run is True
        drag_batches.append(list(inputs))
        # After 5 move-to-start steps + 1 button-down + 2 drag steps -> abort!
        if len(drag_batches) == 8:
            abort_flag.set()
        return len(inputs)

    monkeypatch.setattr(win32_input, "_send_inputs", _spy_drag_send)

    with pytest.raises(ActionAbortedError):
        drag(100, 100, 900, 900, spec, steps=5, dry_run=True, abort_flag=abort_flag)

    # Last batch MUST be MOUSEEVENTF_LEFTUP cleanup!
    last_inp = drag_batches[-1][-1]
    assert last_inp.type == INPUT_MOUSE
    assert last_inp.mi.dwFlags == MOUSEEVENTF_LEFTUP


# ---------------------------------------------------------------------------
# 5. Read-Only Windows API Checks (DPI, Foreground HWND, Elevation, Affinity)
# ---------------------------------------------------------------------------


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only Win32 read-only checks")
def test_readonly_win32_window_and_dpi_apis() -> None:
    # DPI awareness is idempotent and returns True on Win11
    assert init_dpi_awareness() is True
    assert init_dpi_awareness() is True

    fg = get_foreground_hwnd()
    assert isinstance(fg, int) and fg >= 0
    assert isinstance(get_window_title(fg), str)
    assert get_window_title(0) == ""

    assert isinstance(is_current_process_elevated(), bool)
    assert isinstance(is_foreground_window_elevated(), bool)

    # Null/invalid HWND gracefully returns False without side effects
    assert set_window_exclude_from_capture(0, True) is False
    assert windows.restore_foreground_hwnd(0) is False
    assert windows.find_window_by_title("") == 0
    assert windows.find_window_by_title("__nonexistent_window_title_xyz_99999__") == 0

    spec = get_primary_monitor_spec()
    assert spec.width >= 640
    assert spec.height >= 480
    assert spec.dpi_scale >= 1.0

    # Verify explicit Win64 argtypes/restype are populated on key Win32 DLL bindings
    assert windows._user32.SetWindowDisplayAffinity.argtypes is not None
    assert windows._kernel32.OpenProcess.argtypes is not None
    assert windows._advapi32.OpenProcessToken.argtypes is not None
    assert win32_input._user32.SendInput.argtypes is not None


# ---------------------------------------------------------------------------
# 6. SafetyMonitor Hotkey Parsing, Non-Hook Registration, & Pure Hook State
# ---------------------------------------------------------------------------


def test_parse_hotkey_spec_and_win11_reserved_rejection() -> None:
    mods, vk = parse_hotkey_spec("ctrl+shift+f12")
    assert mods == (MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT)
    assert vk == VK_MAP["f12"]

    mods2, vk2 = parse_hotkey_spec("alt+shift+esc")
    assert mods2 == (MOD_ALT | MOD_SHIFT | MOD_NOREPEAT)
    assert vk2 == VK_MAP["esc"]

    mods3, vk3 = parse_hotkey_spec("ctrl+alt+s")
    assert mods3 == (MOD_CONTROL | MOD_ALT | MOD_NOREPEAT)
    assert vk3 == VK_MAP["s"]

    # Windows 11 reserved hotkeys MUST be rejected
    for reserved in ("ctrl+shift+esc", "Control+Shift+Escape", "f12", "F12"):
        with pytest.raises(ValueError, match="reserved"):
            parse_hotkey_spec(reserved)

    with pytest.raises(ValueError):
        parse_hotkey_spec("")
    with pytest.raises(ValueError):
        parse_hotkey_spec("ctrl+shift")


def test_safety_monitor_double_esc_and_mouse_yield_state_machine() -> None:
    cfg = SafetyConfig(
        double_esc_window_ms=350,
        mouse_yield_threshold_px=40,
        enable_double_esc_abort=True,
        enable_mouse_yield=True,
    )
    mon = SafetyMonitor(cfg, enable_hooks=False)
    assert isinstance(mon, SafetyMonitorProtocol)

    # Double-Esc state machine (pure unit test, zero hooks!)
    assert mon.process_key_event(0x1B, flags=LLKHF_INJECTED, now_mono=1.00) is False
    assert mon.process_key_event(0x1B, flags=0, now_mono=1.00) is False  # First press
    assert mon.process_key_event(0x1B, flags=0, now_mono=1.50) is False  # 500ms > 350ms -> reset
    assert mon.process_key_event(0x1B, flags=0, now_mono=1.75) is True  # 250ms <= 350ms -> trigger!
    # Next single Esc starts fresh
    assert mon.process_key_event(0x1B, flags=0, now_mono=1.80) is False

    # Physical mouse yield state machine (pure unit test, zero hooks!)
    # While ai_active is False, never triggers
    assert mon.process_mouse_event(500, 500, flags=0) is None

    mon.set_ai_active(True)
    # Injected AI glide updates anchor to (800, 500) and does NOT trigger yield
    assert mon.process_mouse_event(800, 500, flags=LLMHF_INJECTED) is None
    # Small physical bump (10px <= 40px) does NOT trigger
    assert mon.process_mouse_event(810, 500, flags=0) is None
    # Large physical user swipe (60px > 40px) triggers and returns distance!
    dist = mon.process_mouse_event(860, 500, flags=0)
    assert dist == 60
    # Auto-disarmed until AI resumes
    assert mon.ai_active is False
    assert mon.process_mouse_event(1000, 500, flags=0) is None

    # Live update_config disables double-Esc & mouse yield immediately
    mon.update_config(
        SafetyConfig(
            double_esc_window_ms=350,
            mouse_yield_threshold_px=40,
            enable_double_esc_abort=False,
            enable_mouse_yield=False,
        )
    )
    assert mon.process_key_event(0x1B, flags=0, now_mono=2.00) is False
    assert mon.process_key_event(0x1B, flags=0, now_mono=2.10) is False
    mon.set_ai_active(True)
    assert mon.process_mouse_event(100, 100, flags=LLMHF_INJECTED) is None
    assert mon.process_mouse_event(400, 400, flags=0) is None
    assert mon.ai_active is True

    # Re-enabling via update_config with updated threshold takes effect immediately
    mon.update_config(
        SafetyConfig(
            double_esc_window_ms=200,
            mouse_yield_threshold_px=80,
            enable_double_esc_abort=True,
            enable_mouse_yield=True,
        )
    )
    assert mon.process_key_event(0x1B, flags=0, now_mono=3.00) is False
    assert mon.process_key_event(0x1B, flags=0, now_mono=3.15) is True
    assert mon.process_mouse_event(100, 100, flags=LLMHF_INJECTED) is None
    assert mon.process_mouse_event(160, 100, flags=0) is None  # 60px <= 80px
    assert mon.process_mouse_event(200, 100, flags=0) == 100  # 100px > 80px


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-only RegisterHotKey test")
def test_safety_monitor_hotkey_register_and_immediate_unregister_without_hooks() -> None:
    """Register safe Win11 global hotkeys via pump thread and immediately unregister (NO hooks!)."""
    cfg = SafetyConfig(
        emergency_hotkey="ctrl+shift+f12",
        secondary_hotkey="alt+shift+esc",
        toggle_stream_hotkey="ctrl+alt+s",
        enable_double_esc_abort=False,
        enable_mouse_yield=False,
    )
    mon = SafetyMonitor(cfg, enable_hooks=False)

    status = mon.start(on_emergency_stop=lambda _reason: None)
    try:
        assert mon.is_running is True
        assert status["emergency_hotkey"] is True
        assert status["secondary_hotkey"] is True
        assert status["toggle_stream_hotkey"] is True
        assert status["keyboard_hook"] is False
        assert status["mouse_hook"] is False
    finally:
        mon.stop()

    assert mon.is_running is False

    # Re-registering immediately confirms previous hotkeys were cleanly unregistered
    status2 = mon.start(on_emergency_stop=lambda _reason: None)
    try:
        assert status2["emergency_hotkey"] is True
        assert status2["secondary_hotkey"] is True
        assert status2["toggle_stream_hotkey"] is True
    finally:
        mon.stop()
    assert mon.is_running is False


def test_v020_phys_to_abs_with_flags_and_window_listing() -> None:
    from try_ds_fast_cu.actuator import list_visible_windows
    from try_ds_fast_cu.actuator.win32_input import phys_to_abs_with_flags
    from try_ds_fast_cu.core.display import MOUSEEVENTF_VIRTUALDESK, DisplayGeometry

    spec = MonitorSpec(width=2560, height=1600, dpi_scale=1.5)
    ax, ay, flags = phys_to_abs_with_flags(1280, 800, spec)
    assert 32700 <= ax <= 32850
    assert 32700 <= ay <= 32850
    assert flags == 0

    dual_geom = DisplayGeometry(
        width=2560,
        height=1600,
        dpi_scale=1.5,
        virtual_x=-1920,
        virtual_y=0,
        virtual_width=4480,
        virtual_height=1600,
        monitor_count=2,
    )
    ax2, ay2, flags2 = phys_to_abs_with_flags(0, 800, dual_geom)
    assert flags2 == MOUSEEVENTF_VIRTUALDESK
    assert 28000 <= ax2 <= 28200
    assert 32700 <= ay2 <= 32850

    # Read-only visible windows list never throws and returns tuple(str, list[str])
    fg, titles = list_visible_windows(limit=6)
    assert isinstance(fg, str)
    assert isinstance(titles, list)
    assert len(titles) <= 6


def test_v040_release_active_inputs_drag_virtualdesk_nullsafe_and_window_matching(
    monkeypatch: pytest.MonkeyPatch,
    block_live_win32_side_effects: None,
) -> None:
    from try_ds_fast_cu.actuator import (
        clean_window_title,
        match_window_title,
        release_active_inputs,
    )
    from try_ds_fast_cu.core.display import MOUSEEVENTF_VIRTUALDESK, DisplayGeometry

    # 1. Zero-width Unicode chars in Microsoft Edge titles are stripped & matched cleanly
    raw_edge = "DeepSeek 开放平台 - 个人 - Microsoft\u200b Edge"
    cleaned_edge = clean_window_title(raw_edge)
    assert "\u200b" not in cleaned_edge
    assert cleaned_edge == "DeepSeek 开放平台 - 个人 - Microsoft Edge"
    assert match_window_title("Microsoft Edge", raw_edge) >= 80
    assert match_window_title("浏览器", raw_edge) >= 40
    assert match_window_title("微信", "WeChat") >= 40
    assert match_window_title("记事本", "无标题 - Notepad") >= 40
    assert match_window_title("完全无关窗口", raw_edge) == 0

    # 2. drag() uses MOUSEEVENTF_VIRTUALDESK when live DisplayGeometry spans multiple monitors
    dual_geom = DisplayGeometry(
        width=2560,
        height=1600,
        dpi_scale=1.5,
        virtual_x=-1920,
        virtual_y=0,
        virtual_width=4480,
        virtual_height=1600,
        monitor_count=2,
    )
    monkeypatch.setattr(win32_input, "probe_display_geometry", lambda: dual_geom)
    drag_batches: list[list[INPUT]] = []

    def _spy_send(inputs: list[INPUT], *, dry_run: bool = False) -> int:
        drag_batches.append(list(inputs))
        return len(inputs)

    monkeypatch.setattr(win32_input, "_send_inputs", _spy_send)
    drag(100, 100, 600, 500, dual_geom, steps=3, dry_run=True)  # type: ignore[arg-type]
    move_flags = [
        inp.mi.dwFlags
        for batch in drag_batches
        for inp in batch
        if inp.type == INPUT_MOUSE and (inp.mi.dwFlags & win32_input.MOUSEEVENTF_MOVE)
    ]
    assert move_flags and all(f & MOUSEEVENTF_VIRTUALDESK for f in move_flags)
    assert drag_batches[-1][-1].mi.dwFlags == MOUSEEVENTF_LEFTUP

    # 3. release_active_inputs() releases any tracked stuck mouse button & modifier VK idempotently
    released_batches: list[list[INPUT]] = []
    monkeypatch.setattr(
        win32_input,
        "_send_inputs",
        lambda inputs, *, dry_run=False: (released_batches.append(list(inputs)) or len(inputs)),
    )
    win32_input._track_mouse_button("left", True)
    win32_input._track_vk(VK_MAP["ctrl"], True)
    released_count = release_active_inputs(dry_run=True)
    assert released_count == 2
    assert len(released_batches) == 1
    assert any(
        inp.type == INPUT_MOUSE and inp.mi.dwFlags == MOUSEEVENTF_LEFTUP
        for inp in released_batches[0]
    )
    assert any(
        inp.type == win32_input.INPUT_KEYBOARD
        and inp.ki.wVk == VK_MAP["ctrl"]
        and (inp.ki.dwFlags & win32_input.KEYEVENTF_KEYUP)
        for inp in released_batches[0]
    )
    assert release_active_inputs(dry_run=True) == 0

    # 4. ActionExecutor handles null optional params safely & exposes release_active_inputs()
    executor = ActionExecutor(MonitorSpec(width=1920, height=1080), dry_run=True)
    assert executor.execute(ActionSpec(op="click", params={"x": 500, "y": 500, "button": None})).ok is True
    assert executor.execute(ActionSpec(op="type_text", params={"text": "hi", "method": None})).ok is True
    assert executor.execute(ActionSpec(op="key_press", params={"key": "enter", "repeat": None})).ok is True
    assert executor.execute(ActionSpec(op="drag", params={"x": 100, "y": 100, "to_x": 300, "to_y": 300, "duration_ms": None})).ok is True
    assert executor.release_active_inputs() == 0


