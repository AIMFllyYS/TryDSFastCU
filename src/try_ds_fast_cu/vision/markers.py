"""Lightweight OpenCV visual marker rendering onto model-bound resized BGR frames.

Draws subtle cursor crosshairs, numbered click ripple markers (1, 2, ...), and high-contrast
`T+0.4s` timestamp badges directly onto resized BGR images (<1 ms) without touching the real desktop.
"""

from __future__ import annotations

from collections.abc import Sequence

import cv2
import numpy as np

from try_ds_fast_cu.core.models import ClickMarker


def _norm_to_px(nx: int, ny: int, width: int, height: int) -> tuple[int, int]:
    cx = int(round(max(0, min(1000, nx)) * max(1, width - 1) / 1000.0))
    cy = int(round(max(0, min(1000, ny)) * max(1, height - 1) / 1000.0))
    return cx, cy


def draw_visual_markers(
    bgr: np.ndarray,
    *,
    cursor_norm: tuple[int, int] | None = None,
    click_markers: Sequence[ClickMarker] = (),
    timestamp_label: str | None = None,
    draw_cursor: bool = True,
    draw_clicks: bool = True,
    in_place: bool = True,
) -> np.ndarray:
    """Render cursor crosshair, numbered click ripples, and timestamp pill onto a BGR image."""
    img = bgr if in_place else bgr.copy()
    h, w = img.shape[:2]
    scale = max(0.55, min(1.3, w / 1280.0))

    # 1) Subtle high-contrast cursor crosshair (dark halo + bright cyan reticle)
    if draw_cursor and cursor_norm is not None:
        cx, cy = _norm_to_px(cursor_norm[0], cursor_norm[1], w, h)
        r = max(5, int(round(9 * scale)))
        arm = max(3, int(round(5 * scale)))
        thick_outer = max(2, int(round(3 * scale)))
        thick_inner = max(1, int(round(1.5 * scale)))
        # Dark outline for readability on light backgrounds
        cv2.circle(img, (cx, cy), r, (20, 20, 24), thick_outer, cv2.LINE_AA)
        cv2.line(img, (cx - r - arm, cy), (cx - r + 1, cy), (20, 20, 24), thick_outer, cv2.LINE_AA)
        cv2.line(img, (cx + r - 1, cy), (cx + r + arm, cy), (20, 20, 24), thick_outer, cv2.LINE_AA)
        cv2.line(img, (cx, cy - r - arm), (cx, cy - r + 1), (20, 20, 24), thick_outer, cv2.LINE_AA)
        cv2.line(img, (cx, cy + r - 1), (cx, cy + r + arm), (20, 20, 24), thick_outer, cv2.LINE_AA)
        # Bright cyan (#00E5FF -> BGR 255, 229, 0) inner reticle
        cyan = (255, 229, 0)
        cv2.circle(img, (cx, cy), r, cyan, thick_inner, cv2.LINE_AA)
        cv2.line(img, (cx - r - arm, cy), (cx - r + 1, cy), cyan, thick_inner, cv2.LINE_AA)
        cv2.line(img, (cx + r - 1, cy), (cx + r + arm, cy), cyan, thick_inner, cv2.LINE_AA)
        cv2.line(img, (cx, cy - r - arm), (cx, cy - r + 1), cyan, thick_inner, cv2.LINE_AA)
        cv2.line(img, (cx, cy + r - 1), (cx, cy + r + arm), cyan, thick_inner, cv2.LINE_AA)

    # 2) Numbered click ripple markers (red/coral inner ring + cyan outer ripple + numbered pill)
    if draw_clicks and click_markers:
        r_inner = max(7, int(round(12 * scale)))
        r_outer = max(12, int(round(20 * scale)))
        badge_r = max(7, int(round(10 * scale)))
        font_scale = max(0.36, 0.48 * scale)
        for marker in click_markers:
            kx, ky = _norm_to_px(marker.x_norm, marker.y_norm, w, h)
            # Outer cyan ripple + inner bright red-coral ring (#FF4D6D -> BGR 109, 77, 255)
            cv2.circle(img, (kx, ky), r_outer, (255, 229, 0), max(1, int(round(1.5 * scale))), cv2.LINE_AA)
            cv2.circle(img, (kx, ky), r_inner, (20, 20, 24), max(2, int(round(3.5 * scale))), cv2.LINE_AA)
            cv2.circle(img, (kx, ky), r_inner, (80, 70, 255), max(1, int(round(2.0 * scale))), cv2.LINE_AA)
            cv2.circle(img, (kx, ky), 2, (80, 70, 255), -1, cv2.LINE_AA)

            # Numbered circle badge offset to top-right so target pixel stays unobscured
            bx = min(w - badge_r - 2, max(badge_r + 2, kx + r_inner + 4))
            by = min(h - badge_r - 2, max(badge_r + 2, ky - r_inner - 2))
            cv2.circle(img, (bx, by), badge_r, (40, 40, 235), -1, cv2.LINE_AA)
            cv2.circle(img, (bx, by), badge_r, (255, 255, 255), 1, cv2.LINE_AA)
            num_txt = str(marker.index)
            (tw, th), _ = cv2.getTextSize(num_txt, cv2.FONT_HERSHEY_SIMPLEX, font_scale, 1)
            cv2.putText(
                img,
                num_txt,
                (bx - tw // 2, by + th // 2),
                cv2.FONT_HERSHEY_SIMPLEX,
                font_scale,
                (255, 255, 255),
                1,
                cv2.LINE_AA,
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
