"""Full Step-by-Step Call, Screenshot & Reasoning Trace Inspector (`TraceInspectorWindow`).

3-Pane Observability Studio:
- Top KPI Strip: Steps, Avg Fast TTFT, Avg 1st-Action ms, Avg ASR RTT, Live KV Cache Hit %, Total Tokens.
- Left Pane: Live chronological timeline grouped by `epoch_id` / `step_id` with kind filters.
- Center Pane: Zoomable image viewer with two tabs:
  1) "实际发送给 AI 的截图/拼图" (exact sent primary frame & optional burst collage)
  2) "1~9 宫格时间轴拼图" (local rolling 1..9 filmstrip)
- Right Pane: Tabbed detail inspector:
  1) "执行动作与结果"
  2) "后台 Verifier 思考链与裁决" (streaming `reasoning_content` + verdict card)
  3) "原始 JSON & Token 明细"
- Applies `WDA_EXCLUDEFROMCAPTURE (0x11)` when configured so users can keep it open
  side-by-side during Streaming Mode without confusing the vision model!
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPixmap, QResizeEvent, QShowEvent, QWheelEvent
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGraphicsPixmapItem,
    QGraphicsScene,
    QGraphicsView,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..core.config import AppConfig
from ..core.events import VerifierUpdateEvent
from ..core.models import SessionKPIs, ThemeId, TokenUsage, TraceEvent, VerifierVerdict
from .bridge import default_set_exclude_from_capture, is_offscreen_platform
from .dwm_glass import apply_dwm_glass, hex_to_rgb
from .icon import create_app_icon
from .icons import svg_icon
from .theme import (
    ThemeTokens,
    apply_theme,
    event_kind_visual,
    get_theme_tokens,
    make_mono_font,
    verdict_visual,
)
from .widgets import IosToggleSwitch


class ZoomableImageView(QWidget):
    """Smooth zoomable & pannable image viewport for sent frames and 1..9 filmstrips."""

    def __init__(self, empty_hint: str = "当前步骤暂无关联图像", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._empty_hint = empty_hint
        self._zoom_factor: float = 1.0
        self._has_pixmap: bool = False
        self._auto_fit: bool = True
        self._current_path: Path | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(6)

        # Mini zoom toolbar
        toolbar = QHBoxLayout()
        toolbar.setSpacing(6)

        self.meta_label = QLabel(empty_hint, self)
        self.meta_label.setProperty("role", "muted")
        toolbar.addWidget(self.meta_label, 1)

        zoom_icon_style = "padding: 0px; font-weight: 700; font-size: 14px; border-radius: 8px;"
        zoom_text_style = "padding: 2px 10px; font-size: 12px; border-radius: 8px;"

        self.zoom_out_btn = QPushButton("", self)
        self.zoom_out_btn.setIcon(svg_icon("minus", "#64748B", 14, 2.4))
        self.zoom_out_btn.setIconSize(QSize(14, 14))
        self.zoom_out_btn.setFixedSize(30, 26)
        self.zoom_out_btn.setStyleSheet(zoom_icon_style)
        self.zoom_out_btn.setToolTip("缩小图像")
        self.zoom_out_btn.clicked.connect(lambda: self.zoom_by(0.8))
        toolbar.addWidget(self.zoom_out_btn)

        self.zoom_in_btn = QPushButton("", self)
        self.zoom_in_btn.setIcon(svg_icon("plus", "#64748B", 14, 2.4))
        self.zoom_in_btn.setIconSize(QSize(14, 14))
        self.zoom_in_btn.setFixedSize(30, 26)
        self.zoom_in_btn.setStyleSheet(zoom_icon_style)
        self.zoom_in_btn.setToolTip("放大图像")
        self.zoom_in_btn.clicked.connect(lambda: self.zoom_by(1.25))
        toolbar.addWidget(self.zoom_in_btn)

        self.fit_btn = QPushButton("适应窗口", self)
        self.fit_btn.setFixedHeight(26)
        self.fit_btn.setStyleSheet(zoom_text_style)
        self.fit_btn.clicked.connect(self.fit_to_view)
        toolbar.addWidget(self.fit_btn)

        self.actual_btn = QPushButton("100%", self)
        self.actual_btn.setFixedHeight(26)
        self.actual_btn.setStyleSheet(zoom_text_style)
        self.actual_btn.clicked.connect(self.reset_zoom)
        toolbar.addWidget(self.actual_btn)

        layout.addLayout(toolbar)

        self._scene = QGraphicsScene(self)
        self._pixmap_item = QGraphicsPixmapItem()
        self._scene.addItem(self._pixmap_item)

        self._view = _WheelZoomGraphicsView(self._scene, self)
        self._view.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        self._view.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        self._view.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.apply_theme_tokens(get_theme_tokens(ThemeId.IOS_LIGHT_GLASS))
        self._view.wheel_zoomed.connect(self.zoom_by)
        self._view.resized.connect(self._refit_if_auto)
        layout.addWidget(self._view, 1)

    def apply_theme_tokens(self, tokens: ThemeTokens) -> None:
        self._view.setStyleSheet(
            f"background-color: {tokens.bg_input}; "
            f"border: 1px solid {tokens.border_subtle}; border-radius: 10px;"
        )
        self.zoom_out_btn.setIcon(svg_icon("minus", tokens.text_secondary, 14, 2.4))
        self.zoom_in_btn.setIcon(svg_icon("plus", tokens.text_secondary, 14, 2.4))

    @property
    def has_image(self) -> bool:
        return self._has_pixmap

    @property
    def current_path(self) -> Path | None:
        return self._current_path

    def clear_image(self, hint: str | None = None) -> None:
        self._pixmap_item.setPixmap(QPixmap())
        self._has_pixmap = False
        self._current_path = None
        self._scene.setSceneRect(0, 0, 10, 10)
        self.meta_label.setText(hint or self._empty_hint)

    def load_image_path(self, path: Path | str | None) -> bool:
        if not path:
            self.clear_image()
            return False
        p = Path(path)
        if not p.is_file():
            self.clear_image(f"图像文件不存在: {p.name}")
            return False
        pix = QPixmap(str(p))
        if pix.isNull():
            self.clear_image(f"无法解码图像: {p.name}")
            return False
        return self.set_pixmap(pix, path=p)

    def set_pixmap(self, pixmap: QPixmap, *, path: Path | None = None) -> bool:
        if pixmap.isNull():
            self.clear_image()
            return False
        self._pixmap_item.setPixmap(pixmap)
        self._scene.setSceneRect(pixmap.rect())
        self._has_pixmap = True
        self._auto_fit = True
        self._current_path = path
        size_txt = ""
        if path is not None and path.is_file():
            kb = path.stat().st_size / 1024.0
            size_txt = f" · {kb:.1f} KB · {path.name}"
        self.meta_label.setText(f"{pixmap.width()} × {pixmap.height()} px{size_txt}")
        self.fit_to_view()
        QTimer.singleShot(0, self._refit_if_auto)
        return True

    def _refit_if_auto(self) -> None:
        if self._has_pixmap and self._auto_fit:
            self.fit_to_view()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        QTimer.singleShot(0, self._refit_if_auto)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._refit_if_auto()

    def fit_to_view(self) -> None:
        if not self._has_pixmap:
            return
        self._auto_fit = True
        vp = self._view.viewport()
        if vp is not None and (vp.width() < 24 or vp.height() < 24):
            return
        self._view.resetTransform()
        self._view.fitInView(self._pixmap_item, Qt.AspectRatioMode.KeepAspectRatio)
        self._zoom_factor = 1.0

    def reset_zoom(self) -> None:
        if not self._has_pixmap:
            return
        self._auto_fit = False
        self._view.resetTransform()
        self._zoom_factor = 1.0

    def zoom_by(self, factor: float) -> None:
        if not self._has_pixmap:
            return
        self._auto_fit = False
        new_zoom = max(0.15, min(8.0, self._zoom_factor * factor))
        ratio = new_zoom / self._zoom_factor
        self._zoom_factor = new_zoom
        self._view.scale(ratio, ratio)


class _WheelZoomGraphicsView(QGraphicsView):
    wheel_zoomed = Signal(float)
    resized = Signal()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self.resized.emit()

    def wheelEvent(self, event: QWheelEvent) -> None:
        delta = event.angleDelta().y()
        if delta > 0:
            self.wheel_zoomed.emit(1.15)
        elif delta < 0:
            self.wheel_zoomed.emit(0.87)
        event.accept()


class _KpiCard(QFrame):
    def __init__(self, label: str, initial_value: str = "—", accent: str | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setProperty("kpi", True)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 6, 10, 6)
        lay.setSpacing(2)

        self.title_lbl = QLabel(label, self)
        self.title_lbl.setProperty("role", "kpiLabel")
        self.value_lbl = QLabel(initial_value, self)
        self.value_lbl.setProperty("role", "kpiValue")
        if accent:
            self.value_lbl.setStyleSheet(f"color: {accent};")
        lay.addWidget(self.title_lbl)
        lay.addWidget(self.value_lbl)

    def set_accent(self, hex_color: str) -> None:
        self.value_lbl.setStyleSheet(f"color: {hex_color};")

    def set_value(self, value: str, tooltip: str = "") -> None:
        self.value_lbl.setText(value)
        if tooltip:
            self.setToolTip(tooltip)


class TraceInspectorWindow(QMainWindow):
    """Side-by-side live & historical Trace, Vision Collage, and Verifier Inspector."""

    closed = Signal()

    def __init__(
        self,
        config: AppConfig | None = None,
        *,
        exclude_from_capture_fn: Callable[[int, bool], bool] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._config = config or AppConfig()
        self._tokens: ThemeTokens = get_theme_tokens(self._config.ui.theme_id)
        self._enable_acrylic: bool = bool(self._config.ui.enable_acrylic_blur)
        self._exclude_fn = exclude_from_capture_fn or default_set_exclude_from_capture
        self._exclude_from_capture = bool(self._config.ui.exclude_inspector_from_capture)

        self._session_dir: Path | None = None
        self._events: list[TraceEvent] = []
        self._kpis: SessionKPIs = SessionKPIs()
        self._fast_ttft_samples: list[float] = []
        self._first_action_samples: list[float] = []
        self._asr_rtt_samples: list[float] = []
        self._latest_filmstrip_path: Path | None = None
        self._active_filter: str = "all"
        self._showing_burst_collage: bool = False
        self._selected_event: TraceEvent | None = None

        self.setWindowTitle("Trace & Context Inspector — TryDeepSeekFastComputerUse")
        self.setWindowIcon(create_app_icon())
        self.resize(1240, 760)
        self.setMinimumSize(980, 620)

        self._build_ui()
        self.apply_theme_tokens(self._tokens, enable_acrylic=self._enable_acrylic)

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------
    @property
    def event_count(self) -> int:
        return len(self._events)

    @property
    def session_dir(self) -> Path | None:
        return self._session_dir

    @property
    def kpis(self) -> SessionKPIs:
        return self._kpis

    @property
    def tokens(self) -> ThemeTokens:
        return self._tokens

    def apply_theme_tokens(
        self,
        tokens: ThemeTokens | ThemeId | str,
        *,
        enable_acrylic: bool | None = None,
    ) -> None:
        t = tokens if isinstance(tokens, ThemeTokens) else get_theme_tokens(tokens)
        self._tokens = t
        if enable_acrylic is not None:
            self._enable_acrylic = bool(enable_acrylic)
        apply_theme(self, t)
        self.sent_image_view.apply_theme_tokens(t)
        self.filmstrip_view.apply_theme_tokens(t)
        self.exclude_capture_cb.apply_theme_tokens(t)
        self.follow_latest_cb.apply_theme_tokens(t)
        self.kpi_fast_ttft.set_accent(t.accent_primary)
        self.kpi_first_action.set_accent(t.accent_primary)
        self.kpi_asr_rtt.set_accent(t.accent_emerald)
        self.kpi_kv_hit.set_accent(t.accent_emerald)
        self.kpi_tokens.set_accent(t.accent_violet)
        self._rebuild_timeline()
        if not is_offscreen_platform():
            try:
                hwnd = int(self.winId())
                if hwnd:
                    apply_dwm_glass(
                        hwnd,
                        dark=t.is_dark,
                        enable_acrylic=self._enable_acrylic,
                        rounded=True,
                        border_rgb=t.dwm_border_rgb,
                        caption_rgb=hex_to_rgb(t.bg_canvas_mid),
                        text_rgb=hex_to_rgb(t.text_primary),
                    )
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Native Win32 Capture Exclusion
    # ------------------------------------------------------------------
    def set_exclude_from_capture(self, enabled: bool) -> bool:
        self._exclude_from_capture = bool(enabled)
        self.exclude_capture_cb.blockSignals(True)
        self.exclude_capture_cb.setChecked(self._exclude_from_capture)
        self.exclude_capture_cb.blockSignals(False)
        if is_offscreen_platform():
            return False
        try:
            hwnd = int(self.winId())
        except Exception:
            return False
        if not hwnd:
            return False
        return bool(self._exclude_fn(hwnd, self._exclude_from_capture))

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        if not is_offscreen_platform():
            try:
                hwnd = int(self.winId())
                if hwnd:
                    self._exclude_fn(hwnd, self._exclude_from_capture)
                    apply_dwm_glass(
                        hwnd,
                        dark=self._tokens.is_dark,
                        enable_acrylic=self._enable_acrylic,
                        rounded=True,
                        border_rgb=self._tokens.dwm_border_rgb,
                        caption_rgb=hex_to_rgb(self._tokens.bg_canvas_mid),
                        text_rgb=hex_to_rgb(self._tokens.text_primary),
                    )
            except Exception:
                pass

    def closeEvent(self, event: object) -> None:
        self.closed.emit()
        super().closeEvent(event)  # type: ignore[arg-type]

    # ------------------------------------------------------------------
    # UI Layout Construction
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        central = QWidget(self)
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(12, 10, 12, 12)
        root.setSpacing(10)

        # Header + Session Meta + Controls
        header = QHBoxLayout()
        header.setSpacing(10)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title_lbl = QLabel("上下文 & 调用链 Trace 检查器", self)
        title_lbl.setProperty("role", "title")
        self.session_subtitle = QLabel("实时会话监控模式 · 支持边运行边查看模型所见截图", self)
        self.session_subtitle.setProperty("role", "subtitle")
        title_col.addWidget(title_lbl)
        title_col.addWidget(self.session_subtitle)
        header.addLayout(title_col, 1)

        self.exclude_capture_cb = IosToggleSwitch(
            "防截屏隐身 (WDA 0x11)", self, tokens=self._tokens
        )
        self.exclude_capture_cb.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.exclude_capture_cb.setChecked(self._exclude_from_capture)
        self.exclude_capture_cb.setToolTip("开启后 AI 截屏不会看到本 Trace 窗口，可与流式模式并排打开")
        self.exclude_capture_cb.toggled.connect(self.set_exclude_from_capture)
        header.addWidget(self.exclude_capture_cb)

        self.follow_latest_cb = IosToggleSwitch("跟随最新", self, tokens=self._tokens)
        self.follow_latest_cb.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.follow_latest_cb.setChecked(True)
        header.addWidget(self.follow_latest_cb)

        self.clear_btn = QPushButton("清空视图", self)
        self.clear_btn.clicked.connect(self.clear_session)
        header.addWidget(self.clear_btn)

        root.addLayout(header)

        # Top KPI Strip (6 cards)
        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(8)
        t = self._tokens
        self.kpi_steps = _KpiCard("会话步数 / 动作", "0 turns · 0 act")
        self.kpi_fast_ttft = _KpiCard("平均 Fast TTFT", "— ms", t.accent_primary)
        self.kpi_first_action = _KpiCard("平均首动作延迟", "— ms", t.accent_primary)
        self.kpi_asr_rtt = _KpiCard("平均 ASR 延迟", "— ms", t.accent_emerald)
        self.kpi_kv_hit = _KpiCard("KV Cache 命中率", "0.0%", t.accent_emerald)
        self.kpi_tokens = _KpiCard("总 Token 消耗", "0", t.accent_violet)

        for card in (
            self.kpi_steps,
            self.kpi_fast_ttft,
            self.kpi_first_action,
            self.kpi_asr_rtt,
            self.kpi_kv_hit,
            self.kpi_tokens,
        ):
            kpi_row.addWidget(card, 1)
        root.addLayout(kpi_row)

        # 3-Pane Main Splitter
        self.splitter = QSplitter(Qt.Orientation.Horizontal, self)
        self.splitter.setChildrenCollapsible(False)

        # --- LEFT PANE: Chronological Timeline ---
        left_pane = QFrame(self)
        left_pane.setProperty("card", True)
        left_lay = QVBoxLayout(left_pane)
        left_lay.setContentsMargins(8, 8, 8, 8)
        left_lay.setSpacing(6)

        left_header = QLabel("调用时间轴 (按 Epoch / Step)", left_pane)
        left_header.setProperty("role", "section")
        left_lay.addWidget(left_header)

        filter_grid = QGridLayout()
        filter_grid.setContentsMargins(0, 0, 0, 0)
        filter_grid.setHorizontalSpacing(5)
        filter_grid.setVerticalSpacing(5)
        self._filter_buttons: dict[str, QPushButton] = {}
        filter_specs: tuple[tuple[str, str, int, int, int, str], ...] = (
            ("all", "全部", 0, 0, 1, "显示全部时间轴事件"),
            ("asr", "ASR", 0, 1, 1, "仅显示语音/文本指令与 ASR 识别"),
            ("fast", "Fast", 0, 2, 1, "仅显示 Fast-Track 极速推理"),
            ("action", "动作", 0, 3, 1, "仅显示动作执行与安全确认"),
            ("vision", "视觉", 1, 0, 1, "仅显示截屏与 1~9 拼图帧"),
            ("verifier", "核验", 1, 1, 1, "仅显示后台 Verifier 思考链与裁决"),
            ("thinking_tts", "思考/TTS", 1, 2, 2, "仅显示 AI 思考提炼与并发语音播报"),
        )
        for key, label, row, col, col_span, tip in filter_specs:
            btn = QPushButton(label, left_pane)
            btn.setProperty("pill", True)
            btn.setStyleSheet("padding: 4px 8px;")
            btn.setToolTip(tip)
            btn.setCheckable(True)
            btn.setChecked(key == "all")
            btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            btn.clicked.connect(lambda _checked=False, k=key: self.set_filter(k))
            self._filter_buttons[key] = btn
            filter_grid.addWidget(btn, row, col, 1, col_span)
        for col_idx in range(4):
            filter_grid.setColumnStretch(col_idx, 1)
        left_lay.addLayout(filter_grid)

        self.timeline_list = QListWidget(left_pane)
        self.timeline_list.currentRowChanged.connect(self._on_timeline_row_changed)
        left_lay.addWidget(self.timeline_list, 1)
        self.splitter.addWidget(left_pane)

        # --- CENTER PANE: Zoomable Image Viewer (2 Tabs) ---
        center_pane = QFrame(self)
        center_pane.setProperty("card", True)
        center_lay = QVBoxLayout(center_pane)
        center_lay.setContentsMargins(8, 8, 8, 8)
        center_lay.setSpacing(6)

        self.image_tabs = QTabWidget(center_pane)

        # Tab 1: Exact Sent Frame / Burst Collage
        sent_tab = QWidget(self.image_tabs)
        sent_lay = QVBoxLayout(sent_tab)
        sent_lay.setContentsMargins(4, 4, 4, 4)
        sent_lay.setSpacing(4)

        sent_switch_row = QHBoxLayout()
        self.primary_img_btn = QPushButton("主图 (1280px 清晰帧)", sent_tab)
        self.primary_img_btn.setProperty("pill", True)
        self.primary_img_btn.setCheckable(True)
        self.primary_img_btn.setChecked(True)
        self.primary_img_btn.clicked.connect(lambda: self._select_sent_image_variant(False))
        sent_switch_row.addWidget(self.primary_img_btn)

        self.burst_img_btn = QPushButton("连拍爆发拼图 (Burst)", sent_tab)
        self.burst_img_btn.setProperty("pill", True)
        self.burst_img_btn.setCheckable(True)
        self.burst_img_btn.setEnabled(False)
        self.burst_img_btn.clicked.connect(lambda: self._select_sent_image_variant(True))
        sent_switch_row.addWidget(self.burst_img_btn)
        sent_switch_row.addStretch(1)
        sent_lay.addLayout(sent_switch_row)

        self.sent_image_view = ZoomableImageView("选择带视觉输入的步骤查看实际发送给 AI 的截图", sent_tab)
        sent_lay.addWidget(self.sent_image_view, 1)
        self.image_tabs.addTab(sent_tab, "实际发送给 AI 的截图/拼图")

        # Tab 2: Local Rolling 1..9 Filmstrip Collage
        self.filmstrip_view = ZoomableImageView("尚未生成 1~9 宫格时间轴拼图", self.image_tabs)
        self.image_tabs.addTab(self.filmstrip_view, "1~9 宫格时间轴拼图")

        center_lay.addWidget(self.image_tabs, 1)
        self.splitter.addWidget(center_pane)

        # --- RIGHT PANE: Tabbed Detail Inspector ---
        right_pane = QFrame(self)
        right_pane.setProperty("card", True)
        right_lay = QVBoxLayout(right_pane)
        right_lay.setContentsMargins(8, 8, 8, 8)
        right_lay.setSpacing(6)

        self.detail_tabs = QTabWidget(right_pane)
        self.detail_tabs.tabBar().setUsesScrollButtons(False)
        self.detail_tabs.setStyleSheet(
            "QTabBar::tab { padding: 6px 9px; margin-right: 3px; font-size: 12px; }"
        )

        # Tab 1: Executed Actions & Results
        action_tab = QWidget(self.detail_tabs)
        action_lay = QVBoxLayout(action_tab)
        action_lay.setContentsMargins(6, 6, 6, 6)
        action_lay.setSpacing(6)
        self.action_summary_lbl = QLabel("请选择左侧时间轴事件查看详情", action_tab)
        self.action_summary_lbl.setWordWrap(True)
        self.action_summary_lbl.setProperty("role", "section")
        action_lay.addWidget(self.action_summary_lbl)

        self.action_detail_text = QPlainTextEdit(action_tab)
        self.action_detail_text.setReadOnly(True)
        self.action_detail_text.setFont(make_mono_font(9))
        action_lay.addWidget(self.action_detail_text, 1)
        self.detail_tabs.addTab(action_tab, "动作与结果")
        self.detail_tabs.setTabToolTip(0, "执行动作与结果")

        # Tab 2: Background Verifier Reasoning & Verdict
        verifier_tab = QWidget(self.detail_tabs)
        verifier_lay = QVBoxLayout(verifier_tab)
        verifier_lay.setContentsMargins(6, 6, 6, 6)
        verifier_lay.setSpacing(6)

        ver_top = QHBoxLayout()
        self.verifier_status_badge = QLabel("Verifier", verifier_tab)
        self.verifier_status_badge.setProperty("badge", "idle")
        ver_top.addWidget(self.verifier_status_badge)
        self.verifier_meta_lbl = QLabel("等待后台 Verifier 裁决...", verifier_tab)
        self.verifier_meta_lbl.setProperty("role", "muted")
        ver_top.addWidget(self.verifier_meta_lbl, 1)
        verifier_lay.addLayout(ver_top)

        self.verifier_verdict_text = QPlainTextEdit(verifier_tab)
        self.verifier_verdict_text.setReadOnly(True)
        self.verifier_verdict_text.setMaximumHeight(160)
        self.verifier_verdict_text.setPlaceholderText("策略意图、安全评估与纠偏指令将显示在此处...")
        verifier_lay.addWidget(self.verifier_verdict_text)

        reason_lbl = QLabel("Verifier 实时思考链 (reasoning_content)", verifier_tab)
        reason_lbl.setProperty("role", "muted")
        verifier_lay.addWidget(reason_lbl)

        self.verifier_reasoning_text = QPlainTextEdit(verifier_tab)
        self.verifier_reasoning_text.setReadOnly(True)
        self.verifier_reasoning_text.setFont(make_mono_font(9))
        self.verifier_reasoning_text.setPlaceholderText("流式 reasoning_content 输出...")
        verifier_lay.addWidget(self.verifier_reasoning_text, 1)
        self.detail_tabs.addTab(verifier_tab, "Verifier 核验")
        self.detail_tabs.setTabToolTip(1, "后台 Verifier 思考链与裁决")

        # Tab 3: Raw JSON & Token Breakdown
        raw_tab = QWidget(self.detail_tabs)
        raw_lay = QVBoxLayout(raw_tab)
        raw_lay.setContentsMargins(6, 6, 6, 6)
        raw_lay.setSpacing(6)

        tok_row = QHBoxLayout()
        self.token_summary_lbl = QLabel("Token 明细: —", raw_tab)
        self.token_summary_lbl.setProperty("role", "muted")
        self.token_summary_lbl.setWordWrap(True)
        tok_row.addWidget(self.token_summary_lbl, 1)

        self.copy_json_btn = QPushButton("复制 JSON", raw_tab)
        self.copy_json_btn.setFixedHeight(26)
        self.copy_json_btn.clicked.connect(self._copy_raw_json)
        tok_row.addWidget(self.copy_json_btn)
        raw_lay.addLayout(tok_row)

        self.raw_json_text = QPlainTextEdit(raw_tab)
        self.raw_json_text.setReadOnly(True)
        self.raw_json_text.setFont(make_mono_font(9))
        raw_lay.addWidget(self.raw_json_text, 1)
        self.detail_tabs.addTab(raw_tab, "JSON && Token")
        self.detail_tabs.setTabToolTip(2, "原始 JSON & Token 明细")

        right_lay.addWidget(self.detail_tabs, 1)
        self.splitter.addWidget(right_pane)

        self.splitter.setSizes([280, 480, 470])
        root.addWidget(self.splitter, 1)

    # ------------------------------------------------------------------
    # Filtering & Timeline Helpers
    # ------------------------------------------------------------------
    def _matches_filter(self, event: TraceEvent) -> bool:
        f = self._active_filter
        if f == "all":
            return True
        if f == "asr":
            return event.kind in ("asr_call", "user_voice_interim", "user_voice_final", "user_text")
        if f == "fast":
            return event.kind == "fast_track_call"
        if f == "action":
            return event.kind in ("action_exec", "safety_gate", "user_yield")
        if f == "vision":
            return event.kind == "capture_collage" or bool(event.image_path or event.filmstrip_path)
        if f == "verifier":
            return event.kind in ("medium_verify_call", "supervisor_sync")
        if f == "thinking_tts":
            return event.kind in ("thinking_distilled", "tts_speak")
        return True

    def set_filter(self, filter_key: str) -> None:
        self._active_filter = filter_key
        for k, btn in self._filter_buttons.items():
            btn.blockSignals(True)
            btn.setChecked(k == filter_key)
            btn.blockSignals(False)
        self._rebuild_timeline()

    def _format_timeline_item(self, event: TraceEvent) -> QListWidgetItem:
        tag, hex_color = event_kind_visual(event.kind, self._tokens)
        t_str = time.strftime("%H:%M:%S", time.localtime(event.timestamp_wall))
        extras: list[str] = []
        if event.latency_ms > 0:
            extras.append(f"{event.latency_ms:.0f}ms")
        if event.usage is not None and (event.usage.prompt_cache_hit_tokens + event.usage.prompt_cache_miss_tokens) > 0:
            extras.append(f"KV {event.usage.cache_hit_ratio * 100:.0f}%")
        if event.image_path or event.burst_collage_path:
            extras.append("IMG")
        suffix = f"  [{' · '.join(extras)}]" if extras else ""

        line1 = f"E{event.epoch_id}·S{event.step_id}  [{tag}]  {t_str}{suffix}"
        summary = event.summary.strip() or event.kind
        if len(summary) > 48:
            summary = summary[:47] + "…"
        item = QListWidgetItem(f"{line1}\n{summary}")
        item.setForeground(QColor(hex_color))
        item.setData(Qt.ItemDataRole.UserRole, event.event_id)
        return item

    def _rebuild_timeline(self) -> None:
        self.timeline_list.blockSignals(True)
        self.timeline_list.clear()
        for ev in self._events:
            if self._matches_filter(ev):
                self.timeline_list.addItem(self._format_timeline_item(ev))
        self.timeline_list.blockSignals(False)
        if self.timeline_list.count() > 0:
            self.timeline_list.setCurrentRow(self.timeline_list.count() - 1)

    # ------------------------------------------------------------------
    # Public Data Ingestion API
    # ------------------------------------------------------------------
    def clear_session(self) -> None:
        self._session_dir = None
        self._events.clear()
        self._kpis = SessionKPIs()
        self._fast_ttft_samples.clear()
        self._first_action_samples.clear()
        self._asr_rtt_samples.clear()
        self._latest_filmstrip_path = None
        self._selected_event = None
        self.timeline_list.clear()
        self.sent_image_view.clear_image()
        self.filmstrip_view.clear_image()
        self.action_summary_lbl.setText("请选择左侧时间轴事件查看详情")
        self.action_detail_text.clear()
        self.verifier_verdict_text.clear()
        self.verifier_reasoning_text.clear()
        self.raw_json_text.clear()
        self.token_summary_lbl.setText("Token 明细: —")
        self.session_subtitle.setText("实时会话监控模式 · 支持边运行边查看模型所见截图")
        self._render_kpis()

    def _record_event_metrics(self, event: TraceEvent) -> None:
        if event.kind == "fast_track_call":
            if event.ttft_ms > 0:
                self._fast_ttft_samples.append(event.ttft_ms)
            fa_ms = float(event.payload.get("first_action_ms") or 0.0)
            if fa_ms > 0:
                self._first_action_samples.append(fa_ms)
            elif event.latency_ms > 0 and event.ttft_ms <= 0:
                self._fast_ttft_samples.append(event.latency_ms)
        elif event.kind == "asr_call" and event.latency_ms > 0:
            self._asr_rtt_samples.append(event.latency_ms)

        if event.filmstrip_path:
            resolved = self._resolve_asset_path(event.filmstrip_path)
            if resolved is not None:
                self._latest_filmstrip_path = resolved

    def append_trace_event(self, event: TraceEvent, kpis: SessionKPIs | None = None) -> None:
        """Append one live `TraceEvent` and refresh KPIs + timeline."""
        self._events.append(event)
        self._record_event_metrics(event)

        if kpis is not None:
            self._kpis = kpis.snapshot()
        else:
            self._accumulate_event_into_kpis(event)

        self._render_kpis()

        if self._matches_filter(event):
            item = self._format_timeline_item(event)
            self.timeline_list.addItem(item)
            if self.follow_latest_cb.isChecked():
                self.timeline_list.setCurrentRow(self.timeline_list.count() - 1)
                self.timeline_list.scrollToBottom()

    def _accumulate_event_into_kpis(self, event: TraceEvent) -> None:
        if event.kind == "fast_track_call":
            self._kpis.total_fast_calls += 1
            self._kpis.total_turns += 1
            if event.ttft_ms > 0:
                self._kpis.last_fast_ttft_ms = event.ttft_ms
            fa_ms = float(event.payload.get("first_action_ms") or 0.0)
            if fa_ms > 0:
                self._kpis.last_first_action_ms = fa_ms
        elif event.kind == "action_exec":
            self._kpis.total_actions += 1
        elif event.kind == "asr_call":
            self._kpis.total_asr_calls += 1
            if event.latency_ms > 0:
                self._kpis.last_asr_ms = event.latency_ms
        elif event.kind == "medium_verify_call":
            self._kpis.total_verifier_calls += 1
            if event.latency_ms > 0:
                self._kpis.last_verifier_ms = event.latency_ms
        elif event.kind == "capture_collage" and event.latency_ms > 0:
            self._kpis.last_capture_ms = event.latency_ms
        if event.usage is not None:
            self._kpis.record_usage(event.usage)

    def append_verifier_update(self, update: VerifierUpdateEvent) -> None:
        """Stream live Background Verifier reasoning chunks and final verdict."""
        if update.reasoning_chunk:
            self.verifier_reasoning_text.moveCursor(self.verifier_reasoning_text.textCursor().MoveOperation.End)
            self.verifier_reasoning_text.insertPlainText(update.reasoning_chunk)
        if update.verdict is not None:
            self._render_verifier_verdict(update.verdict)

    def update_kpis(self, kpis: SessionKPIs) -> None:
        self._kpis = kpis.snapshot()
        self._render_kpis()

    def load_session_dir(self, session_dir: Path | str) -> int:
        """Load a persisted session directory (`trace.jsonl` + `frames/`) into Inspector."""
        path = Path(session_dir)
        trace_file = path / "trace.jsonl"
        self.clear_session()
        self._session_dir = path
        self.session_subtitle.setText(f"历史会话回放 · {path.name} ({path})")

        if not trace_file.is_file():
            return 0

        loaded = 0
        for raw_line in trace_file.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            try:
                data = json.loads(line)
                ev = TraceEvent.from_dict(data)
            except Exception:
                continue
            self._events.append(ev)
            self._record_event_metrics(ev)
            self._accumulate_event_into_kpis(ev)
            loaded += 1

        self._render_kpis()
        self._rebuild_timeline()

        # Prefer selecting the most recent event with a screenshot so the user immediately sees context
        for idx in range(self.timeline_list.count() - 1, -1, -1):
            ev_id = self.timeline_list.item(idx).data(Qt.ItemDataRole.UserRole)
            ev = self._find_event_by_id(ev_id)
            if ev is not None and (ev.image_path or ev.filmstrip_path):
                self.timeline_list.setCurrentRow(idx)
                break
        return loaded

    # ------------------------------------------------------------------
    # Rendering Helpers
    # ------------------------------------------------------------------
    def _render_kpis(self) -> None:
        k = self._kpis
        self.kpi_steps.set_value(f"{k.total_turns} turns · {k.total_actions} act")

        avg_ttft = (
            sum(self._fast_ttft_samples) / len(self._fast_ttft_samples)
            if self._fast_ttft_samples
            else k.last_fast_ttft_ms
        )
        self.kpi_fast_ttft.set_value(f"{avg_ttft:.0f} ms" if avg_ttft > 0 else "— ms")

        avg_fa = (
            sum(self._first_action_samples) / len(self._first_action_samples)
            if self._first_action_samples
            else k.last_first_action_ms
        )
        self.kpi_first_action.set_value(f"{avg_fa:.0f} ms" if avg_fa > 0 else "— ms")

        avg_asr = (
            sum(self._asr_rtt_samples) / len(self._asr_rtt_samples)
            if self._asr_rtt_samples
            else k.last_asr_ms
        )
        self.kpi_asr_rtt.set_value(f"{avg_asr:.0f} ms" if avg_asr > 0 else "— ms")

        kv_pct = k.cache_hit_ratio * 100.0
        self.kpi_kv_hit.set_value(
            f"{kv_pct:.1f}%",
            tooltip=(
                f"命中: {k.total_cache_hit_tokens:,} tok / "
                f"未命中: {k.total_cache_miss_tokens:,} tok"
            ),
        )
        total_toks = k.total_prompt_tokens + k.total_completion_tokens
        self.kpi_tokens.set_value(
            f"{total_toks:,}",
            tooltip=(
                f"Prompt: {k.total_prompt_tokens:,} · "
                f"Completion: {k.total_completion_tokens:,} · "
                f"Reasoning: {k.total_reasoning_tokens:,}"
            ),
        )

    def _find_event_by_id(self, event_id: object) -> TraceEvent | None:
        for ev in self._events:
            if ev.event_id == event_id:
                return ev
        return None

    def _resolve_asset_path(self, raw_path: str | None) -> Path | None:
        if not raw_path:
            return None
        p = Path(raw_path)
        if p.is_file():
            return p
        if self._session_dir is not None:
            candidate = self._session_dir / raw_path
            if candidate.is_file():
                return candidate
            candidate2 = self._session_dir / "frames" / p.name
            if candidate2.is_file():
                return candidate2
        return p

    def _on_timeline_row_changed(self, row: int) -> None:
        if row < 0:
            return
        item = self.timeline_list.item(row)
        if item is None:
            return
        ev = self._find_event_by_id(item.data(Qt.ItemDataRole.UserRole))
        if ev is not None:
            self._display_event(ev)

    def _select_sent_image_variant(self, show_burst: bool) -> None:
        self._showing_burst_collage = show_burst
        self.primary_img_btn.blockSignals(True)
        self.burst_img_btn.blockSignals(True)
        self.primary_img_btn.setChecked(not show_burst)
        self.burst_img_btn.setChecked(show_burst)
        self.primary_img_btn.blockSignals(False)
        self.burst_img_btn.blockSignals(False)
        if self._selected_event is not None:
            self._load_event_images(self._selected_event)

    def _load_event_images(self, event: TraceEvent) -> None:
        has_burst = bool(event.burst_collage_path)
        self.burst_img_btn.setEnabled(has_burst)
        if not has_burst and self._showing_burst_collage:
            self._showing_burst_collage = False
            self.primary_img_btn.setChecked(True)
            self.burst_img_btn.setChecked(False)

        target_raw = event.burst_collage_path if (self._showing_burst_collage and has_burst) else event.image_path
        resolved_sent = self._resolve_asset_path(target_raw)
        if resolved_sent is not None:
            self.sent_image_view.load_image_path(resolved_sent)
        else:
            self.sent_image_view.clear_image("该步骤未附带主图 / 连拍图")

        resolved_film = self._resolve_asset_path(event.filmstrip_path) or self._latest_filmstrip_path
        if resolved_film is not None:
            self.filmstrip_view.load_image_path(resolved_film)
        else:
            self.filmstrip_view.clear_image("尚未生成 1~9 宫格时间轴拼图")

    def _display_event(self, event: TraceEvent) -> None:
        self._selected_event = event
        self._load_event_images(event)

        # 1) Actions & Results Tab
        tag, _ = event_kind_visual(event.kind, self._tokens)
        self.action_summary_lbl.setText(
            f"Epoch #{event.epoch_id} · Step #{event.step_id} · [{tag}] — {event.summary}"
        )
        lines: list[str] = [
            f"Event ID   : {event.event_id}",
            f"Kind       : {event.kind}",
            f"Latency    : {event.latency_ms:.2f} ms" + (f"  (TTFT: {event.ttft_ms:.2f} ms)" if event.ttft_ms > 0 else ""),
        ]
        payload = event.payload or {}
        if event.kind == "thinking_distilled":
            lines.append(f"\n[AI Distilled Thinking · {payload.get('track', '')}/{payload.get('phase', '')}]")
            if payload.get("headline"):
                lines.append(f"Headline : {payload['headline']}")
            for bullet in payload.get("bullets") or []:
                lines.append(f"  • {bullet}")
        if event.kind == "tts_speak":
            lines.append("\n[Concurrent TTS Utterance]")
            lines.append(f"Provider : {payload.get('provider', '')} ({payload.get('voice', '')})")
            lines.append(f"Spoken   : {payload.get('text', '')}")
            if payload.get("ttfa_ms"):
                lines.append(f"TTFA     : {payload['ttfa_ms']} ms")
            if payload.get("audio_duration_ms"):
                lines.append(f"Duration : {payload['audio_duration_ms']} ms")
        if "action" in payload:
            lines.append("\n[Executed Action]")
            lines.append(json.dumps(payload["action"], indent=2, ensure_ascii=False))
        if "result" in payload:
            lines.append("\n[Execution Result]")
            lines.append(json.dumps(payload["result"], indent=2, ensure_ascii=False))
        elif "ok" in payload:
            flat_result = {
                k: payload[k]
                for k in ("ok", "duration_ms", "dry_run", "physical_pos", "error")
                if k in payload
            }
            lines.append("\n[Execution Result]")
            lines.append(json.dumps(flat_result, indent=2, ensure_ascii=False))
        if "actions" in payload:
            lines.append(f"\n[Planned Actions ({len(payload['actions'])})]")
            lines.append(json.dumps(payload["actions"], indent=2, ensure_ascii=False))
        if "say" in payload and payload["say"]:
            lines.append(f"\n[AI Say]\n{payload['say']}")
        if "text" in payload and payload["text"]:
            lines.append(f"\n[Transcript / Text]\n{payload['text']}")
        if len(lines) <= 3 and payload:
            lines.append("\n[Payload]")
            lines.append(json.dumps(payload, indent=2, ensure_ascii=False))
        self.action_detail_text.setPlainText("\n".join(lines))

        # 2) Verifier Tab (if event carries verdict/reasoning)
        if event.kind in ("medium_verify_call", "supervisor_sync"):
            verdict_dict = payload.get("verdict") if isinstance(payload.get("verdict"), dict) else payload
            status = verdict_dict.get("status")
            text_badge, hex_color = verdict_visual(status, self._tokens)
            self.verifier_status_badge.setText(text_badge)
            self.verifier_status_badge.setStyleSheet(
                f"color: {hex_color}; border: 1px solid {hex_color}; border-radius: 10px; padding: 3px 10px; font-weight: 700;"
            )
            self.verifier_meta_lbl.setText(
                f"Epoch #{event.epoch_id} · Step #{event.step_id} · 耗时 {event.latency_ms:.0f}ms"
            )
            v_lines = [
                f"裁决状态 : {status or '—'}",
                f"安全级别 : {verdict_dict.get('safety_level', 'safe')}",
                f"理解意图 : {verdict_dict.get('intent_understood', '')}",
                f"计划摘要 : {verdict_dict.get('plan_summary', '')}",
            ]
            if verdict_dict.get("risk_reason"):
                v_lines.append(f"风险原因 : {verdict_dict['risk_reason']}")
            if verdict_dict.get("correction_instruction"):
                v_lines.append(f"纠偏指令 : {verdict_dict['correction_instruction']}")
            self.verifier_verdict_text.setPlainText("\n".join(v_lines))
            raw_reasoning = str(verdict_dict.get("raw_reasoning") or payload.get("raw_reasoning") or "")
            if raw_reasoning:
                self.verifier_reasoning_text.setPlainText(raw_reasoning)

        # 3) Raw JSON & Token Breakdown
        self._render_token_usage(event.usage)
        self.raw_json_text.setPlainText(
            json.dumps(event.to_dict(), indent=2, ensure_ascii=False)
        )

    def _render_verifier_verdict(self, verdict: VerifierVerdict) -> None:
        text_badge, hex_color = verdict_visual(verdict.status, self._tokens)
        self.verifier_status_badge.setText(text_badge)
        self.verifier_status_badge.setStyleSheet(
            f"color: {hex_color}; border: 1px solid {hex_color}; border-radius: 10px; padding: 3px 10px; font-weight: 700;"
        )
        self.verifier_meta_lbl.setText(
            f"Epoch #{verdict.epoch_id} · Step #{verdict.step_id} · "
            f"Reason TTFT {verdict.ttft_reason_ms:.0f}ms · 总耗时 {verdict.total_ms:.0f}ms"
        )
        lines = [
            f"裁决状态 : {verdict.status}",
            f"安全级别 : {verdict.safety_level}",
            f"理解意图 : {verdict.intent_understood}",
            f"计划摘要 : {verdict.plan_summary}",
        ]
        if verdict.risk_reason:
            lines.append(f"风险原因 : {verdict.risk_reason}")
        if verdict.correction_instruction:
            lines.append(f"纠偏指令 : {verdict.correction_instruction}")
        self.verifier_verdict_text.setPlainText("\n".join(lines))
        if verdict.raw_reasoning:
            self.verifier_reasoning_text.setPlainText(verdict.raw_reasoning)

    def _render_token_usage(self, usage: TokenUsage | None) -> None:
        if usage is None:
            self.token_summary_lbl.setText("Token 明细: 本事件无模型 Token 消耗")
            return
        self.token_summary_lbl.setText(
            f"Prompt: {usage.prompt_tokens:,}  |  "
            f"Completion: {usage.completion_tokens:,}  |  "
            f"Reasoning: {usage.reasoning_tokens:,}  |  "
            f"Cache Hit: {usage.prompt_cache_hit_tokens:,} ({usage.cache_hit_ratio * 100:.1f}%)  |  "
            f"Miss: {usage.prompt_cache_miss_tokens:,}"
        )

    def _copy_raw_json(self) -> None:
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(self.raw_json_text.toPlainText())
