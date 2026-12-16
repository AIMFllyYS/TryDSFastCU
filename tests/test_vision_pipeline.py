"""Non-intrusive unit & read-only integration tests for `try_ds_fast_cu.vision`.

ZERO mouse/keyboard injection and ZERO visible windows are created by any test here.
"""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

import cv2
import numpy as np
import pytest

from try_ds_fast_cu.core.config import VisionConfig
from try_ds_fast_cu.core.interfaces import ScreenCapturerProtocol, VisionPipelineProtocol
from try_ds_fast_cu.core.models import (
    CapturedFrame,
    ClickMarker,
    CollageMode,
    MonitorSpec,
)
from try_ds_fast_cu.vision import (
    CollageBuilder,
    FrameDiffGate,
    MssCapturer,
    VisionPipeline,
    Win32BitBltCapturer,
    compute_single_target_size,
    create_default_capturer,
    draw_visual_markers,
    encode_single_frame,
    get_cursor_norm,
    grid_for_count,
)


def _make_bgra(width: int = 2560, height: int = 1600, fill_bgr: tuple[int, int, int] = (40, 50, 60)) -> np.ndarray:
    arr = np.empty((height, width, 4), dtype=np.uint8)
    arr[:, :, 0] = fill_bgr[0]
    arr[:, :, 1] = fill_bgr[1]
    arr[:, :, 2] = fill_bgr[2]
    arr[:, :, 3] = 255
    return arr


def _make_frame(
    idx: int = 0,
    *,
    width: int = 2560,
    height: int = 1600,
    rel_time_s: float = 0.0,
    fill_bgr: tuple[int, int, int] | None = None,
    click_markers: tuple[ClickMarker, ...] = (),
) -> CapturedFrame:
    color = fill_bgr if fill_bgr is not None else ((30 + idx * 22) % 250, (60 + idx * 17) % 250, (90 + idx * 13) % 250)
    bgra = _make_bgra(width, height, color)
    # Paint a distinct moving rectangle so frames look realistic to JPEG & diff
    x0 = (100 + idx * 140) % max(200, width - 260)
    y0 = (120 + idx * 90) % max(200, height - 180)
    bgra[y0 : y0 + 140, x0 : x0 + 220, :3] = (230, 180, 40)
    return CapturedFrame(
        timestamp_mono=1000.0 + idx * 0.25,
        rel_time_s=rel_time_s,
        bgra=bgra,
        width=width,
        height=height,
        cursor_norm=(min(999, 100 + idx * 80), min(999, 150 + idx * 60)),
        click_markers=click_markers,
    )


class _SequenceMockCapturer:
    """Fast deterministic in-memory capturer returning a scripted sequence of BGRA frames."""

    def __init__(self, frames: list[np.ndarray], *, width: int = 640, height: int = 400) -> None:
        self._frames = frames
        self._idx = 0
        self._spec = MonitorSpec(width=width, height=height, dpi_scale=1.5)
        self.closed = False
        self.calls = 0

    def get_monitor_spec(self) -> MonitorSpec:
        return self._spec

    def capture_bgra(self) -> np.ndarray:
        self.calls += 1
        arr = self._frames[min(self._idx, len(self._frames) - 1)]
        self._idx += 1
        return arr

    def close(self) -> None:
        self.closed = True


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 GDI BitBlt is Windows-only")
def test_win32_bitblt_capturer_readonly_and_perf() -> None:
    with Win32BitBltCapturer() as cap:
        assert isinstance(cap, ScreenCapturerProtocol)
        spec = cap.get_monitor_spec()
        assert spec.width >= 640 and spec.height >= 480
        assert spec.dpi_scale >= 1.0

        cursor = get_cursor_norm(spec)
        assert cursor is not None
        assert 0 <= cursor[0] <= 1000 and 0 <= cursor[1] <= 1000

        # Warmup + 5 timed frames
        _ = cap.capture_bgra()
        t0 = time.perf_counter()
        last = None
        for _ in range(5):
            last = cap.capture_bgra()
        mean_ms = (time.perf_counter() - t0) * 1000.0 / 5.0

        assert last is not None
        assert last.shape == (spec.height, spec.width, 4)
        assert last.dtype == np.uint8
        assert last.flags["C_CONTIGUOUS"]
        assert mean_ms < 150.0, f"BitBlt too slow: {mean_ms:.2f}ms"

        # Verify copy=True returns independent memory
        copied = cap.capture_bgra(copy=True)
        assert copied.base is None
        assert copied.shape == last.shape
    # Idempotent close
    cap.close()


def test_mss_capturer_and_default_factory() -> None:
    with MssCapturer() as cap:
        assert isinstance(cap, ScreenCapturerProtocol)
        spec = cap.get_monitor_spec()
        assert spec.width >= 320 and spec.height >= 240
        frame = cap.capture_bgra()
        assert frame.shape == (spec.height, spec.width, 4)
        assert frame.dtype == np.uint8
        assert frame.flags["C_CONTIGUOUS"]
    cap.close()

    default_cap = create_default_capturer()
    try:
        assert isinstance(default_cap, ScreenCapturerProtocol)
        if sys.platform == "win32":
            assert isinstance(default_cap, Win32BitBltCapturer)
        arr = default_cap.capture_bgra()
        assert arr.ndim == 3 and arr.shape[2] == 4
    finally:
        default_cap.close()


def test_frame_diff_gate_accuracy_and_sub_ms_perf() -> None:
    gate = FrameDiffGate(change_threshold=1.8, settle_threshold=0.8)
    base = _make_bgra(2560, 1600, (30, 40, 50))
    same = base.copy()
    alpha_only = base.copy()
    alpha_only[:, :, 3] = 128

    changed = base.copy()
    changed[200:900, 300:1500, :3] = (240, 240, 240)

    assert gate.mad(base, same) == 0.0
    assert not gate.has_changed(base, same)
    assert gate.has_settled(base, same)

    # Alpha-only difference must NOT falsely trigger a visual diff
    assert gate.mad(base, alpha_only) == 0.0

    diff_val = gate.mad(base, changed)
    assert diff_val > 10.0
    assert gate.has_changed(base, changed)
    assert not gate.has_settled(base, changed)

    # Performance assertion: contiguous BGRA diff MUST be <1.0 ms (measured ~0.02 ms)
    t_prev = gate.make_thumbnail(base)
    _ = gate.make_thumbnail(changed)
    t0 = time.perf_counter()
    for _ in range(50):
        t_cur = gate.make_thumbnail(changed)
        _ = gate.diff_from_thumbs(t_cur, t_prev)
    mean_ms = (time.perf_counter() - t0) * 1000.0 / 50.0
    assert mean_ms < 1.0, f"FrameDiffGate exceeded 1ms target: {mean_ms:.3f}ms"


def test_draw_visual_markers_and_single_frame_encode(tmp_path: Path) -> None:
    blank = np.full((720, 1280, 3), 20, dtype=np.uint8)
    markers = (ClickMarker(index=1, x_norm=500, y_norm=500, label="Submit"),)
    rendered = draw_visual_markers(
        blank,
        cursor_norm=(250, 250),
        click_markers=markers,
        timestamp_label="T+0.4s",
        in_place=False,
    )
    # in_place=False must not mutate input
    assert int(blank.max()) == 20
    # Markers must paint visible pixels at crosshair, click center, and top-left badge
    assert int(rendered[10:24, 10:60].max()) > 100
    assert int(rendered[350:370, 630:650].max()) > 100
    assert int(rendered[170:190, 310:330].max()) > 100

    # Target size computation checks (16:10 vs 16:9 vs force_720p)
    assert compute_single_target_size(2560, 1600, long_edge=1280, force_720p=False) == (1280, 800)
    assert compute_single_target_size(1920, 1080, long_edge=1280, force_720p=False) == (1280, 720)
    assert compute_single_target_size(2560, 1600, long_edge=1280, force_720p=True) == (1280, 720)

    # Full 2560x1600 contiguous BGRA encode speed & JPEG validity
    frame = _make_frame(0, width=2560, height=1600, click_markers=markers)
    save_file = tmp_path / "single.jpg"
    # Warmup
    _ = encode_single_frame(frame, long_edge=1280, force_720p=True, jpeg_quality=75)
    enc = encode_single_frame(
        frame,
        long_edge=1280,
        force_720p=True,
        jpeg_quality=75,
        timestamp_label="T+0.0s",
        save_path=save_file,
    )
    assert enc.width == 1280 and enc.height == 720
    assert enc.frame_count == 1 and enc.grid_shape == (1, 1) and not enc.is_collage
    assert enc.saved_path == str(save_file) and save_file.is_file()
    assert enc.encode_ms < 25.0, f"Single encode unexpectedly slow: {enc.encode_ms:.2f}ms"
    decoded = cv2.imdecode(np.frombuffer(enc.jpeg_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)
    assert decoded is not None and decoded.shape == (720, 1280, 3)


def test_collage_builder_all_counts_1_to_9_and_cache(tmp_path: Path) -> None:
    expected_grids = {
        1: (1, 1),
        2: (1, 2),
        3: (1, 3),
        4: (2, 2),
        5: (2, 3),
        6: (2, 3),
        7: (3, 3),
        8: (3, 3),
        9: (3, 3),
    }
    frames = [_make_frame(i, width=1280, height=800, rel_time_s=round(i * 0.3, 1)) for i in range(11)]
    builder = CollageBuilder(canvas_width=1536, canvas_height=864, jpeg_quality=75)

    for n, expected_grid in expected_grids.items():
        assert grid_for_count(n) == expected_grid
        out_path = tmp_path / f"collage_{n}.jpg"
        enc = builder.build(frames[:n], save_path=out_path)
        assert enc.width == 1536 and enc.height == 864
        assert enc.frame_count == n
        assert enc.grid_shape == expected_grid
        assert enc.is_collage == (n > 1)
        assert len(enc.timestamps_s) == n
        assert out_path.is_file()
        decoded = cv2.imdecode(np.frombuffer(enc.jpeg_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)
        assert decoded is not None and decoded.shape == (864, 1536, 3)

    # >9 frames must clamp to latest 9
    enc_11 = builder.build(frames)
    assert enc_11.frame_count == 9
    assert enc_11.grid_shape == (3, 3)
    assert enc_11.timestamps_s[0] == frames[2].rel_time_s

    # Cached 3x3 rebuild speed test (<15ms, typically ~3ms)
    enc_cached = builder.build(frames[:9])
    assert builder.cache_size >= 9
    assert enc_cached.encode_ms < 20.0, f"Cached 3x3 collage too slow: {enc_cached.encode_ms:.2f}ms"

    # Full 2560x1600 3x3 cold encode performance check
    big_frames = [_make_frame(i, width=2560, height=1600, rel_time_s=i * 0.4) for i in range(9)]
    cold_builder = CollageBuilder(canvas_width=1536, canvas_height=864, jpeg_quality=75)
    # Warm OpenCV thread pool once
    _ = cold_builder.build(big_frames[:1])
    cold_builder.clear_cache()
    enc_cold_9 = cold_builder.build(big_frames)
    assert enc_cold_9.frame_count == 9
    assert enc_cold_9.encode_ms < 30.0, f"Cold 3x3 2560x1600 collage too slow: {enc_cold_9.encode_ms:.2f}ms"


async def test_vision_pipeline_hybrid_adaptive_burst_and_early_settle(tmp_path: Path) -> None:
    f0 = _make_bgra(640, 400, (20, 20, 20))
    f1 = _make_bgra(640, 400, (90, 90, 90))
    f2 = _make_bgra(640, 400, (180, 180, 180))
    f3 = _make_bgra(640, 400, (240, 240, 240))

    # Case 1: Only 2 changed frames (f1, f2 then settles) -> clean standalone primary frame ONLY
    # (avoids attaching a 16:9 2-frame collage that degrades 16:10 grounding precision!)
    mock_cap_2 = _SequenceMockCapturer([f0, f1, f2, f2, f2, f2])
    cfg = VisionConfig(
        collage_mode=CollageMode.HYBRID_DELTA_BURST,
        burst_probe_interval_ms=100,
        burst_max_frames=9,
        burst_max_window_ms=1500,
    )
    pipe2 = VisionPipeline(cfg, capturer=mock_cap_2, read_cursor=False)
    assert isinstance(pipe2, VisionPipelineProtocol)
    try:
        enc0, prev = pipe2.capture_single(save_dir=tmp_path, step_tag="init")
        assert enc0.saved_path is not None and Path(enc0.saved_path).is_file()

        clicks = (ClickMarker(index=1, x_norm=500, y_norm=500),)
        bundle2, latest2 = await pipe2.capture_adaptive_burst(
            prev,
            click_markers=clicks,
            interval_ms=10,
            max_window_ms=500,
            save_dir=tmp_path,
            step_tag="step1_two",
        )
        assert bundle2.frames_sampled == 3
        assert bundle2.frames_kept == 2
        assert bundle2.diff_mad > 10.0
        assert bundle2.primary_frame.frame_count == 1
        assert bundle2.burst_collage is None
        assert bundle2.primary_frame.saved_path is not None
        assert latest2.width == 640 and latest2.height == 400
    finally:
        pipe2.close()
    assert mock_cap_2.closed

    # Case 2: >=3 genuine multi-stage transitions (f1, f2, f3, then settles) -> attaches 3-frame burst collage!
    mock_cap_3 = _SequenceMockCapturer([f0, f1, f2, f3, f3, f3])
    pipe3 = VisionPipeline(cfg, capturer=mock_cap_3, read_cursor=False)
    try:
        _, prev3 = pipe3.capture_single(save_dir=tmp_path, step_tag="init3")
        bundle3, latest3 = await pipe3.capture_adaptive_burst(
            prev3,
            click_markers=(ClickMarker(index=1, x_norm=500, y_norm=500),),
            interval_ms=10,
            max_window_ms=500,
            save_dir=tmp_path,
            step_tag="step1_three",
        )
        assert bundle3.frames_sampled == 4
        assert bundle3.frames_kept == 3
        assert bundle3.burst_collage is not None
        assert bundle3.burst_collage.frame_count == 3
        assert bundle3.burst_collage.saved_path is not None
        assert latest3.width == 640 and latest3.height == 400
    finally:
        pipe3.close()
    assert mock_cap_3.closed


async def test_vision_pipeline_static_early_exit_and_abort() -> None:
    static = _make_bgra(640, 400, (50, 50, 50))
    mock_cap = _SequenceMockCapturer([static] * 10)
    pipe = VisionPipeline(VisionConfig(collage_mode=CollageMode.HYBRID_DELTA_BURST), capturer=mock_cap, read_cursor=False)
    try:
        _, prev = pipe.capture_single()
        bundle, _ = await pipe.capture_adaptive_burst(
            prev,
            max_frames=9,
            interval_ms=10,
            max_window_ms=500,
        )
        # Guarded static early exit: waits min_static_probes (>=3) and still exits well before max_frames=9
        assert 3 <= bundle.frames_sampled <= 5
        assert bundle.burst_collage is None
        assert bundle.primary_frame.frame_count == 1

        # Explicit wait_hint_ms=0 allows immediate 2-probe static exit
        bundle_fast, _ = await pipe.capture_adaptive_burst(
            prev,
            max_frames=9,
            interval_ms=10,
            max_window_ms=500,
            wait_hint_ms=0,
        )
        assert bundle_fast.frames_sampled == 2
        assert bundle_fast.burst_collage is None

        # Pre-aborted event exits cleanly with 1 fallback frame
        abort = asyncio.Event()
        abort.set()
        bundle_abort, _ = await pipe.capture_adaptive_burst(prev, abort_event=abort, interval_ms=50)
        assert bundle_abort.frames_sampled == 1
        assert bundle_abort.primary_frame.frame_count == 1
    finally:
        pipe.close()


async def test_vision_pipeline_single_delta_and_cumulative_1_to_9_modes(tmp_path: Path) -> None:
    # 1) SINGLE_DELTA_ONLY never emits burst_collage even when multiple frames change
    seq = [_make_bgra(640, 400, (i * 40 % 250, 50, 80)) for i in range(6)]
    cap_single = _SequenceMockCapturer(seq)
    pipe_single = VisionPipeline(
        VisionConfig(collage_mode=CollageMode.SINGLE_DELTA_ONLY),
        capturer=cap_single,
        read_cursor=False,
    )
    try:
        _, prev = pipe_single.capture_single()
        bundle, _ = await pipe_single.capture_adaptive_burst(
            prev, max_frames=3, interval_ms=5, max_window_ms=200
        )
        assert bundle.primary_frame.frame_count == 1
        assert bundle.burst_collage is None
    finally:
        pipe_single.close()

    # 2) CUMULATIVE_1_TO_9_APPEND grows 1 -> 2 -> 3 -> ... -> 9 and caps at 9
    cum_frames = [_make_bgra(640, 400, ((i * 23) % 250, (i * 41) % 250, 90)) for i in range(15)]
    cap_cum = _SequenceMockCapturer(cum_frames)
    pipe_cum = VisionPipeline(
        VisionConfig(collage_mode=CollageMode.CUMULATIVE_1_TO_9_APPEND),
        capturer=cap_cum,
        read_cursor=False,
    )
    try:
        _, prev = pipe_cum.capture_single()
        seen_counts = []
        for _ in range(10):
            bundle, prev = await pipe_cum.capture_adaptive_burst(
                prev, max_frames=1, interval_ms=5, max_window_ms=100
            )
            assert bundle.burst_collage is not None
            seen_counts.append(bundle.burst_collage.frame_count)
        # Starts at 1 anchor + 1st burst = 2, grows to 9, stays capped at 9
        assert seen_counts == [2, 3, 4, 5, 6, 7, 8, 9, 9, 9]

        # build_filmstrip produces valid JPEG for Trace Inspector
        film_path = tmp_path / "filmstrip.jpg"
        assert pipe_cum.build_filmstrip([]) is None
        film = pipe_cum.build_filmstrip([_make_frame(i, width=640, height=400) for i in range(4)], out_path=film_path)
        assert film is not None
        assert film.grid_shape == (2, 2)
        assert film_path.is_file()
    finally:
        pipe_cum.close()


async def test_vision_pipeline_live_update_config() -> None:
    frames = [_make_bgra(2560, 1600, ((i * 55) % 250, 70, 110)) for i in range(6)]
    cap = _SequenceMockCapturer(frames, width=2560, height=1600)
    pipe = VisionPipeline(
        VisionConfig(
            collage_mode=CollageMode.HYBRID_DELTA_BURST,
            force_720p=False,
            jpeg_quality=75,
            collage_width=1536,
            collage_height=864,
            diff_change_threshold=1.8,
            diff_settle_threshold=0.8,
            draw_cursor_marker=True,
            draw_click_markers=True,
        ),
        capturer=cap,
        read_cursor=False,
    )
    try:
        enc_before, prev = pipe.capture_single()
        assert (enc_before.width, enc_before.height) == (1280, 800)
        # Seed collage tile cache before update
        _ = pipe.build_filmstrip([prev])
        assert pipe.collage_builder.cache_size == 1

        new_cfg = VisionConfig(
            collage_mode=CollageMode.SINGLE_DELTA_ONLY,
            force_720p=True,
            jpeg_quality=60,
            collage_width=1280,
            collage_height=720,
            diff_change_threshold=3.5,
            diff_settle_threshold=1.2,
            draw_cursor_marker=False,
            draw_click_markers=False,
        )
        pipe.update_config(new_cfg)

        assert pipe.config is new_cfg
        assert pipe.diff_gate.change_threshold == 3.5
        assert pipe.diff_gate.settle_threshold == 1.2
        assert pipe.collage_builder.canvas_width == 1280
        assert pipe.collage_builder.canvas_height == 720
        assert pipe.collage_builder.jpeg_quality == 60
        assert pipe.collage_builder.draw_cursor is False
        assert pipe.collage_builder.draw_clicks is False
        assert pipe.collage_builder.cache_size == 0

        # Verify force_720p and SINGLE_DELTA_ONLY take effect immediately
        bundle, _ = await pipe.capture_adaptive_burst(prev, max_frames=3, interval_ms=5, max_window_ms=100)
        assert (bundle.primary_frame.width, bundle.primary_frame.height) == (1280, 720)
        assert bundle.burst_collage is None

        film = pipe.build_filmstrip([prev])
        assert film is not None and (film.width, film.height) == (1280, 720)
    finally:
        pipe.close()


class _TimeTriggeredMockCapturer:
    """Returns `before` until `change_after_s` seconds after `arm()`, then returns `after`."""

    def __init__(self, before: np.ndarray, after: np.ndarray, change_after_s: float) -> None:
        self._before = before
        self._after = after
        self._change_after_s = change_after_s
        self._armed_at: float | None = None
        self._spec = MonitorSpec(width=before.shape[1], height=before.shape[0], dpi_scale=1.5)

    def arm(self) -> None:
        self._armed_at = time.perf_counter()

    def get_monitor_spec(self) -> MonitorSpec:
        return self._spec

    def capture_bgra(self) -> np.ndarray:
        if self._armed_at is not None and (time.perf_counter() - self._armed_at) >= self._change_after_s:
            return self._after
        return self._before

    def close(self) -> None:
        pass


async def test_vision_pipeline_120ms_fast_click_vs_delayed_render_and_no_change_exit() -> None:
    before = _make_bgra(640, 400, (30, 40, 50))
    after = _make_bgra(640, 400, (210, 220, 230))

    # 1) Fast UI click (changes immediately on frame 1, settles on frame 2 at 120 ms interval)
    fast_cap = _SequenceMockCapturer([before, after, after, after, after])
    cfg = VisionConfig()
    assert cfg.burst_probe_interval_ms == 120
    pipe_fast = VisionPipeline(cfg, capturer=fast_cap, read_cursor=False)
    try:
        _, prev = pipe_fast.capture_single()
        t0 = time.perf_counter()
        bundle_fast, latest_fast = await pipe_fast.capture_adaptive_burst(
            prev,
            wait_hint_ms=500,
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        # Probe 1 captures `after` (changed), Probe 2 at ~120 ms sees settled -> fast exit!
        assert bundle_fast.frames_sampled == 2
        assert bundle_fast.frames_kept == 1
        assert bundle_fast.diff_mad > 50.0
        assert elapsed_ms < 320.0, f"Fast click took too long: {elapsed_ms:.1f}ms"
        assert int(latest_fast.bgra[0, 0, 0]) == 210
    finally:
        pipe_fast.close()

    # 2) Delayed render: static for first ~200 ms, renders at 210 ms (caught by 300 ms guard!)
    delayed_cap = _TimeTriggeredMockCapturer(before, after, change_after_s=0.20)
    pipe_delayed = VisionPipeline(VisionConfig(), capturer=delayed_cap, read_cursor=False)
    try:
        _, prev = pipe_delayed.capture_single()
        delayed_cap.arm()
        bundle_delayed, latest_delayed = await pipe_delayed.capture_adaptive_burst(
            prev,
            wait_hint_ms=500,  # clamped to min(500, 300) = 300 ms pre-change static guard
            max_window_ms=1200,
        )
        assert bundle_delayed.diff_mad > 50.0
        assert bundle_delayed.frames_kept == 1
        assert bundle_delayed.frames_sampled >= 3  # survived 0ms, 120ms static probes -> caught 200ms render!
        assert int(latest_delayed.bgra[0, 0, 0]) == 210
    finally:
        pipe_delayed.close()

    # 3) Missed click (no change at all): exits promptly at ~300-450 ms so Fast-Track retries fast
    missed_cap = _TimeTriggeredMockCapturer(before, after, change_after_s=5.0)
    pipe_missed = VisionPipeline(VisionConfig(), capturer=missed_cap, read_cursor=False)
    try:
        _, prev = pipe_missed.capture_single()
        missed_cap.arm()
        t0 = time.perf_counter()
        bundle_missed, _ = await pipe_missed.capture_adaptive_burst(
            prev,
            wait_hint_ms=500,
            max_window_ms=1200,
        )
        missed_elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert bundle_missed.diff_mad < 1.0
        assert 280.0 <= missed_elapsed_ms <= 600.0, f"Missed-click static guard out of range: {missed_elapsed_ms:.1f}ms"
        assert bundle_missed.frames_sampled <= 5
    finally:
        pipe_missed.close()

    # 4) Abort during pre-change static guard wakes immediately (<200 ms)
    slow_cap = _TimeTriggeredMockCapturer(before, after, change_after_s=5.0)
    pipe_abort = VisionPipeline(VisionConfig(), capturer=slow_cap, read_cursor=False)
    try:
        _, prev = pipe_abort.capture_single()
        slow_cap.arm()
        abort = asyncio.Event()

        async def _trigger_abort() -> None:
            await asyncio.sleep(0.06)
            abort.set()

        t0 = time.perf_counter()
        abort_task = asyncio.create_task(_trigger_abort())
        bundle_aborted, _ = await pipe_abort.capture_adaptive_burst(
            prev,
            wait_hint_ms=500,
            abort_event=abort,
        )
        await abort_task
        abort_elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert abort_elapsed_ms < 220.0, f"Abort did not cancel guard promptly: {abort_elapsed_ms:.1f}ms"
        assert bundle_aborted.primary_frame.frame_count == 1
    finally:
        pipe_abort.close()


def test_vision_pipeline_default_16x10_q68() -> None:
    cfg = VisionConfig()
    assert cfg.force_720p is False
    assert cfg.jpeg_quality == 68
    assert cfg.burst_probe_interval_ms == 120

    bgra_16x10 = _make_bgra(2560, 1600, (35, 65, 95))
    # Add rich gradient + box detail so q=68 vs q=85 size difference is measurable
    bgra_16x10[100:700, 200:1400, 0] = np.linspace(20, 240, 1200, dtype=np.uint8)
    cap = _SequenceMockCapturer([bgra_16x10], width=2560, height=1600)
    pipe = VisionPipeline(cfg, capturer=cap, read_cursor=False)
    try:
        enc_q68, frame = pipe.capture_single()
        assert (enc_q68.width, enc_q68.height) == (1280, 800)
        assert enc_q68.width / enc_q68.height == pytest.approx(16 / 10)
        enc_q85 = encode_single_frame(frame, long_edge=1280, force_720p=False, jpeg_quality=85)
        assert len(enc_q68.jpeg_bytes) < len(enc_q85.jpeg_bytes)
    finally:
        pipe.close()


def test_v050_cursor_state_edge_rulers_and_calibration_zoom_crop(tmp_path: Path) -> None:
    from try_ds_fast_cu.vision import build_calibration_zoom_crop, get_cursor_state

    # 1. Read-only Win32 cursor state probe (norm, phys, shape) never throws
    state = get_cursor_state(MonitorSpec(width=2560, height=1600, dpi_scale=1.5))
    if sys.platform == "win32" and state is not None:
        (nx, ny), (px, py), shape = state
        assert 0 <= nx <= 1000 and 0 <= ny <= 1000
        assert isinstance(px, int) and isinstance(py, int)
        assert shape in {"ARROW", "HAND", "IBEAM", "WAIT", "CROSS", "SIZE", "UNKNOWN"}

    # 2. Standalone frame renders subtle edge rulers & non-occluding hollow markers
    bgra = _make_bgra(2560, 1600, (30, 35, 42))
    frame = CapturedFrame(
        timestamp_mono=1.0,
        rel_time_s=0.4,
        bgra=bgra,
        width=2560,
        height=1600,
        cursor_norm=(203, 625),
        cursor_phys=(519, 999),
        cursor_shape="HAND",
        click_markers=(ClickMarker(index=1, x_norm=203, y_norm=625),),
    )
    out_crop = tmp_path / "e18_s2_calib.jpg"
    zoom_enc = build_calibration_zoom_crop(
        frame,
        anchor_norm=(203, 625),
        click_norm=(203, 625),
        save_path=out_crop,
    )
    assert (zoom_enc.width, zoom_enc.height) == (768, 480)
    assert zoom_enc.encode_ms < 50.0
    assert out_crop.is_file()
    decoded = cv2.imdecode(np.frombuffer(zoom_enc.jpeg_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)
    assert decoded is not None and decoded.shape == (480, 768, 3)
    # Header banner + calibration grid rendered bright pixels on top bar
    assert int(decoded[0:20, 0:400].max()) > 150

