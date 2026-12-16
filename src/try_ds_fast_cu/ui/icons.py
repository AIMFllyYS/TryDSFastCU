"""Inline SVG icon library (`ui/icons.py`) — replaces every emoji / pictograph in the GUI.

- 24x24 stroke icons (Lucide-style geometry, ISC-compatible hand-written paths) kept as
  plain strings: zero asset files, works identically in dev, offscreen tests and PyInstaller.
- Rendered through `QSvgRenderer` at 2x device pixel ratio so they stay crisp on HiDPI.
- Colours are injected at render time, so icons follow the active theme tokens.

Public helpers:
    svg_icon(name, color, size)          -> QIcon (single state)
    state_icon(name, off, on, size)      -> QIcon (Off/On states for checkable buttons)
    icon_pixmap(name, color, size)       -> QPixmap (for QLabel / painters)
    paint_icon(painter, name, rect, col) -> draw straight into a QPainter
    set_button_icon(btn, name, color)    -> convenience for QAbstractButton
"""

from __future__ import annotations

from functools import lru_cache

from PySide6.QtCore import QByteArray, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QAbstractButton

_DPR = 2  # render scale; crisp on 100%–200% displays

# name -> inner SVG markup. Stroke-based unless a shape carries its own fill attribute.
_PATHS: dict[str, str] = {
    # --- audio / voice ---
    "volume": '<path d="M11 5 6 9H2v6h4l5 4V5z"/><path d="M15.5 8.5a5 5 0 0 1 0 7"/><path d="M19 5a9 9 0 0 1 0 14"/>',
    "volume-off": '<path d="M11 5 6 9H2v6h4l5 4V5z"/><path d="m22 9-6 6"/><path d="m16 9 6 6"/>',
    "mic": '<rect x="9" y="2" width="6" height="12" rx="3"/><path d="M5 11a7 7 0 0 0 14 0"/><path d="M12 18v4"/>',
    "mic-off": '<path d="m2 2 20 20"/><path d="M9 9v2a3 3 0 0 0 5.1 2.1"/><path d="M15 9.3V5a3 3 0 0 0-5.7-1.3"/><path d="M5 11a7 7 0 0 0 11.4 5.4"/><path d="M19 11a7 7 0 0 1-.6 2.8"/><path d="M12 18v4"/>',
    "keyboard": '<rect x="2" y="6" width="20" height="12" rx="2"/><path d="M6 10h.01M10 10h.01M14 10h.01M18 10h.01M7 14h10"/>',
    "send": '<path d="m22 2-7 20-4-9-9-4z"/><path d="M22 2 11 13"/>',
    # --- transport / control ---
    "pause": '<rect x="6" y="4" width="4" height="16" rx="1"/><rect x="14" y="4" width="4" height="16" rx="1"/>',
    "play": '<path d="M7 4.5v15a1 1 0 0 0 1.5.9l12-7.5a1 1 0 0 0 0-1.8l-12-7.5A1 1 0 0 0 7 4.5z"/>',
    "stop": '<rect x="5" y="5" width="14" height="14" rx="3"/>',
    "power": '<path d="M12 2v10"/><path d="M18.4 6.6a9 9 0 1 1-12.8 0"/>',
    "log-out": '<path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/><path d="m16 17 5-5-5-5"/><path d="M21 12H9"/>',
    "refresh": '<path d="M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/><path d="M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16"/><path d="M8 16H3v5"/>',
    "reset": '<path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/>',
    # --- status / semantic ---
    "check": '<path d="M20 6 9 17l-5-5"/>',
    "x": '<path d="M18 6 6 18"/><path d="m6 6 12 12"/>',
    "x-circle": '<circle cx="12" cy="12" r="10"/><path d="m15 9-6 6"/><path d="m9 9 6 6"/>',
    "check-circle": '<circle cx="12" cy="12" r="10"/><path d="m9 12 2 2 4-4"/>',
    "alert": '<path d="m21.7 18-8-14a2 2 0 0 0-3.4 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.7-3z"/><path d="M12 9v4"/><path d="M12 17h.01"/>',
    "info": '<circle cx="12" cy="12" r="10"/><path d="M12 16v-4"/><path d="M12 8h.01"/>',
    "shield": '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/>',
    "shield-check": '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/><path d="m9 12 2 2 4-4"/>',
    "zap": '<path d="M13 2 3 14h9l-1 8 10-12h-9l1-8z"/>',
    "sparkles": '<path d="M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9z"/><path d="M19 3v4"/><path d="M17 5h4"/><path d="M5 17v4"/><path d="M3 19h4"/>',
    "hand": '<path d="M18 11V6a2 2 0 0 0-4 0v5"/><path d="M14 10V4a2 2 0 0 0-4 0v6"/><path d="M10 10.5V6a2 2 0 0 0-4 0v8"/><path d="M18 8a2 2 0 1 1 4 0v6a8 8 0 0 1-8 8h-2c-2.8 0-4.5-.9-5.9-2.4L3.4 16a2 2 0 0 1 3.2-2.4L8 15"/>',
    "blank": '',
    "dot": '<circle cx="12" cy="12" r="5" fill="{c}" stroke="none"/>',
    "eye": '<path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>',
    "eye-off": '<path d="M9.9 4.2A10 10 0 0 1 12 5c6.4 0 10 7 10 7a17 17 0 0 1-2.2 3.2"/><path d="M6.6 6.6A16.6 16.6 0 0 0 2 12s3.6 7 10 7a9.7 9.7 0 0 0 5.4-1.6"/><path d="M14.1 14.1A3 3 0 0 1 9.9 9.9"/><path d="m2 2 20 20"/>',
    # --- navigation / sections ---
    "sliders": '<path d="M21 4h-7"/><path d="M10 4H3"/><path d="M21 12h-9"/><path d="M8 12H3"/><path d="M21 20h-5"/><path d="M12 20H3"/><path d="M14 2v4"/><path d="M8 10v4"/><path d="M16 18v4"/>',
    "activity": '<path d="M22 12h-4l-3 9L9 3l-3 9H2"/>',
    "history": '<path d="M3 12a9 9 0 1 0 3-6.7L3 8"/><path d="M3 3v5h5"/><path d="M12 7v5l4 2"/>',
    "list": '<path d="M3 6h.01M3 12h.01M3 18h.01"/><path d="M8 6h13M8 12h13M8 18h13"/>',
    "palette": '<circle cx="13.5" cy="6.5" r=".6"/><circle cx="17.5" cy="10.5" r=".6"/><circle cx="8.5" cy="7.5" r=".6"/><circle cx="6.5" cy="12.5" r=".6"/><path d="M12 2C6.5 2 2 6.5 2 12s4.5 10 10 10c.9 0 1.6-.7 1.6-1.6 0-.4-.2-.8-.4-1.1-.3-.3-.4-.7-.4-1.1 0-.9.7-1.6 1.6-1.6H16c3.3 0 6-2.7 6-6 0-4.9-4.5-9-10-9z"/>',
    "monitor": '<rect x="2" y="3" width="20" height="14" rx="2"/><path d="M8 21h8"/><path d="M12 17v4"/>',
    "image": '<rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="9" cy="9" r="2"/><path d="m21 15-3.1-3.1a2 2 0 0 0-2.8 0L6 21"/>',
    "key": '<circle cx="7.5" cy="15.5" r="5.5"/><path d="m21 2-9.6 9.6"/><path d="m15.5 7.5 3 3L22 7l-3-3"/>',
    "folder": '<path d="M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.7-.9l-.8-1.2A2 2 0 0 0 7.9 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2z"/>',
    "save": '<path d="M15.2 3a2 2 0 0 1 1.4.6l3.8 3.8a2 2 0 0 1 .6 1.4V19a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2z"/><path d="M17 21v-7a1 1 0 0 0-1-1H8a1 1 0 0 0-1 1v7"/><path d="M7 3v4a1 1 0 0 0 1 1h7"/>',
    "flask": '<path d="M10 2v7.5L4.5 19a2 2 0 0 0 1.8 3h11.4a2 2 0 0 0 1.8-3L14 9.5V2"/><path d="M8.5 2h7"/><path d="M7 16h10"/>',
    "hard-drive": '<path d="M22 12H2"/><path d="M5.45 5.11 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.45-6.89A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z"/><path d="M6 16h.01M10 16h.01"/>',
    "command": '<path d="M15 6v12a3 3 0 1 0 3-3H6a3 3 0 1 0 3 3V6a3 3 0 1 0-3 3h12a3 3 0 1 0-3-3"/>',
    "mouse-pointer": '<path d="m4 4 7.1 16.6a.5.5 0 0 0 .9-.1l2.4-6.6a.5.5 0 0 1 .3-.3l6.6-2.4a.5.5 0 0 0 .1-.9z"/>',
    "image-stack": '<rect x="3" y="3" width="14" height="14" rx="2"/><path d="M7 21h12a2 2 0 0 0 2-2V7"/><path d="m3 14 3.5-3.5a1.5 1.5 0 0 1 2 0L13 15"/>',
    "plus": '<path d="M12 5v14"/><path d="M5 12h14"/>',
    "minus": '<path d="M5 12h14"/>',
    "chevron-down": '<path d="m6 9 6 6 6-6"/>',
    "chevron-up": '<path d="m18 15-6-6-6 6"/>',
    "chevron-right": '<path d="m9 18 6-6-6-6"/>',
    "grip": '<path d="M9 5h.01M15 5h.01M9 12h.01M15 12h.01M9 19h.01M15 19h.01"/>',
    "panel": '<rect x="3" y="3" width="18" height="18" rx="2"/><path d="M3 9h18"/>',
    "bug": '<path d="m8 2 1.88 1.88"/><path d="M14.12 3.88 16 2"/><path d="M9 7.13v-1a3 3 0 1 1 6 0v1"/><path d="M12 20c-3.3 0-6-2.7-6-6v-3a4 4 0 0 1 4-4h4a4 4 0 0 1 4 4v3c0 3.3-2.7 6-6 6z"/><path d="M12 20v-9"/><path d="M6.53 9C4.6 8.8 3 7.1 3 5"/><path d="M6 13H2"/><path d="M3 21c0-2.1 1.7-3.9 3.8-4"/><path d="M20.97 5c0 2.1-1.6 3.8-3.5 4"/><path d="M22 13h-4"/><path d="M17.2 17c2.1.1 3.8 1.9 3.8 4"/>',
    "crosshair": '<circle cx="12" cy="12" r="9"/><path d="M22 12h-4"/><path d="M6 12H2"/><path d="M12 6V2"/><path d="M12 22v-4"/>',
    "help": '<circle cx="12" cy="12" r="10"/><path d="M9.1 9a3 3 0 0 1 5.8 1c0 2-3 3-3 3"/><path d="M12 17h.01"/>',
}

ICON_NAMES: tuple[str, ...] = tuple(sorted(_PATHS))


def has_icon(name: str) -> bool:
    return name in _PATHS


def svg_markup(name: str, color: str = "#000000", stroke: float = 1.9) -> str:
    """Return a complete standalone SVG document for `name` tinted with `color`."""
    body = _PATHS.get(name, _PATHS["dot"]).replace("{c}", color)
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
        f'stroke="{color}" stroke-width="{stroke}" stroke-linecap="round" stroke-linejoin="round">'
        f"{body}</svg>"
    )


@lru_cache(maxsize=1024)
def _render(name: str, color: str, size: int, stroke: float) -> QPixmap:
    px_size = max(8, int(size)) * _DPR
    renderer = QSvgRenderer(QByteArray(svg_markup(name, color, stroke).encode("utf-8")))
    img = QImage(px_size, px_size, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    try:
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        renderer.render(p, QRectF(0.0, 0.0, float(px_size), float(px_size)))
    finally:
        p.end()
    pm = QPixmap.fromImage(img)
    pm.setDevicePixelRatio(float(_DPR))
    return pm


def _norm(color: str | QColor) -> str:
    if isinstance(color, QColor):
        return color.name(QColor.NameFormat.HexRgb)
    c = QColor(color)
    return c.name(QColor.NameFormat.HexRgb) if c.isValid() else "#64748B"


def icon_pixmap(name: str, color: str | QColor = "#64748B", size: int = 18, stroke: float = 1.9) -> QPixmap:
    return _render(name, _norm(color), int(size), float(stroke))


def svg_icon(name: str, color: str | QColor = "#64748B", size: int = 18, stroke: float = 1.9) -> QIcon:
    icon = QIcon()
    icon.addPixmap(icon_pixmap(name, color, size, stroke), QIcon.Mode.Normal, QIcon.State.Off)
    icon.addPixmap(icon_pixmap(name, color, size, stroke), QIcon.Mode.Normal, QIcon.State.On)
    # Disabled: same glyph at low alpha via a faded copy.
    faded = QPixmap(icon_pixmap(name, color, size, stroke))
    p = QPainter(faded)
    p.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
    p.fillRect(faded.rect(), QColor(0, 0, 0, 100))
    p.end()
    icon.addPixmap(faded, QIcon.Mode.Disabled, QIcon.State.Off)
    icon.addPixmap(faded, QIcon.Mode.Disabled, QIcon.State.On)
    return icon


def state_icon(
    name: str,
    off_color: str | QColor,
    on_color: str | QColor,
    size: int = 18,
    stroke: float = 1.9,
    *,
    on_name: str | None = None,
) -> QIcon:
    """Icon whose glyph/colour switches automatically with a checkable button's state."""
    icon = QIcon()
    icon.addPixmap(icon_pixmap(name, off_color, size, stroke), QIcon.Mode.Normal, QIcon.State.Off)
    icon.addPixmap(icon_pixmap(on_name or name, on_color, size, stroke), QIcon.Mode.Normal, QIcon.State.On)
    icon.addPixmap(icon_pixmap(name, off_color, size, stroke), QIcon.Mode.Active, QIcon.State.Off)
    icon.addPixmap(icon_pixmap(on_name or name, on_color, size, stroke), QIcon.Mode.Active, QIcon.State.On)
    return icon


def set_button_icon(
    btn: QAbstractButton,
    name: str,
    color: str | QColor,
    size: int = 16,
    *,
    on_color: str | QColor | None = None,
    on_name: str | None = None,
    stroke: float = 1.9,
) -> None:
    if on_color is not None or on_name is not None:
        btn.setIcon(state_icon(name, color, on_color or color, size, stroke, on_name=on_name))
    else:
        btn.setIcon(svg_icon(name, color, size, stroke))
    btn.setIconSize(QSize(size, size))


def paint_icon(
    painter: QPainter,
    name: str,
    rect: QRectF,
    color: str | QColor,
    *,
    stroke: float = 1.9,
) -> None:
    """Draw icon centred in `rect` (uses the rect's shorter side as pixel size)."""
    side = int(round(min(rect.width(), rect.height())))
    pm = icon_pixmap(name, color, side, stroke)
    x = rect.x() + (rect.width() - side) / 2.0
    y = rect.y() + (rect.height() - side) / 2.0
    painter.drawPixmap(int(round(x)), int(round(y)), pm)
