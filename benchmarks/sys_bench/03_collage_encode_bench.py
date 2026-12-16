"""03_collage_encode_bench.py — Benchmark raw BGRA -> cursor/click/timestamp -> 1..9 collage
-> resize -> JPEG/WebP in-memory encoding (Pillow vs NumPy+Pillow vs OpenCV) + <1ms frame-diff."""
from __future__ import annotations

import io
import json
import statistics
import time
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont


def load_base_frame() -> np.ndarray:
    p = Path(__file__).parent / "_sample_frame_bgra.npy"
    if p.exists():
        return np.load(p)
    # Fallback: capture one frame with mss
    import ctypes
    import mss
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    with mss.mss() as sct:
        return np.asarray(sct.grab(sct.monitors[1])).copy()


def make_variant_frames(base_bgra: np.ndarray, count: int = 9) -> list[np.ndarray]:
    """Create 9 slightly distinct realistic desktop frames (simulating cursor/UI changes)."""
    frames = []
    h, w, _ = base_bgra.shape
    for i in range(count):
        f = base_bgra.copy()
        # Simulate minor UI change (e.g. moving highlight box)
        x0 = 200 + i * 180
        y0 = 200 + (i % 3) * 140
        f[y0 : y0 + 60, x0 : x0 + 160, 0] = (f[y0 : y0 + 60, x0 : x0 + 160, 0].astype(np.int32) + 40).clip(0, 255)
        frames.append(f)
    return frames


def bench_frame_diff(f1: np.ndarray, f2: np.ndarray, f1_same: np.ndarray, iters: int = 100) -> dict:
    results = {}

    # 1) NumPy strided subsampling (every 16th pixel -> 160x100 RGB)
    for stride in (8, 16, 32):
        lats = []
        mad_diff = 0.0
        for _ in range(iters):
            t0 = time.perf_counter()
            s1 = f1[::stride, ::stride, :3].astype(np.int16)
            s2 = f2[::stride, ::stride, :3].astype(np.int16)
            mad_diff = float(np.abs(s1 - s2).mean())
            lats.append((time.perf_counter() - t0) * 1000.0)
        s1_same = f1[::stride, ::stride, :3].astype(np.int16)
        s2_same = f1_same[::stride, ::stride, :3].astype(np.int16)
        mad_same = float(np.abs(s1_same - s2_same).mean())
        lats.sort()
        results[f"numpy_stride{stride}_mad"] = {
            "sample_shape": [f1.shape[0] // stride, f1.shape[1] // stride],
            "mean_ms": round(statistics.mean(lats), 4),
            "p95_ms": round(lats[int(len(lats) * 0.95)], 4),
            "mad_changed": round(mad_diff, 4),
            "mad_identical": round(mad_same, 4),
        }

    # 2) NumPy strided with pre-cached previous thumbnail (realistic streaming loop: only subsample new frame!)
    prev_thumb = f1[::16, ::16, :3].astype(np.int16)
    lats = []
    for _ in range(iters):
        t0 = time.perf_counter()
        cur_thumb = f2[::16, ::16, :3].astype(np.int16)
        _ = float(np.abs(cur_thumb - prev_thumb).mean())
        lats.append((time.perf_counter() - t0) * 1000.0)
    lats.sort()
    results["numpy_stride16_cached_prev"] = {
        "mean_ms": round(statistics.mean(lats), 4),
        "p95_ms": round(lats[int(len(lats) * 0.95)], 4),
    }

    # 3) OpenCV cv2.resize(160x100) + cv2.absdiff
    prev_cv = cv2.resize(f1[:, :, :3], (160, 100), interpolation=cv2.INTER_NEAREST)
    lats = []
    for _ in range(iters):
        t0 = time.perf_counter()
        cur_cv = cv2.resize(f2[:, :, :3], (160, 100), interpolation=cv2.INTER_NEAREST)
        _ = float(cv2.absdiff(cur_cv, prev_cv).mean())
        lats.append((time.perf_counter() - t0) * 1000.0)
    lats.sort()
    results["opencv_nearest_160x100_absdiff"] = {
        "mean_ms": round(statistics.mean(lats), 4),
        "p95_ms": round(lats[int(len(lats) * 0.95)], 4),
    }

    return results


def draw_overlays_pil(img: Image.Image, label: str, cursor_xy: tuple[int, int], click_xy: tuple[int, int] | None) -> None:
    draw = ImageDraw.Draw(img)
    w, h = img.size
    cx, cy = cursor_xy
    # Crosshair
    r = max(6, w // 120)
    draw.ellipse((cx - r, cy - r, cx + r, cy + r), outline=(255, 60, 60), width=2)
    draw.line((cx - r - 4, cy, cx + r + 4, cy), fill=(255, 60, 60), width=2)
    draw.line((cx, cy - r - 4, cx, cy + r + 4), fill=(255, 60, 60), width=2)
    if click_xy:
        kx, ky = click_xy
        kr = max(10, w // 70)
        draw.ellipse((kx - kr, ky - kr, kx + kr, ky + kr), outline=(255, 220, 0), width=3)
    # Timestamp badge top-left
    bw, bh = max(72, len(label) * 9 + 14), 22
    draw.rectangle((4, 4, 4 + bw, 4 + bh), fill=(15, 15, 20))
    draw.text((10, 8), label, fill=(255, 255, 120))


def draw_overlays_cv2(img: np.ndarray, label: str, cursor_xy: tuple[int, int], click_xy: tuple[int, int] | None) -> None:
    h, w = img.shape[:2]
    cx, cy = cursor_xy
    r = max(6, w // 120)
    cv2.circle(img, (cx, cy), r, (60, 60, 255), 2, cv2.LINE_AA)
    cv2.line(img, (cx - r - 4, cy), (cx + r + 4, cy), (60, 60, 255), 2, cv2.LINE_AA)
    cv2.line(img, (cx, cy - r - 4), (cx, cy + r + 4), (60, 60, 255), 2, cv2.LINE_AA)
    if click_xy:
        kx, ky = click_xy
        kr = max(10, w // 70)
        cv2.circle(img, (kx, ky), kr, (0, 220, 255), 3, cv2.LINE_AA)
    # Badge top-left
    (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.55, 2)
    cv2.rectangle(img, (4, 4), (16 + tw, 14 + th), (20, 15, 15), -1)
    cv2.putText(img, label, (10, 10 + th), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (120, 255, 255), 2, cv2.LINE_AA)


def encode_pil(img: Image.Image, fmt: str, quality: int, webp_method: int = 4) -> bytes:
    buf = io.BytesIO()
    if fmt == "jpeg":
        img.save(buf, format="JPEG", quality=quality)
    elif fmt == "webp":
        img.save(buf, format="WEBP", quality=quality, method=webp_method)
    return buf.getvalue()


def encode_cv2(bgr: np.ndarray, fmt: str, quality: int) -> bytes:
    if fmt == "jpeg":
        ok, enc = cv2.imencode(".jpg", bgr, [cv2.IMWRITE_JPEG_QUALITY, quality])
    else:
        ok, enc = cv2.imencode(".webp", bgr, [cv2.IMWRITE_WEBP_QUALITY, quality])
    assert ok
    return enc.tobytes()


def run_pipeline_pil_pure(
    frames: list[np.ndarray], grid: tuple[int, int], out_size: tuple[int, int], fmt: str, quality: int, webp_method: int = 4
) -> bytes:
    rows, cols = grid
    out_w, out_h = out_size
    tile_w, tile_h = out_w // cols, out_h // rows
    canvas = Image.new("RGB", (out_w, out_h), (12, 12, 16))
    for idx, f in enumerate(frames[: rows * cols]):
        r, c = divmod(idx, cols)
        # Pure PIL decode from raw BGRA bytes
        h, w, _ = f.shape
        im = Image.frombuffer("RGB", (w, h), f, "raw", "BGRX", 0, 1)
        tile = im.resize((tile_w, tile_h), Image.Resampling.BILINEAR)
        draw_overlays_pil(tile, f"T+{idx * 0.8:.1f}s", (tile_w // 2, tile_h // 2), (tile_w // 3, tile_h // 3))
        canvas.paste(tile, (c * tile_w, r * tile_h))
    return encode_pil(canvas, fmt, quality, webp_method=webp_method)


def run_pipeline_numpy_pil(
    frames: list[np.ndarray], grid: tuple[int, int], out_size: tuple[int, int], fmt: str, quality: int, webp_method: int = 4
) -> bytes:
    rows, cols = grid
    out_w, out_h = out_size
    tile_w, tile_h = out_w // cols, out_h // rows
    # Pre-stitch in NumPy at tile resolution using cv2/PIL? Here: NumPy RGB array + PIL resize per tile, stitched in NumPy, encoded via PIL
    canvas_arr = np.full((out_h, out_w, 3), 14, dtype=np.uint8)
    for idx, f in enumerate(frames[: rows * cols]):
        r, c = divmod(idx, cols)
        rgb = f[:, :, 2::-1]  # NumPy BGRA->RGB view
        im = Image.fromarray(rgb)
        tile = im.resize((tile_w, tile_h), Image.Resampling.BILINEAR)
        draw_overlays_pil(tile, f"T+{idx * 0.8:.1f}s", (tile_w // 2, tile_h // 2), (tile_w // 3, tile_h // 3))
        canvas_arr[r * tile_h : (r + 1) * tile_h, c * tile_w : (c + 1) * tile_w] = np.asarray(tile)
    return encode_pil(Image.fromarray(canvas_arr), fmt, quality, webp_method=webp_method)


def run_pipeline_opencv(
    frames: list[np.ndarray], grid: tuple[int, int], out_size: tuple[int, int], fmt: str, quality: int, interp: int = cv2.INTER_LINEAR
) -> bytes:
    rows, cols = grid
    out_w, out_h = out_size
    tile_w, tile_h = out_w // cols, out_h // rows
    canvas = np.full((out_h, out_w, 3), 14, dtype=np.uint8)
    for idx, f in enumerate(frames[: rows * cols]):
        r, c = divmod(idx, cols)
        # Drop alpha via slice view (zero-copy) -> resize directly into BGR
        tile = cv2.resize(f[:, :, :3], (tile_w, tile_h), interpolation=interp)
        draw_overlays_cv2(tile, f"T+{idx * 0.8:.1f}s", (tile_w // 2, tile_h // 2), (tile_w // 3, tile_h // 3))
        canvas[r * tile_h : (r + 1) * tile_h, c * tile_w : (c + 1) * tile_w] = tile
    return encode_cv2(canvas, fmt, quality)


def run_pipeline_opencv_cached_tiles(
    pre_resized_tiles: list[np.ndarray], grid: tuple[int, int], out_size: tuple[int, int], fmt: str, quality: int
) -> bytes:
    """Realistic incremental streaming optimization: earlier frames already resized/annotated on capture;
    only stitch pre-built tiles + encode on each step."""
    rows, cols = grid
    out_w, out_h = out_size
    tile_w, tile_h = out_w // cols, out_h // rows
    canvas = np.full((out_h, out_w, 3), 14, dtype=np.uint8)
    for idx, tile in enumerate(pre_resized_tiles[: rows * cols]):
        r, c = divmod(idx, cols)
        canvas[r * tile_h : (r + 1) * tile_h, c * tile_w : (c + 1) * tile_w] = tile
    return encode_cv2(canvas, fmt, quality)


def time_fn(fn, iters: int = 12) -> dict:
    # Warmup
    data = fn()
    lats = []
    for _ in range(iters):
        t0 = time.perf_counter()
        data = fn()
        lats.append((time.perf_counter() - t0) * 1000.0)
    lats.sort()
    return {
        "mean_ms": round(statistics.mean(lats), 2),
        "p95_ms": round(lats[min(len(lats) - 1, int(len(lats) * 0.95))], 2),
        "min_ms": round(lats[0], 2),
        "size_kb": round(len(data) / 1024.0, 1),
    }


def main() -> None:
    base = load_base_frame()
    print(f"Loaded frame shape: {base.shape}")
    frames = make_variant_frames(base, 9)

    results: dict = {"input_shape": list(base.shape)}

    print("\n=== 1) Frame-diff detection (<1ms target) ===")
    results["frame_diff"] = bench_frame_diff(frames[0], frames[1], frames[0].copy(), iters=120)
    for k, v in results["frame_diff"].items():
        print(f"  {k:32s}: mean={v['mean_ms']}ms p95={v['p95_ms']}ms")

    print("\n=== 2) Pipeline comparison: Pure PIL vs NumPy+PIL vs OpenCV (JPEG q=80 @ 1536x864) ===")
    grids = {
        "1x1": (1, 1),
        "1x2": (1, 2),
        "1x3": (1, 3),
        "2x2": (2, 2),
        "2x3": (2, 3),
        "3x3": (3, 3),
    }
    results["pipeline_comparison_1536x864_jpeg80"] = {}
    for gname, g in grids.items():
        r_pil = time_fn(lambda g=g: run_pipeline_pil_pure(frames, g, (1536, 864), "jpeg", 80), iters=8)
        r_np_pil = time_fn(lambda g=g: run_pipeline_numpy_pil(frames, g, (1536, 864), "jpeg", 80), iters=8)
        r_cv_lin = time_fn(lambda g=g: run_pipeline_opencv(frames, g, (1536, 864), "jpeg", 80, cv2.INTER_LINEAR), iters=12)
        r_cv_area = time_fn(lambda g=g: run_pipeline_opencv(frames, g, (1536, 864), "jpeg", 80, cv2.INTER_AREA), iters=12)

        # Cached tiles benchmark (incremental stitch + encode)
        rows, cols = g
        tw, th = 1536 // cols, 864 // rows
        tiles = []
        for idx in range(rows * cols):
            t = cv2.resize(frames[idx][:, :, :3], (tw, th), interpolation=cv2.INTER_AREA)
            draw_overlays_cv2(t, f"T+{idx * 0.8:.1f}s", (tw // 2, th // 2), (tw // 3, th // 3))
            tiles.append(t)
        r_cv_cached = time_fn(lambda g=g, tiles=tiles: run_pipeline_opencv_cached_tiles(tiles, g, (1536, 864), "jpeg", 80), iters=15)

        results["pipeline_comparison_1536x864_jpeg80"][gname] = {
            "pil_pure": r_pil,
            "numpy_pil": r_np_pil,
            "opencv_linear": r_cv_lin,
            "opencv_area": r_cv_area,
            "opencv_cached_tiles": r_cv_cached,
        }
        print(
            f"  {gname}: PIL={r_pil['mean_ms']}ms | NP+PIL={r_np_pil['mean_ms']}ms | "
            f"CV_LIN={r_cv_lin['mean_ms']}ms | CV_AREA={r_cv_area['mean_ms']}ms | "
            f"CV_CACHED={r_cv_cached['mean_ms']}ms ({r_cv_lin['size_kb']}KB)"
        )

    print("\n=== 3) Resolution x Format x Quality Matrix (OpenCV LINEAR + PIL WebP comparison) ===")
    resolutions = {
        "1280x720": (1280, 720),
        "1280x800_16x10": (1280, 800),
        "1536x864": (1536, 864),
        "1536x960_16x10": (1536, 960),
        "1920x1080": (1920, 1080),
    }
    results["res_format_matrix"] = {}
    for rname, rsize in resolutions.items():
        results["res_format_matrix"][rname] = {}
        for gname, g in [("1x1", (1, 1)), ("2x2", (2, 2)), ("3x3", (3, 3))]:
            entry = {}
            for fmt, q in [("jpeg", 70), ("jpeg", 80), ("webp", 70), ("webp", 80)]:
                entry[f"cv2_{fmt}_q{q}"] = time_fn(
                    lambda g=g, rsize=rsize, fmt=fmt, q=q: run_pipeline_opencv(frames, g, rsize, fmt, q, cv2.INTER_LINEAR),
                    iters=10,
                )
            # Also test Pillow WebP method=0 (fast) vs method=4 (default) on 1x1 & 3x3 for 1536x864
            if rname == "1536x864":
                entry["pil_webp_q80_m0"] = time_fn(
                    lambda g=g, rsize=rsize: run_pipeline_pil_pure(frames, g, rsize, "webp", 80, webp_method=0),
                    iters=8,
                )
                entry["pil_webp_q80_m4"] = time_fn(
                    lambda g=g, rsize=rsize: run_pipeline_pil_pure(frames, g, rsize, "webp", 80, webp_method=4),
                    iters=8,
                )
            results["res_format_matrix"][rname][gname] = entry
            print(
                f"  {rname:15s} {gname}: "
                f"JPG70={entry['cv2_jpeg_q70']['mean_ms']}ms/{entry['cv2_jpeg_q70']['size_kb']}KB | "
                f"JPG80={entry['cv2_jpeg_q80']['mean_ms']}ms/{entry['cv2_jpeg_q80']['size_kb']}KB | "
                f"WEBP70={entry['cv2_webp_q70']['mean_ms']}ms/{entry['cv2_webp_q70']['size_kb']}KB | "
                f"WEBP80={entry['cv2_webp_q80']['mean_ms']}ms/{entry['cv2_webp_q80']['size_kb']}KB"
            )

    # Breakdown of single-frame 2560x1600 -> 1536x864 steps in OpenCV
    print("\n=== 4) Per-stage latency breakdown (1x1 -> 1536x864, OpenCV) ===")
    bgr = frames[0][:, :, :3]
    t_resize = time_fn(lambda: cv2.resize(bgr, (1536, 864), interpolation=cv2.INTER_LINEAR).tobytes()[:1], iters=20)
    resized = cv2.resize(bgr, (1536, 864), interpolation=cv2.INTER_LINEAR)
    t_draw = time_fn(lambda: (draw_overlays_cv2(resized.copy(), "T+0.0s", (768, 432), (500, 300)), b"x")[1], iters=20)
    t_jpg80 = time_fn(lambda: encode_cv2(resized, "jpeg", 80), iters=20)
    t_webp80 = time_fn(lambda: encode_cv2(resized, "webp", 80), iters=20)
    results["stage_breakdown_1x1_1536x864"] = {
        "resize_linear_ms": t_resize["mean_ms"],
        "draw_overlay_ms": t_draw["mean_ms"],
        "encode_jpeg80_ms": t_jpg80["mean_ms"],
        "encode_jpeg80_kb": t_jpg80["size_kb"],
        "encode_webp80_ms": t_webp80["mean_ms"],
        "encode_webp80_kb": t_webp80["size_kb"],
    }
    print(" ", results["stage_breakdown_1x1_1536x864"])

    out_path = Path(__file__).parent / "03_collage_results.json"
    out_path.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(f"\nSaved to {out_path}")


if __name__ == "__main__":
    main()
