# -*- coding: utf-8 -*-
"""
绘图画布控件
============
把 matplotlib 的 Figure 嵌进 Qt，并提供四种交互模式：

    取值    —— 鼠标移动时读出示数（状态栏显示经纬度与数值）
    框选缩放 —— 拉框放大到该区域
    平移    —— 按住拖动
    圈选区域 —— 拉框得到经纬度范围，回填到「区域范围」面板

没有用 matplotlib 自带的 NavigationToolbar —— 它那套彩色图标跟简约白主题
不搭。这里自己实现，颜色与图标跟界面统一。

性能要点：**只维护一个 Figure**。每次渲染前清空它，让渲染器在同一张图上
重建坐标轴。GeoAxes（投影图）与普通 Axes 可以在同一张图上交替出现，
不需要重建 canvas —— 这是交互流畅的关键。
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_API", "pyside6")

import numpy as np
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QLabel, QMenu, QSizePolicy, QVBoxLayout,
                               QWidget)

import matplotlib
matplotlib.use("QtAgg", force=True)
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg as FigureCanvas
from matplotlib.figure import Figure
from matplotlib.widgets import RectangleSelector

from ..core.detect import AxisRole

MODES = [("pick", "取值"), ("zoom", "框选缩放"), ("pan", "平移"), ("region", "圈选区域")]


class PlotView(QWidget):
    """matplotlib 画布 + 交互。"""

    coordsChanged = Signal(str)          # 状态栏文字
    regionSelected = Signal(list)        # [lon_min, lon_max, lat_min, lat_max]
    modeChanged = Signal(str)
    copyImageRequested = Signal()        # 右键菜单：复制图像到剪贴板
    pinCompareRequested = Signal(str)    # 右键菜单：设为对比图 "A" / "B"

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setStyleSheet("background:#ffffff;")

        self._mode = "pick"
        self._data = None
        self._selector = None
        self._pan_origin = None
        self._pan_limits = None
        self._has_plot = False
        self._last_sample = ""
        self._loading_active = False
        self._loading_label = None
        self._context_menu = None

        self._figure = Figure(figsize=(7, 4), dpi=110, facecolor="#ffffff")
        self.canvas = FigureCanvas(self._figure)
        self.canvas.setStyleSheet("background:#ffffff;")
        self._connect_canvas(self.canvas)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self._lay = lay
        lay.addWidget(self.canvas)

    # ------------------------------------------------------------------
    #: 当前 Figure（异步渲染时会整体替换）
    @property
    def figure(self) -> Figure:
        return self._figure

    def canvas_size(self):
        """画布像素尺寸 —— 用来决定屏幕渲染的降采样上限。"""
        try:
            sz = self.canvas.size()
            return max(1, sz.width()), max(1, sz.height())
        except Exception:                               # noqa: BLE001
            return 800, 500

    # ------------------------------------------------------------------
    # 渲染接口（主窗口调用）
    # ------------------------------------------------------------------
    def prepare(self) -> Figure:
        """
        同步渲染路径用：清空当前 Figure 并返回它。
        （异步渲染不经过这里，见 adopt()。）
        """
        self._detach_selector()
        self._data = None
        self._has_plot = False
        self._last_sample = ""
        self._pan_origin = None
        self._pan_limits = None
        self.figure.clear()
        self.figure.set_facecolor("#ffffff")
        return self.figure

    def adopt(self, result) -> None:
        """
        接管一份渲染结果。

        **这是异步渲染的关键**：Figure 是在工作线程里用非 pyplot 的方式建出来的，
        这里把它接到主线程的 Qt 画布上。

        换 Figure 时无法「就地替换」——FigureCanvasQTAgg 内部缓存着针对某个
        Figure 尺寸的渲染器，直接改 `canvas.figure` 会留下脏状态。所以干脆
        重建一个画布控件（几十毫秒，相对渲染开销可忽略），旧的那个 deleteLater。
        """
        fig = result.fig
        if fig is not self._figure:
            self._swap_canvas(fig)
        self._install_selector(result.ax)
        self._data = result.data
        self._has_plot = True
        self._last_sample = ""
        self._apply_cursor()
        self.canvas.draw_idle()

    #: 兼容同步渲染路径的旧名字
    finished = adopt

    def _detach_selector(self) -> None:
        """安全断开并置空 RectangleSelector，避免残留回调引用旧坐标轴。"""
        sel = self._selector
        self._selector = None
        if sel is not None:
            try:
                sel.set_active(False)
            except Exception:                           # noqa: BLE001
                pass
            try:
                sel.disconnect_events()
            except Exception:                           # noqa: BLE001
                pass
            try:
                sel.set_visible(False)
            except Exception:                           # noqa: BLE001
                pass

    def _apply_cursor(self) -> None:
        """按当前交互模式设置画布光标（重建画布后也必须恢复）。"""
        cursors = {"pick": Qt.CrossCursor, "zoom": Qt.CrossCursor,
                   "pan": Qt.OpenHandCursor, "region": Qt.CrossCursor}
        try:
            self.canvas.setCursor(cursors.get(self._mode, Qt.ArrowCursor))
        except Exception:                               # noqa: BLE001
            pass
        if self._selector is not None:
            try:
                self._selector.set_active(self._mode in ("zoom", "region"))
            except Exception:                           # noqa: BLE001
                pass

    def _swap_canvas(self, fig) -> None:
        old = self.canvas
        self._lay.removeWidget(old)
        old.setParent(None)

        # ★ 先"解绑"再删除 ★
        # FigureCanvasQTAgg 在构造时会把自己挂到 figure.canvas 上（反向引用）。
        # 如果直接 deleteLater() 掉画布，旧 Figure 的 .canvas 就指向了一个
        # **已销毁的 C++ 对象** —— 一旦有代码碰到它（改图、刷新、matplotlib
        # 内部回调），就是段错误级别的硬崩溃：进程直接消失，没有 traceback。
        # 这里先给它换上一个纯 Agg 画布，把引用链断开，顺手 clear 释放内存。
        old_fig = getattr(old, "figure", None)
        if old_fig is not None:
            try:
                from matplotlib.backends.backend_agg import FigureCanvasAgg
                old_fig.set_canvas(FigureCanvasAgg(old_fig))
            except Exception:                           # noqa: BLE001
                pass
            try:
                old_fig.clear()                         # 释放网格/底图对象
            except Exception:                           # noqa: BLE001
                pass
        old.deleteLater()

        canvas = FigureCanvas(fig)
        canvas.setStyleSheet("background:#ffffff;")
        self._connect_canvas(canvas)
        self._lay.addWidget(canvas)

        self.canvas = canvas
        self._figure = fig
        self._selector = None
        # 新画布默认箭头光标，必须恢复当前交互模式对应光标
        self._apply_cursor()
        if self._loading_active:
            self._position_loading()

    def _connect_canvas(self, canvas) -> None:
        canvas.mpl_connect("motion_notify_event", self._on_motion)
        canvas.mpl_connect("button_press_event", self._on_press)
        canvas.mpl_connect("button_release_event", self._on_release)
        canvas.mpl_connect("scroll_event", self._on_scroll)
        canvas.mpl_connect("axes_leave_event", self._on_axes_leave)
        # 画布右键菜单：Qt 自定义上下文菜单信号
        try:
            canvas.setContextMenuPolicy(Qt.CustomContextMenu)
            canvas.customContextMenuRequested.connect(
                lambda pos, c=canvas: self._show_context_menu(
                    c.mapToGlobal(pos), c))
        except Exception:                               # noqa: BLE001
            pass

    def _on_axes_leave(self, _event) -> None:
        """鼠标离开坐标轴时清空读数缓存与状态栏。"""
        self._last_sample = ""
        self.coordsChanged.emit("")

    def clear(self) -> None:
        self._detach_selector()
        self.figure.clear()
        self.canvas.draw_idle()
        self._data = None
        self._has_plot = False
        self._last_sample = ""
        self._pan_origin = None
        self._pan_limits = None

    @property
    def has_plot(self) -> bool:
        return self._has_plot

    def save_figure(self, path: str, **kw) -> str:
        self.figure.savefig(path, **kw)
        return path

    # ------------------------------------------------------------------
    # 交互模式
    # ------------------------------------------------------------------
    def set_mode(self, mode: str) -> None:
        self._mode = mode
        self._apply_cursor()
        self.modeChanged.emit(mode)

    @property
    def mode(self) -> str:
        return self._mode

    def reset_view(self) -> None:
        """请求主窗口按 spec 重新渲染（回到原始范围）。"""
        self.regionSelected.emit([])

    # ------------------------------------------------------------------
    # 滚轮以光标为中心缩放
    # ------------------------------------------------------------------
    def _geo_limits(self, ax):
        """返回当前坐标轴允许的经纬度合法边界（非地理轴返回 None）。"""
        proj = getattr(ax, "projection", None)
        if proj is not None:
            # 仅 PlateCarree 的坐标即经纬度；中心经度非零时不做硬裁剪
            if type(proj).__name__ == "PlateCarree":
                lon0 = getattr(proj, "central_longitude", 0.0) or 0.0
                if abs(float(lon0)) < 1e-6:
                    return (-180.0, 180.0), (-90.0, 90.0)
            return None, None
        d = self._data
        is_geo = (d is not None
                  and getattr(d, "x_role", None) is AxisRole.LON
                  and getattr(d, "y_role", None) is AxisRole.LAT)
        if is_geo:
            lon_lim = (-180.0, 180.0)
            try:
                xv = np.asarray(d.x, dtype="float64").ravel()
                xv = xv[np.isfinite(xv)]
                if xv.size and (float(xv.min()) > 180.0
                                or float(xv.max()) > 180.0):
                    lon_lim = (0.0, 360.0)
            except Exception:                           # noqa: BLE001
                pass
            return lon_lim, (-90.0, 90.0)
        # 普通 Axes：若当前范围落在经纬度合法区间内，也温和钳位
        lon_lim = lat_lim = None
        try:
            xl = sorted(float(v) for v in ax.get_xlim())
            yl = sorted(float(v) for v in ax.get_ylim())
            if xl[0] >= -180.0 - 1e-6 and xl[1] <= 180.0 + 1e-6:
                lon_lim = (-180.0, 180.0)
            if yl[0] >= -90.0 - 1e-6 and yl[1] <= 90.0 + 1e-6:
                lat_lim = (-90.0, 90.0)
        except Exception:                               # noqa: BLE001
            pass
        return lon_lim, lat_lim

    def _on_scroll(self, event) -> None:
        """鼠标滚轮以光标所在数据坐标为锚点缩放（上滚放大 0.8 / 下滚缩小 1.25）。"""
        button = str(getattr(event, "button", "") or "").lower()
        if button == "up":
            factor = 0.8
        elif button == "down":
            factor = 1.25
        else:
            return
        ax = getattr(event, "inaxes", None) or self._first_axes()
        if ax is None:
            return
        x, y = getattr(event, "xdata", None), getattr(event, "ydata", None)
        if x is None or y is None:
            # 有些后端只给像素坐标，尝试通过 transData 反算
            try:
                ex, ey = getattr(event, "x", None), getattr(event, "y", None)
                if ex is not None and ey is not None:
                    x, y = ax.transData.inverted().transform(
                        (float(ex), float(ey)))
            except Exception:                           # noqa: BLE001
                return
        if x is None or y is None:
            return
        try:
            xl = sorted(float(v) for v in ax.get_xlim())
            yl = sorted(float(v) for v in ax.get_ylim())
            xf, yf = float(x), float(y)
            if not (np.isfinite(xf) and np.isfinite(yf)):
                return
            if not all(np.isfinite(v) for v in xl + yl):
                return
            # 光标超出当前范围时先夹到范围内，保证锚点有效
            xc = min(max(xf, xl[0]), xl[1])
            yc = min(max(yf, yl[0]), yl[1])
            nx0 = xc - (xc - xl[0]) * factor
            nx1 = xc + (xl[1] - xc) * factor
            ny0 = yc - (yc - yl[0]) * factor
            ny1 = yc + (yl[1] - yc) * factor

            lon_lim, lat_lim = self._geo_limits(ax)
            if lon_lim is not None:
                nx0 = max(lon_lim[0], min(lon_lim[1], nx0))
                nx1 = max(lon_lim[0], min(lon_lim[1], nx1))
            if lat_lim is not None:
                ny0 = max(lat_lim[0], min(lat_lim[1], ny0))
                ny1 = max(lat_lim[0], min(lat_lim[1], ny1))
            if not (np.isfinite(nx0) and np.isfinite(nx1)
                    and nx1 - nx0 > 1e-9):
                return
            if not (np.isfinite(ny0) and np.isfinite(ny1)
                    and ny1 - ny0 > 1e-9):
                return

            orig_x = ax.get_xlim()
            orig_y = ax.get_ylim()
            if orig_x[0] <= orig_x[1]:
                ax.set_xlim(nx0, nx1)
            else:
                ax.set_xlim(nx1, nx0)
            if orig_y[0] <= orig_y[1]:
                ax.set_ylim(ny0, ny1)
            else:
                ax.set_ylim(ny1, ny0)
            self.canvas.draw_idle()
        except Exception:                               # noqa: BLE001
            pass

    # ------------------------------------------------------------------
    # 轻量加载提示层（右上角半透明胶囊，不阻塞重绘）
    # ------------------------------------------------------------------
    @property
    def is_loading(self) -> bool:
        return bool(self._loading_active)

    def set_loading(self, active: bool, message: str = "正在渲染…") -> None:
        """在画布右上角显示/隐藏轻量加载提示；离屏环境同样安全。"""
        self._loading_active = bool(active)
        try:
            if self._loading_label is None:
                lbl = QLabel(self)
                lbl.setAttribute(Qt.WA_TransparentForMouseEvents, True)
                lbl.setAlignment(Qt.AlignCenter)
                self._loading_label = lbl
            lbl = self._loading_label
            lbl.setText(str(message or "正在渲染…"))
            lbl.setStyleSheet(
                "QLabel { background-color: rgba(31, 41, 55, 210);"
                " color: #ffffff; border-radius: 11px;"
                " padding: 5px 12px; font-size: 12px; }"
            )
            if self._loading_active:
                lbl.adjustSize()
                lbl.show()
                lbl.raise_()
                self._position_loading()
            else:
                lbl.hide()
        except Exception:                               # noqa: BLE001
            pass

    def _position_loading(self) -> None:
        lbl = self._loading_label
        if lbl is None:
            return
        try:
            lbl.adjustSize()
            x = max(8, self.width() - lbl.width() - 14)
            lbl.move(x, 14)
            lbl.raise_()
        except Exception:                               # noqa: BLE001
            pass

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._position_loading()

    # ------------------------------------------------------------------
    # 右键上下文菜单
    # ------------------------------------------------------------------
    def _sample_at_local(self, local_pos) -> str:
        """把画布本地像素坐标换算成数据坐标并取值。"""
        if local_pos is None:
            return ""
        try:
            x = float(local_pos.x())
            y = float(self.canvas.height()) - float(local_pos.y())
            ax = self._first_axes()
            if ax is None:
                return ""
            xd, yd = ax.transData.inverted().transform((x, y))
            return self._sample(float(xd), float(yd), ax=ax)
        except Exception:                               # noqa: BLE001
            return ""

    def _create_context_menu(self, global_pos=None, widget=None) -> QMenu:
        """构建右键菜单（独立方法便于离屏测试直接检查/触发动作）。"""
        sample = ""
        try:
            if global_pos is not None:
                w = widget or self.canvas
                if w is self:
                    w = self.canvas
                local = w.mapFromGlobal(global_pos)
                sample = self._sample_at_local(local)
        except Exception:                               # noqa: BLE001
            sample = ""
        if not sample:
            sample = self._last_sample

        menu = QMenu(self)
        act_copy_img = menu.addAction("复制图像到剪贴板")
        act_copy_img.triggered.connect(self.copyImageRequested.emit)

        act_copy_val = menu.addAction("复制当前点数值")
        act_copy_val.setEnabled(bool(sample))

        def _copy_value() -> None:
            if not sample:
                return
            try:
                from PySide6.QtWidgets import QApplication
                QApplication.clipboard().setText(sample)
            except Exception:                           # noqa: BLE001
                pass

        act_copy_val.triggered.connect(_copy_value)
        act_reset = menu.addAction("重置视图")
        act_reset.triggered.connect(self.reset_view)

        menu.addSeparator()
        act_pin_a = menu.addAction("设为对比图 A（基准）")
        act_pin_a.triggered.connect(
            lambda _checked=False: self.pinCompareRequested.emit("A"))
        act_pin_b = menu.addAction("设为对比图 B（对比）")
        act_pin_b.triggered.connect(
            lambda _checked=False: self.pinCompareRequested.emit("B"))

        # 保存动作引用，方便集成/测试按属性查找
        self._ctx_copy_image = act_copy_img
        self._ctx_copy_value = act_copy_val
        self._ctx_reset_view = act_reset
        self._ctx_pin_a = act_pin_a
        self._ctx_pin_b = act_pin_b
        self._context_menu = menu
        return menu

    def _show_context_menu(self, global_pos, widget=None) -> None:
        try:
            menu = self._create_context_menu(global_pos, widget)
            menu.exec(global_pos)
        except Exception:                               # noqa: BLE001
            pass

    def contextMenuEvent(self, event) -> None:
        """控件级右键事件兜底（画布覆盖时主要由 customContextMenuRequested 触发）。"""
        try:
            self._show_context_menu(event.globalPos(), self.canvas)
        except Exception:                               # noqa: BLE001
            pass

    # ------------------------------------------------------------------
    def _install_selector(self, ax) -> None:
        self._detach_selector()
        try:
            self._selector = RectangleSelector(
                ax, self._on_rect, useblit=False, button=[1],
                interactive=False, minspanx=0.0, minspany=0.0,
                props=dict(facecolor="#2563eb", edgecolor="#2563eb",
                           alpha=0.12, linewidth=0.9))
            self._selector.set_active(self._mode in ("zoom", "region"))
        except Exception:                               # noqa: BLE001
            self._selector = None

    def _first_axes(self):
        return self.figure.axes[0] if self.figure.axes else None

    def _to_lonlat(self, ax, x: float, y: float):
        """投影坐标转经纬度；普通 Axes 直接原样返回。"""
        if ax is not None and hasattr(ax, "projection"):
            try:
                import cartopy.crs as ccrs
                lon, lat = ccrs.PlateCarree().transform_point(
                    x, y, src_crs=ax.projection)
                if np.isfinite(lon) and np.isfinite(lat):
                    return float(lon), float(lat)
                return None, None
            except Exception:                           # noqa: BLE001
                return None, None
        return float(x), float(y)

    def _on_rect(self, eclick, erelease) -> None:
        if eclick.xdata is None or erelease.xdata is None:
            return
        ax = self._first_axes()
        x0, y0 = float(eclick.xdata), float(eclick.ydata)
        x1, y1 = float(erelease.xdata), float(erelease.ydata)
        if abs(x1 - x0) < 1e-9 or abs(y1 - y0) < 1e-9:
            return

        if self._mode == "region":
            lon0, lat0 = self._to_lonlat(ax, x0, y0)
            lon1, lat1 = self._to_lonlat(ax, x1, y1)
            if lon0 is None or lon1 is None:
                return
            self.regionSelected.emit([
                min(lon0, lon1), max(lon0, lon1),
                min(lat0, lat1), max(lat0, lat1),
            ])
            return

        if ax is None:
            return
        if hasattr(ax, "set_extent"):
            try:
                import cartopy.crs as ccrs
                lon0, lat0 = self._to_lonlat(ax, x0, y0)
                lon1, lat1 = self._to_lonlat(ax, x1, y1)
                if lon0 is None or lon1 is None:
                    return
                ax.set_extent([min(lon0, lon1), max(lon0, lon1),
                               min(lat0, lat1), max(lat0, lat1)],
                              crs=ccrs.PlateCarree())
                self.canvas.draw_idle()
                return
            except Exception:                           # noqa: BLE001
                pass
        ax.set_xlim(min(x0, x1), max(x0, x1))
        ax.set_ylim(min(y0, y1), max(y0, y1))
        self.canvas.draw_idle()

    # ------------------------------------------------------------------
    # 鼠标取值
    # ------------------------------------------------------------------
    def _on_motion(self, event) -> None:
        if self._mode == "pan" and event.button == 1 \
                and self._pan_origin is not None and event.x is not None:
            self._do_pan(event)
            return
        if self._mode != "pick" or self._data is None:
            return
        if event.inaxes is None or event.xdata is None:
            return
        text = self._sample(event.xdata, event.ydata, ax=event.inaxes)
        if text:
            self._last_sample = text
            self.coordsChanged.emit(text)

    def _sample(self, x, y, ax=None) -> str:
        d = self._data
        if d is None or d.values is None:
            return ""
        try:
            if d.x_role is AxisRole.LON and d.y_role is AxisRole.LAT \
                    and np.ndim(d.x) == 1 and np.ndim(d.y) == 1:
                lon, lat = self._to_lonlat(ax or self._first_axes(), x, y)
                if lon is None or lat is None:
                    return ""
                xs, ys = np.asarray(d.x), np.asarray(d.y)
                ix = int(np.argmin(np.abs(xs - lon)))
                iy = int(np.argmin(np.abs(ys - lat)))
                val = float(d.values[iy, ix])
                shown = ("%.6g" % val) if np.isfinite(val) else "缺失"
                return "经度 %.4f°   纬度 %.4f°    %s = %s%s" % (
                    xs[ix], ys[iy], d.name, shown,
                    (" %s" % d.units) if d.units else "")
            # 非地理场（时间剖面等）
            xv = np.asarray(d.x).ravel()
            yv = np.asarray(d.y).ravel()
            if xv.size < 2 or yv.size < 2:
                return ""
            ix = int(np.argmin(np.abs(xv - x)))
            iy = int(np.argmin(np.abs(yv - y)))
            val = float(np.asarray(d.values)[iy, ix])
            return "%s = %.6g    (%s=%.4g, %s=%.4g)" % (
                d.name, val, d.x_name, xv[ix], d.y_name, yv[iy])
        except Exception:                               # noqa: BLE001
            return ""

    # ------------------------------------------------------------------
    # 平移
    # ------------------------------------------------------------------
    def _on_press(self, event) -> None:
        if self._mode != "pan" or event.button != 1:
            return
        ax = self._first_axes()
        if ax is None or event.x is None or event.y is None:
            return
        self._pan_origin = (event.x, event.y)
        self._pan_limits = (ax.get_xlim(), ax.get_ylim())

    def _do_pan(self, event) -> None:
        ax = self._first_axes()
        if ax is None or event.x is None or event.y is None:
            return
        ox, oy = self._pan_origin
        (x0, x1), (y0, y1) = self._pan_limits
        try:
            bbox = ax.get_window_extent()
            if bbox.width <= 0 or bbox.height <= 0:
                return
            dx = (ox - event.x) * (x1 - x0) / bbox.width
            dy = (oy - event.y) * (y1 - y0) / bbox.height
            ax.set_xlim(x0 + dx, x1 + dx)
            ax.set_ylim(y0 + dy, y1 + dy)
            self.canvas.draw_idle()
        except Exception:                               # noqa: BLE001
            pass

    def _on_release(self, event) -> None:
        self._pan_origin = None
        self._pan_limits = None

    def to_array(self):
        """把当前画布抓成 numpy 数组（预览/缩略图用）。"""
        self.canvas.draw()
        return np.asarray(self.canvas.buffer_rgba())[:, :, :3].copy()
