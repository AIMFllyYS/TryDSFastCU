"""Frozen-ready Windows windowed entrypoint (`try-ds-fast-cu`) for `TryDeepSeekFastComputerUse`.

Startup order invariants:
1. Calls `init_dpi_awareness()` (Per-Monitor DPI Awareness v2) FIRST, before `QApplication`.
2. Calls `setup_file_logging()` SECOND (rotating UTF-8 `data/app.log` + crash log; works cleanly
   when `sys.stdout` / `sys.stderr` are `None` under PyInstaller `--windowed`).
3. Installs windowed-safe `sys.excepthook` logging full tracebacks to `data/app.log` and
   displaying a clean `QMessageBox.critical` dialog in interactive GUI mode.
4. Enforces `SingleInstanceGuard` on interactive GUI launch (activates existing window &
   exits 0 on duplicate launch; bypassed for `--diagnostics-only`, `--smoke-offscreen`, and
   `QT_QPA_PLATFORM=offscreen`).
5. Wires all subsystems including `TtsService` & `DeepSeekAsrClient` on a dedicated audio HTTP/2
   pool (`llm_client.audio_http_client` so audio never stalls LLM streaming) + VAD echo gate,
   `ThinkingDistiller`, `ThemeManager` (4 glassmorphism themes + Win11 DWM Acrylic),
   `ThinkingGlassHud`, `FloatingTopBar`, `AnnotationOverlay`, `TraceInspectorWindow`,
   and `MainWindow`.
"""

from __future__ import annotations

import argparse
import asyncio
import atexit
import json
import logging
import os
import sys
import traceback
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .actuator import (
    ActionExecutor,
    LocalSafetyGuard,
    SafetyMonitor,
    get_foreground_hwnd,
    init_dpi_awareness,
    is_current_process_elevated,
    list_visible_windows,
    restore_foreground_hwnd,
    set_window_exclude_from_capture,
)
from .audio import AudioCaptureService, DeepSeekAsrClient, TtsService
from .core.config import AppConfig, load_app_config, load_dotenv_file
from .core.display import DisplayGeometry, probe_display_geometry
from .core.events import EventBus
from .core.models import DiagnosticsReport, ThinkingSnapshot
from .core.runtime_paths import (
    SingleInstanceGuard,
    get_app_base_dir,
    is_frozen,
    resolve_writable_base_dir,
    setup_file_logging,
)
from .llm import ContextManager, DeepSeekClient
from .orchestrator import OrchestratorEngine, ThinkingDistiller, TraceStore
from .vision import VisionPipeline, create_default_capturer

logger = logging.getLogger(__name__)


def _safe_stdout_write(text: str) -> None:
    """Write text to stdout only when a stdout stream is attached (`--windowed` & `cp1252` safe)."""
    stream = sys.stdout
    if stream is None:
        return
    out = text if text.endswith("\n") else text + "\n"
    try:
        stream.write(out)
        stream.flush()
    except UnicodeEncodeError:
        try:
            buf = getattr(stream, "buffer", None)
            if buf is not None:
                buf.write(out.encode("utf-8", errors="replace"))
                buf.flush()
            else:
                enc = getattr(stream, "encoding", None) or "ascii"
                stream.write(out.encode(enc, errors="replace").decode(enc, errors="replace"))
                stream.flush()
        except OSError:
            pass
    except OSError:
        pass


def _write_json_output(payload: dict[str, Any], out_path: Path | None) -> str:
    rendered = json.dumps(payload, indent=2, ensure_ascii=False)
    if out_path is not None:
        target = Path(out_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(rendered + "\n", encoding="utf-8")
    _safe_stdout_write(rendered)
    return rendered


def _flush_root_logging() -> None:
    root = logging.getLogger()
    for handler in list(root.handlers):
        try:
            handler.flush()
        except Exception:
            pass


def install_crash_hook(log_path: Path, *, interactive_gui: bool = True) -> None:
    """Install a windowed-safe `sys.excepthook` that logs tracebacks & shows crash dialog."""

    def _handle_uncaught(
        exc_type: type[BaseException],
        exc_value: BaseException,
        exc_tb: Any,
    ) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            return
        logger.critical("Unhandled application exception", exc_info=(exc_type, exc_value, exc_tb))
        _flush_root_logging()

        if sys.stderr is not None:
            try:
                traceback.print_exception(exc_type, exc_value, exc_tb, file=sys.stderr)
            except OSError:
                pass

        if interactive_gui and os.environ.get("QT_QPA_PLATFORM", "").strip().lower() != "offscreen":
            try:
                from PySide6.QtWidgets import QApplication, QMessageBox

                app = QApplication.instance()
                if app is not None:
                    QMessageBox.critical(
                        None,
                        "TryDeepSeekFastComputerUse — 运行异常",
                        f"程序遇到未捕获异常：\n{exc_type.__name__}: {exc_value}\n\n"
                        f"完整错误日志已写入：\n{log_path}",
                    )
            except Exception:
                pass

    sys.excepthook = _handle_uncaught


@dataclass
class AppRuntime:
    """Container holding all wired backend subsystems for lifecycle & clean shutdown."""

    config: AppConfig
    event_bus: EventBus
    vision: VisionPipeline
    audio: AudioCaptureService
    llm: DeepSeekClient
    asr: DeepSeekAsrClient
    fast_ctx: ContextManager
    verifier_ctx: ContextManager
    safety_guard: LocalSafetyGuard
    safety_monitor: SafetyMonitor
    executor: ActionExecutor
    trace_store: TraceStore
    orchestrator: OrchestratorEngine
    tts: TtsService | None = None
    thinking_distiller: ThinkingDistiller | None = None

    def set_api_key(self, api_key: str) -> None:
        """Propagate a newly saved DeepSeek API key live to LLM, ASR, and TTS (zero restart)."""
        cleaned = api_key.strip()
        self.llm.set_api_key(cleaned)
        self.asr.set_api_key(cleaned)
        if self.tts is not None:
            self.tts.set_api_key(cleaned)

    def set_dry_run(self, enabled: bool) -> None:
        """Toggle dry-run mode live across config, executor, and orchestrator."""
        flag = bool(enabled)
        self.config.safety.dry_run = flag
        self.executor.dry_run = flag
        self.orchestrator.update_config(self.config)

    def refresh_display_geometry(self, geom: DisplayGeometry | None = None) -> DisplayGeometry:
        """Sync refreshed physical monitor/DPI geometry live into ActionExecutor."""
        detected = geom if geom is not None else probe_display_geometry()
        self.executor.monitor_spec = detected.to_monitor_spec()
        return detected

    def apply_config(self, updated: AppConfig) -> None:
        """Propagate saved `AppConfig` live across all running backend subsystems."""
        self.config = updated
        self.executor.dry_run = bool(updated.safety.dry_run)
        self.fast_ctx.set_collage_mode(updated.vision.collage_mode)
        self.verifier_ctx.set_collage_mode(updated.vision.collage_mode)
        for ctx in (self.fast_ctx, self.verifier_ctx):
            set_max = getattr(ctx, "set_max_turns", None)
            if callable(set_max):
                set_max(updated.model.max_context_turns)
        self.vision.update_config(updated.vision)
        self.llm.update_config(updated)
        self.asr.update_config(updated)
        self.audio.update_config(updated.audio)
        set_echo_cfg = getattr(self.audio, "set_echo_gate_config", None)
        if callable(set_echo_cfg):
            set_echo_cfg(
                enabled=updated.tts.gate_vad_while_speaking,
                tail_guard_ms=updated.tts.echo_tail_guard_ms,
            )
        set_barge = getattr(self.audio, "set_barge_in_passthrough", None)
        if callable(set_barge):
            set_barge(bool(updated.audio.enable_voice_barge_in))
        if self.tts is not None:
            self.tts.update_config(updated)
        self.safety_monitor.update_config(updated.safety)
        self.orchestrator.update_config(updated)

    def sync_close(self, async_loop_runner: Any | None = None) -> None:
        """Idempotently close all backend handles (capture, audio, tts, safety, HTTP/2)."""
        try:
            if self.tts is not None:
                try:
                    self.tts.stop_immediately()
                except Exception:
                    logger.debug("tts.stop_immediately failed during teardown", exc_info=True)
            if async_loop_runner is not None and async_loop_runner.is_running:
                try:
                    async_loop_runner.run_sync(self.orchestrator.stop_streaming_mode(), timeout=3.0)
                except Exception:
                    logger.debug("stop_streaming_mode during teardown failed", exc_info=True)
                if self.tts is not None:
                    try:
                        async_loop_runner.run_sync(self.tts.aclose(), timeout=3.0)
                    except Exception:
                        logger.debug("tts.aclose during teardown failed", exc_info=True)
                try:
                    async_loop_runner.run_sync(self.llm.aclose(), timeout=3.0)
                except Exception:
                    logger.debug("llm.aclose during teardown failed", exc_info=True)
        finally:
            for closer in (self.safety_monitor.stop, self.audio.stop, self.vision.close):
                try:
                    closer()
                except Exception:
                    logger.debug("Cleanup callback %r failed", closer, exc_info=True)

    async def aclose(self) -> None:
        """Async close for CLI / `--diagnostics-only` execution."""
        if self.tts is not None:
            try:
                self.tts.stop_immediately()
            except Exception:
                pass
        try:
            await self.orchestrator.stop_streaming_mode()
        except Exception:
            logger.debug("stop_streaming_mode failed during aclose", exc_info=True)
        for closer in (self.safety_monitor.stop, self.audio.stop, self.vision.close):
            try:
                closer()
            except Exception:
                logger.debug("Cleanup callback %r failed", closer, exc_info=True)
        if self.tts is not None:
            try:
                await self.tts.aclose()
            except Exception:
                logger.debug("tts.aclose failed during aclose", exc_info=True)
        try:
            await self.llm.aclose()
        except Exception:
            logger.debug("llm.aclose failed during aclose", exc_info=True)


def build_runtime(
    config: AppConfig,
    *,
    enable_safety_hooks: bool | None = None,
) -> AppRuntime:
    """Instantiate and wire all backend subsystems against `config`."""
    event_bus = EventBus()
    capturer = create_default_capturer()
    vision = VisionPipeline(config.vision, capturer=capturer)
    monitor_spec = vision.get_monitor_spec()

    llm_client = DeepSeekClient(config)
    asr_client = DeepSeekAsrClient(llm_client.audio_http_client, config=config)
    audio_service = AudioCaptureService(config.audio)
    audio_service.set_echo_gate_config(
        enabled=config.tts.gate_vad_while_speaking,
        tail_guard_ms=config.tts.echo_tail_guard_ms,
    )
    audio_service.set_barge_in_passthrough(bool(config.audio.enable_voice_barge_in))
    tts_service = TtsService(
        config,
        http_client=llm_client.audio_http_client,
        on_speaking_change=audio_service.set_tts_speaking,
    )
    thinking_distiller = ThinkingDistiller()

    fast_ctx = ContextManager(
        "fast",
        collage_mode=config.vision.collage_mode,
        max_turns=config.model.max_context_turns,
    )
    verifier_ctx = ContextManager(
        "verifier",
        collage_mode=config.vision.collage_mode,
        max_turns=config.model.max_context_turns,
    )

    safety_guard = LocalSafetyGuard()
    safety_monitor = SafetyMonitor(config.safety, enable_hooks=enable_safety_hooks)
    executor = ActionExecutor(
        monitor_spec,
        safety_guard=safety_guard,
        dry_run=config.safety.dry_run,
    )
    trace_store = TraceStore(config.resolve_data_dir())

    orchestrator = OrchestratorEngine(
        config=config,
        event_bus=event_bus,
        vision=vision,
        llm=llm_client,
        fast_ctx=fast_ctx,
        verifier_ctx=verifier_ctx,
        executor=executor,
        trace_store=trace_store,
        audio=audio_service,
        asr=asr_client,
        tts=tts_service,
        thinking_distiller=thinking_distiller,
        safety_monitor=safety_monitor,
        window_list_provider=list_visible_windows,
        max_steps_per_epoch=config.model.max_steps_per_epoch,
    )

    return AppRuntime(
        config=config,
        event_bus=event_bus,
        vision=vision,
        audio=audio_service,
        llm=llm_client,
        asr=asr_client,
        fast_ctx=fast_ctx,
        verifier_ctx=verifier_ctx,
        safety_guard=safety_guard,
        safety_monitor=safety_monitor,
        executor=executor,
        trace_store=trace_store,
        orchestrator=orchestrator,
        tts=tts_service,
        thinking_distiller=thinking_distiller,
    )


def diagnostics_report_to_dict(report: DiagnosticsReport) -> dict[str, Any]:
    return {
        "all_ok": report.all_ok,
        "timestamp_wall": report.timestamp_wall,
        "checks": [
            {
                "name": c.name,
                "ok": c.ok,
                "latency_ms": round(c.latency_ms, 2),
                "detail": c.detail,
            }
            for c in report.checks
        ],
    }


async def _run_diagnostics_cli(config: AppConfig) -> dict[str, Any]:
    runtime = build_runtime(config, enable_safety_hooks=False)
    try:
        report = await runtime.orchestrator.run_diagnostics()
        return diagnostics_report_to_dict(report)
    finally:
        await runtime.aclose()


def _run_smoke_offscreen(
    config: AppConfig,
    *,
    config_path: Path | None,
    log_path: Path,
    smoke_out: Path | None,
) -> int:
    """100% non-intrusive offscreen smoke check verifying full Qt, 4 themes, HUD & TTS wiring."""
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    config.safety.dry_run = True
    config.tts.volume = 0.0  # Sleep-safe zero volume during smoke test

    from PySide6.QtWidgets import QApplication

    from .ui import (
        THEME_ORDER,
        WINDOW_TITLE,
        AnnotationOverlay,
        AsyncEngineThread,
        DebugMiniPanel,
        FloatingTopBar,
        MainWindow,
        QtEventBridge,
        ThemeManager,
        ThinkingGlassHud,
        TraceInspectorWindow,
        apply_theme,
        create_app_icon,
    )

    existing_app = QApplication.instance()
    if isinstance(existing_app, QApplication):
        app = existing_app
    else:
        app = QApplication([sys.argv[0]])

    app.setApplicationName(WINDOW_TITLE)
    app_icon = create_app_icon()
    app.setWindowIcon(app_icon)
    theme_manager = ThemeManager(
        config.ui.theme_id,
        enable_acrylic=config.ui.enable_acrylic_blur,
    )
    apply_theme(app, theme_manager.tokens)

    runtime = build_runtime(config, enable_safety_hooks=False)
    async_thread = AsyncEngineThread()
    async_thread.start()
    bridge = QtEventBridge(runtime.event_bus)

    floating_bar = FloatingTopBar(
        config,
        exclude_from_capture_fn=set_window_exclude_from_capture,
        get_foreground_hwnd_fn=get_foreground_hwnd,
        restore_foreground_hwnd_fn=restore_foreground_hwnd,
    )
    thinking_hud = ThinkingGlassHud(
        config,
        exclude_from_capture_fn=set_window_exclude_from_capture,
    )
    debug_panel = DebugMiniPanel(
        config,
        exclude_from_capture_fn=set_window_exclude_from_capture,
    )
    overlay = AnnotationOverlay(
        config,
        exclude_from_capture_fn=set_window_exclude_from_capture,
    )
    trace_inspector = TraceInspectorWindow(
        config,
        exclude_from_capture_fn=set_window_exclude_from_capture,
    )
    window = MainWindow(
        config=config,
        event_bus=runtime.event_bus,
        orchestrator=runtime.orchestrator,
        bridge=bridge,
        async_thread=async_thread,
        theme_manager=theme_manager,
        floating_bar=floating_bar,
        thinking_hud=thinking_hud,
        debug_panel=debug_panel,
        overlay=overlay,
        trace_inspector=trace_inspector,
        audio_devices_provider=runtime.audio.list_input_devices,
        is_elevated_provider=is_current_process_elevated,
        config_path=config_path,
    )
    window.setWindowIcon(app_icon)
    window.api_key_saved.connect(runtime.set_api_key)
    window.dry_run_changed.connect(runtime.set_dry_run)
    window.config_updated.connect(runtime.apply_config)
    window.display_geometry_refreshed.connect(runtime.refresh_display_geometry)

    try:
        # Exercise live 4-theme switching and offscreen ThinkingGlassHud paint
        verified_themes: list[str] = []
        for tid in THEME_ORDER:
            tok = theme_manager.set_theme(tid)
            verified_themes.append(tok.theme_id.value)
        theme_manager.set_theme(config.ui.theme_id)

        thinking_hud.update_thinking(
            ThinkingSnapshot(
                epoch_id=1,
                step_id=1,
                track="fast",
                phase="acting",
                headline="Smoke offscreen HUD render check",
                bullets=["验证玻璃拟态思考浮窗渲染"],
                is_streaming=False,
            )
        )
        hud_img = thinking_hud.render_to_image()
        thinking_hud.clear_hud()
        debug_img = debug_panel.render_to_image()
        debug_panel.clear_events()

        app.processEvents()
        writable_base, is_portable = resolve_writable_base_dir()
        logger.info("Offscreen smoke check initialized successfully (portable=%s)", is_portable)
        _flush_root_logging()

        from .ui.icons import ICON_NAMES, icon_pixmap

        svg_icon_ok = not icon_pixmap("sparkles", "#007AFF", 18).isNull()
        summary: dict[str, Any] = {
            "ok": True,
            "frozen": is_frozen(),
            "platform": app.platformName(),
            "window_title": window.windowTitle(),
            "default_tab_index": window.page_stack.currentIndex(),
            "default_theme_id": theme_manager.current_theme_id.value,
            "themes_verified": verified_themes,
            "thinking_hud_rendered": not hud_img.isNull(),
            "debug_panel_rendered": not debug_img.isNull(),
            "svg_icons_ok": svg_icon_ok,
            "svg_icons_count": len(ICON_NAMES),
            "tts_wired": runtime.tts is not None,
            "dedicated_audio_pool": getattr(runtime.llm, "audio_http_client", None) is not None,
            "onboarding_banner_present": hasattr(window, "onboarding_banner"),
            "icon_valid": not app_icon.isNull(),
            "tray_menu_actions": len(window.tray_menu.actions()),
            "dry_run": runtime.executor.dry_run,
            "is_portable": is_portable,
            "app_base_dir": str(get_app_base_dir()),
            "writable_base_dir": str(writable_base),
            "log_path": str(log_path),
            "log_exists": log_path.is_file(),
            "display_geometry": window.display_geometry.summary_text(),
            "widgets_ok": True,
        }
        _write_json_output(summary, smoke_out)
        return 0
    finally:
        try:
            bridge.disconnect_bus()
        except Exception:
            pass
        try:
            window.shutdown()
            window.close()
        except Exception:
            pass
        try:
            runtime.sync_close(async_loop_runner=async_thread)
        finally:
            async_thread.stop()
        app.processEvents()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="try-ds-fast-cu",
        description="TryDeepSeekFastComputerUse — Ultra-low-latency Windows Computer Use Agent",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Run with dry_run=True (zero real mouse/keyboard injection).",
    )
    parser.add_argument(
        "--streaming",
        action="store_true",
        help="Start directly in Streaming Mode (Floating Top Bar + Annotation Overlay).",
    )
    parser.add_argument(
        "--diagnostics-only",
        action="store_true",
        help="Run non-intrusive system diagnostics, print JSON, and exit without GUI.",
    )
    parser.add_argument(
        "--diagnostics-out",
        type=Path,
        default=None,
        help="Optional file path to write `--diagnostics-only` JSON output.",
    )
    parser.add_argument(
        "--smoke-offscreen",
        action="store_true",
        help="Run non-intrusive headless offscreen UI + runtime smoke verification and exit.",
    )
    parser.add_argument(
        "--smoke-out",
        type=Path,
        default=None,
        help="Optional file path to write `--smoke-offscreen` JSON summary.",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Optional path to custom config.json file.",
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=("DEBUG", "INFO", "WARNING", "ERROR"),
        help="Logging verbosity level.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    level = getattr(logging, args.log_level, logging.INFO)

    # 1. Per-Monitor DPI Awareness v2 MUST be initialized BEFORE QApplication!
    init_dpi_awareness()

    # 2. Rotating UTF-8 file logging + faulthandler (safe when sys.stdout/stderr is None!)
    log_path = setup_file_logging(level=level)
    interactive_gui = not (args.diagnostics_only or args.smoke_offscreen)
    install_crash_hook(log_path, interactive_gui=interactive_gui)

    # 3. Load `.env` secrets into env (never into config.json) & load AppConfig
    load_dotenv_file(populate_env=True)
    config = load_app_config(args.config)
    if args.dry_run:
        config.safety.dry_run = True

    # 4. Non-intrusive headless CLI diagnostics mode (zero GUI windows!)
    if args.diagnostics_only:
        payload = asyncio.run(_run_diagnostics_cli(config))
        _write_json_output(payload, args.diagnostics_out)
        _flush_root_logging()
        return 0

    # 5. Non-intrusive offscreen smoke mode (verifies full Qt + runtime without visible UI!)
    if args.smoke_offscreen:
        code = _run_smoke_offscreen(
            config,
            config_path=args.config,
            log_path=log_path,
            smoke_out=args.smoke_out,
        )
        _flush_root_logging()
        return code

    # 6. Single-instance lock for interactive GUI launch (skip under offscreen platform)
    offscreen_env = os.environ.get("QT_QPA_PLATFORM", "").strip().lower() in (
        "offscreen",
        "minimal",
        "minimalegl",
    )
    instance_guard: SingleInstanceGuard | None = None
    if not offscreen_env:
        instance_guard = SingleInstanceGuard()
        if not instance_guard.acquire():
            logger.info("Another instance is already running; activating existing window.")
            instance_guard.notify_existing_window()
            _flush_root_logging()
            return 0

    # 7. Construct PySide6 QApplication & Multi-Theme iOS Glass UI Surfaces
    from PySide6.QtWidgets import QApplication

    from .ui import (
        WINDOW_TITLE,
        AnnotationOverlay,
        AsyncEngineThread,
        DebugMiniPanel,
        FloatingTopBar,
        MainWindow,
        QtEventBridge,
        ThemeManager,
        ThinkingGlassHud,
        TraceInspectorWindow,
        apply_theme,
        create_app_icon,
    )

    qt_args = [sys.argv[0]]
    app = QApplication(qt_args)
    app.setApplicationName(WINDOW_TITLE)
    app_icon = create_app_icon()
    app.setWindowIcon(app_icon)
    if not offscreen_env:
        app.setQuitOnLastWindowClosed(False)

    theme_manager = ThemeManager(
        config.ui.theme_id,
        enable_acrylic=config.ui.enable_acrylic_blur,
        parent=app,
    )
    apply_theme(app, theme_manager.tokens)

    runtime = build_runtime(config)
    async_thread = AsyncEngineThread()
    async_thread.start()
    bridge = QtEventBridge(runtime.event_bus, app)

    floating_bar = FloatingTopBar(
        config,
        exclude_from_capture_fn=set_window_exclude_from_capture,
        get_foreground_hwnd_fn=get_foreground_hwnd,
        restore_foreground_hwnd_fn=restore_foreground_hwnd,
    )
    thinking_hud = ThinkingGlassHud(
        config,
        exclude_from_capture_fn=set_window_exclude_from_capture,
    )
    debug_panel = DebugMiniPanel(
        config,
        exclude_from_capture_fn=set_window_exclude_from_capture,
    )
    overlay = AnnotationOverlay(
        config,
        exclude_from_capture_fn=set_window_exclude_from_capture,
    )
    trace_inspector = TraceInspectorWindow(
        config,
        exclude_from_capture_fn=set_window_exclude_from_capture,
    )

    window = MainWindow(
        config=config,
        event_bus=runtime.event_bus,
        orchestrator=runtime.orchestrator,
        bridge=bridge,
        async_thread=async_thread,
        theme_manager=theme_manager,
        floating_bar=floating_bar,
        thinking_hud=thinking_hud,
        debug_panel=debug_panel,
        overlay=overlay,
        trace_inspector=trace_inspector,
        audio_devices_provider=runtime.audio.list_input_devices,
        is_elevated_provider=is_current_process_elevated,
        config_path=args.config,
    )
    window.setWindowIcon(app_icon)

    # Propagate live UI toggles, API key updates, and saved settings to running backend
    window.api_key_saved.connect(runtime.set_api_key)
    window.dry_run_changed.connect(runtime.set_dry_run)
    window.config_updated.connect(runtime.apply_config)
    window.display_geometry_refreshed.connect(runtime.refresh_display_geometry)

    # Guarded idempotent teardown registered on both Qt aboutToQuit & Python atexit
    cleaned_up = {"done": False}

    def _cleanup() -> None:
        if cleaned_up["done"]:
            return
        cleaned_up["done"] = True
        try:
            bridge.disconnect_bus()
        except Exception:
            pass
        try:
            window.shutdown()
        except Exception:
            pass
        try:
            runtime.sync_close(async_loop_runner=async_thread)
        finally:
            async_thread.stop()
            if instance_guard is not None:
                instance_guard.release()
            _flush_root_logging()

    app.aboutToQuit.connect(_cleanup)
    atexit.register(_cleanup)

    if args.streaming:
        window.enter_streaming_mode()
    else:
        window.show()

    exit_code = int(app.exec())
    _cleanup()
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
