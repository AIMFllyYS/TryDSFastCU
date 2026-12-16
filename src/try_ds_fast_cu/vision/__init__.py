"""Vision capture, frame-diff, visual marker, 1..9 collage, and pipeline subsystem."""

from .capture import (
    MssCapturer,
    Win32BitBltCapturer,
    create_default_capturer,
    ensure_dpi_awareness,
    get_cursor_norm,
    get_cursor_state,
    query_primary_monitor_spec,
)
from .collage import (
    CollageBuilder,
    build_calibration_zoom_crop,
    compute_single_target_size,
    encode_single_frame,
    grid_for_count,
    resize_bgra_to_bgr,
)
from .diff import FrameDiffGate
from .markers import draw_calibration_grid, draw_visual_markers
from .pipeline import VisionPipeline

__all__ = [
    "CollageBuilder",
    "FrameDiffGate",
    "MssCapturer",
    "VisionPipeline",
    "Win32BitBltCapturer",
    "build_calibration_zoom_crop",
    "compute_single_target_size",
    "create_default_capturer",
    "draw_calibration_grid",
    "draw_visual_markers",
    "encode_single_frame",
    "ensure_dpi_awareness",
    "get_cursor_norm",
    "get_cursor_state",
    "grid_for_count",
    "query_primary_monitor_spec",
    "resize_bgra_to_bgr",
]
