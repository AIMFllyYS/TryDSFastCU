"""02_screen_capture_bench.py — Non-intrusive (read-only) benchmark of mss, ctypes BitBlt,
PrintWindow, DXGI (dxcam/bettercam) + hidden-HWND WDA_EXCLUDEFROMCAPTURE API verification.

Pass `--live-interactive` ONLY when desktop is unattended to also run the visible magenta
window pixel-exclusion visual E2E test."""
from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wt
import json
import statistics
import time
from pathlib import Path

import numpy as np

# --- DPI Awareness (MUST be set before any Win32 screen/window call) ---
user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32
kernel32 = ctypes.windll.kernel32
user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2

WDA_NONE = 0x00000000
WDA_MONITOR = 0x00000001
WDA_EXCLUDEFROMCAPTURE = 0x00000011

SRCCOPY = 0x00CC0020
CAPTUREBLT = 0x40000000
DIB_RGB_COLORS = 0
BI_RGB = 0
PW_RENDERFULLCONTENT = 0x00000002

WS_POPUP = 0x80000000
WS_VISIBLE = 0x10000000
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
SW_SHOWNOACTIVATE = 4
LWA_ALPHA = 0x00000002


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wt.DWORD),
        ("biWidth", wt.LONG),
        ("biHeight", wt.LONG),
        ("biPlanes", wt.WORD),
        ("biBitCount", wt.WORD),
        ("biCompression", wt.DWORD),
        ("biSizeImage", wt.DWORD),
        ("biXPelsPerMeter", wt.LONG),
        ("biYPelsPerMeter", wt.LONG),
        ("biClrUsed", wt.DWORD),
        ("biClrImportant", wt.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", BITMAPINFOHEADER),
        ("bmiColors", wt.DWORD * 3),
    ]


WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.UINT),
        ("style", wt.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wt.HINSTANCE),
        ("hIcon", wt.HICON),
        ("hCursor", wt.HANDLE),
        ("hbrBackground", wt.HBRUSH),
        ("lpszMenuName", wt.LPCWSTR),
        ("lpszClassName", wt.LPCWSTR),
        ("hIconSm", wt.HICON),
    ]


user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.DefWindowProcW.restype = ctypes.c_ssize_t
user32.CreateWindowExW.argtypes = [
    wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID,
]
user32.CreateWindowExW.restype = wt.HWND
user32.SetWindowDisplayAffinity.argtypes = [wt.HWND, wt.DWORD]
user32.SetWindowDisplayAffinity.restype = wt.BOOL
user32.GetWindowDisplayAffinity.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
user32.GetWindowDisplayAffinity.restype = wt.BOOL
user32.PrintWindow.argtypes = [wt.HWND, wt.HDC, wt.UINT]
user32.PrintWindow.restype = wt.BOOL
user32.GetDC.argtypes = [wt.HWND]
user32.GetDC.restype = wt.HDC
user32.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
user32.ReleaseDC.restype = ctypes.c_int
user32.GetDesktopWindow.argtypes = []
user32.GetDesktopWindow.restype = wt.HWND
user32.DestroyWindow.argtypes = [wt.HWND]
user32.DestroyWindow.restype = wt.BOOL
gdi32.CreateCompatibleDC.argtypes = [wt.HDC]
gdi32.CreateCompatibleDC.restype = wt.HDC
gdi32.DeleteDC.argtypes = [wt.HDC]
gdi32.DeleteDC.restype = wt.BOOL
gdi32.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
gdi32.SelectObject.restype = wt.HGDIOBJ
gdi32.DeleteObject.argtypes = [wt.HGDIOBJ]
gdi32.DeleteObject.restype = wt.BOOL
gdi32.BitBlt.argtypes = [
    wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wt.HDC, ctypes.c_int, ctypes.c_int, wt.DWORD,
]
gdi32.BitBlt.restype = wt.BOOL
gdi32.CreateDIBSection.argtypes = [
    wt.HDC, ctypes.POINTER(BITMAPINFO), wt.UINT,
    ctypes.POINTER(ctypes.c_void_p), wt.HANDLE, wt.DWORD,
]
gdi32.CreateDIBSection.restype = wt.HBITMAP


def pump_messages(duration_s: float = 0.05) -> None:
    msg = wt.MSG()
    end = time.perf_counter() + duration_s
    while time.perf_counter() < end:
        while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        time.sleep(0.005)


class ReusableBitBltCapturer:
    """Fast zero-alloc Win32 GDI BitBlt capturer with persistent DIBSection (read-only)."""

    def __init__(self, width: int, height: int, rop: int = SRCCOPY) -> None:
        self.width = width
        self.height = height
        self.rop = rop
        self.hdc_screen = user32.GetDC(0)
        self.hdc_mem = gdi32.CreateCompatibleDC(self.hdc_screen)

        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = width
        bmi.bmiHeader.biHeight = -height  # top-down DIB
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = BI_RGB

        self.bits_ptr = ctypes.c_void_p()
        self.hbmp = gdi32.CreateDIBSection(
            self.hdc_mem, ctypes.byref(bmi), DIB_RGB_COLORS,
            ctypes.byref(self.bits_ptr), None, 0,
        )
        self.old_obj = gdi32.SelectObject(self.hdc_mem, self.hbmp)
        buf_type = ctypes.c_ubyte * (width * height * 4)
        self._buf = buf_type.from_address(self.bits_ptr.value)
        self.view = np.ctypeslib.as_array(self._buf).reshape((height, width, 4))

    def grab(self, copy: bool = True) -> np.ndarray:
        gdi32.BitBlt(
            self.hdc_mem, 0, 0, self.width, self.height,
            self.hdc_screen, 0, 0, self.rop,
        )
        return self.view.copy() if copy else self.view

    def close(self) -> None:
        gdi32.SelectObject(self.hdc_mem, self.old_obj)
        gdi32.DeleteObject(self.hbmp)
        gdi32.DeleteDC(self.hdc_mem)
        user32.ReleaseDC(0, self.hdc_screen)


def summarize(latencies_ms: list[float], cpu_s: float, wall_s: float, shape: tuple, extra: dict | None = None) -> dict:
    s = sorted(latencies_ms)
    n = len(s)
    res = {
        "n": n,
        "shape": list(shape),
        "mean_ms": round(statistics.mean(s), 3),
        "p50_ms": round(s[n // 2], 3),
        "p95_ms": round(s[min(n - 1, int(n * 0.95))], 3),
        "min_ms": round(s[0], 3),
        "max_ms": round(s[-1], 3),
        "fps_equiv": round(1000.0 / statistics.mean(s), 1) if statistics.mean(s) > 0 else 0,
        "cpu_pct_1core": round((cpu_s / wall_s) * 100.0, 1) if wall_s > 0 else 0,
    }
    if extra:
        res.update(extra)
    return res


def verify_wda_api_hidden() -> dict:
    """Non-intrusive WDA_EXCLUDEFROMCAPTURE (0x11) API & readback verification on UNSHOWN hidden HWNDs.
    Never shows a visible window and never steals focus."""
    results = {}
    hinst = kernel32.GetModuleHandleW(None)

    @WNDPROC
    def wndproc(hwnd, msg, wp, lp):
        return user32.DefWindowProcW(hwnd, msg, wp, lp)

    for label, ex_extra in [
        ("hidden_solid_top_level", 0),
        ("hidden_layered_transparent_overlay", WS_EX_LAYERED | WS_EX_TRANSPARENT),
    ]:
        cls_name = f"SysBenchHiddenWDA_{int(time.time()*1000)}_{label}"
        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.lpfnWndProc = wndproc
        wc.hInstance = hinst
        wc.lpszClassName = cls_name
        user32.RegisterClassExW(ctypes.byref(wc))

        ex_style = WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | ex_extra
        # Note: NO WS_VISIBLE flag and never call ShowWindow -> completely invisible!
        hwnd = user32.CreateWindowExW(
            ex_style, cls_name, "SysBenchHidden", WS_POPUP,
            0, 0, 100, 50, None, None, hinst, None,
        )
        try:
            aff_before = wt.DWORD(999)
            user32.GetWindowDisplayAffinity(hwnd, ctypes.byref(aff_before))
            ok_set = bool(user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE))
            err_set = 0 if ok_set else kernel32.GetLastError()
            aff_after = wt.DWORD(999)
            user32.GetWindowDisplayAffinity(hwnd, ctypes.byref(aff_after))
            ok_reset = bool(user32.SetWindowDisplayAffinity(hwnd, WDA_NONE))
            aff_reset = wt.DWORD(999)
            user32.GetWindowDisplayAffinity(hwnd, ctypes.byref(aff_reset))
            results[label] = {
                "hwnd_created": bool(hwnd),
                "visible_window_shown": False,
                "affinity_before": hex(aff_before.value),
                "set_0x11_ok": ok_set,
                "set_0x11_last_error": err_set,
                "readback_after_0x11": hex(aff_after.value),
                "reset_to_0x0_ok": ok_reset,
                "readback_after_reset": hex(aff_reset.value),
            }
        finally:
            if hwnd:
                user32.DestroyWindow(hwnd)
            user32.UnregisterClassW(cls_name, hinst)
    return results


def bench_mss(n_frames: int = 40) -> tuple[dict, np.ndarray]:
    import mss
    with mss.mss() as sct:
        mon = sct.monitors[1]
        for _ in range(3):
            np.asarray(sct.grab(mon))
        lats = []
        t_cpu0 = time.process_time()
        t_w0 = time.perf_counter()
        last = None
        for _ in range(n_frames):
            t0 = time.perf_counter()
            raw = sct.grab(mon)
            arr = np.asarray(raw)
            lats.append((time.perf_counter() - t0) * 1000.0)
            last = arr
        t_w1 = time.perf_counter()
        t_cpu1 = time.process_time()
    return summarize(lats, t_cpu1 - t_cpu0, t_w1 - t_w0, last.shape, {
        "monitor": mon,
        "mean_pixel_val": round(float(last[:, :, :3].mean()), 2),
        "is_all_black": bool(last[:, :, :3].max() == 0),
    }), last.copy()


def bench_bitblt(width: int, height: int, rop: int, label: str, n_frames: int = 40, copy: bool = True) -> tuple[dict, np.ndarray]:
    cap = ReusableBitBltCapturer(width, height, rop=rop)
    try:
        for _ in range(3):
            cap.grab(copy=copy)
        lats = []
        t_cpu0 = time.process_time()
        t_w0 = time.perf_counter()
        last = None
        for _ in range(n_frames):
            t0 = time.perf_counter()
            last = cap.grab(copy=copy)
            lats.append((time.perf_counter() - t0) * 1000.0)
        t_w1 = time.perf_counter()
        t_cpu1 = time.process_time()
        return summarize(lats, t_cpu1 - t_cpu0, t_w1 - t_w0, last.shape, {
            "copy": copy,
            "label": label,
            "mean_pixel_val": round(float(last[:, :, :3].mean()), 2),
            "is_all_black": bool(last[:, :, :3].max() == 0),
        }), last.copy()
    finally:
        cap.close()


def bench_printwindow_desktop(w: int, h: int, n_frames: int = 10) -> dict:
    hwnd = user32.GetDesktopWindow()
    hdc_screen = user32.GetDC(0)
    hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
    bmi = BITMAPINFO()
    bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bmi.bmiHeader.biWidth = w
    bmi.bmiHeader.biHeight = -h
    bmi.bmiHeader.biPlanes = 1
    bmi.bmiHeader.biBitCount = 32
    bmi.bmiHeader.biCompression = BI_RGB
    bits_ptr = ctypes.c_void_p()
    hbmp = gdi32.CreateDIBSection(hdc_mem, ctypes.byref(bmi), DIB_RGB_COLORS, ctypes.byref(bits_ptr), None, 0)
    old = gdi32.SelectObject(hdc_mem, hbmp)
    buf = (ctypes.c_ubyte * (w * h * 4)).from_address(bits_ptr.value)
    view = np.ctypeslib.as_array(buf).reshape((h, w, 4))
    try:
        lats = []
        ok_count = 0
        t_cpu0 = time.process_time()
        t_w0 = time.perf_counter()
        for _ in range(n_frames):
            t0 = time.perf_counter()
            ok = user32.PrintWindow(hwnd, hdc_mem, PW_RENDERFULLCONTENT)
            lats.append((time.perf_counter() - t0) * 1000.0)
            if ok:
                ok_count += 1
        t_w1 = time.perf_counter()
        t_cpu1 = time.process_time()
        return summarize(lats, t_cpu1 - t_cpu0, t_w1 - t_w0, view.shape, {
            "ok_count": ok_count,
            "mean_pixel_val": round(float(view[:, :, :3].mean()), 2),
            "is_all_black": bool(view[:, :, :3].max() == 0),
        })
    finally:
        gdi32.SelectObject(hdc_mem, old)
        gdi32.DeleteObject(hbmp)
        gdi32.DeleteDC(hdc_mem)
        user32.ReleaseDC(0, hdc_screen)


def bench_dxgi_lib(lib_name: str, n_frames: int = 40) -> dict:
    try:
        mod = __import__(lib_name)
    except Exception as e:
        return {"available": False, "error": str(e)}

    info = {
        "available": True,
        "device_info": mod.device_info() if hasattr(mod, "device_info") else "",
        "output_info": mod.output_info() if hasattr(mod, "output_info") else "",
    }
    cam = None
    try:
        t0 = time.perf_counter()
        cam = mod.create(output_color="BGRA")
        info["init_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)

        # 1) Single-shot grab() behavior (note: DXGI returns None when desktop unchanged)
        none_count = 0
        non_none_lats = []
        all_lats = []
        last_frame = None
        for _ in range(15):
            ts = time.perf_counter()
            f = cam.grab()
            dt = (time.perf_counter() - ts) * 1000.0
            all_lats.append(dt)
            if f is None:
                none_count += 1
            else:
                non_none_lats.append(dt)
                last_frame = f
            time.sleep(0.01)

        info["single_shot_grab_15"] = {
            "none_count": none_count,
            "got_frames": len(non_none_lats),
            "all_mean_ms": round(statistics.mean(all_lats), 3),
            "frame_mean_ms": round(statistics.mean(non_none_lats), 3) if non_none_lats else None,
            "is_all_black": bool(last_frame is not None and last_frame[:, :, :3].max() == 0),
            "mean_pixel_val": round(float(last_frame[:, :, :3].mean()), 2) if last_frame is not None else None,
            "shape": list(last_frame.shape) if last_frame is not None else None,
        }

        # 2) Continuous video_mode=True @ 30fps (gentle on hybrid GPU) + get_latest_frame()
        cam.start(target_fps=30, video_mode=True)
        time.sleep(0.15)
        lats = []
        t_cpu0 = time.process_time()
        t_w0 = time.perf_counter()
        last = None
        for _ in range(n_frames):
            ts = time.perf_counter()
            f = cam.get_latest_frame()
            lats.append((time.perf_counter() - ts) * 1000.0)
            last = f
        t_w1 = time.perf_counter()
        t_cpu1 = time.process_time()
        cam.stop()
        info["video_mode_30fps_get_latest"] = summarize(
            lats, t_cpu1 - t_cpu0, t_w1 - t_w0, last.shape,
            {
                "is_all_black": bool(last[:, :, :3].max() == 0),
                "mean_pixel_val": round(float(last[:, :, :3].mean()), 2),
            },
        )
        return info
    except Exception as e:
        info["error"] = f"{type(e).__name__}: {e}"
        return info
    finally:
        if cam is not None:
            try:
                if getattr(cam, "is_capturing", False):
                    cam.stop()
                cam.release()
            except Exception:
                pass


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--live-interactive", action="store_true", help="Also pop up a visible test window to verify pixel exclusion (do NOT run while user is using desktop)")
    args = parser.parse_args()

    w = user32.GetSystemMetrics(0)
    h = user32.GetSystemMetrics(1)
    print(f"Native screen (PMv2): {w}x{h} (read-only non-intrusive mode)")

    out: dict = {"screen": {"width": w, "height": h}, "mode": "live-interactive" if args.live_interactive else "non-intrusive-readonly"}

    print("1) Benchmarking mss (read-only)...")
    out["mss"], sample_frame = bench_mss(n_frames=40)
    print("  mss:", out["mss"])

    print("2) Benchmarking ctypes BitBlt (SRCCOPY, copy=True)...")
    out["bitblt_srccopy_copy"], _ = bench_bitblt(w, h, SRCCOPY, "SRCCOPY_copy", n_frames=40, copy=True)
    print("  bitblt_srccopy_copy:", out["bitblt_srccopy_copy"])

    print("3) Benchmarking ctypes BitBlt (SRCCOPY, zero-copy view)...")
    out["bitblt_srccopy_view"], _ = bench_bitblt(w, h, SRCCOPY, "SRCCOPY_view", n_frames=40, copy=False)
    print("  bitblt_srccopy_view:", out["bitblt_srccopy_view"])

    print("4) Benchmarking ctypes BitBlt (SRCCOPY|CAPTUREBLT, copy=True)...")
    out["bitblt_captureblt_copy"], _ = bench_bitblt(w, h, SRCCOPY | CAPTUREBLT, "CAPTUREBLT_copy", n_frames=40, copy=True)
    print("  bitblt_captureblt_copy:", out["bitblt_captureblt_copy"])

    print("5) Benchmarking PrintWindow(GetDesktopWindow())...")
    out["printwindow_desktop"] = bench_printwindow_desktop(w, h, n_frames=10)
    print("  printwindow_desktop:", out["printwindow_desktop"])

    for lib in ("bettercam", "dxcam"):
        print(f"6) Benchmarking DXGI ({lib}, read-only)...")
        res = bench_dxgi_lib(lib, n_frames=40)
        out[f"dxgi_{lib}"] = res
        print(f"  dxgi_{lib}:", {k: v for k, v in res.items() if k not in ("device_info", "output_info")})
        if res.get("device_info"):
            print(f"  [{lib} device_info]:\n{res['device_info'].strip()}")
        if res.get("output_info"):
            print(f"  [{lib} output_info]:\n{res['output_info'].strip()}")

    print("7) Verifying WDA_EXCLUDEFROMCAPTURE (0x11) API on hidden HWNDs (zero visible UI)...")
    out["wda_api_hidden"] = verify_wda_api_hidden()
    print("  wda_api_hidden:", json.dumps(out["wda_api_hidden"], indent=2))

    # Save one captured frame in memory -> scratch npy for pure-memory collage/encode benchmark
    frame_path = Path(__file__).parent / "_sample_frame_bgra.npy"
    np.save(frame_path, sample_frame)

    out_path = Path(__file__).parent / "02_capture_results.json"
    out_path.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(f"Saved results to {out_path}")


if __name__ == "__main__":
    main()
