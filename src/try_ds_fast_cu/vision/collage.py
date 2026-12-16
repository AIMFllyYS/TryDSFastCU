"""Contiguous BGRA single-frame encoder and 1..9 timed collage builder.

Follows the empirically verified ~3.8 ms hot path:
  contiguous 4-ch BGRA -> cv2.resize(INTER_LINEAR) -> cv2.cvtColor(BGRA2BGR)
  -> draw_visual_markers -> cv2.imencode(".jpg", ..., [IMWRITE_JPEG_QUALITY, q])
"""

from __future__ import annotations

import time
from collections import OrderedDict
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from try_ds_fast_cu.core.models import CapturedFrame, EncodedImage

from .markers import draw_calibration_grid, draw_visual_markers

_GRID_TABLE: dict[int, tuple[int, int]] = {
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


def grid_for_count(count: int) -> tuple[int, int]:
    """Return `(rows, cols)` for 1..9 collage frames (`>9` clamps to `3x3`)."""
    if count <= 1:
        return (1, 1)
    if count >= 9:
        return (3, 3)
    return _GRID_TABLE[count]


def compute_single_target_size(
    src_w: int,
    src_h: int,
    *,
    long_edge: int = 1280,
    force_720p: bool = False,
) -> tuple[int, int]:
    """Compute target `(width, height)` for a standalone frame (even dims for JPEG 4:2:0)."""
    if force_720p:
        return (1280, 720)
    src_w = max(2, int(src_w))
    src_h = max(2, int(src_h))
    longest = max(src_w, src_h)
    if longest <= long_edge:
        return (src_w - (src_w % 2), src_h - (src_h % 2))
    scale = long_edge / float(longest)
    dst_w = max(2, int(round(src_w * scale)) & ~1)
    dst_h = max(2, int(round(src_h * scale)) & ~1)
    return (dst_w, dst_h)


def resize_bgra_to_bgr(raw: np.ndarray, width: int, height: int) -> np.ndarray:
    """Resize contiguous 4-ch BGRA FIRST, then drop alpha via `cv2.cvtColor` (21x faster)."""
    arr = raw if raw.flags["C_CONTIGUOUS"] else np.ascontiguousarray(raw)
    if arr.shape[1] != width or arr.shape[0] != height:
        small = cv2.resize(arr, (width, height), interpolation=cv2.INTER_LINEAR)
    else:
        small = arr
    if small.ndim == 3 and small.shape[2] == 4:
        return cv2.cvtColor(small, cv2.COLOR_BGRA2BGR)
    if small.ndim == 3 and small.shape[2] == 3:
        return small.copy() if small is raw else small
    raise ValueError(f"Expected (H, W, 4) BGRA or (H, W, 3) BGR image, got shape {raw.shape}")


def _encode_jpeg(bgr: np.ndarray, quality: int) -> bytes:
    ok, buf = cv2.imencode(".jpg", bgr, [cv2.IMWRITE_JPEG_QUALITY, int(quality)])
    if not ok:
        raise RuntimeError("cv2.imencode('.jpg', ...) failed.")
    return buf.tobytes()


def _write_if_requested(jpeg_bytes: bytes, save_path: Path | None) -> str | None:
    if save_path is None:
        return None
    save_path.parent.mkdir(parents=True, exist_ok=True)
    save_path.write_bytes(jpeg_bytes)
    return str(save_path)


def encode_single_frame(
    frame: CapturedFrame,
    *,
    long_edge: int = 1280,
    force_720p: bool = False,
    jpeg_quality: int = 68,
    draw_cursor: bool = True,
    draw_clicks: bool = True,
    timestamp_label: str | None = None,
    capture_ms: float = 0.0,
    save_path: Path | None = None,
) -> EncodedImage:
    """Resize, annotate, and JPEG-encode a single standalone frame (~3.8 ms on 2560x1600)."""
    t0 = time.perf_counter()
    raw = np.asarray(frame.bgra, dtype=np.uint8)
    src_h, src_w = raw.shape[:2]
    dst_w, dst_h = compute_single_target_size(
        src_w, src_h, long_edge=long_edge, force_720p=force_720p
    )
    bgr = resize_bgra_to_bgr(raw, dst_w, dst_h)
    draw_visual_markers(
        bgr,
        cursor_norm=frame.cursor_norm,
        cursor_shape=frame.cursor_shape,
        click_markers=frame.click_markers,
        timestamp_label=timestamp_label,
        draw_cursor=draw_cursor,
        draw_clicks=draw_clicks,
        draw_rulers=True,
        in_place=True,
    )
    jpeg_bytes = _encode_jpeg(bgr, jpeg_quality)
    encode_ms = (time.perf_counter() - t0) * 1000.0
    saved = _write_if_requested(jpeg_bytes, save_path)
    return EncodedImage(
        jpeg_bytes=jpeg_bytes,
        width=dst_w,
        height=dst_h,
        frame_count=1,
        grid_shape=(1, 1),
        timestamps_s=(float(frame.rel_time_s),),
        capture_ms=float(capture_ms),
        encode_ms=encode_ms,
        is_collage=False,
        saved_path=saved,
    )


def build_calibration_zoom_crop(
    frame: CapturedFrame,
    *,
    anchor_norm: tuple[int, int] | None = None,
    click_norm: tuple[int, int] | None = None,
    half_span_norm: int = 180,
    out_width: int = 768,
    out_height: int = 480,
    jpeg_quality: int = 78,
    save_path: Path | None = None,
) -> EncodedImage:
    """Build a zoomed HD calibration crop around real cursor/click with explicit `[0..1000]` grid."""
    t0 = time.perf_counter()
    raw = np.asarray(frame.bgra, dtype=np.uint8)
    src_h, src_w = raw.shape[:2]
    center = anchor_norm or frame.cursor_norm or click_norm or (500, 500)
    cx = max(0, min(1000, int(center[0])))
    cy = max(0, min(1000, int(center[1])))
    span = max(60, min(350, int(half_span_norm)))

    x0_n = max(0, cx - span)
    x1_n = min(1000, x0_n + span * 2)
    x0_n = max(0, x1_n - span * 2)

    y0_n = max(0, cy - span)
    y1_n = min(1000, y0_n + span * 2)
    y0_n = max(0, y1_n - span * 2)

    px0 = max(0, min(src_w - 2, int(round(x0_n * (src_w - 1) / 1000.0))))
    px1 = max(px0 + 2, min(src_w, int(round(x1_n * (src_w - 1) / 1000.0)) + 1))
    py0 = max(0, min(src_h - 2, int(round(y0_n * (src_h - 1) / 1000.0))))
    py1 = max(py0 + 2, min(src_h, int(round(y1_n * (src_h - 1) / 1000.0)) + 1))

    # Recompute exact normalized bounds matching the integer pixel slice
    exact_x0 = px0 * 1000.0 / max(1, src_w - 1)
    exact_x1 = (px1 - 1) * 1000.0 / max(1, src_w - 1)
    exact_y0 = py0 * 1000.0 / max(1, src_h - 1)
    exact_y1 = (py1 - 1) * 1000.0 / max(1, src_h - 1)

    crop_raw = np.ascontiguousarray(raw[py0:py1, px0:px1])
    crop_bgr = resize_bgra_to_bgr(crop_raw, out_width, out_height)
    annotated = draw_calibration_grid(
        crop_bgr,
        x0_norm=exact_x0,
        y0_norm=exact_y0,
        x1_norm=exact_x1,
        y1_norm=exact_y1,
        cursor_norm=frame.cursor_norm,
        cursor_shape=frame.cursor_shape,
        click_norm=click_norm,
    )
    jpeg_bytes = _encode_jpeg(annotated, jpeg_quality)
    encode_ms = (time.perf_counter() - t0) * 1000.0
    saved = _write_if_requested(jpeg_bytes, save_path)
    return EncodedImage(
        jpeg_bytes=jpeg_bytes,
        width=out_width,
        height=out_height,
        frame_count=1,
        grid_shape=(1, 1),
        timestamps_s=(float(frame.rel_time_s),),
        capture_ms=0.0,
        encode_ms=encode_ms,
        is_collage=False,
        saved_path=saved,
    )


class CollageBuilder:
    """1..9 timed collage builder with bounded LRU pre-resized tile cache (~3.1 ms cached)."""

    def __init__(
        self,
        *,
        canvas_width: int = 1536,
        canvas_height: int = 864,
        jpeg_quality: int = 68,
        draw_cursor: bool = True,
        draw_clicks: bool = True,
        max_cache_entries: int = 64,
    ) -> None:
        self.canvas_width = int(canvas_width)
        self.canvas_height = int(canvas_height)
        self.jpeg_quality = int(jpeg_quality)
        self.draw_cursor = bool(draw_cursor)
        self.draw_clicks = bool(draw_clicks)
        self._max_cache_entries = max(9, int(max_cache_entries))
        self._tile_cache: OrderedDict[tuple[Any, ...], np.ndarray] = OrderedDict()

    def clear_cache(self) -> None:
        self._tile_cache.clear()

    @property
    def cache_size(self) -> int:
        return len(self._tile_cache)

    def _get_or_render_tile(
        self,
        frame: CapturedFrame,
        tile_w: int,
        tile_h: int,
        *,
        ts_label: str,
    ) -> np.ndarray:
        cache_key = (
            id(frame.bgra),
            frame.timestamp_mono,
            ts_label,
            tile_w,
            tile_h,
            frame.cursor_norm if self.draw_cursor else None,
            frame.click_markers if self.draw_clicks else (),
        )
        cached = self._tile_cache.get(cache_key)
        if cached is not None:
            self._tile_cache.move_to_end(cache_key)
            return cached

        raw = np.asarray(frame.bgra, dtype=np.uint8)
        tile = resize_bgra_to_bgr(raw, tile_w, tile_h)
        draw_visual_markers(
            tile,
            cursor_norm=frame.cursor_norm,
            cursor_shape=frame.cursor_shape,
            click_markers=frame.click_markers,
            timestamp_label=ts_label,
            draw_cursor=self.draw_cursor,
            draw_clicks=self.draw_clicks,
            draw_rulers=False,
            in_place=True,
        )
        self._tile_cache[cache_key] = tile
        while len(self._tile_cache) > self._max_cache_entries:
            self._tile_cache.popitem(last=False)
        return tile

    def build(
        self,
        frames: Sequence[CapturedFrame],
        *,
        capture_ms: float = 0.0,
        save_path: Path | None = None,
    ) -> EncodedImage:
        """Stitch 1..9 frames (keeping latest 9 if >9) into a timed JPEG collage."""
        if not frames:
            raise ValueError("CollageBuilder.build requires at least 1 frame.")
        t0 = time.perf_counter()
        kept = list(frames[-9:])
        count = len(kept)
        rows, cols = grid_for_count(count)
        tile_w = self.canvas_width // cols
        tile_h = self.canvas_height // rows

        canvas = np.full((self.canvas_height, self.canvas_width, 3), 16, dtype=np.uint8)
        timestamps: list[float] = []
        for idx, frame in enumerate(kept):
            r, c = divmod(idx, cols)
            rel_s = max(0.0, float(frame.rel_time_s))
            timestamps.append(rel_s)
            ts_label = f"T+{rel_s:.1f}s"
            tile = self._get_or_render_tile(frame, tile_w, tile_h, ts_label=ts_label)
            y0 = r * tile_h
            x0 = c * tile_w
            canvas[y0 : y0 + tile_h, x0 : x0 + tile_w] = tile

        # Subtle grid separators so tile boundaries are unambiguous
        if cols > 1:
            for c in range(1, cols):
                x = c * tile_w
                cv2.line(canvas, (x, 0), (x, self.canvas_height - 1), (42, 48, 60), 2)
        if rows > 1:
            for r in range(1, rows):
                y = r * tile_h
                cv2.line(canvas, (0, y), (self.canvas_width - 1, y), (42, 48, 60), 2)

        jpeg_bytes = _encode_jpeg(canvas, self.jpeg_quality)
        encode_ms = (time.perf_counter() - t0) * 1000.0
        saved = _write_if_requested(jpeg_bytes, save_path)
        return EncodedImage(
            jpeg_bytes=jpeg_bytes,
            width=self.canvas_width,
            height=self.canvas_height,
            frame_count=count,
            grid_shape=(rows, cols),
            timestamps_s=tuple(timestamps),
            capture_ms=float(capture_ms),
            encode_ms=encode_ms,
            is_collage=count > 1,
            saved_path=saved,
        )
