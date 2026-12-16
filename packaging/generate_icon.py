"""Generate multi-resolution Windows `packaging/app.ico` (16..256 px) using PySide6-Essentials.

Runs 100% headless (`QT_QPA_PLATFORM=offscreen`) with zero Pillow dependency by rendering each
resolution with `QPainter` to PNG bytes and packing a standard Windows ICO container.
"""

from __future__ import annotations

import os
import struct
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QBuffer, QIODevice, QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QGuiApplication,
    QImage,
    QLinearGradient,
    QPainter,
    QPen,
    QPolygonF,
    QRadialGradient,
)

ICON_SIZES: tuple[int, ...] = (16, 24, 32, 48, 64, 128, 256)
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def render_icon_image(size: int) -> QImage:
    """Render the dark obsidian + glowing cyan lightning-cursor emblem at `size x size`."""
    img = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)

    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    s = float(size)
    margin = max(1.0, s * 0.055)
    radius = s * 0.22
    bg_rect = QRectF(margin, margin, s - 2.0 * margin, s - 2.0 * margin)

    # 1) Dark obsidian rounded tile
    bg_grad = QLinearGradient(0.0, margin, s, s - margin)
    bg_grad.setColorAt(0.0, QColor("#141D2B"))
    bg_grad.setColorAt(0.55, QColor("#0D1117"))
    bg_grad.setColorAt(1.0, QColor("#070B10"))
    p.setBrush(bg_grad)
    p.setPen(Qt.PenStyle.NoPen)
    p.drawRoundedRect(bg_rect, radius, radius)

    # 2) Subtle inner cyan radial glow
    glow = QRadialGradient(QPointF(s * 0.42, s * 0.42), s * 0.48)
    glow.setColorAt(0.0, QColor(34, 211, 238, 64))
    glow.setColorAt(0.55, QColor(31, 111, 235, 24))
    glow.setColorAt(1.0, QColor(13, 17, 23, 0))
    p.setBrush(glow)
    p.drawRoundedRect(bg_rect, radius, radius)

    # 3) Glowing border (#1F6FEB -> #22D3EE)
    border_grad = QLinearGradient(margin, margin, s - margin, s - margin)
    border_grad.setColorAt(0.0, QColor("#22D3EE"))
    border_grad.setColorAt(0.5, QColor("#1F6FEB"))
    border_grad.setColorAt(1.0, QColor("#10B981"))
    border_w = max(1.0, s * 0.045)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(border_grad, border_w))
    inset = margin + border_w * 0.5
    p.drawRoundedRect(
        QRectF(inset, inset, s - 2.0 * inset, s - 2.0 * inset),
        max(2.0, radius - border_w * 0.4),
        max(2.0, radius - border_w * 0.4),
    )

    # 4) Cyan-to-emerald speed lightning bolt (left-center)
    bolt = QPolygonF(
        [
            QPointF(s * 0.49, s * 0.17),
            QPointF(s * 0.25, s * 0.53),
            QPointF(s * 0.42, s * 0.53),
            QPointF(s * 0.34, s * 0.83),
            QPointF(s * 0.62, s * 0.44),
            QPointF(s * 0.45, s * 0.44),
        ]
    )
    bolt_grad = QLinearGradient(s * 0.25, s * 0.17, s * 0.62, s * 0.83)
    bolt_grad.setColorAt(0.0, QColor("#22D3EE"))
    bolt_grad.setColorAt(1.0, QColor("#10B981"))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(bolt_grad)
    p.drawPolygon(bolt)

    # 5) Sleek pointer cursor arrow (bottom-right accent)
    cursor_poly = QPolygonF(
        [
            QPointF(s * 0.54, s * 0.50),
            QPointF(s * 0.54, s * 0.82),
            QPointF(s * 0.63, s * 0.73),
            QPointF(s * 0.71, s * 0.84),
            QPointF(s * 0.77, s * 0.80),
            QPointF(s * 0.69, s * 0.69),
            QPointF(s * 0.81, s * 0.67),
        ]
    )
    p.setBrush(QColor("#F8FAFC"))
    p.setPen(QPen(QColor("#0D1117"), max(0.8, s * 0.025), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    p.drawPolygon(cursor_poly)

    p.end()
    return img


def image_to_png_bytes(img: QImage) -> bytes:
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    ok = img.save(buf, "PNG")
    if not ok:
        raise RuntimeError("Failed to encode QImage to PNG bytes.")
    data = bytes(buf.data().data())
    buf.close()
    if not data.startswith(PNG_SIGNATURE):
        raise RuntimeError("Encoded frame is missing PNG signature.")
    return data


def pack_ico(frames: list[tuple[int, bytes]]) -> bytes:
    """Pack `(size, png_bytes)` frames into a valid Windows ICO binary."""
    count = len(frames)
    header = struct.pack("<HHH", 0, 1, count)
    entries = bytearray()
    payload = bytearray()
    offset = 6 + 16 * count
    for size, png_data in frames:
        dim_byte = 0 if size >= 256 else size
        entries.extend(
            struct.pack(
                "<BBBBHHII",
                dim_byte,  # width (0 means 256)
                dim_byte,  # height (0 means 256)
                0,  # color palette count
                0,  # reserved
                1,  # color planes
                32,  # bits per pixel
                len(png_data),
                offset,
            )
        )
        payload.extend(png_data)
        offset += len(png_data)
    return header + bytes(entries) + bytes(payload)


def verify_ico(path: Path, expected_sizes: tuple[int, ...] = ICON_SIZES) -> list[int]:
    """Validate ICO header, directory entries, and embedded PNG signatures."""
    data = path.read_bytes()
    if len(data) < 6:
        raise ValueError("ICO file too small.")
    reserved, ico_type, count = struct.unpack_from("<HHH", data, 0)
    if (reserved, ico_type) != (0, 1):
        raise ValueError(f"Invalid ICO header: reserved={reserved}, type={ico_type}")
    if count != len(expected_sizes):
        raise ValueError(f"Expected {len(expected_sizes)} icon frames, found {count}")

    parsed_sizes: list[int] = []
    for i in range(count):
        w, h, _, _, planes, bpp, size_bytes, offset = struct.unpack_from("<BBBBHHII", data, 6 + i * 16)
        width = 256 if w == 0 else w
        height = 256 if h == 0 else h
        if width != height or planes != 1 or bpp != 32:
            raise ValueError(f"Unexpected entry {i}: {width}x{height} planes={planes} bpp={bpp}")
        chunk = data[offset : offset + size_bytes]
        if len(chunk) != size_bytes or not chunk.startswith(PNG_SIGNATURE):
            raise ValueError(f"Corrupt PNG frame at index {i} (size={width})")
        parsed_sizes.append(width)

    if tuple(parsed_sizes) != expected_sizes:
        raise ValueError(f"Icon sizes mismatch: got {parsed_sizes}, expected {list(expected_sizes)}")
    return parsed_sizes


def generate_app_ico(out_path: Path | None = None) -> Path:
    target = out_path if out_path is not None else (Path(__file__).resolve().parent / "app.ico")
    app = QGuiApplication.instance()
    owns_app = app is None
    if owns_app:
        app = QGuiApplication(sys.argv[:1])

    frames: list[tuple[int, bytes]] = []
    for sz in ICON_SIZES:
        img = render_icon_image(sz)
        frames.append((sz, image_to_png_bytes(img)))

    ico_bytes = pack_ico(frames)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(ico_bytes)
    verified = verify_ico(target)
    print(f"Generated valid ICO: {target} ({len(ico_bytes) / 1024.0:.1f} KB, sizes={verified})")
    return target


if __name__ == "__main__":
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    generate_app_ico(out)
