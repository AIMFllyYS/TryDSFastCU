"""Ultra-fast (<0.05 ms) frame-difference & animation-settle gate.

CRITICAL PERFORMANCE INVARIANT:
Always call `cv2.resize` on the **contiguous 4-channel BGRA** frame FIRST (0.02 ms), and only drop
the alpha channel on the tiny 160x100 thumbnail. Slicing `bgra[:, :, :3]` BEFORE `cv2.resize`
creates a non-contiguous view that forces OpenCV to repack 16 MB on CPU (~17.3 ms, 867x slower!).
"""

from __future__ import annotations

import cv2
import numpy as np


class FrameDiffGate:
    """Downsampled 160x100 L1/MAD visual change & settle detector."""

    def __init__(
        self,
        *,
        change_threshold: float = 1.8,
        settle_threshold: float = 0.8,
        thumb_size: tuple[int, int] = (160, 100),
    ) -> None:
        self.change_threshold = float(change_threshold)
        self.settle_threshold = float(settle_threshold)
        self.thumb_size = (int(thumb_size[0]), int(thumb_size[1]))

    def make_thumbnail(self, frame: np.ndarray) -> np.ndarray:
        """Downsample a contiguous BGRA or BGR frame to `thumb_size` in ~0.02 ms."""
        arr = frame if frame.flags["C_CONTIGUOUS"] else np.ascontiguousarray(frame)
        tw, th = self.thumb_size
        if arr.shape[1] == tw and arr.shape[0] == th:
            return arr
        return cv2.resize(arr, (tw, th), interpolation=cv2.INTER_NEAREST)

    def diff_from_thumbs(self, thumb_a: np.ndarray, thumb_b: np.ndarray) -> float:
        """Compute RGB Mean Absolute Difference (0..255) between two already-downsampled thumbnails."""
        if thumb_a.shape[:2] != thumb_b.shape[:2]:
            thumb_b = cv2.resize(
                thumb_b, (thumb_a.shape[1], thumb_a.shape[0]), interpolation=cv2.INTER_NEAREST
            )
        ch = min(3, thumb_a.shape[2] if thumb_a.ndim == 3 else 1, thumb_b.shape[2] if thumb_b.ndim == 3 else 1)
        if thumb_a.ndim == 3:
            a_rgb = thumb_a[:, :, :ch]
            b_rgb = thumb_b[:, :, :ch]
        else:
            a_rgb = thumb_a
            b_rgb = thumb_b
        return float(cv2.absdiff(a_rgb, b_rgb).mean())

    def mad(self, a: np.ndarray, b: np.ndarray) -> float:
        """Compute downsampled RGB MAD (0..255) between two BGRA/BGR frames or thumbnails."""
        ta = self.make_thumbnail(a)
        tb = self.make_thumbnail(b)
        return self.diff_from_thumbs(ta, tb)

    def has_changed(
        self,
        a: np.ndarray,
        b: np.ndarray,
        *,
        threshold: float | None = None,
    ) -> bool:
        """Return True if visual difference between `a` and `b` meets/exceeds change threshold."""
        thresh = self.change_threshold if threshold is None else float(threshold)
        return self.mad(a, b) >= thresh

    def has_settled(
        self,
        a: np.ndarray,
        b: np.ndarray,
        *,
        threshold: float | None = None,
    ) -> bool:
        """Return True if visual difference between `a` and `b` is at or below settle threshold."""
        thresh = self.settle_threshold if threshold is None else float(threshold)
        return self.mad(a, b) <= thresh
