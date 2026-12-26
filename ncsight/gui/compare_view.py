# -*- coding: utf-8 -*-
"""
双图对比工作台
==============
独立可复用的双图对比控件，提供三种模式：

    swipe       —— 左右卷帘平滑拖动对比（纯像素裁剪，60fps 拖动不重绘 matplotlib）
    side_by_side —— 单 Figure 1×2 并排 + 公共色标，防文字黏连布局
    diff        —— 差值图 B − A，居中于零的发散色表 + TwoSlopeNorm

两幅对齐的 Figure 由 ``FigureCanvasAgg`` 离屏抓成 QPixmap，再交给
``QPainter`` 做像素级合成：鼠标拖动只改 ``split_ratio`` 并重绘控件，
绝不触发 matplotlib 重跑。所有渲染逻辑与主窗口解耦，供 Wave 2 直接集成。
"""

from __future__ import annotations

import os
from types import SimpleNamespace
from typing import Any, Dict, Optional, Tuple

import numpy as np

from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.cm import ScalarMappable
from matplotlib.colors import TwoSlopeNorm
from matplotlib.figure import Figure

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import (QColor, QFont, QFontMetrics, QImage, QPainter,
                           QPainterPath, QPen, QPixmap)
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QFileDialog,
                               QHBoxLayout, QLabel, QPushButton,
                               QSizePolicy, QSlider, QVBoxLayout, QWidget)

from .. import style
from ..core.colormap import make_norm, resolve_colormap
from ..core.detect import AxisRole
from ..core.plot.base import (PlotSpec, attach_colorbar, compute_range,
                              recommend_colormap)

#: 支持的对比模式（顺序与顶栏按钮一致）
MODES: Tuple[str, ...] = ("swipe", "side_by_side", "diff")

#: 卷帘比例合法范围，避免分割线贴边无法拖动
MIN_SPLIT = 0.02
MAX_SPLIT = 0.98

#: 屏幕预览与导出抓图的默认尺寸（两幅单图必须完全同尺寸、同布局）
_SINGLE_FIGSIZE = (6.4, 4.1)
_SIDE_FIGSIZE = (9.4, 4.3)
_DIFF_FIGSIZE = (7.2, 4.4)


# ---------------------------------------------------------------------------
# 通用小工具
# ---------------------------------------------------------------------------
def _fmt_degree(value, _pos=None, pos_suffix: str = "E",
                neg_suffix: str = "W") -> str:
    """经纬度刻度格式化为 120°E / 60°W / 0° / 30°N 形式。"""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return ""
    if not np.isfinite(v):
        return ""
    if abs(v) < 1e-9:
        return "0°"
    suf = pos_suffix if v > 0 else neg_suffix
    return "%g°%s" % (abs(v), suf)


def _fmt_units(units: str) -> str:
    """把 CF 单位简化为可读符号（与 base._format_units 保持一致）。"""
    s = str(units or "").strip()
    if not s:
        return ""
    low = s.lower().replace(" ", "_").replace("-", "_")
    mapping = {
        "degree_c": "°C", "degrees_c": "°C", "degc": "°C", "deg_c": "°C",
        "degree_celsius": "°C", "degrees_celsius": "°C", "celsius": "°C",
        "degrees_north": "°N", "degree_north": "°N", "degrees_east": "°E",
        "degree_east": "°E",
    }
    return mapping.get(low, s)


def _short_title(text: str, max_chars: int = 14) -> str:
    """长标题截断，避免并排模式下左右标题横向越界黏连。"""
    s = str(text or "").strip()
    if len(s) <= max_chars:
        return s
    return s[:max(1, max_chars - 1)].rstrip() + "…"


def _clone_spec(spec: Optional[PlotSpec], data: Optional[Any]) -> PlotSpec:
    """克隆调用方 PlotSpec，避免对比过程中意外改写调用方状态。"""
    if isinstance(spec, PlotSpec):
        out = spec.clone()
    elif spec is not None:
        try:
            out = PlotSpec.from_dict(dict(spec))
        except Exception:                                   # noqa: BLE001
            out = PlotSpec(kind="map")
    else:
        out = PlotSpec(kind="map")
    if not out.kind:
        out.kind = "map"
    if not out.variable and data is not None:
        out.variable = str(getattr(data, "name", "") or "")
    return out


def _safe_range(fd: Optional[Any], spec: PlotSpec) -> Tuple[float, float]:
    """稳健读取单幅场数据的色标范围，异常时退回有限值分位数。"""
    if fd is not None:
        try:
            lo, hi = compute_range(fd, spec)
            lo, hi = float(lo), float(hi)
            if np.isfinite(lo) and np.isfinite(hi) and hi > lo:
                return lo, hi
        except Exception:                                   # noqa: BLE001
            pass
        try:
            vals = np.asarray(fd.values, dtype="float64").ravel()
            vals = vals[np.isfinite(vals)]
            if vals.size:
                lo, hi = (float(v) for v in np.percentile(vals, [1, 99]))
                if not np.isfinite(lo) or not np.isfinite(hi):
                    lo, hi = float(vals.min()), float(vals.max())
                if hi <= lo:
                    hi = lo + 1.0
                return lo, hi
        except Exception:                                   # noqa: BLE001
            pass
    return 0.0, 1.0


def _make_cmap(fd: Any, spec: PlotSpec):
    """按字段语义与规格解析色表（SST auto 走海洋 thermal，内嵌色表优先逻辑保留）。"""
    try:
        shim = SimpleNamespace(
            name=str(getattr(fd, "name", "") or ""),
            long_name=str(getattr(fd, "long_name", "") or ""),
            attrs=dict(getattr(fd, "attrs", {}) or {}),
        )
        name = recommend_colormap(shim, spec)
    except Exception:                                       # noqa: BLE001
        name = spec.cmap or "thermal"
    base = resolve_colormap(name, table_path=spec.table_path,
                            reverse=bool(spec.reverse))
    try:
        cmap = base.copy()
    except Exception:                                       # noqa: BLE001
        cmap = base
    try:
        cmap.set_bad((0.0, 0.0, 0.0, 0.0))
    except Exception:                                       # noqa: BLE001
        pass
    return cmap


def _make_field_norm(vmin: float, vmax: float, spec: PlotSpec):
    """构造与主图一致的归一化器（连续 / 离散 / 对数）。"""
    if vmax <= vmin:
        vmax = vmin + 1.0
    return make_norm(float(vmin), float(vmax), int(spec.nbins or 21),
                     log=bool(spec.log and vmin > 0),
                     center_zero=bool(spec.center_zero),
                     discrete=bool(spec.discrete and not spec.log))


def _apply_degree_ticks(ax) -> None:
    """经纬度轴使用带方向后缀的度数刻度（prune 去掉视野外刻度防边缘越界）。"""
    from matplotlib.ticker import FuncFormatter, MaxNLocator
    ax.xaxis.set_major_locator(MaxNLocator(nbins=6, min_n_ticks=3,
                                           prune="both"))
    ax.yaxis.set_major_locator(MaxNLocator(nbins=5, min_n_ticks=3,
                                           prune="both"))
    ax.xaxis.set_major_formatter(FuncFormatter(
        lambda v, pos=None: _fmt_degree(v, pos, "E", "W")))
    ax.yaxis.set_major_formatter(FuncFormatter(
        lambda v, pos=None: _fmt_degree(v, pos, "N", "S")))


def _is_geo_field(fd: Any) -> bool:
    """判断 FieldData 是否为规则经纬网格地图。"""
    return (getattr(fd, "x_role", None) is AxisRole.LON
            and getattr(fd, "y_role", None) is AxisRole.LAT)


def _draw_field(ax, fd: Any, cmap, norm, spec: PlotSpec,
                title: str = "", show_title: bool = True,
                stats_text: str = "", hide_y_labels: bool = False) -> Any:
    """在指定 Axes 上绘制二维场（地图风格刻度/网格/边框）。失败时给出可读占位。"""
    values = np.ma.masked_invalid(np.asarray(fd.values, dtype="float64"))
    x = np.asarray(fd.x)
    y = np.asarray(fd.y)
    geo = _is_geo_field(fd)
    ax.set_facecolor(style.COLORS["ocean"] if geo else style.COLORS["bg"])
    mesh = None
    try:
        if x.ndim == 1 and y.ndim == 1:
            mesh = ax.pcolormesh(x, y, values, shading="auto", cmap=cmap,
                                 norm=norm, rasterized=True, zorder=3)
        else:
            mesh = ax.pcolormesh(x, y, values, shading="auto", cmap=cmap,
                                 norm=norm, rasterized=True, zorder=3)
    except Exception:                                       # noqa: BLE001
        try:
            ax.imshow(values, origin="upper", aspect="auto", cmap=cmap,
                      norm=norm, interpolation="nearest", zorder=3)
            mesh = ax.images[-1] if ax.images else None
        except Exception:                                   # noqa: BLE001
            ax.text(0.5, 0.5, "数据绘制失败", transform=ax.transAxes,
                    ha="center", va="center", color=style.COLORS["fg_muted"])

    # 坐标轴标签：右侧子图可隐藏重复 Y 轴标签但保留刻度对齐
    if geo:
        xlabel = spec.xlabel or "经度"
        ylabel = spec.ylabel or "纬度"
        _apply_degree_ticks(ax)
        ax.grid(True, color=style.COLORS["grid"], linewidth=0.5,
                alpha=0.9, zorder=2)
    else:
        xlabel = spec.xlabel or str(getattr(fd, "x_name", "x") or "x")
        ylabel = spec.ylabel or str(getattr(fd, "y_name", "y") or "y")
    ax.set_xlabel(xlabel, fontsize=9, color=style.COLORS["fg"])
    ax.set_ylabel("" if hide_y_labels else ylabel,
                  fontsize=9, color=style.COLORS["fg"])
    if hide_y_labels:
        try:
            ax.tick_params(axis="y", labelleft=False)
        except Exception:                                   # noqa: BLE001
            pass

    if show_title and title:
        ax.set_title(title, loc="left", fontsize=10,
                     color=style.COLORS["fg"], pad=6)

    # 范围严格取数据坐标范围，两图共用相同范围保证对齐
    try:
        xv = np.asarray(x, dtype="float64").ravel()
        yv = np.asarray(y, dtype="float64").ravel()
        xv = xv[np.isfinite(xv)]
        yv = yv[np.isfinite(yv)]
        if xv.size and yv.size:
            xmin, xmax = float(xv.min()), float(xv.max())
            ymin, ymax = float(yv.min()), float(yv.max())
            if xmax <= xmin:
                xmax = xmin + 1.0
            if ymax <= ymin:
                ymax = ymin + 1.0
            ax.set_xlim(xmin, xmax)
            ax.set_ylim(ymin, ymax)
    except Exception:                                       # noqa: BLE001
        pass

    ax.set_aspect("equal" if geo else "auto", adjustable="box")
    style.tidy_axes(ax, grid=False, box=True)

    if stats_text:
        ax.text(0.012, 0.985, stats_text, transform=ax.transAxes,
                ha="left", va="top", fontsize=8.0,
                color=style.COLORS["fg"], linespacing=1.35, zorder=20,
                bbox=dict(boxstyle="round,pad=0.35", fc="white",
                          ec=style.COLORS["spine"], lw=0.6, alpha=0.9))
    return mesh


def _grab_pixmap(fig: Figure) -> QPixmap:
    """用 FigureCanvasAgg 离屏渲染 Figure 并转成 QPixmap（不依赖 GUI 后端）。"""
    canvas = getattr(fig, "canvas", None)
    if not isinstance(canvas, FigureCanvasAgg):
        canvas = FigureCanvasAgg(fig)
    canvas.draw()
    width, height = canvas.get_width_height()
    buf = np.asarray(canvas.buffer_rgba())
    h, w = int(buf.shape[0]), int(buf.shape[1])
    if width != w or height != h:
        w, h = width, height
    data = np.ascontiguousarray(buf[:, :, :4])
    image = QImage(data.data, w, h, 4 * w, QImage.Format_RGBA8888).copy()
    return QPixmap.fromImage(image)


# ---------------------------------------------------------------------------
# 卷帘画布控件
# ---------------------------------------------------------------------------
class _CompareCanvas(QWidget):
    """对比画布：负责卷帘拖动交互与三种模式的 QPainter 绘制。"""

    def __init__(self, view: "CompareView"):
        super().__init__()
        self._view = view
        self._dragging = False
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMinimumSize(420, 280)
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)
        self.setMouseTracking(True)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        try:
            painter.fillRect(self.rect(), QColor("#ffffff"))
            self._view._paint_canvas(painter, QRectF(self.rect()))
        finally:
            painter.end()

    def _ratio_from_x(self, x: float) -> float:
        width = max(1.0, float(self.width()))
        return float(x) / width

    def mousePressEvent(self, event) -> None:
        try:
            left = event.button() == Qt.LeftButton
        except Exception:                                   # noqa: BLE001
            left = False
        if left and self._view.compare_mode == "swipe":
            self._dragging = True
            self._view.set_split_ratio(self._ratio_from_x(event.position().x()))
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._dragging and self._view.compare_mode == "swipe":
            self._view.set_split_ratio(self._ratio_from_x(event.position().x()))
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if self._dragging:
            try:
                if event.button() == Qt.LeftButton:
                    self._view.set_split_ratio(
                        self._ratio_from_x(event.position().x()))
            except Exception:                               # noqa: BLE001
                pass
            self._dragging = False
            event.accept()
            return
        super().mouseReleaseEvent(event)


# ---------------------------------------------------------------------------
# 主控件
# ---------------------------------------------------------------------------
class CompareView(QWidget):
    """双图对比工作台（swipe / side_by_side / diff）。"""

    exitRequested = Signal()
    exportRequested = Signal(str)
    modeChanged = Signal(str)
    splitRatioChanged = Signal(float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setStyleSheet("CompareView { background: #ffffff; }")

        # ---- 数据与状态 ----
        self._data_a: Optional[Any] = None
        self._data_b: Optional[Any] = None
        self._label_a: str = "图 A"
        self._label_b: str = "图 B"
        self._given_fig_a: Optional[Figure] = None
        self._given_fig_b: Optional[Figure] = None
        self._spec: PlotSpec = PlotSpec(kind="map")
        self._mode: str = "swipe"
        self._split_ratio: float = 0.5
        self._sync_scale: bool = True
        self._range_a: Tuple[float, float] = (0.0, 1.0)
        self._range_b: Tuple[float, float] = (0.0, 1.0)
        self._range_shared: Tuple[float, float] = (0.0, 1.0)

        # ---- 缓存的可视化资产 ----
        self._pix_a: Optional[QPixmap] = None
        self._pix_b: Optional[QPixmap] = None
        self._side_fig: Optional[Figure] = None
        self._pix_side: Optional[QPixmap] = None
        self._diff_fig: Optional[Figure] = None
        self._pix_diff: Optional[QPixmap] = None
        self._diff_message: str = ""
        self._diff_stats: Dict[str, float] = {}

        # ---- 顶栏控制条 ----
        self._build_topbar()
        # ---- 画布 ----
        self.canvas = _CompareCanvas(self)
        self._canvas = self.canvas

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._topbar)
        root.addWidget(self.canvas, 1)

        self._sync_controls()
        self._apply_canvas_cursor()

    # ------------------------------------------------------------------
    # 顶栏
    # ------------------------------------------------------------------
    def _build_topbar(self) -> None:
        bar = QWidget(self)
        bar.setObjectName("CompareTopBar")
        bar.setAttribute(Qt.WA_StyledBackground, True)
        bar.setStyleSheet(
            "QWidget#CompareTopBar { background: #ffffff;"
            " border-bottom: 1px solid #e4e4e7; }"
            "QPushButton[modeBtn='true'] {"
            " background: #ffffff; border: 1px solid #d4d4d8;"
            " border-radius: 5px; padding: 5px 10px; color: #18181b; }"
            "QPushButton[modeBtn='true']:hover { background: #f8fafc; }"
            "QPushButton[modeBtn='true']:checked {"
            " background: #eff6ff; border-color: #2563eb; color: #2563eb; }"
            "QPushButton#CompareExitBtn {"
            " background: #ffffff; border: 1px solid #d4d4d8;"
            " border-radius: 5px; padding: 5px 10px; color: #18181b; }"
            "QPushButton#CompareExitBtn:hover { background: #fef2f2;"
            " border-color: #fca5a5; color: #b91c1c; }"
        )
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(10, 6, 10, 6)
        lay.setSpacing(6)

        self._mode_group = QButtonGroup(self)
        self._mode_group.setExclusive(True)
        self._mode_buttons: Dict[str, QPushButton] = {}
        mode_texts = [
            ("swipe", "卷帘对比 (swipe)"),
            ("side_by_side", "并排对比 (side_by_side)"),
            ("diff", "差值图 B−A (diff)"),
        ]
        for mode, text in mode_texts:
            btn = QPushButton(text, bar)
            btn.setProperty("modeBtn", "true")
            btn.setCheckable(True)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setToolTip("切换到%s" % text)
            btn.clicked.connect(
                lambda _checked=False, m=mode: self.set_compare_mode(m))
            self._mode_group.addButton(btn)
            self._mode_buttons[mode] = btn
            lay.addWidget(btn)

        lay.addSpacing(4)
        self.sync_check = QCheckBox("同步色标范围", bar)
        self.sync_check.setChecked(True)
        self.sync_check.setToolTip("默认取两图共同范围统一色标，确保左右颜色可比")
        self.sync_check.toggled.connect(self._on_sync_toggled)
        lay.addWidget(self.sync_check)

        self.split_slider = QSlider(Qt.Horizontal, bar)
        self.split_slider.setRange(int(round(MIN_SPLIT * 100)),
                                   int(round(MAX_SPLIT * 100)))
        self.split_slider.setValue(int(round(self._split_ratio * 100)))
        self.split_slider.setFixedWidth(132)
        self.split_slider.setToolTip("卷帘分割线位置")
        self.split_slider.valueChanged.connect(self._on_slider_changed)
        lay.addWidget(self.split_slider)
        self.split_label = QLabel("50%", bar)
        self.split_label.setProperty("muted", "true")
        self.split_label.setMinimumWidth(36)
        self.split_label.setAlignment(Qt.AlignCenter)
        self.split_label.setStyleSheet("color: #71717a; font-size: 12px;")
        lay.addWidget(self.split_label)

        lay.addStretch(1)
        self.btn_swap = QPushButton("左右互换", bar)
        self.btn_swap.setToolTip("交换图 A 与图 B 的左右位置")
        self.btn_swap.clicked.connect(self.swap)
        lay.addWidget(self.btn_swap)

        self.btn_export = QPushButton("导出对比图…", bar)
        self.btn_export.setProperty("primary", "true")
        self.btn_export.setToolTip("将当前对比模式以高分辨率导出为 PNG")
        self.btn_export.clicked.connect(self._on_export_clicked)
        lay.addWidget(self.btn_export)

        self.btn_exit = QPushButton("退出对比", bar)
        self.btn_exit.setObjectName("CompareExitBtn")
        self.btn_exit.setToolTip("退出双图对比并返回主画布")
        self.btn_exit.clicked.connect(self.exitRequested.emit)
        lay.addWidget(self.btn_exit)

        self._topbar = bar

    # ------------------------------------------------------------------
    # 公开属性
    # ------------------------------------------------------------------
    @property
    def compare_mode(self) -> str:
        return self._mode

    @property
    def split_ratio(self) -> float:
        return float(self._split_ratio)

    @property
    def data_a(self) -> Optional[Any]:
        return self._data_a

    @property
    def data_b(self) -> Optional[Any]:
        return self._data_b

    @property
    def label_a(self) -> str:
        return self._label_a

    @property
    def label_b(self) -> str:
        return self._label_b

    @property
    def diff_message(self) -> str:
        return self._diff_message

    @property
    def diff_stats(self) -> Dict[str, float]:
        return dict(self._diff_stats)

    @property
    def sync_scale(self) -> bool:
        return bool(self._sync_scale)

    @property
    def side_by_side_figure(self) -> Optional[Figure]:
        """并排对比模式的单 Figure（1×2 子图 + 公共色标）。"""
        return self._side_fig

    @property
    def diff_figure(self) -> Optional[Figure]:
        """差值图模式的 Figure。"""
        return self._diff_fig

    # ------------------------------------------------------------------
    # 公开接口
    # ------------------------------------------------------------------
    def set_pair(self, data_a, data_b, label_a: str = "图 A",
                 label_b: str = "图 B", fig_a=None, fig_b=None,
                 spec=None) -> None:
        """载入待对比的两幅 FieldData（以及可选预渲染 Figure / PlotSpec）。"""
        self._data_a = data_a
        self._data_b = data_b
        self._label_a = str(label_a or "图 A")
        self._label_b = str(label_b or "图 B")
        self._given_fig_a = fig_a if isinstance(fig_a, Figure) else None
        self._given_fig_b = fig_b if isinstance(fig_b, Figure) else None
        self._spec = _clone_spec(spec, data_a)
        self._recompute_ranges()
        self._invalidate_visuals()
        self._refresh_current()

    def set_compare_mode(self, mode: str) -> None:
        """切换对比模式：swipe / side_by_side / diff。"""
        if mode not in MODES:
            raise ValueError("未知对比模式：%r（可选：%s）"
                             % (mode, " / ".join(MODES)))
        self._mode = mode
        self._sync_controls()
        self._apply_canvas_cursor()
        self._refresh_current()
        self.modeChanged.emit(mode)

    def set_split_ratio(self, ratio: float) -> float:
        """设置卷帘分割比例并钳位到 [0.02, 0.98]，仅刷新像素不重绘 matplotlib。"""
        try:
            r = float(ratio)
        except (TypeError, ValueError):
            r = self._split_ratio
        if not np.isfinite(r):
            r = self._split_ratio
        r = max(MIN_SPLIT, min(MAX_SPLIT, r))
        self._split_ratio = float(r)
        self._sync_split_controls()
        if self.canvas is not None:
            self.canvas.update()
        self.splitRatioChanged.emit(float(r))
        return float(r)

    def swap(self) -> None:
        """交换图 A / 图 B 的数据、标签、预渲染 Figure 与可视化缓存。"""
        self._data_a, self._data_b = self._data_b, self._data_a
        self._label_a, self._label_b = self._label_b, self._label_a
        self._given_fig_a, self._given_fig_b = (self._given_fig_b,
                                                self._given_fig_a)
        # 预渲染 Figure 若伴随数据互换，单图缓存直接互换更高效；
        # 但差值图必须按新的 B−A 重算，这里统一走失效重建保证一致。
        swappable = (self._mode == "swipe"
                     and self._given_fig_a is not None
                     and self._given_fig_b is not None
                     and self._pix_a is not None and self._pix_b is not None)
        self._pix_a, self._pix_b = self._pix_b, self._pix_a
        self._side_fig = None
        self._pix_side = None
        self._diff_fig = None
        self._pix_diff = None
        self._diff_message = ""
        self._diff_stats = {}
        if not swappable:
            self._pix_a = None
            self._pix_b = None
        self._refresh_current()

    def export_image(self, path: str, dpi: int = 200) -> str:
        """按当前对比模式与指定 dpi 导出高分辨率 PNG，返回写出的路径。"""
        path = os.fspath(path)
        if not path:
            raise ValueError("导出路径不能为空")
        parent = os.path.dirname(os.path.abspath(path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        dpi = max(72, int(dpi or 200))
        mode = self._mode
        if mode == "swipe":
            pix_a, pix_b = self._make_pair_pixmaps(dpi)
            out = self._compose_swipe_pixmap(pix_a, pix_b)
        elif mode == "side_by_side":
            fig = self._build_side_figure(dpi)
            out = _grab_pixmap(fig)
        else:
            fig = self._build_diff_figure(dpi)[0]
            out = _grab_pixmap(fig)
        if out is None or out.isNull():
            raise RuntimeError("导出对比图失败：图像为空")
        if not out.save(path, "PNG"):
            raise RuntimeError("导出对比图失败：无法写入 %s" % path)
        return path

    # ------------------------------------------------------------------
    # 控件联动
    # ------------------------------------------------------------------
    def _sync_controls(self) -> None:
        """同步模式按钮选中态（不触发额外重建）。"""
        for mode, btn in getattr(self, "_mode_buttons", {}).items():
            btn.blockSignals(True)
            btn.setChecked(mode == self._mode)
            btn.blockSignals(False)
        self._sync_split_controls()

    def _sync_split_controls(self) -> None:
        if hasattr(self, "split_slider") and self.split_slider is not None:
            val = int(round(self._split_ratio * 100))
            val = max(self.split_slider.minimum(),
                      min(self.split_slider.maximum(), val))
            self.split_slider.blockSignals(True)
            self.split_slider.setValue(val)
            self.split_slider.blockSignals(False)
        if hasattr(self, "split_label") and self.split_label is not None:
            self.split_label.setText("%d%%" % int(round(self._split_ratio * 100)))

    def _on_slider_changed(self, value: int) -> None:
        self.set_split_ratio(float(value) / 100.0)

    def _on_sync_toggled(self, checked: bool) -> None:
        self._sync_scale = bool(checked)
        # 给出提示：同步色标会统一两图范围；取消时各自独立范围
        self._invalidate_visuals()
        self._refresh_current()

    def _on_export_clicked(self) -> None:
        default = "NCSight_对比图_%s.png" % self._mode
        path, _flt = QFileDialog.getSaveFileName(
            self, "导出对比图", default, "PNG 图像 (*.png)")
        if not path:
            return
        if not path.lower().endswith(".png"):
            path += ".png"
        try:
            out = self.export_image(path, dpi=200)
        except Exception as exc:                            # noqa: BLE001
            try:
                from PySide6.QtWidgets import QMessageBox
                QMessageBox.warning(self, "导出失败", str(exc))
            except Exception:                               # noqa: BLE001
                pass
            return
        self.exportRequested.emit(out)

    def _apply_canvas_cursor(self) -> None:
        if self.canvas is None:
            return
        self.canvas.setCursor(Qt.SplitHCursor
                              if self._mode == "swipe" else Qt.ArrowCursor)

    # ------------------------------------------------------------------
    # 渲染调度与缓存
    # ------------------------------------------------------------------
    def _recompute_ranges(self) -> None:
        self._range_a = _safe_range(self._data_a, self._spec)
        self._range_b = _safe_range(self._data_b, self._spec)
        lo = min(self._range_a[0], self._range_b[0])
        hi = max(self._range_a[1], self._range_b[1])
        if not np.isfinite(lo) or not np.isfinite(hi) or hi <= lo:
            hi = lo + 1.0 if np.isfinite(lo) else 1.0
            lo = 0.0 if not np.isfinite(lo) else lo
        self._range_shared = (float(lo), float(hi))

    def _ranges_for_pair(self) -> Tuple[Tuple[float, float],
                                        Tuple[float, float]]:
        if self._sync_scale:
            return self._range_shared, self._range_shared
        return self._range_a, self._range_b

    def _invalidate_visuals(self) -> None:
        self._pix_a = None
        self._pix_b = None
        self._side_fig = None
        self._pix_side = None
        self._diff_fig = None
        self._pix_diff = None
        self._diff_message = ""
        self._diff_stats = {}

    def _refresh_current(self) -> None:
        if self._mode == "swipe":
            self._refresh_swipe()
        elif self._mode == "side_by_side":
            self._refresh_side()
        else:
            self._refresh_diff()
        if self.canvas is not None:
            self.canvas.update()

    def _has_any_data(self) -> bool:
        return self._data_a is not None or self._data_b is not None

    def _build_single_figure(self, index: int, dpi: int) -> Optional[Figure]:
        """构造单幅对比图（等尺寸、同布局、同坐标范围；标题留空由徽章承担）。"""
        data = self._data_a if index == 0 else self._data_b
        given = self._given_fig_a if index == 0 else self._given_fig_b
        if given is not None:
            return given
        if data is None:
            return None
        style.apply_theme(base_fontsize=9.0)
        rng = self._ranges_for_pair()[index]
        spec = self._spec.clone(vmin=float(rng[0]), vmax=float(rng[1]))
        fig = Figure(figsize=_SINGLE_FIGSIZE, dpi=int(dpi),
                     facecolor=style.COLORS["bg"])
        FigureCanvasAgg(fig)
        ax = fig.add_subplot(111)
        # 两图采用完全一致的 subplots_adjust，保证 axes 像素位置逐一对齐
        fig.subplots_adjust(left=0.105, right=0.87, top=0.94, bottom=0.16)
        cmap = _make_cmap(data, spec)
        norm = _make_field_norm(rng[0], rng[1], spec)
        mesh = _draw_field(ax, data, cmap, norm, spec,
                           show_title=False)
        try:
            attach_colorbar(fig, ax, mesh, spec, data.caption)
        except Exception:                                   # noqa: BLE001
            pass
        return fig

    def _make_pair_pixmaps(self, dpi: int = 110) -> Tuple[Optional[QPixmap],
                                                          Optional[QPixmap]]:
        fig_a = self._build_single_figure(0, dpi)
        fig_b = self._build_single_figure(1, dpi)
        pix_a = _grab_pixmap(fig_a) if fig_a is not None else None
        pix_b = _grab_pixmap(fig_b) if fig_b is not None else None
        return pix_a, pix_b

    def _refresh_swipe(self) -> None:
        if self._pix_a is not None and self._pix_b is not None:
            return
        if not self._has_any_data():
            self._pix_a = None
            self._pix_b = None
            return
        try:
            self._pix_a, self._pix_b = self._make_pair_pixmaps(110)
        except Exception:                                   # noqa: BLE001
            self._pix_a = None
            self._pix_b = None

    def _refresh_side(self) -> None:
        if self._pix_side is not None and self._side_fig is not None:
            return
        if not self._has_any_data():
            self._pix_side = None
            return
        try:
            self._side_fig = self._build_side_figure(110)
            self._pix_side = _grab_pixmap(self._side_fig)
        except Exception:                                   # noqa: BLE001
            self._side_fig = None
            self._pix_side = None

    def _refresh_diff(self) -> None:
        if self._pix_diff is not None and self._diff_fig is not None:
            return
        if not self._has_any_data():
            self._pix_diff = None
            self._diff_message = ""
            return
        try:
            self._diff_fig, self._diff_message = self._build_diff_figure(110)
            self._pix_diff = _grab_pixmap(self._diff_fig)
        except Exception:                                   # noqa: BLE001
            self._diff_fig = None
            self._pix_diff = None
            self._diff_message = "构建差值图时发生异常"

    # ------------------------------------------------------------------
    # 并排模式（1×2 + 单一公共色标，防文字黏连）
    # ------------------------------------------------------------------
    def _build_side_figure(self, dpi: int = 110) -> Figure:
        """构建防文字黏连的 1×2 并排对比 Figure。"""
        style.apply_theme(base_fontsize=9.0)
        fig = Figure(figsize=_SIDE_FIGSIZE, dpi=int(dpi),
                     facecolor=style.COLORS["bg"])
        FigureCanvasAgg(fig)
        data_a = self._data_a
        data_b = self._data_b
        if data_a is None or data_b is None:
            fig.text(0.5, 0.5, "并排对比需要两幅有效数据", ha="center",
                     va="center", fontsize=11, color=style.COLORS["fg_muted"])
            return fig
        sync = self._sync_scale
        if sync:
            gs = fig.add_gridspec(
                1, 3, width_ratios=[1.0, 1.0, 0.040],
                left=0.075, right=0.915, top=0.86, bottom=0.165,
                wspace=0.16)
            ax_l = fig.add_subplot(gs[0, 0])
            ax_r = fig.add_subplot(gs[0, 1])
            cax = fig.add_subplot(gs[0, 2])
            rng = self._range_shared
            spec_l = self._spec.clone(vmin=float(rng[0]), vmax=float(rng[1]))
            cmap = _make_cmap(data_a, spec_l)
            norm = _make_field_norm(rng[0], rng[1], spec_l)
            _draw_field(ax_l, data_a, cmap, norm, spec_l,
                        title=_short_title(self._label_a), show_title=True)
            _draw_field(ax_r, data_b, cmap, norm, spec_l,
                        title=_short_title(self._label_b), show_title=True,
                        hide_y_labels=True)
            # 单一公共色标：两个子图共用一个 mappable 映射
            sm = ScalarMappable(norm=norm, cmap=cmap)
            sm.set_array([])
            cb = fig.colorbar(sm, cax=cax)
            self._style_side_colorbar(cb, data_a)
        else:
            gs = fig.add_gridspec(
                1, 4, width_ratios=[1.0, 0.036, 1.0, 0.036],
                left=0.07, right=0.945, top=0.86, bottom=0.165,
                wspace=0.15)
            ax_l = fig.add_subplot(gs[0, 0])
            cax_l = fig.add_subplot(gs[0, 1])
            ax_r = fig.add_subplot(gs[0, 2])
            cax_r = fig.add_subplot(gs[0, 3])
            for idx, (ax_cur, cax_cur, data, label, hide_y) in enumerate((
                (ax_l, cax_l, data_a, self._label_a, False),
                (ax_r, cax_r, data_b, self._label_b, True),
            )):
                rng = self._range_a if idx == 0 else self._range_b
                spec_c = self._spec.clone(vmin=float(rng[0]),
                                          vmax=float(rng[1]))
                cmap = _make_cmap(data, spec_c)
                norm = _make_field_norm(rng[0], rng[1], spec_c)
                _draw_field(ax_cur, data, cmap, norm, spec_c,
                            title=_short_title(label), show_title=True,
                            hide_y_labels=hide_y)
                cb = fig.colorbar(ScalarMappable(norm=norm, cmap=cmap),
                                  cax=cax_cur)
                self._style_side_colorbar(cb, data)
        return fig

    @staticmethod
    def _style_side_colorbar(cb, data) -> None:
        """并排图色标的轻量统一样式（细边框、小字号、旋转标题）。"""
        try:
            cb.outline.set_visible(False)
            cb.ax.tick_params(labelsize=8.0, length=2.2, width=0.6,
                              colors=style.COLORS["fg_muted"])
            unit = _fmt_units(getattr(data, "units", ""))
            name = str(getattr(data, "long_name", "") or
                       getattr(data, "name", "") or "")
            label = ("%s / %s" % (name, unit)) if (name and unit) else (
                unit or name)
            if label:
                cb.set_label(label, fontsize=8.5, rotation=90,
                             labelpad=6, color=style.COLORS["fg"])
        except Exception:                                   # noqa: BLE001
            pass

    # ------------------------------------------------------------------
    # 差值图模式（B - A 居中于零）
    # ------------------------------------------------------------------
    def _build_diff_figure(self, dpi: int = 110
                           ) -> Tuple[Figure, str]:
        """构建 B−A 差值图；形状不一致时返回可读中文提示 Figure。"""
        style.apply_theme(base_fontsize=9.0)
        fig = Figure(figsize=_DIFF_FIGSIZE, dpi=int(dpi),
                     facecolor=style.COLORS["bg"])
        FigureCanvasAgg(fig)
        data_a, data_b = self._data_a, self._data_b
        if data_a is None or data_b is None:
            msg = "差值图需要两幅有效数据"
            self._diff_stats = {}
            fig.text(0.5, 0.5, msg, ha="center", va="center",
                     fontsize=11, color=style.COLORS["fg_muted"])
            return fig, msg

        va = np.asarray(data_a.values, dtype="float64")
        vb = np.asarray(data_b.values, dtype="float64")
        if va.shape != vb.shape:
            shape_a = "×".join(str(v) for v in va.shape) or "未知"
            shape_b = "×".join(str(v) for v in vb.shape) or "未知"
            msg = (
                "无法计算差值图：两幅数据的网格形状不一致"
                "（A：%s，B：%s）。\n"
                "请选择网格形状或经纬网格一致的两幅数据后再试。" %
                (shape_a, shape_b)
            )
            self._diff_stats = {}
            fig.text(0.5, 0.56, "差值图不可用", ha="center", va="center",
                     fontsize=13, color=style.COLORS["fg"])
            fig.text(0.5, 0.42, msg, ha="center", va="center",
                     fontsize=10, color=style.COLORS["fg_muted"],
                     linespacing=1.6)
            return fig, msg

        diff = vb - va
        finite = diff[np.isfinite(diff)]
        if finite.size:
            dmin = float(np.min(finite))
            dmax = float(np.max(finite))
            dmean = float(np.mean(finite))
            max_change = float(np.max(np.abs(finite)))
            limit = max(abs(dmin), abs(dmax))
            if not np.isfinite(limit) or limit <= 0.0:
                limit = 1.0
            stats = {
                "count": int(finite.size),
                "mean": dmean,
                "min": dmin,
                "max": dmax,
                "max_abs": max_change,
            }
            stats_text = (
                "Δ = B − A\n"
                "均值 = %+.4g\n"
                "最大变化 = %.4g（|Δ|max）\n"
                "范围 = %+.4g ~ %+.4g"
            ) % (dmean, max_change, dmin, dmax)
        else:
            limit = 1.0
            stats = {"count": 0}
            stats_text = "Δ = B − A\n无有效差值数据"
        self._diff_stats = stats

        # 居中于零的发散色表：balance 优先，缺失时退回 RdBu_r
        cmap = None
        try:
            cmap = resolve_colormap("balance").copy()
        except Exception:                                   # noqa: BLE001
            cmap = None
        if cmap is None:
            try:
                cmap = resolve_colormap("RdBu_r").copy()
            except Exception:                               # noqa: BLE001
                cmap = resolve_colormap("coolwarm").copy()
        try:
            cmap.set_bad((0.0, 0.0, 0.0, 0.0))
        except Exception:                                   # noqa: BLE001
            pass
        norm = TwoSlopeNorm(vmin=-limit, vcenter=0.0, vmax=limit)

        spec_diff = self._spec.clone(
            vmin=-limit, vmax=limit, center_zero=True, discrete=False,
            log=False, cmap="balance", title="Δ = B − A")
        fig.subplots_adjust(left=0.105, right=0.87, top=0.90, bottom=0.16)
        ax = fig.add_subplot(111)
        diff_fd = SimpleNamespace(
            name="delta", long_name="变化量 Δ", units=getattr(data_a, "units", ""),
            values=diff, x=data_a.x, y=data_a.y,
            x_name=getattr(data_a, "x_name", "x"),
            y_name=getattr(data_a, "y_name", "y"),
            x_role=getattr(data_a, "x_role", AxisRole.OTHER),
            y_role=getattr(data_a, "y_role", AxisRole.OTHER),
            attrs={}, label="变化量 Δ",
            caption=("变化量 Δ [%s]" % _fmt_units(getattr(data_a, "units", "")))
            if getattr(data_a, "units", "") else "变化量 Δ",
        )
        mesh = _draw_field(ax, diff_fd, cmap, norm, spec_diff,
                           title="Δ = B − A", show_title=True,
                           stats_text=stats_text)
        try:
            attach_colorbar(fig, ax, mesh, spec_diff, diff_fd.caption)
        except Exception:                                   # noqa: BLE001
            pass
        return fig, ""

    # ------------------------------------------------------------------
    # QPainter 绘制
    # ------------------------------------------------------------------
    def _paint_canvas(self, painter: QPainter, rect: QRectF) -> None:
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        mode = self._mode
        if mode == "swipe":
            if self._pix_a is not None and self._pix_b is not None:
                self._paint_swipe(painter, rect, self._pix_a, self._pix_b,
                                  self._split_ratio)
            elif self._pix_a is not None:
                self._paint_fit(painter, rect, self._pix_a)
            elif self._pix_b is not None:
                self._paint_fit(painter, rect, self._pix_b)
            else:
                self._paint_placeholder(painter, rect, "请选择两幅数据开始卷帘对比")
            return
        if mode == "side_by_side":
            if self._pix_side is not None:
                self._paint_fit(painter, rect, self._pix_side)
            else:
                self._paint_placeholder(painter, rect, "请选择两幅数据开始并排对比")
            return
        if mode == "diff":
            if self._pix_diff is not None:
                self._paint_fit(painter, rect, self._pix_diff)
            else:
                self._paint_placeholder(painter, rect, "请选择两幅数据计算差值图")
            return

    def _paint_placeholder(self, painter: QPainter, rect: QRectF,
                           text: str) -> None:
        painter.setPen(QColor("#71717a"))
        font = QFont("Microsoft YaHei", 10)
        painter.setFont(font)
        painter.drawText(rect, Qt.AlignCenter, text)

    def _paint_fit(self, painter: QPainter, rect: QRectF,
                   pix: QPixmap) -> None:
        """等比缩放居中绘制 QPixmap（白底）。"""
        if pix is None or pix.isNull():
            return
        pw, ph = float(pix.width()), float(pix.height())
        if pw <= 0 or ph <= 0:
            return
        scale = min(rect.width() / pw, rect.height() / ph)
        w, h = pw * scale, ph * scale
        x = rect.left() + (rect.width() - w) / 2.0
        y = rect.top() + (rect.height() - h) / 2.0
        painter.drawPixmap(QRectF(x, y, w, h), pix, QRectF(pix.rect()))

    def _paint_swipe(self, painter: QPainter, rect: QRectF,
                     pix_a: QPixmap, pix_b: QPixmap,
                     ratio: float) -> None:
        """卷帘合成：左侧画 A，右侧画 B，中央分割线 + 圆形手柄 + A/B 徽章。"""
        if pix_a is None or pix_b is None:
            return
        r = max(MIN_SPLIT, min(MAX_SPLIT, float(ratio)))
        split_x = rect.left() + rect.width() * r
        left_w = split_x - rect.left()
        right_w = rect.width() - left_w

        # 纯像素裁剪绘制两幅 QPixmap，两图同尺寸同范围确保无缝对齐
        painter.save()
        painter.setClipRect(QRectF(rect.left(), rect.top(),
                                   left_w, rect.height()))
        painter.drawPixmap(rect, pix_a, QRectF(pix_a.rect()))
        painter.restore()
        painter.save()
        painter.setClipRect(QRectF(split_x, rect.top(),
                                   right_w, rect.height()))
        painter.drawPixmap(rect, pix_b, QRectF(pix_b.rect()))
        painter.restore()

        # 2px 垂直分割线（先垫 4px 白色描边保证深浅背景都清晰）
        painter.save()
        painter.setPen(QPen(QColor(255, 255, 255, 220), 4.0))
        painter.drawLine(int(round(split_x)), int(rect.top()),
                         int(round(split_x)), int(rect.bottom()))
        pen = QPen(QColor("#2563eb"), 2.0)
        pen.setCapStyle(Qt.FlatCap)
        painter.setPen(pen)
        painter.drawLine(int(round(split_x)), int(rect.top()),
                         int(round(split_x)), int(rect.bottom()))

        # 圆形拖动手柄 ◂▸
        radius = max(11.0, min(22.0, rect.width() * 0.018))
        cx = split_x
        cy = rect.center().y()
        painter.setPen(QPen(QColor("#2563eb"), 2.0))
        painter.setBrush(QColor(255, 255, 255, 245))
        painter.drawEllipse(QRectF(cx - radius, cy - radius,
                                   radius * 2, radius * 2))
        font = QFont("Microsoft YaHei")
        font.setPixelSize(max(10, int(round(radius * 0.95))))
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(QColor("#2563eb"))
        painter.drawText(QRectF(cx - radius, cy - radius,
                                radius * 2, radius * 2),
                         Qt.AlignCenter, "◂▸")
        painter.restore()

        # 左上 A 徽章、右上 B 徽章
        badge_font = QFont("Microsoft YaHei")
        badge_font.setPixelSize(max(10, int(round(rect.width() * 0.0135))))
        badge_font.setBold(True)
        fm = QFontMetrics(badge_font)
        pad_x, pad_y = max(7.0, rect.width() * 0.008), max(4.0,
                                                          rect.height() * 0.01)
        max_text_w = max(60.0, rect.width() * 0.30)
        badge_h = fm.height() + pad_y * 2
        margin_x = max(10.0, rect.width() * 0.018)
        margin_y = max(10.0, rect.height() * 0.022)

        self._draw_badge(
            painter, badge_font, fm,
            rect.left() + margin_x, rect.top() + margin_y,
            self._label_a, pad_x, pad_y, badge_h, max_text_w,
            bg=QColor(37, 99, 235, 238), fg=QColor("#ffffff"),
            border=None)
        label_b = self._label_b
        text_w = min(fm.horizontalAdvance(label_b), int(max_text_w))
        badge_b_w = text_w + pad_x * 2
        self._draw_badge(
            painter, badge_font, fm,
            rect.right() - margin_x - badge_b_w, rect.top() + margin_y,
            label_b, pad_x, pad_y, badge_h, max_text_w,
            bg=QColor(255, 255, 255, 242), fg=QColor("#2563eb"),
            border=QColor("#2563eb"))

    @staticmethod
    def _draw_badge(painter: QPainter, font: QFont, fm: QFontMetrics,
                    x: float, y: float, text: str, pad_x: float,
                    pad_y: float, height: float, max_text_w: float,
                    bg: QColor, fg: QColor,
                    border: Optional[QColor]) -> None:
        """绘制圆角标签徽章（长文本自动省略）。"""
        elided = fm.elidedText(str(text or ""),
                               Qt.ElideRight, int(max_text_w))
        width = fm.horizontalAdvance(elided) + pad_x * 2
        box = QRectF(x, y, width, height)
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        path = QPainterPath()
        path.addRoundedRect(box, 6.0, 6.0)
        painter.fillPath(path, bg)
        if border is not None:
            painter.setPen(QPen(border, 1.2))
            painter.drawPath(path)
        painter.setFont(font)
        painter.setPen(fg)
        painter.drawText(box, Qt.AlignCenter, elided)
        painter.restore()

    def _compose_swipe_pixmap(self, pix_a: Optional[QPixmap],
                              pix_b: Optional[QPixmap]) -> QPixmap:
        """把两幅高分辨率 QPixmap 合成为当前卷帘状态的导出图。"""
        if pix_a is None and pix_b is None:
            raise RuntimeError("导出对比图失败：没有可导出的图像")
        base = pix_a if pix_a is not None else pix_b
        w, h = base.width(), base.height()
        out = QPixmap(w, h)
        out.fill(QColor("#ffffff"))
        painter = QPainter(out)
        try:
            if pix_a is not None and pix_b is not None:
                self._paint_swipe(painter, QRectF(0, 0, w, h),
                                  pix_a, pix_b, self._split_ratio)
            elif pix_a is not None:
                painter.drawPixmap(0, 0, pix_a)
            else:
                painter.drawPixmap(0, 0, pix_b)
        finally:
            painter.end()
        return out


__all__ = ["CompareView", "MODES"]
