"""High-level VisionPipeline combining capture, adaptive diff-settle burst probing,
marker rendering, all 3 CollageMode strategies, and rolling 1..9 Trace Inspector filmstrips."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Sequence
from pathlib import Path

import numpy as np

from try_ds_fast_cu.core.config import VisionConfig
from try_ds_fast_cu.core.interfaces import ScreenCapturerProtocol
from try_ds_fast_cu.core.models import (
    CapturedFrame,
    ClickMarker,
    CollageMode,
    EncodedImage,
    MonitorSpec,
    VisualTurnBundle,
)

from .capture import create_default_capturer, get_cursor_norm, get_cursor_state
from .collage import CollageBuilder, build_calibration_zoom_crop, encode_single_frame
from .diff import FrameDiffGate


def _ensure_owned_contiguous(raw: np.ndarray) -> np.ndarray:
    """Return an owned contiguous uint8 array so retained frames never alias live DIB views."""
    arr = np.asarray(raw, dtype=np.uint8)
    if arr.base is not None or not arr.flags["C_CONTIGUOUS"]:
        return np.array(arr, dtype=np.uint8, copy=True, order="C")
    return arr


async def _sleep_or_abort(seconds: float, abort_event: asyncio.Event | None) -> bool:
    """Sleep up to `seconds`, returning True immediately if `abort_event` triggers."""
    if seconds <= 0:
        return bool(abort_event and abort_event.is_set())
    if abort_event is None:
        await asyncio.sleep(seconds)
        return False
    if abort_event.is_set():
        return True
    try:
        await asyncio.wait_for(abort_event.wait(), timeout=seconds)
        return True
    except TimeoutError:
        return abort_event.is_set()


class VisionPipeline:
    """Implements `VisionPipelineProtocol` across all 3 `CollageMode` strategies."""

    def __init__(
        self,
        config: VisionConfig | None = None,
        *,
        capturer: ScreenCapturerProtocol | None = None,
        read_cursor: bool = True,
    ) -> None:
        self._config = config if config is not None else VisionConfig()
        self._capturer: ScreenCapturerProtocol = (
            capturer if capturer is not None else create_default_capturer()
        )
        self._read_cursor = bool(read_cursor)
        self._diff = FrameDiffGate(
            change_threshold=self._config.diff_change_threshold,
            settle_threshold=self._config.diff_settle_threshold,
        )
        self._collage = CollageBuilder(
            canvas_width=self._config.collage_width,
            canvas_height=self._config.collage_height,
            jpeg_quality=self._config.jpeg_quality,
            draw_cursor=self._config.draw_cursor_marker,
            draw_clicks=self._config.draw_click_markers,
        )
        self._epoch_start_mono: float = time.perf_counter()
        self._cumulative_frames: list[CapturedFrame] = []

    @property
    def config(self) -> VisionConfig:
        return self._config

    @property
    def diff_gate(self) -> FrameDiffGate:
        return self._diff

    @property
    def collage_builder(self) -> CollageBuilder:
        return self._collage

    def reset_epoch(self) -> None:
        """Clear cumulative 1..9 rolling state at the start of a new user epoch."""
        self._epoch_start_mono = time.perf_counter()
        self._cumulative_frames.clear()

    def update_config(self, config: VisionConfig) -> None:
        """Apply live Settings updates to pipeline, collage builder, and diff gate."""
        old = self._config
        self._config = config
        self._diff.change_threshold = float(config.diff_change_threshold)
        self._diff.settle_threshold = float(config.diff_settle_threshold)

        invalidate_tiles = (
            old.collage_width != config.collage_width
            or old.collage_height != config.collage_height
            or old.draw_cursor_marker != config.draw_cursor_marker
            or old.draw_click_markers != config.draw_click_markers
        )
        self._collage.canvas_width = int(config.collage_width)
        self._collage.canvas_height = int(config.collage_height)
        self._collage.jpeg_quality = int(config.jpeg_quality)
        self._collage.draw_cursor = bool(config.draw_cursor_marker)
        self._collage.draw_clicks = bool(config.draw_click_markers)
        if invalidate_tiles:
            self._collage.clear_cache()

    def get_monitor_spec(self) -> MonitorSpec:
        return self._capturer.get_monitor_spec()

    def _safe_cursor_state(
        self,
    ) -> tuple[tuple[int, int] | None, tuple[int, int] | None, str]:
        if not self._read_cursor:
            return None, None, ""
        try:
            state = get_cursor_state(self.get_monitor_spec())
            if state is not None:
                return state[0], state[1], state[2]
        except Exception:
            pass
        try:
            return get_cursor_norm(self.get_monitor_spec()), None, ""
        except Exception:
            return None, None, ""

    def _safe_cursor_norm(self) -> tuple[int, int] | None:
        return self._safe_cursor_state()[0]

    def capture_single(
        self,
        *,
        click_markers: Sequence[ClickMarker] = (),
        save_dir: Path | None = None,
        step_tag: str = "",
    ) -> tuple[EncodedImage, CapturedFrame]:
        """Capture one primary-monitor frame and encode it at standalone crisp resolution."""
        t0 = time.perf_counter()
        raw = self._capturer.capture_bgra()
        capture_ms = (time.perf_counter() - t0) * 1000.0
        now_mono = time.perf_counter()

        owned = _ensure_owned_contiguous(raw)
        h, w = owned.shape[:2]
        cur_norm, cur_phys, cur_shape = self._safe_cursor_state()
        frame = CapturedFrame(
            timestamp_mono=now_mono,
            rel_time_s=0.0,
            bgra=owned,
            width=w,
            height=h,
            cursor_norm=cur_norm,
            click_markers=tuple(click_markers),
            cursor_phys=cur_phys,
            cursor_shape=cur_shape,
        )

        # Anchor cumulative 1..9 mode at this initial frame
        self._epoch_start_mono = now_mono
        self._cumulative_frames = [frame]

        prefix = step_tag.strip() or "step0"
        save_path = (save_dir / f"{prefix}_primary.jpg") if save_dir is not None else None
        encoded = encode_single_frame(
            frame,
            long_edge=self._config.single_long_edge,
            force_720p=self._config.force_720p,
            jpeg_quality=self._config.jpeg_quality,
            draw_cursor=self._config.draw_cursor_marker,
            draw_clicks=self._config.draw_click_markers,
            timestamp_label="T+0.0s" if click_markers else None,
            capture_ms=capture_ms,
            save_path=save_path,
        )
        return encoded, frame

    async def capture_adaptive_burst(
        self,
        prev_frame: CapturedFrame | None,
        *,
        click_markers: Sequence[ClickMarker] = (),
        max_frames: int | None = None,
        interval_ms: int | None = None,
        max_window_ms: int | None = None,
        wait_hint_ms: int | None = None,
        abort_event: asyncio.Event | None = None,
        save_dir: Path | None = None,
        step_tag: str = "",
    ) -> tuple[VisualTurnBundle, CapturedFrame]:
        """Adaptively probe post-action frames, exit early on settle, and bundle per CollageMode.

        Pre-change static guard (capped at 300 ms) catches delayed ~200-300 ms UI renders at the
        tuned 120 ms interval while exiting promptly (~300 ms) on missed clicks so Fast-Track
        immediately receives `[NO_SCREEN_CHANGE_AFTER_CLICK]`.
        """
        cfg = self._config
        limit_frames = max(1, min(9, int(max_frames if max_frames is not None else cfg.burst_max_frames)))
        probe_interval_ms = max(0.0, float(interval_ms if interval_ms is not None else cfg.burst_probe_interval_ms))
        probe_interval_s = probe_interval_ms / 1000.0
        window_ms = max(10.0, float(max_window_ms if max_window_ms is not None else cfg.burst_max_window_ms))
        window_s = window_ms / 1000.0

        # Guard pre-change static early-exit up to min(wait_hint_ms, 300 ms) so brief UI renders
        # are captured while no-change missed clicks trigger fast retry at ~300 ms.
        if wait_hint_ms is not None:
            pre_change_guard_ms = min(max(0.0, float(wait_hint_ms)), 300.0)
        else:
            pre_change_guard_ms = min(300.0, probe_interval_ms * 2.5)
        pre_change_guard_ms = min(pre_change_guard_ms, window_ms)
        min_static_probes = 2 if pre_change_guard_ms == 0.0 else 3

        t_burst_start = time.perf_counter()
        prev_thumb = (
            self._diff.make_thumbnail(np.asarray(prev_frame.bgra, dtype=np.uint8))
            if prev_frame is not None
            else None
        )

        kept_frames: list[CapturedFrame] = []
        frames_sampled = 0
        max_diff_mad = 0.0
        settled_consecutive = 0
        last_capture_ms = 0.0
        last_fallback_raw: np.ndarray | None = None
        last_fallback_mono = t_burst_start
        markers_tuple = tuple(click_markers)

        while frames_sampled < limit_frames:
            if abort_event is not None and abort_event.is_set():
                break
            iter_start = time.perf_counter()
            if frames_sampled > 0 and (iter_start - t_burst_start) >= window_s:
                break

            t_cap0 = time.perf_counter()
            raw = await asyncio.to_thread(self._capturer.capture_bgra)
            last_capture_ms = (time.perf_counter() - t_cap0) * 1000.0
            now_mono = time.perf_counter()
            frames_sampled += 1

            raw_arr = np.asarray(raw, dtype=np.uint8)
            thumb = self._diff.make_thumbnail(raw_arr)
            if prev_thumb is not None:
                mad = self._diff.diff_from_thumbs(thumb, prev_thumb)
                if mad > max_diff_mad:
                    max_diff_mad = mad
                changed = mad >= cfg.diff_change_threshold
                settled = mad <= cfg.diff_settle_threshold
            else:
                mad = 0.0
                changed = True
                settled = False

            if changed:
                owned = _ensure_owned_contiguous(raw_arr)
                h, w = owned.shape[:2]
                frame_markers = markers_tuple if not kept_frames else ()
                cur_norm, cur_phys, cur_shape = self._safe_cursor_state()
                kept_frames.append(
                    CapturedFrame(
                        timestamp_mono=now_mono,
                        rel_time_s=round(now_mono - t_burst_start, 3),
                        bgra=owned,
                        width=w,
                        height=h,
                        cursor_norm=cur_norm,
                        click_markers=frame_markers,
                        cursor_phys=cur_phys,
                        cursor_shape=cur_shape,
                    )
                )
                prev_thumb = thumb
                settled_consecutive = 0
                last_fallback_raw = None
            else:
                last_fallback_raw = _ensure_owned_contiguous(raw_arr)
                last_fallback_mono = now_mono
                if settled:
                    settled_consecutive += 1
                    # Fast exit immediately once UI finishes transitioning after >=1 observed change
                    if kept_frames and settled_consecutive >= 1:
                        break
                    # Guarded early exit when desktop stayed static before any observed change
                    elapsed_ms = (now_mono - t_burst_start) * 1000.0
                    if (
                        not kept_frames
                        and settled_consecutive >= min_static_probes
                        and elapsed_ms >= pre_change_guard_ms
                    ):
                        break

            if frames_sampled >= limit_frames:
                break
            elapsed = time.perf_counter() - t_burst_start
            remaining_window = window_s - elapsed
            if remaining_window <= 0:
                break
            sleep_s = min(probe_interval_s - (time.perf_counter() - iter_start), remaining_window)
            if sleep_s > 0:
                aborted = await _sleep_or_abort(sleep_s, abort_event)
                if aborted:
                    break

        # Guarantee at least one frame (even if screen stayed static or aborted immediately)
        if not kept_frames:
            if last_fallback_raw is None:
                t_cap0 = time.perf_counter()
                raw = await asyncio.to_thread(self._capturer.capture_bgra)
                last_capture_ms = (time.perf_counter() - t_cap0) * 1000.0
                last_fallback_raw = _ensure_owned_contiguous(raw)
                last_fallback_mono = time.perf_counter()
            h, w = last_fallback_raw.shape[:2]
            cur_norm, cur_phys, cur_shape = self._safe_cursor_state()
            kept_frames.append(
                CapturedFrame(
                    timestamp_mono=last_fallback_mono,
                    rel_time_s=round(max(0.0, last_fallback_mono - t_burst_start), 3),
                    bgra=last_fallback_raw,
                    width=w,
                    height=h,
                    cursor_norm=cur_norm,
                    click_markers=markers_tuple,
                    cursor_phys=cur_phys,
                    cursor_shape=cur_shape,
                )
            )
            if frames_sampled == 0:
                frames_sampled = 1

        latest_frame = kept_frames[-1]
        # Attach click markers on latest standalone frame so Fast-Track sees where clicks landed
        if markers_tuple and not latest_frame.click_markers:
            latest_frame_for_primary = CapturedFrame(
                timestamp_mono=latest_frame.timestamp_mono,
                rel_time_s=latest_frame.rel_time_s,
                bgra=latest_frame.bgra,
                width=latest_frame.width,
                height=latest_frame.height,
                cursor_norm=latest_frame.cursor_norm,
                click_markers=markers_tuple,
                cursor_phys=latest_frame.cursor_phys,
                cursor_shape=latest_frame.cursor_shape,
            )
        else:
            latest_frame_for_primary = latest_frame

        prefix = step_tag.strip() or "burst"
        primary_path = (save_dir / f"{prefix}_primary.jpg") if save_dir is not None else None
        collage_path = (save_dir / f"{prefix}_collage.jpg") if save_dir is not None else None

        primary_img = encode_single_frame(
            latest_frame_for_primary,
            long_edge=cfg.single_long_edge,
            force_720p=cfg.force_720p,
            jpeg_quality=cfg.jpeg_quality,
            draw_cursor=cfg.draw_cursor_marker,
            draw_clicks=cfg.draw_click_markers,
            timestamp_label=f"T+{latest_frame.rel_time_s:.1f}s",
            capture_ms=last_capture_ms,
            save_path=primary_path,
        )

        burst_collage: EncodedImage | None = None
        if cfg.collage_mode == CollageMode.HYBRID_DELTA_BURST:
            # Only attach burst collage for genuine multi-stage transitions (>=3 frames);
            # 2-frame before/after pairs already exist across KV turns and can distort 16:10 grounding.
            if len(kept_frames) >= 3:
                burst_collage = self._collage.build(
                    kept_frames,
                    capture_ms=last_capture_ms,
                    save_path=collage_path,
                )
        elif cfg.collage_mode == CollageMode.CUMULATIVE_1_TO_9_APPEND:
            if not self._cumulative_frames:
                self._epoch_start_mono = latest_frame.timestamp_mono
            epoch_rel_s = round(max(0.0, latest_frame.timestamp_mono - self._epoch_start_mono), 3)
            cumulative_entry = CapturedFrame(
                timestamp_mono=latest_frame.timestamp_mono,
                rel_time_s=epoch_rel_s,
                bgra=latest_frame.bgra,
                width=latest_frame.width,
                height=latest_frame.height,
                cursor_norm=latest_frame.cursor_norm,
                click_markers=latest_frame_for_primary.click_markers,
            )
            self._cumulative_frames.append(cumulative_entry)
            if len(self._cumulative_frames) > 9:
                self._cumulative_frames = self._cumulative_frames[-9:]
            burst_collage = self._collage.build(
                self._cumulative_frames,
                capture_ms=last_capture_ms,
                save_path=collage_path,
            )
        # CollageMode.SINGLE_DELTA_ONLY -> burst_collage stays None

        bundle = VisualTurnBundle(
            primary_frame=primary_img,
            burst_collage=burst_collage,
            filmstrip_path=None,
            diff_mad=round(max_diff_mad, 3),
            frames_sampled=frames_sampled,
            frames_kept=len(kept_frames),
        )
        return bundle, latest_frame

    def build_filmstrip(
        self,
        frames: Sequence[CapturedFrame],
        *,
        out_path: Path | None = None,
    ) -> EncodedImage | None:
        """Build a rolling 1..9 timed collage for local Trace Inspector visualization."""
        if not frames:
            return None
        return self._collage.build(frames[-9:], save_path=out_path)

    def build_calibration_crop(
        self,
        frame: CapturedFrame,
        *,
        anchor_norm: tuple[int, int] | None = None,
        click_norm: tuple[int, int] | None = None,
        half_span_norm: int = 180,
        save_path: Path | None = None,
    ) -> EncodedImage:
        """Build an on-demand HD zoomed calibration grid crop around real cursor/click."""
        return build_calibration_zoom_crop(
            frame,
            anchor_norm=anchor_norm,
            click_norm=click_norm,
            half_span_norm=half_span_norm,
            save_path=save_path,
        )

    def close(self) -> None:
        self._collage.clear_cache()
        self._cumulative_frames.clear()
        self._capturer.close()

    def __enter__(self) -> VisionPipeline:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()
