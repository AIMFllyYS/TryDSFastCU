"""Full Live Windows 11 Desktop E2E Closed-Loop & Real DWM Visual QA Suite (`@pytest.mark.live_desktop`).

SLEEP-SAFE & CLEAN-DESKTOP INVARIANTS:
1. EVERY live TTS call strictly enforces `config.tts.volume = 0.0` (runs real DeepSeek
   HTTP/2 PCM + WinRT OneCore + PortAudio output streams with ZERO audible speaker sound!).
2. EVERY test closes Notepad (`taskkill /F /IM Notepad.exe`), restores clipboard, and
   closes all Qt windows cleanly inside `finally:` blocks.
3. Marked `@pytest.mark.live_desktop` so default `uv run pytest` skips it automatically.
   Invoke explicitly via:
       uv run pytest tests/test_e2e_full_suite.py -m live_desktop -v -s
"""

from __future__ import annotations

import asyncio
import ctypes
import ctypes.wintypes as wt
import json
import os
import subprocess
import sys
import time
import wave
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pytest

pytestmark = pytest.mark.live_desktop

ARTIFACT_DIR = Path(
    os.environ.get(
        "TRYDS_QA_ARTIFACT_DIR",
        r"C:\Users\AIMFl\.gemini\antigravity\brain\c4dd25c0-fded-42eb-9c9a-2f03c4875cb7",
    )
)


# ==============================================================================
# Win32 Helpers (DWM Bounds, Clipboard Backup/Read, Notepad Positioning/Cleanup)
# ==============================================================================


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", wt.LONG),
        ("top", wt.LONG),
        ("right", wt.LONG),
        ("bottom", wt.LONG),
    ]


def _get_dwm_window_rect(hwnd: int) -> tuple[int, int, int, int]:
    """Return physical screen `(left, top, right, bottom)` via DWMWA_EXTENDED_FRAME_BOUNDS."""
    dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
    dwmapi.DwmGetWindowAttribute.argtypes = [wt.HWND, wt.DWORD, ctypes.c_void_p, wt.DWORD]
    dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long
    rect = _RECT()
    hr = dwmapi.DwmGetWindowAttribute(wt.HWND(hwnd), wt.DWORD(9), ctypes.byref(rect), ctypes.sizeof(rect))
    if hr == 0 and rect.right > rect.left and rect.bottom > rect.top:
        return int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)

    u32 = ctypes.WinDLL("user32", use_last_error=True)
    u32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(_RECT)]
    u32.GetWindowRect.restype = wt.BOOL
    u32.GetWindowRect(wt.HWND(hwnd), ctypes.byref(rect))
    return int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)


def _save_bgra_png(bgra: np.ndarray, out_path: Path, crop: tuple[int, int, int, int] | None = None) -> Path:
    """Save BGRA ndarray (optionally cropped to physical `(left, top, right, bottom)`) as crisp PNG."""
    h, w = bgra.shape[:2]
    if crop is not None:
        left, top, right, bottom = crop
        left = max(0, min(w - 1, left))
        top = max(0, min(h - 1, top))
        right = max(left + 1, min(w, right))
        bottom = max(top + 1, min(h, bottom))
        region = bgra[top:bottom, left:right]
    else:
        region = bgra
    bgr = cv2.cvtColor(np.ascontiguousarray(region), cv2.COLOR_BGRA2BGR)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    ok, encoded = cv2.imencode(".png", bgr)
    assert ok, f"Failed to encode PNG {out_path}"
    out_path.write_bytes(encoded.tobytes())
    return out_path


def _read_clipboard_unicode() -> str | None:
    if sys.platform != "win32":
        return None
    u32 = ctypes.WinDLL("user32", use_last_error=True)
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    u32.OpenClipboard.argtypes = [wt.HWND]
    u32.OpenClipboard.restype = wt.BOOL
    u32.CloseClipboard.argtypes = []
    u32.CloseClipboard.restype = wt.BOOL
    u32.IsClipboardFormatAvailable.argtypes = [wt.UINT]
    u32.IsClipboardFormatAvailable.restype = wt.BOOL
    u32.GetClipboardData.argtypes = [wt.UINT]
    u32.GetClipboardData.restype = wt.HANDLE
    k32.GlobalLock.argtypes = [wt.HGLOBAL]
    k32.GlobalLock.restype = ctypes.c_void_p
    k32.GlobalUnlock.argtypes = [wt.HGLOBAL]
    k32.GlobalUnlock.restype = wt.BOOL

    cf_unicodetext = 13
    for _ in range(5):
        if u32.OpenClipboard(None):
            break
        time.sleep(0.02)
    else:
        return None
    try:
        if not u32.IsClipboardFormatAvailable(cf_unicodetext):
            return None
        handle = u32.GetClipboardData(cf_unicodetext)
        if not handle:
            return None
        ptr = k32.GlobalLock(handle)
        if not ptr:
            return None
        try:
            return ctypes.wstring_at(ptr)
        finally:
            k32.GlobalUnlock(handle)
    finally:
        u32.CloseClipboard()


def _write_clipboard_unicode(text: str | None) -> None:
    if sys.platform != "win32" or text is None:
        return
    u32 = ctypes.WinDLL("user32", use_last_error=True)
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    u32.OpenClipboard.argtypes = [wt.HWND]
    u32.OpenClipboard.restype = wt.BOOL
    u32.EmptyClipboard.argtypes = []
    u32.EmptyClipboard.restype = wt.BOOL
    u32.SetClipboardData.argtypes = [wt.UINT, wt.HANDLE]
    u32.SetClipboardData.restype = wt.HANDLE
    u32.CloseClipboard.argtypes = []
    u32.CloseClipboard.restype = wt.BOOL
    k32.GlobalAlloc.argtypes = [wt.UINT, ctypes.c_size_t]
    k32.GlobalAlloc.restype = wt.HGLOBAL
    k32.GlobalLock.argtypes = [wt.HGLOBAL]
    k32.GlobalLock.restype = ctypes.c_void_p
    k32.GlobalUnlock.argtypes = [wt.HGLOBAL]
    k32.GlobalUnlock.restype = wt.BOOL

    raw = (text + "\x00").encode("utf-16-le")
    for _ in range(5):
        if u32.OpenClipboard(None):
            break
        time.sleep(0.02)
    else:
        return
    try:
        u32.EmptyClipboard()
        hmem = k32.GlobalAlloc(0x0002, len(raw))
        if not hmem:
            return
        ptr = k32.GlobalLock(hmem)
        if not ptr:
            return
        try:
            ctypes.memmove(ptr, raw, len(raw))
        finally:
            k32.GlobalUnlock(hmem)
        u32.SetClipboardData(13, hmem)
    finally:
        u32.CloseClipboard()


def _position_window_hwnd(hwnd: int, x: int, y: int, w: int, h: int) -> None:
    u32 = ctypes.WinDLL("user32", use_last_error=True)
    u32.MoveWindow.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.BOOL]
    u32.MoveWindow.restype = wt.BOOL
    u32.MoveWindow(wt.HWND(hwnd), x, y, w, h, True)


def _kill_notepad() -> None:
    subprocess.run(
        ["taskkill", "/F", "/IM", "Notepad.exe"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )


def _pump_live(app: Any, duration_s: float = 0.30) -> None:
    deadline = time.perf_counter() + duration_s
    while time.perf_counter() < deadline:
        app.processEvents()
        time.sleep(0.02)
    app.processEvents()


@pytest.fixture(scope="module")
def live_qapp() -> Any:
    """Create a real Win32 GUI `QApplication` with Per-Monitor DPI v2 initialized."""
    from try_ds_fast_cu.actuator import init_dpi_awareness

    init_dpi_awareness()
    os.environ.pop("QT_QPA_PLATFORM", None)

    from PySide6.QtWidgets import QApplication

    from try_ds_fast_cu.ui import apply_theme, create_app_icon

    app = QApplication.instance()
    if app is None:
        app = QApplication(["pytest-live-e2e-full"])
    app.setWindowIcon(create_app_icon())
    apply_theme(app)
    return app


# ==============================================================================
# Track 2: Real Windows 11 DWM Visual Screenshot QA + WDA_EXCLUDEFROMCAPTURE Proof
# ==============================================================================


def test_live_visual_qa_all_themes_streaming_hud_and_wda_proof(
    live_qapp: Any,
    tmp_path: Path,
) -> None:
    """Capture real Win11 DWM-rendered PNGs of all 4 themes + Streaming HUD + WDA proof."""
    from PySide6.QtWidgets import QApplication, QScrollArea

    from try_ds_fast_cu.actuator import (
        WDA_EXCLUDEFROMCAPTURE,
        get_foreground_hwnd,
        get_window_display_affinity,
        restore_foreground_hwnd,
        set_window_exclude_from_capture,
    )
    from try_ds_fast_cu.core.config import AppConfig
    from try_ds_fast_cu.core.events import EventBus, ThinkingUpdateEvent, TtsStateEvent
    from try_ds_fast_cu.core.models import (
        ActionSpec,
        EngineState,
        SessionKPIs,
        ThemeId,
        ThinkingSnapshot,
        TraceEvent,
        VerifierVerdict,
    )
    from try_ds_fast_cu.ui import (
        AnnotationOverlay,
        FloatingTopBar,
        MainWindow,
        QtEventBridge,
        ThemeManager,
        ThinkingGlassHud,
        TraceInspectorWindow,
        create_app_icon,
    )
    from try_ds_fast_cu.vision import create_default_capturer

    assert isinstance(live_qapp, QApplication)
    ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)

    cfg = AppConfig(data_dir=str(tmp_path))
    cfg.safety.dry_run = True
    cfg.tts.volume = 0.0  # SLEEP-SAFE

    bus = EventBus()
    bridge = QtEventBridge(bus)
    theme_mgr = ThemeManager(cfg.ui.theme_id)
    app_icon = create_app_icon()

    floating_bar = FloatingTopBar(
        cfg,
        exclude_from_capture_fn=set_window_exclude_from_capture,
        get_foreground_hwnd_fn=get_foreground_hwnd,
        restore_foreground_hwnd_fn=restore_foreground_hwnd,
    )
    overlay = AnnotationOverlay(cfg, exclude_from_capture_fn=set_window_exclude_from_capture)
    thinking_hud = ThinkingGlassHud(cfg, exclude_from_capture_fn=set_window_exclude_from_capture)
    inspector = TraceInspectorWindow(cfg, exclude_from_capture_fn=set_window_exclude_from_capture)

    win = MainWindow(
        config=cfg,
        event_bus=bus,
        orchestrator=None,
        bridge=bridge,
        floating_bar=floating_bar,
        overlay=overlay,
        trace_inspector=inspector,
        thinking_hud=thinking_hud,
        theme_manager=theme_mgr,
        audio_devices_provider=lambda: [{"name": "麦克风阵列 (Senary Audio)", "default_samplerate": 48000}],
        env_path=tmp_path / ".env",
        config_path=tmp_path / "config.json",
        sessions_dir=tmp_path / "sessions",
    )
    win.setWindowIcon(app_icon)
    win.resize(1140, 780)

    capturer = create_default_capturer()
    try:
        # 1) MainWindow Settings-First Tab 0 across all 4 themes (real Win11 DWM capture!)
        win.show()
        win.raise_()
        win.activateWindow()
        _pump_live(live_qapp, 0.35)

        hwnd_main = int(win.winId())
        left, top, right, bottom = _get_dwm_window_rect(hwnd_main)
        pad = 16
        crop_main = (left - pad, top - pad, right + pad, bottom + pad)

        # Default: ios_light_glass (top)
        assert theme_mgr.current_theme_id is ThemeId.IOS_LIGHT_GLASS
        _save_bgra_png(capturer.capture_bgra(), ARTIFACT_DIR / "main_window_ios_light.png", crop=crop_main)

        # Also capture middle & bottom scroll of Settings Tab 0 (Thinking HUD/TTS + Vision + Mic + Safety)
        scroll_areas = win.findChildren(QScrollArea)
        if scroll_areas:
            sb = scroll_areas[0].verticalScrollBar()
            sb.setValue(sb.maximum() // 2)
            _pump_live(live_qapp, 0.25)
            _save_bgra_png(
                capturer.capture_bgra(),
                ARTIFACT_DIR / "main_window_ios_light_mid.png",
                crop=crop_main,
            )
            sb.setValue(sb.maximum())
            _pump_live(live_qapp, 0.25)
            _save_bgra_png(
                capturer.capture_bgra(),
                ARTIFACT_DIR / "main_window_ios_light_scrolled.png",
                crop=crop_main,
            )
            sb.setValue(0)
            _pump_live(live_qapp, 0.15)

        # Live switch to ios_dark_glass, sky_mint_glass, warm_ivory_glass
        for tid, fname in (
            (ThemeId.IOS_DARK_GLASS, "main_window_ios_dark.png"),
            (ThemeId.SKY_MINT_GLASS, "main_window_sky_mint.png"),
            (ThemeId.WARM_IVORY_GLASS, "main_window_warm_ivory.png"),
        ):
            theme_mgr.set_theme(tid)
            _pump_live(live_qapp, 0.32)
            _save_bgra_png(capturer.capture_bgra(), ARTIFACT_DIR / fname, crop=crop_main)

        # Restore default ios_light_glass & hide MainWindow before Streaming HUD + WDA proof
        theme_mgr.set_theme(ThemeId.IOS_LIGHT_GLASS)
        win.hide()
        _pump_live(live_qapp, 0.30)

        # 2) Baseline desktop capture BEFORE showing FloatingTopBar + ThinkingGlassHud + Overlay
        baseline_bgra = np.array(capturer.capture_bgra(), copy=True)

        # Populate rich Streaming HUD state in ios_light_glass
        floating_bar.set_exclude_from_capture(True)
        thinking_hud.set_exclude_from_capture(True)
        overlay.set_exclude_from_capture(True)

        overlay.show()
        floating_bar.position_top_center()
        floating_bar.show()
        thinking_hud.set_top_anchor_y(floating_bar.y() + floating_bar.height() + 10)
        thinking_hud.update_thinking(
            ThinkingUpdateEvent(
                snapshot=ThinkingSnapshot(
                    epoch_id=1,
                    step_id=2,
                    track="verifier",
                    phase="verifying",
                    headline="高亮记事本编辑区并输入中文测试",
                    bullets=[
                        "已定位记事本主输入区 (500, 420)",
                        "快轨已并发输入测试文本并框选目标",
                        "后台核实安全无风险，等待状态稳定",
                    ],
                    status="approve",
                    is_streaming=True,
                )
            )
        )
        thinking_hud.update_tts_state(
            TtsStateEvent(
                speaking=True,
                text="好的，我已经帮你输入测试内容并高亮了区域。",
                epoch_id=1,
                provider="deepseek",
                rtt_ms=1380.0,
            )
        )
        from try_ds_fast_cu.core.events import (
            StateChangedEvent,
            TraceRecordedEvent,
            VerifierUpdateEvent,
        )

        floating_bar.update_state(StateChangedEvent(state=EngineState.EXECUTING, detail="点击记事本并输入"))
        floating_bar.update_tts_state(
            TtsStateEvent(speaking=True, text="正在同步语音", epoch_id=1, provider="deepseek", rtt_ms=1380.0)
        )
        floating_bar.update_verifier(
            VerifierUpdateEvent(
                epoch_id=1,
                step_id=2,
                verdict=VerifierVerdict(epoch_id=1, step_id=2, status="approve", plan_summary="核实无误"),
            )
        )
        floating_bar.update_trace_kpis(
            TraceRecordedEvent(
                event=TraceEvent.create(epoch_id=1, step_id=2, kind="fast_track_call", summary="输入完成"),
                kpis=SessionKPIs(
                    total_turns=2,
                    total_prompt_tokens=2450,
                    total_cache_hit_tokens=1920,
                    total_cache_miss_tokens=530,
                    last_first_action_ms=642.0,
                ),
            )
        )

        # Paint all 4 annotation shapes on AnnotationOverlay
        overlay.handle_action(
            ActionSpec(
                op="annotate_box",
                params={"id": "qa_box", "x": 220, "y": 310, "w": 280, "h": 150, "text": "记事本输入区域", "ttl_ms": 15000},
            )
        )
        overlay.handle_action(
            ActionSpec(
                op="annotate_circle",
                params={"id": "qa_cir", "x": 580, "y": 420, "rx": 38, "ry": 38, "text": "点击锚点", "ttl_ms": 15000},
            )
        )
        overlay.handle_action(
            ActionSpec(
                op="annotate_arrow",
                params={"id": "qa_arr", "x": 660, "y": 560, "to_x": 510, "to_y": 445, "text": "视觉引导", "ttl_ms": 15000},
            )
        )
        overlay.handle_action(
            ActionSpec(
                op="annotate_callout",
                params={"id": "qa_cal", "x": 760, "y": 360, "text": "iOS 浅色玻璃拟态 + WDA 防截屏隐身", "ttl_ms": 15000},
            )
        )
        _pump_live(live_qapp, 0.35)

        # 3) Verify Win32 WDA_EXCLUDEFROMCAPTURE (0x11) readback on ALL 3 streaming windows!
        bar_hwnd = int(floating_bar.winId())
        hud_hwnd = int(thinking_hud.winId())
        ov_hwnd = int(overlay.winId())
        assert get_window_display_affinity(bar_hwnd) == WDA_EXCLUDEFROMCAPTURE
        assert get_window_display_affinity(hud_hwnd) == WDA_EXCLUDEFROMCAPTURE
        assert get_window_display_affinity(ov_hwnd) == WDA_EXCLUDEFROMCAPTURE

        # Capture with WDA_EXCLUDEFROMCAPTURE=0x11 active -> windows MUST be invisible to BitBlt!
        wda_excluded_bgra = np.array(capturer.capture_bgra(), copy=True)
        _save_bgra_png(wda_excluded_bgra, ARTIFACT_DIR / "wda_proof_bitblt.png")

        # 4) Temporarily set WDA_NONE ONLY to photograph the real DWM-composited Streaming HUD!
        floating_bar.set_exclude_from_capture(False)
        thinking_hud.set_exclude_from_capture(False)
        overlay.set_exclude_from_capture(False)
        _pump_live(live_qapp, 0.25)

        wda_visible_bgra = np.array(capturer.capture_bgra(), copy=True)
        _save_bgra_png(wda_visible_bgra, ARTIFACT_DIR / "streaming_hud_ios_light.png")

        # Immediately restore WDA_EXCLUDEFROMCAPTURE
        floating_bar.set_exclude_from_capture(True)
        thinking_hud.set_exclude_from_capture(True)
        overlay.set_exclude_from_capture(True)

        # Mathematical WDA proof inside FloatingTopBar & ThinkingGlassHud physical bounding boxes
        bl, bt, br, bb = _get_dwm_window_rect(bar_hwnd)
        hl, ht, hr, hb = _get_dwm_window_rect(hud_hwnd)
        h_scr, w_scr = baseline_bgra.shape[:2]

        def _region_mad(a: np.ndarray, b_arr: np.ndarray, rect: tuple[int, int, int, int]) -> float:
            x0 = max(0, min(w_scr - 1, rect[0]))
            y0 = max(0, min(h_scr - 1, rect[1]))
            x1 = max(x0 + 1, min(w_scr, rect[2]))
            y1 = max(y0 + 1, min(h_scr, rect[3]))
            return float(np.mean(np.abs(a[y0:y1, x0:x1, :3].astype(np.float32) - b_arr[y0:y1, x0:x1, :3].astype(np.float32))))

        bar_excl_mad = _region_mad(baseline_bgra, wda_excluded_bgra, (bl, bt, br, bb))
        bar_vis_mad = _region_mad(wda_excluded_bgra, wda_visible_bgra, (bl, bt, br, bb))
        hud_excl_mad = _region_mad(baseline_bgra, wda_excluded_bgra, (hl, ht, hr, hb))
        hud_vis_mad = _region_mad(wda_excluded_bgra, wda_visible_bgra, (hl, ht, hr, hb))

        print(
            "\n=== REAL WIN11 WDA_EXCLUDEFROMCAPTURE MATHEMATICAL PROOF ===\n"
            f"FloatingTopBar rect=({bl},{bt},{br},{bb}): excluded_vs_base_MAD={bar_excl_mad:.2f}, visible_vs_excluded_MAD={bar_vis_mad:.2f}\n"
            f"ThinkingHud    rect=({hl},{ht},{hr},{hb}): excluded_vs_base_MAD={hud_excl_mad:.2f}, visible_vs_excluded_MAD={hud_vis_mad:.2f}\n"
        )
        assert bar_excl_mad < 4.0, f"FloatingTopBar leaked into BitBlt capture! MAD={bar_excl_mad}"
        assert hud_excl_mad < 4.0, f"ThinkingGlassHud leaked into BitBlt capture! MAD={hud_excl_mad}"
        assert bar_vis_mad > 12.0, f"FloatingTopBar not visibly rendered! MAD={bar_vis_mad}"
        assert hud_vis_mad > 12.0, f"ThinkingGlassHud not visibly rendered! MAD={hud_vis_mad}"
    finally:
        overlay.clear_all()
        overlay.close()
        thinking_hud.clear_hud()
        thinking_hud.close()
        floating_bar.close()
        inspector.close()
        win.shutdown()
        win.close()
        bridge.disconnect_bus()
        capturer.close()
        _pump_live(live_qapp, 0.15)


# ==============================================================================
# Track 3: Full Live Real Computer-Use Closed Loop (Notepad + Silent TTS + Trace)
# ==============================================================================


def test_live_full_computer_use_notepad_closed_loop(
    live_qapp: Any,
    tmp_path: Path,
) -> None:
    """Real end-to-end live Windows 11 Notepad control with full production stack & silent TTS."""
    from PySide6.QtWidgets import QApplication

    from try_ds_fast_cu.actuator import (
        ActionExecutor,
        LocalSafetyGuard,
        SafetyMonitor,
        find_window_by_title,
        focus_window_by_title,
        get_foreground_hwnd,
        restore_foreground_hwnd,
        set_window_exclude_from_capture,
    )
    from try_ds_fast_cu.audio import DeepSeekAsrClient, TtsService
    from try_ds_fast_cu.core.config import (
        AppConfig,
        SafetyConfig,
        get_api_key,
        get_project_root,
        load_dotenv_file,
    )
    from try_ds_fast_cu.core.events import (
        ConfirmRequestEvent,
        EventBus,
        ThinkingUpdateEvent,
        TtsStateEvent,
    )
    from try_ds_fast_cu.core.models import ActionSpec, CollageMode, ThemeId
    from try_ds_fast_cu.llm import ContextManager, DeepSeekClient
    from try_ds_fast_cu.orchestrator import (
        OrchestratorEngine,
        ThinkingDistiller,
        TraceStore,
        load_session_events,
    )
    from try_ds_fast_cu.ui import (
        AnnotationOverlay,
        AsyncEngineThread,
        FloatingTopBar,
        QtEventBridge,
        ThinkingGlassHud,
        TraceInspectorWindow,
        create_app_icon,
    )
    from try_ds_fast_cu.vision import VisionPipeline, Win32BitBltCapturer, create_default_capturer

    assert isinstance(live_qapp, QApplication)
    load_dotenv_file(populate_env=True)
    api_key = get_api_key()
    if not api_key:
        pytest.skip("DEEPSEEK_API_KEY not configured in environment or local .env")

    saved_clipboard = _read_clipboard_unicode()
    _kill_notepad()
    time.sleep(0.25)

    # 1. Launch clean Windows Notepad window and position it prominently on screen
    notepad_proc = subprocess.Popen(["notepad.exe"])
    cfg = AppConfig(data_dir=str(tmp_path))
    cfg.safety.dry_run = False  # REAL desktop execution on our controlled Notepad window!
    cfg.vision.collage_mode = CollageMode.HYBRID_DELTA_BURST
    cfg.vision.force_720p = False
    cfg.vision.jpeg_quality = 68
    cfg.vision.burst_probe_interval_ms = 150
    cfg.tts.enabled = True
    cfg.tts.provider = "auto"
    cfg.tts.volume = 0.0  # CRITICAL SLEEP SAFETY: 0.0 volume = ZERO audible speaker output!
    cfg.ui.theme_id = ThemeId.IOS_LIGHT_GLASS

    bus = EventBus()
    capturer = create_default_capturer()
    assert isinstance(capturer, Win32BitBltCapturer)
    vision = VisionPipeline(cfg.vision, capturer=capturer)
    monitor_spec = vision.get_monitor_spec()

    llm = DeepSeekClient(cfg, api_key=api_key)
    asr = DeepSeekAsrClient(llm.http_client, config=cfg)
    tts = TtsService(cfg, http_client=llm.http_client)
    distiller = ThinkingDistiller()
    fast_ctx = ContextManager("fast", collage_mode=cfg.vision.collage_mode)
    verifier_ctx = ContextManager("verifier", collage_mode=cfg.vision.collage_mode)
    safety_guard = LocalSafetyGuard()
    safety_monitor = SafetyMonitor(SafetyConfig(dry_run=False), enable_hooks=False)
    executor = ActionExecutor(monitor_spec, safety_guard=safety_guard, dry_run=False)
    trace_store = TraceStore(tmp_path)

    engine = OrchestratorEngine(
        config=cfg,
        event_bus=bus,
        vision=vision,
        llm=llm,
        fast_ctx=fast_ctx,
        verifier_ctx=verifier_ctx,
        executor=executor,
        trace_store=trace_store,
        audio=None,
        asr=asr,
        tts=tts,
        thinking_distiller=distiller,
        safety_monitor=safety_monitor,
        max_steps_per_epoch=3,
    )

    async_thread = AsyncEngineThread(name="live-e2e-full-loop")
    async_thread.start()
    bridge = QtEventBridge(bus)

    floating_bar = FloatingTopBar(
        cfg,
        exclude_from_capture_fn=set_window_exclude_from_capture,
        get_foreground_hwnd_fn=get_foreground_hwnd,
        restore_foreground_hwnd_fn=restore_foreground_hwnd,
    )
    overlay = AnnotationOverlay(cfg, exclude_from_capture_fn=set_window_exclude_from_capture)
    thinking_hud = ThinkingGlassHud(cfg, exclude_from_capture_fn=set_window_exclude_from_capture)
    inspector = TraceInspectorWindow(cfg, exclude_from_capture_fn=set_window_exclude_from_capture)
    inspector.setWindowIcon(create_app_icon())

    bridge.overlay_command.connect(lambda ev: overlay.handle_action(ev.action))
    bridge.thinking_updated.connect(thinking_hud.update_thinking)
    bridge.tts_state_changed.connect(thinking_hud.update_tts_state)
    bridge.tts_state_changed.connect(floating_bar.update_tts_state)
    bridge.state_changed.connect(floating_bar.update_state)
    bridge.verifier_updated.connect(floating_bar.update_verifier)
    bridge.trace_recorded.connect(floating_bar.update_trace_kpis)

    thinking_events: list[ThinkingUpdateEvent] = []
    tts_events: list[TtsStateEvent] = []
    bus.subscribe(ThinkingUpdateEvent, thinking_events.append)
    bus.subscribe(TtsStateEvent, tts_events.append)
    # Safety net: decline any unexpected destructive confirmation
    bus.subscribe(ConfirmRequestEvent, lambda _ev: engine.confirm_pending_action(False))

    try:
        # Wait for Notepad window, focus it, position cleanly, and clear any restored Win11 text
        notepad_hwnd = 0
        for _ in range(40):
            notepad_hwnd = find_window_by_title("记事本") or find_window_by_title("Notepad")
            if notepad_hwnd:
                break
            time.sleep(0.15)
        assert notepad_hwnd != 0, "Failed to locate Notepad window"

        _position_window_hwnd(notepad_hwnd, 260, 200, 1400, 920)
        assert focus_window_by_title("记事本") or focus_window_by_title("Notepad")
        time.sleep(0.30)

        # Click Notepad editor center and clear any prior session text cleanly
        assert executor.execute(ActionSpec(op="click", params={"x": 380, "y": 420})).ok
        assert executor.execute(ActionSpec(op="hotkey", params={"keys": ["ctrl", "a"]})).ok
        assert executor.execute(ActionSpec(op="key_press", params={"key": "backspace"})).ok
        time.sleep(0.15)

        # Show capture-excluded Streaming UI surfaces (AI cannot see them!)
        overlay.show()
        floating_bar.position_top_center()
        floating_bar.show()
        thinking_hud.set_top_anchor_y(floating_bar.y() + floating_bar.height() + 10)
        _pump_live(live_qapp, 0.25)

        # 2. Warm HTTP/2 pool & measure live ASR + silent local WinRT TTS latency
        async_thread.run_sync(engine.start_streaming_mode(), timeout=15.0)

        wav_path = get_project_root() / "benchmarks" / "api_probe" / "assets" / "audio" / "zh_seg2_mid.wav"
        with wave.open(str(wav_path), "rb") as wf:
            asr_pcm = wf.readframes(wf.getnframes())
            asr_sr = wf.getframerate()
        asr_res = async_thread.run_sync(asr.transcribe_pcm16(asr_pcm, sample_rate=asr_sr, is_final=True), timeout=20.0)
        assert asr_res.text and not asr_res.error, f"Live ASR failed: {asr_res}"

        # Measure silent local WinRT/SAPI warm synthesis (2 calls: warm up + measure)
        cfg_local_probe = cfg.model_copy(deep=True)
        cfg_local_probe.tts.provider = "windows_local"
        cfg_local_probe.tts.volume = 0.0
        local_tts_probe = TtsService(cfg_local_probe, http_client=None)
        try:
            async_thread.run_sync(local_tts_probe.speak("本地语音预热", epoch_id=0), timeout=15.0)
            local_res = async_thread.run_sync(
                local_tts_probe.speak("本地极速核实完成", epoch_id=0),
                timeout=10.0,
            )
        finally:
            async_thread.run_sync(local_tts_probe.aclose(), timeout=5.0)

        # 3. Test A — Real Closed-Loop Live Notepad Control (Turn 1)
        assert focus_window_by_title("记事本") or focus_window_by_title("Notepad")
        time.sleep(0.15)

        t_ep1 = time.perf_counter()
        async_thread.run_sync(
            engine.submit_text_intent(
                "请点击屏幕上打开的记事本白色编辑区，输入 'Hello DeepSeek 快控测试成功'，并用 annotate_box 框出记事本编辑区，完成后立即设置 done=true。"
            ),
            timeout=15.0,
        )
        # Pump Qt UI while engine runs Turn 1
        wait_fut1 = async_thread.submit(engine.wait_for_idle(timeout=45.0))
        while not wait_fut1.done():
            live_qapp.processEvents()
            time.sleep(0.02)
        wait_fut1.result()
        ep1_wall_ms = (time.perf_counter() - t_ep1) * 1000.0
        _pump_live(live_qapp, 0.30)

        # Measure 150ms guarded burst settle on the live desktop
        _, prev_cap = vision.capture_single()
        t_burst = time.perf_counter()
        burst_bundle, _ = async_thread.run_sync(
            vision.capture_adaptive_burst(prev_cap, wait_hint_ms=300),
            timeout=10.0,
        )
        burst_settle_ms = (time.perf_counter() - t_burst) * 1000.0

        # Read back real text from Notepad via Ctrl+A -> Ctrl+C -> Win32 clipboard
        assert focus_window_by_title("记事本") or focus_window_by_title("Notepad")
        time.sleep(0.12)
        _write_clipboard_unicode("__EMPTY_SENTINEL__")
        assert executor.execute(ActionSpec(op="hotkey", params={"keys": ["ctrl", "a"]})).ok
        time.sleep(0.05)
        assert executor.execute(ActionSpec(op="hotkey", params={"keys": ["ctrl", "c"]})).ok
        time.sleep(0.10)
        notepad_text_t1 = _read_clipboard_unicode() or ""
        # Deselect & move caret to end so Turn 2 appends cleanly
        assert executor.execute(ActionSpec(op="key_press", params={"key": "right"})).ok
        time.sleep(0.08)

        assert "Hello DeepSeek" in notepad_text_t1 or "快控测试成功" in notepad_text_t1, (
            f"Expected typed text in Notepad after Turn 1, got: {notepad_text_t1!r}"
        )

        # 4. Test B — Multi-Turn KV Cache + Context-Aware [SPOKEN_TO_USER] (Turn 2)
        # Allow any in-flight Turn 1 silent TTS to register spoken context before Turn 2
        async_thread.run_sync(asyncio.sleep(0.1), timeout=5.0)
        t_ep2 = time.perf_counter()
        async_thread.run_sync(
            engine.submit_text_intent(
                "请直接在当前记事本光标处按回车换行并继续输入 '第二轮KV缓存命中验证'，然后立即设置 done=true。"
            ),
            timeout=15.0,
        )
        wait_fut2 = async_thread.submit(engine.wait_for_idle(timeout=45.0))
        while not wait_fut2.done():
            live_qapp.processEvents()
            time.sleep(0.02)
        wait_fut2.result()
        ep2_wall_ms = (time.perf_counter() - t_ep2) * 1000.0
        _pump_live(live_qapp, 0.30)

        # Read back Notepad after Turn 2
        assert focus_window_by_title("记事本") or focus_window_by_title("Notepad")
        time.sleep(0.12)
        assert executor.execute(ActionSpec(op="hotkey", params={"keys": ["ctrl", "a"]})).ok
        time.sleep(0.05)
        assert executor.execute(ActionSpec(op="hotkey", params={"keys": ["ctrl", "c"]})).ok
        time.sleep(0.10)
        notepad_text_t2 = _read_clipboard_unicode() or ""

        # 5. Inspect persisted TraceStore, KV Cache Hit %, [SPOKEN_TO_USER], & Secret Hygiene
        trace_file = trace_store.session_dir / "trace.jsonl"
        assert trace_file.is_file()
        raw_jsonl = trace_file.read_text(encoding="utf-8")
        assert api_key not in raw_jsonl and api_key[:10] not in raw_jsonl, "API key leaked into trace.jsonl!"

        events = load_session_events(trace_store.session_dir)
        cap_evs = [e for e in events if e.kind == "capture_collage"]
        fast_evs = [e for e in events if e.kind == "fast_track_call"]
        ver_evs = [e for e in events if e.kind == "medium_verify_call"]
        act_evs = [e for e in events if e.kind == "action_exec"]
        think_evs = [e for e in events if e.kind == "thinking_distilled"]
        tts_evs = [e for e in events if e.kind == "tts_speak"]

        assert len(cap_evs) >= 2
        assert len(fast_evs) >= 2
        assert len(ver_evs) >= 1
        assert len(act_evs) >= 2
        assert len(think_evs) >= 2
        assert len(thinking_events) >= 2
        assert len(tts_events) >= 1
        assert len(tts_evs) >= 1

        # Verify valid primary JPEG + 1..9 filmstrip JPEG on disk
        for cap_ev in cap_evs:
            assert cap_ev.image_path and Path(cap_ev.image_path).is_file()
            assert Path(cap_ev.image_path).read_bytes()[:2] == b"\xff\xd8"
            assert cap_ev.filmstrip_path and Path(cap_ev.filmstrip_path).is_file()
            assert Path(cap_ev.filmstrip_path).read_bytes()[:2] == b"\xff\xd8"

        # Verify Turn 2 KV Cache Hit Rate (>65%!) & [SPOKEN_TO_USER] injection
        t1_fast = fast_evs[0]
        t2_fast = fast_evs[-1]
        assert t2_fast.usage is not None
        kv_hit_pct = t2_fast.usage.cache_hit_ratio * 100.0
        assert kv_hit_pct >= 65.0, f"Expected Turn 2 KV cache hit >= 65%, got {kv_hit_pct:.1f}% ({t2_fast.usage})"

        fast_msgs_json = json.dumps(fast_ctx.build_messages(), ensure_ascii=False)
        spoken_synced = "[SPOKEN_TO_USER:" in fast_msgs_json
        assert spoken_synced, "Expected [SPOKEN_TO_USER: ...] synced into Turn 2 append-only context!"

        # Verify real text landed in Notepad across both turns
        assert ("第二轮KV缓存命中验证" in notepad_text_t2) or ("KV缓存" in notepad_text_t2), (
            f"Expected Turn 2 text in Notepad, got: {notepad_text_t2!r}"
        )

        # 6. Hide streaming widgets & capture real DWM TraceInspectorWindow screenshot (#6 in Track 2!)
        overlay.clear_all()
        overlay.hide()
        thinking_hud.clear_hud()
        thinking_hud.hide()
        floating_bar.hide()
        _pump_live(live_qapp, 0.20)

        loaded_cnt = inspector.load_session_dir(trace_store.session_dir)
        assert loaded_cnt == len(events)
        assert inspector.sent_image_view.has_image is True
        assert inspector.filmstrip_view.has_image is True
        inspector.set_exclude_from_capture(False)  # Temporarily allow DWM screenshot of TraceInspector
        inspector.resize(1260, 780)
        inspector.show()
        inspector.raise_()
        inspector.activateWindow()
        _pump_live(live_qapp, 0.40)

        insp_hwnd = int(inspector.winId())
        il, it, ir, ib = _get_dwm_window_rect(insp_hwnd)
        _save_bgra_png(
            capturer.capture_bgra(),
            ARTIFACT_DIR / "trace_inspector_ios_light.png",
            crop=(il - 16, it - 16, ir + 16, ib + 16),
        )
        inspector.set_exclude_from_capture(True)

        # Print complete real latency table for Wave 4C report
        v1 = ver_evs[0]
        ds_tts_ms = tts_evs[0].latency_ms if tts_evs else 0.0
        ds_tts_provider = str(tts_evs[0].payload.get("provider", "deepseek")) if tts_evs else "none"
        print(
            "\n=== FULL LIVE WINDOWS 11 E2E CLOSED-LOOP METRICS ===\n"
            f"ASR (zh_seg2_mid.wav) : {asr_res.rtt_ms:.1f}ms -> {asr_res.text!r}\n"
            f"BitBlt Cap+Enc (q=68) : {cap_evs[0].latency_ms:.1f}ms ({monitor_spec.width}x{monitor_spec.height} -> 1280x800)\n"
            f"Fast-Track T1         : TTFT={t1_fast.ttft_ms:.1f}ms, 1stAction={t1_fast.payload.get('first_action_ms')}ms, Total={t1_fast.latency_ms:.1f}ms, pt={t1_fast.usage.prompt_tokens if t1_fast.usage else 0}\n"
            f"Fast-Track T2         : TTFT={t2_fast.ttft_ms:.1f}ms, 1stAction={t2_fast.payload.get('first_action_ms')}ms, Total={t2_fast.latency_ms:.1f}ms, KV_Hit={t2_fast.usage.prompt_cache_hit_tokens}/{t2_fast.usage.prompt_tokens} ({kv_hit_pct:.1f}%)\n"
            f"Verifier T1 (low)     : status={v1.payload.get('status')}, ttft_r={v1.ttft_ms:.1f}ms, Total={v1.latency_ms:.1f}ms, r_tok={v1.usage.reasoning_tokens if v1.usage else 0}\n"
            f"TTS Concurrent (vol=0): {ds_tts_provider} {ds_tts_ms:.1f}ms | Local WinRT warm={local_res.ttfa_ms:.1f}ms (tot={local_res.total_ms:.1f}ms)\n"
            f"150ms Burst Settle    : {burst_settle_ms:.1f}ms (sampled={burst_bundle.frames_sampled}, kept={burst_bundle.frames_kept})\n"
            f"Notepad Readback T1   : {notepad_text_t1!r}\n"
            f"Notepad Readback T2   : {notepad_text_t2!r}\n"
            f"Context Sync & Trace  : [SPOKEN_TO_USER]={spoken_synced}, events={len(events)}, thinking={len(think_evs)}, tts={len(tts_evs)}, 0 leaked secrets\n"
            f"Wall Times            : Ep1={ep1_wall_ms:.1f}ms, Ep2={ep2_wall_ms:.1f}ms\n"
        )
    finally:
        # Cleanly close all Qt windows, stop engine/TTS/LLM/capturer, kill Notepad, restore clipboard
        try:
            bridge.disconnect_bus()
        except Exception:
            pass
        for w in (overlay, thinking_hud, floating_bar, inspector):
            try:
                w.close()
            except Exception:
                pass
        _pump_live(live_qapp, 0.10)
        try:
            tts.stop_immediately()
            async_thread.run_sync(engine.stop_streaming_mode(), timeout=5.0)
            async_thread.run_sync(tts.aclose(), timeout=5.0)
            async_thread.run_sync(llm.aclose(), timeout=5.0)
        except Exception:
            pass
        finally:
            async_thread.stop()
            vision.close()
        _kill_notepad()
        try:
            notepad_proc.wait(timeout=2.0)
        except Exception:
            pass
        _write_clipboard_unicode(saved_clipboard)
