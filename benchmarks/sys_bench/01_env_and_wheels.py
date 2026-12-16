"""01_env_and_wheels.py — Machine audit & prebuilt binary wheel matrix via `uv pip compile --no-build`."""
from __future__ import annotations

import json
import platform
import subprocess
import sys
import time
from pathlib import Path

PACKAGES = [
    "PySide6",
    "PySide6-Essentials",
    "PyQt6",
    "mss",
    "dxcam",
    "bettercam",
    "Pillow",
    "numpy",
    "opencv-python-headless",
    "sounddevice",
    "webrtcvad-wheels",
    "webrtcvad",
    "silero-vad",
    "onnxruntime",
    "httpx[http2]",
    "pyperclip",
    "pynput",
    "keyboard",
    "av",
    "soundfile",
    "pydantic",
]

PY_VERSIONS = ["3.12", "3.13", "3.14"]


def check_wheel(pkg: str, py_ver: str) -> dict:
    t0 = time.perf_counter()
    cmd = [
        "uv",
        "pip",
        "compile",
        "-",
        "--python-version",
        py_ver,
        "--python-platform",
        "x86_64-pc-windows-msvc",
        "--no-build",
        "--no-python-downloads",
        "--quiet",
    ]
    try:
        proc = subprocess.run(
            cmd,
            input=f"{pkg}\n",
            text=True,
            capture_output=True,
            timeout=25,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "version": None, "deps": 0, "ms": 25000.0, "err": "TIMEOUT"}
    dt_ms = (time.perf_counter() - t0) * 1000
    if proc.returncode == 0:
        # Extract resolved version for the requested package
        base = pkg.split("[")[0].lower().replace("_", "-")
        resolved = ""
        dep_count = 0
        for line in proc.stdout.splitlines():
            line = line.strip()
            if not line or line.startswith("#") or line.startswith("-"):
                continue
            dep_count += 1
            if "==" in line:
                name, ver = line.split("==", 1)
                if name.lower().replace("_", "-") == base:
                    resolved = ver
        return {
            "ok": True,
            "version": resolved or "ok",
            "deps": dep_count,
            "ms": round(dt_ms, 1),
            "err": "",
        }
    else:
        err_lines = [l.strip() for l in proc.stderr.splitlines() if l.strip()]
        short_err = " | ".join(err_lines[-3:]) if err_lines else "failed"
        return {
            "ok": False,
            "version": None,
            "deps": 0,
            "ms": round(dt_ms, 1),
            "err": short_err[:240],
        }


def main() -> None:
    results: dict[str, dict[str, dict]] = {}
    for pkg in PACKAGES:
        results[pkg] = {}
        row = [f"{pkg:24s}"]
        for py in PY_VERSIONS:
            res = check_wheel(pkg, py)
            results[pkg][py] = res
            tag = f"OK ({res['version']})" if res["ok"] else "FAIL"
            row.append(f"{py}: {tag:22s}")
        print(" | ".join(row), flush=True)

    # Also test full recommended bundle resolution for 3.12, 3.13, 3.14
    bundles = {
        "core_stack": [
            "PySide6",
            "mss",
            "Pillow",
            "numpy",
            "opencv-python-headless",
            "sounddevice",
            "webrtcvad-wheels",
            "httpx[http2]",
            "pydantic",
        ],
        "core_plus_dxcam": [
            "PySide6",
            "mss",
            "dxcam",
            "Pillow",
            "numpy",
            "opencv-python-headless",
            "sounddevice",
            "webrtcvad-wheels",
            "httpx[http2]",
            "pydantic",
        ],
        "core_plus_av": [
            "PySide6",
            "mss",
            "Pillow",
            "numpy",
            "opencv-python-headless",
            "sounddevice",
            "webrtcvad-wheels",
            "httpx[http2]",
            "av",
            "pydantic",
        ],
    }
    bundle_results: dict[str, dict[str, dict]] = {}
    print("\n=== Full Bundle Resolution (--no-build) ===")
    for bname, pkgs in bundles.items():
        bundle_results[bname] = {}
        for py in PY_VERSIONS:
            t0 = time.perf_counter()
            proc = subprocess.run(
                [
                    "uv",
                    "pip",
                    "compile",
                    "-",
                    "--python-version",
                    py,
                    "--python-platform",
                    "x86_64-pc-windows-msvc",
                    "--no-build",
                    "--no-python-downloads",
                    "--quiet",
                ],
                input="\n".join(pkgs) + "\n",
                text=True,
                capture_output=True,
                timeout=60,
            )
            dt_ms = (time.perf_counter() - t0) * 1000
            err = " | ".join([l.strip() for l in proc.stderr.splitlines() if l.strip()][-3:])[:240]
            bundle_results[bname][py] = {
                "ok": proc.returncode == 0,
                "ms": round(dt_ms, 1),
                "err": "" if proc.returncode == 0 else err,
            }
            status = f"OK ({dt_ms:.0f}ms)" if proc.returncode == 0 else f"FAIL: {err[:100]}"
            print(f"{bname:18s} | py{py}: {status}", flush=True)

    out_path = Path(__file__).parent / "01_wheels_results.json"
    out_path.write_text(
        json.dumps(
            {
                "host_python": platform.python_version(),
                "packages": results,
                "bundles": bundle_results,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"\nSaved to {out_path}")


if __name__ == "__main__":
    main()
