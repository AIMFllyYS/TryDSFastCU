"""Lightweight OpenCV visual marker & calibration grid rendering onto model-bound BGR frames.

v0.5.0 upgrades:
- Replaces the legacy solid red `1` circle badge (which VLMs frequently mistook for QQ/chat
  red unread-count badges) with a non-occluding hollow targeting diamond/crosshair plus a
  tiny high-contrast dark pill displaying explicit `[0..1000]` coordinates (`CUR(x,y)` / `CLK(x,y)`).
- Adds subtle `[0..1000]` edge ruler ticks along top & left borders of standalone frames (<0.4ms)
  so No-Think models have an absolute coordinate reference frame.
- Adds `draw_calibration_grid()` for high-resolution zoomed calibration crops centered on the
  real Win32 cursor position (`GetCursorPos`), printing explicit `[0..1000]` numbered grid lines.
"""

from __future__ import annotations

from collections.abc import Sequence

import cv2
import numpy as np

from try_ds_fast_cu.core.models import ClickMarker

_SHAPE_TAG: dict[str, str] = {
    "HAND": "[H]",
    "IBEAM": "[I]",
    "WAIT": "[W]",
    "CROSS": "[+]",
    "SIZE": "[S]",
}


def _norm_to_px(nx: int, ny: int, width: int, height: int) -> tuple[int, int]:
    cx = int(round(max(0, min(1000, nx)) * max(1, width - 1) / 1000.0))
    cy = int(round(max(0, min(1000, ny)) * max(1, height - 1) / 1000.0))
    return cx, cy


def _draw_compact_pill(
    img: np.ndarray,
    text: str,
    anchor_x: int,
    anchor_y: int,
    *,
    border_bgr: tuple[int, int, int],
    text_bgr: tuple[int, int, int],
    font_scale: float = 0.36,
) -> None:
    """Draw a tiny dark-backed coordinate label pill clamped strictly inside `img`."""
    h, w = img.shape[:2]
    (tw, th), baseline = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, font_scale, 1)
    pad_x, pad_y = 4, 2
    box_w = tw + pad_x * 2
    box_h = th + baseline + pad_y * 2
    x1 = max(2, min(w - box_w - 2, anchor_x))
    y1 = max(2, min(h - box_h - 2, anchor_y))
    x2 = x1 + box_w
    y2 = y1 + box_h
    cv2.rectangle(img, (x1, y1), (x2, y2), (16, 20, 28), -1)
    cv2.rectangle(img, (x1, y1), (x2, y2), border_bgr, 1)
    cv2.putText(
        img,
        text,
        (x1 + pad_x, y1 + pad_y + th - 1),
        cv2.FONT_HERSHEY_SIMPLEX,
        font_scale,
        text_bgr,
        1,
        cv2.LINE_AA,
    )


def _draw_edge_rulers(img: np.ndarray) -> None:
    """Draw ultra-subtle `[0..1000]` coordinate ruler ticks every 100 units along top & left edges."""
    h, w = img.shape[:2]
    if w < 800 or h < 450:
        return
    tick_color = (220, 230, 140)  # Soft cyan-yellow tick
    bg_color = (18, 22, 30)
    font_scale = 0.32
    for val in range(100, 1000, 100):
        # Top edge X-axis ticks (skip x=100 if it risks overlapping T+0.4s top-left pill)
        px = int(round(val * (w - 1) / 1000.0))
        if px >= 92:
            cv2.line(img, (px, 0), (px, 6), bg_color, 3)
            cv2.line(img, (px, 0), (px, 5), tick_color, 1)
            lbl = str(val)
            (tw, th), _ = cv2.getTextSize(lbl, cv2.FONT_HERSHEY_SIMPLEX, font_scale, 1)
            lx = max(92, min(w - tw - 3, px - tw // 2))
            cv2.rectangle(img, (lx - 2, 6), (lx + tw + 2, 6 + th + 3), bg_color, -1)
            cv2.putText(img, lbl, (lx, 6 + th + 1), cv2.FONT_HERSHEY_SIMPLEX, font_scale, tick_color, 1, cv2.LINE_AA)

        # Left edge Y-axis ticks (skip near top-left timestamp pill)
        py = int(round(val * (h - 1) / 1000.0))
        if py >= 34:
            cv2.line(img, (0, py), (6, py), bg_color, 3)
            cv2.line(img, (0, py), (5, py), tick_color, 1)
            lbl = str(val)
            (tw, th), _ = cv2.getTextSize(lbl, cv2.FONT_HERSHEY_SIMPLEX, font_scale, 1)
            ly = max(36 + th, min(h - 3, py + th // 2))
            cv2.rectangle(img, (6, ly - th - 2), (6 + tw + 4, ly + 2), bg_color, -1)
            cv2.putText(img, lbl, (8, ly), cv2.FONT_HERSHEY_SIMPLEX, font_scale, tick_color, 1, cv2.LINE_AA)


def draw_visual_markers(
    bgr: np.ndarray,
    *,
    cursor_norm: tuple[int, int] | None = None,
    cursor_shape: str = "",
    click_markers: Sequence[ClickMarker] = (),
    timestamp_label: str | None = None,
    draw_cursor: bool = True,
    draw_clicks: bool = True,
    draw_rulers: bool = True,
    in_place: bool = True,
) -> np.ndarray:
    """Render edge rulers, hollow cursor reticle, non-occluding click markers, and timestamp pill."""
    img = bgr if in_place else bgr.copy()
    h, w = img.shape[:2]
    scale = max(0.55, min(1.3, w / 1280.0))

    if draw_rulers and w >= 800:
        _draw_edge_rulers(img)

    # 1) High-contrast hollow real-cursor crosshair (dark halo + bright cyan reticle + coord pill)
    if draw_cursor and cursor_norm is not None:
        cx, cy = _norm_to_px(cursor_norm[0], cursor_norm[1], w, h)
        r = max(5, int(round(8 * scale)))
        arm = max(4, int(round(6 * scale)))
        thick_outer = max(2, int(round(3 * scale)))
        thick_inner = max(1, int(round(1.5 * scale)))
        cyan = (255, 229, 0)
        dark = (18, 20, 26)
        cv2.circle(img, (cx, cy), r, dark, thick_outer, cv2.LINE_AA)
        cv2.line(img, (cx - r - arm, cy), (cx - r + 1, cy), dark, thick_outer, cv2.LINE_AA)
        cv2.line(img, (cx + r - 1, cy), (cx + r + arm, cy), dark, thick_outer, cv2.LINE_AA)
        cv2.line(img, (cx, cy - r - arm), (cx, cy - r + 1), dark, thick_outer, cv2.LINE_AA)
        cv2.line(img, (cx, cy + r - 1), (cx, cy + r + arm), dark, thick_outer, cv2.LINE_AA)

        cv2.circle(img, (cx, cy), r, cyan, thick_inner, cv2.LINE_AA)
        cv2.line(img, (cx - r - arm, cy), (cx - r + 1, cy), cyan, thick_inner, cv2.LINE_AA)
        cv2.line(img, (cx + r - 1, cy), (cx + r + arm, cy), cyan, thick_inner, cv2.LINE_AA)
        cv2.line(img, (cx, cy - r - arm), (cx, cy - r + 1), cyan, thick_inner, cv2.LINE_AA)
        cv2.line(img, (cx, cy + r - 1), (cx, cy + r + arm), cyan, thick_inner, cv2.LINE_AA)

        if w >= 640:
            shape_suffix = _SHAPE_TAG.get(cursor_shape.upper(), "")
            cur_lbl = f"CUR({cursor_norm[0]},{cursor_norm[1]}){shape_suffix}"
            _draw_compact_pill(
                img,
                cur_lbl,
                cx + r + arm + 3,
                cy + 4,
                border_bgr=cyan,
                text_bgr=(255, 245, 160),
                font_scale=max(0.32, 0.36 * scale),
            )

    # 2) Non-occluding hollow click landing diamond (NO red solid circle badge that looks like unread count!)
    if draw_clicks and click_markers:
        r_ring = max(6, int(round(10 * scale)))
        arm_d = max(9, int(round(14 * scale)))
        magenta = (210, 60, 255)  # Vivid magenta-pink, visually distinct from QQ red unread dots
        dark = (18, 20, 26)
        for marker in click_markers:
            kx, ky = _norm_to_px(marker.x_norm, marker.y_norm, w, h)
            diamond = np.array(
                [
                    [kx, ky - arm_d],
                    [kx + arm_d, ky],
                    [kx, ky + arm_d],
                    [kx - arm_d, ky],
                ],
                dtype=np.int32,
            )
            cv2.polylines(img, [diamond], True, dark, max(2, int(round(3.0 * scale))), cv2.LINE_AA)
            cv2.polylines(img, [diamond], True, magenta, max(1, int(round(1.6 * scale))), cv2.LINE_AA)
            cv2.circle(img, (kx, ky), r_ring, magenta, max(1, int(round(1.2 * scale))), cv2.LINE_AA)
            # Tiny 1px center dot (leaves icon underneath readable while giving exact center anchor)
            cv2.circle(img, (kx, ky), 2, magenta, -1, cv2.LINE_AA)

            # Only draw separate CLK pill if cursor label isn't right on top of the exact same point
            same_as_cursor = (
                draw_cursor
                and cursor_norm is not None
                and abs(cursor_norm[0] - marker.x_norm) <= 3
                and abs(cursor_norm[1] - marker.y_norm) <= 3
            )
            if w >= 640 and not same_as_cursor:
                clk_lbl = f"CLK({marker.x_norm},{marker.y_norm})"
                _draw_compact_pill(
                    img,
                    clk_lbl,
                    kx + arm_d + 3,
                    ky - arm_d - 12,
                    border_bgr=magenta,
                    text_bgr=(255, 210, 255),
                    font_scale=max(0.32, 0.36 * scale),
                )

    # 3) High-contrast timestamp badge pill at top-left (e.g. "T+0.4s")
    if timestamp_label:
        font_scale = max(0.42, min(0.62, 0.55 * scale))
        thick = 1 if w < 640 else 2
        (tw, th), baseline = cv2.getTextSize(
            timestamp_label, cv2.FONT_HERSHEY_SIMPLEX, font_scale, thick
        )
        pad_x = max(5, int(round(7 * scale)))
        pad_y = max(3, int(round(5 * scale)))
        x1, y1 = 4, 4
        x2 = min(w - 2, x1 + tw + pad_x * 2)
        y2 = min(h - 2, y1 + th + baseline + pad_y * 2 - 2)
        cv2.rectangle(img, (x1, y1), (x2, y2), (18, 22, 30), -1)
        cv2.rectangle(img, (x1, y1), (x2, y2), (255, 229, 0), 1)
        cv2.putText(
            img,
            timestamp_label,
            (x1 + pad_x, y1 + pad_y + th),
            cv2.FONT_HERSHEY_SIMPLEX,
            font_scale,
            (130, 255, 255),
            thick,
            cv2.LINE_AA,
        )

    return img


def draw_calibration_grid(
    crop_bgr: np.ndarray,
    *,
    x0_norm: float,
    y0_norm: float,
    x1_norm: float,
    y1_norm: float,
    cursor_norm: tuple[int, int] | None = None,
    cursor_shape: str = "",
    click_norm: tuple[int, int] | None = None,
) -> np.ndarray:
    """Overlay an explicit numbered `[0..1000]` precision coordinate grid onto a zoomed HD crop."""
    img = crop_bgr.copy()
    h, w = img.shape[:2]
    span_x = max(1.0, x1_norm - x0_norm)
    span_y = max(1.0, y1_norm - y0_norm)

    def _to_crop_px(nx: float, ny: float) -> tuple[int, int]:
        px = int(round((nx - x0_norm) / span_x * (w - 1)))
        py = int(round((ny - y0_norm) / span_y * (h - 1)))
        return px, py

    # Choose clean grid step (25 norm units for tight crops, 50 for wider crops)
    step = 25 if max(span_x, span_y) <= 260 else 50
    overlay = img.copy()
    grid_minor = (170, 210, 90)
    grid_major = (230, 240, 120)

    first_x = int((int(x0_norm) // step + 1) * step)
    for gx in range(first_x, int(x1_norm), step):
        px, _ = _to_crop_px(gx, y0_norm)
        is_major = (gx % 100) == 0
        cv2.line(overlay, (px, 0), (px, h - 1), grid_major if is_major else grid_minor, 1)

    first_y = int((int(y0_norm) // step + 1) * step)
    for gy in range(first_y, int(y1_norm), step):
        _, py = _to_crop_px(x0_norm, gy)
        is_major = (gy % 100) == 0
        cv2.line(overlay, (0, py), (w - 1, py), grid_major if is_major else grid_minor, 1)

    # Blend subtle translucent grid so underlying icons stay crystal-clear
    cv2.addWeighted(overlay, 0.32, img, 0.68, 0.0, img)

    # Crisp dark-pill coordinate axis numbers along top & left borders
    for gx in range(first_x, int(x1_norm), step):
        px, _ = _to_crop_px(gx, y0_norm)
        if 36 <= px <= w - 28:
            _draw_compact_pill(
                img,
                str(gx),
                px - 14,
                22,
                border_bgr=(220, 230, 120),
                text_bgr=(230, 255, 180),
                font_scale=0.34,
            )

    for gy in range(first_y, int(y1_norm), step):
        _, py = _to_crop_px(x0_norm, gy)
        if 42 <= py <= h - 16:
            _draw_compact_pill(
                img,
                str(gy),
                4,
                py - 8,
                border_bgr=(220, 230, 120),
                text_bgr=(230, 255, 180),
                font_scale=0.34,
            )

    # Draw exact REAL cursor crosshair
    if cursor_norm is not None and x0_norm <= cursor_norm[0] <= x1_norm and y0_norm <= cursor_norm[1] <= y1_norm:
        cx, cy = _to_crop_px(cursor_norm[0], cursor_norm[1])
        cyan = (255, 229, 0)
        cv2.circle(img, (cx, cy), 10, (16, 20, 28), 3, cv2.LINE_AA)
        cv2.circle(img, (cx, cy), 10, cyan, 2, cv2.LINE_AA)
        cv2.line(img, (cx - 18, cy), (cx - 6, cy), cyan, 2, cv2.LINE_AA)
        cv2.line(img, (cx + 6, cy), (cx + 18, cy), cyan, 2, cv2.LINE_AA)
        cv2.line(img, (cx, cy - 18), (cx, cy - 6), cyan, 2, cv2.LINE_AA)
        cv2.line(img, (cx, cy + 6), (cx, cy + 18), cyan, 2, cv2.LINE_AA)
        shape_tag = f" {cursor_shape}" if cursor_shape and cursor_shape != "UNKNOWN" else ""
        _draw_compact_pill(
            img,
            f"REAL({cursor_norm[0]},{cursor_norm[1]}){shape_tag}",
            cx + 14,
            cy + 6,
            border_bgr=cyan,
            text_bgr=(255, 248, 170),
            font_scale=0.38,
        )

    # Draw requested click marker if distinct from real cursor
    if (
        click_norm is not None
        and x0_norm <= click_norm[0] <= x1_norm
        and y0_norm <= click_norm[1] <= y1_norm
        and (
            cursor_norm is None
            or abs(cursor_norm[0] - click_norm[0]) > 2
            or abs(cursor_norm[1] - click_norm[1]) > 2
        )
    ):
        kx, ky = _to_crop_px(click_norm[0], click_norm[1])
        magenta = (210, 60, 255)
        diamond = np.array([[kx, ky - 13], [kx + 13, ky], [kx, ky + 13], [kx - 13, ky]], dtype=np.int32)
        cv2.polylines(img, [diamond], True, (16, 20, 28), 3, cv2.LINE_AA)
        cv2.polylines(img, [diamond], True, magenta, 2, cv2.LINE_AA)
        _draw_compact_pill(
            img,
            f"CLK({click_norm[0]},{click_norm[1]})",
            kx + 14,
            ky - 20,
            border_bgr=magenta,
            text_bgr=(255, 210, 255),
            font_scale=0.38,
        )

    # Crisp header banner naming exact normalized range
    header = (
        f"ZOOM CALIBRATION GRID  X:[{int(round(x0_norm))}..{int(round(x1_norm))}] "
        f"Y:[{int(round(y0_norm))}..{int(round(y1_norm))}]  (step={step})"
    )
    cv2.rectangle(img, (0, 0), (w, 19), (16, 20, 28), -1)
    cv2.putText(img, header, (8, 14), cv2.FONT_HERSHEY_SIMPLEX, 0.42, (140, 255, 255), 1, cv2.LINE_AA)
    return img

