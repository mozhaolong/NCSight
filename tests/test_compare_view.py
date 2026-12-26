# -*- coding: utf-8 -*-
"""
双图对比工作台与画布交互回归测试（离屏）
========================================
覆盖 P2-T4 契约：
  * CompareView 载入单日带云 SST 与 8 日去云合成 SST，在 swipe / side_by_side / diff 间切换
  * 卷帘比例钳位与滑块/百分比双向联动，拖动不重绘 matplotlib
  * swap 互换标签与数据；export_image 在 swipe / diff 模式写出非空 PNG
  * side_by_side 左右子图文字包围盒无黏连重叠且共享单一公共色标
  * diff 形状不一致给可读中文提示不崩溃
  * PlotView 滚轮以光标为中心缩放与经纬度边界钳位、_swap_canvas 恢复模式光标
  * PlotView clear()/prepare() 状态清理、set_loading 切换、右键菜单信号
"""

from __future__ import annotations

import os
from types import SimpleNamespace

import numpy as np
import pytest

# 必须在导入 PySide6 之前设置离屏平台
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("MPLBACKEND", "Agg")

pytest.importorskip("PySide6")


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    a = QApplication.instance() or QApplication([])
    yield a


def _make_field(nlat=48, nlon=96, seed=7):
    """构造经纬网格 FieldData：单日带云 SST 与 8 日去云合成 SST。"""
    from ncsight.core.detect import AxisRole
    from ncsight.core.reader import FieldData

    lat = np.linspace(89.0, -89.0, nlat).astype("f4")
    lon = np.linspace(-179.0, 179.0, nlon).astype("f4")
    lat2, lon2 = np.meshgrid(lat, lon, indexing="ij")
    base = 26.0 - 0.26 * np.abs(lat2) + 4.0 * np.cos(np.radians(lon2) * 2.0)
    base += 1.1 * np.exp(-((lat2 - 5.0) ** 2 + (lon2 - 140.0) ** 2) / 900.0)

    rng = np.random.default_rng(seed)
    cloudy = rng.random((nlat, nlon)) < 0.72
    single = np.where(cloudy, np.nan, base).astype("f4")
    composite = (base + 0.35 * np.sin(np.radians(lat2) * 3.0)).astype("f4")
    attrs = {
        "long_name": "Sea Surface Temperature",
        "standard_name": "sea_surface_temperature",
        "units": "degree_C",
        "display_min": -2.0,
        "display_max": 45.0,
    }
    fd_a = FieldData(name="sst", values=single, x=lon, y=lat,
                     x_name="lon", y_name="lat",
                     x_role=AxisRole.LON, y_role=AxisRole.LAT,
                     long_name="Sea Surface Temperature",
                     units="degree_C", attrs=dict(attrs))
    fd_b = FieldData(name="sst", values=composite, x=lon, y=lat,
                     x_name="lon", y_name="lat",
                     x_role=AxisRole.LON, y_role=AxisRole.LAT,
                     long_name="Sea Surface Temperature",
                     units="degree_C", attrs=dict(attrs))
    return fd_a, fd_b


@pytest.fixture()
def fields():
    return _make_field()


class TestCompareViewModes:
    def test_三种模式切换并发射模式信号(self, app, fields):
        from ncsight.gui.compare_view import CompareView
        fd_a, fd_b = fields
        view = CompareView()
        emitted = []
        view.modeChanged.connect(emitted.append)
        view.set_pair(fd_a, fd_b, label_a="单日带云", label_b="8日合成")
        assert view.compare_mode == "swipe"
        assert view._pix_a is not None and view._pix_b is not None
        assert view._pix_a.width() == view._pix_b.width()
        assert view._pix_a.height() == view._pix_b.height()

        for mode in ("side_by_side", "diff", "swipe"):
            view.set_compare_mode(mode)
            assert view.compare_mode == mode
            assert emitted[-1] == mode
            assert view.modeChanged is not None

        # 并排模式缓存了单 Figure 1×2 + 公共色标（3 个 axes）
        view.set_compare_mode("side_by_side")
        assert view._pix_side is not None
        fig = view.side_by_side_figure
        assert fig is not None and len(fig.axes) == 3

        # 差值模式计算了 B − A 统计
        view.set_compare_mode("diff")
        assert view._pix_diff is not None
        stats = view.diff_stats
        expected = np.asarray(fd_b.values, dtype=float) \
            - np.asarray(fd_a.values, dtype=float)
        finite = expected[np.isfinite(expected)]
        assert stats["count"] == finite.size
        assert abs(stats["mean"] - float(finite.mean())) < 1e-6
        assert abs(stats["max_abs"] - float(np.abs(finite).max())) < 1e-6

        # 未知模式给出明确异常
        with pytest.raises(ValueError):
            view.set_compare_mode("unknown")
        view.deleteLater()

    def test_非法比例钳位与滑块双向联动且不触发重绘(self, app, fields):
        from ncsight.gui.compare_view import CompareView
        fd_a, fd_b = fields
        view = CompareView()
        view.set_pair(fd_a, fd_b)
        pix_a, pix_b = view._pix_a, view._pix_b

        assert view.set_split_ratio(0.0) == pytest.approx(0.02)
        assert view.split_ratio == pytest.approx(0.02)
        assert view.split_label.text() == "2%"
        assert view.split_slider.value() == 2

        assert view.set_split_ratio(1.0) == pytest.approx(0.98)
        assert view.split_label.text() == "98%"
        assert view.split_slider.value() == 98

        view.set_split_ratio(0.37)
        assert view.split_ratio == pytest.approx(0.37)
        assert view.split_slider.value() == 37
        assert view.split_label.text() == "37%"

        # 滑块驱动比例（双向联动）
        view.split_slider.setValue(64)
        assert view.split_ratio == pytest.approx(0.64)
        assert view.split_label.text() == "64%"

        # 纯像素裁剪：比例变化不重建 pixmap / 不重绘 matplotlib
        assert view._pix_a is pix_a
        assert view._pix_b is pix_b

        # 模拟画布鼠标拖动更新比例
        view.resize(500, 360)
        view.canvas.resize(500, 360)
        view.canvas._view.set_split_ratio(200.0 / 500.0)
        assert view.split_ratio == pytest.approx(0.40)
        view.deleteLater()

    def test_swap互换标签数据与差值符号(self, app, fields):
        from ncsight.gui.compare_view import CompareView
        fd_a, fd_b = fields
        view = CompareView()
        view.set_pair(fd_a, fd_b, label_a="图 A", label_b="图 B")
        view.set_compare_mode("diff")
        mean_before = view.diff_stats["mean"]
        view.swap()
        assert view.label_a == "图 B"
        assert view.label_b == "图 A"
        assert view.data_a is fd_b
        assert view.data_b is fd_a
        assert view.diff_stats["mean"] == pytest.approx(-mean_before, abs=1e-6)
        # 交换后仍保持当前模式与比例
        assert view.compare_mode == "diff"
        assert view.split_ratio == pytest.approx(0.5)
        view.deleteLater()

    def test_export_image写出非空PNG(self, app, fields, tmp_path):
        from ncsight.gui.compare_view import CompareView
        fd_a, fd_b = fields
        view = CompareView()
        view.set_pair(fd_a, fd_b, label_a="单日带云", label_b="8日合成")

        view.set_compare_mode("swipe")
        view.set_split_ratio(0.35)
        p_swipe = tmp_path / "swipe.png"
        out = view.export_image(str(p_swipe), dpi=150)
        assert out == str(p_swipe)
        assert p_swipe.exists() and p_swipe.stat().st_size > 1000
        assert p_swipe.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"

        view.set_compare_mode("diff")
        p_diff = tmp_path / "diff.png"
        out2 = view.export_image(str(p_diff), dpi=150)
        assert out2 == str(p_diff)
        assert p_diff.exists() and p_diff.stat().st_size > 1000
        assert p_diff.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"

        view.set_compare_mode("side_by_side")
        p_side = tmp_path / "side.png"
        view.export_image(str(p_side), dpi=150)
        assert p_side.exists() and p_side.stat().st_size > 1000
        view.deleteLater()


class TestSideBySideLayout:
    def test_并排子图文字包围盒无黏连重叠(self, app, fields):
        from ncsight.gui.compare_view import CompareView
        fd_a, fd_b = fields
        view = CompareView()
        view.set_pair(fd_a, fd_b,
                      label_a="单日带云海温观测（含云洞）",
                      label_b="8日去云空间合成海温")
        view.set_compare_mode("side_by_side")
        fig = view.side_by_side_figure
        assert fig is not None
        fig.canvas.draw()
        renderer = fig.canvas.get_renderer()
        axes = fig.axes
        assert len(axes) == 3, "并排模式应为 1×2 子图 + 单一公共色标"
        ax_l, ax_r = axes[0], axes[1]

        # 右侧子图隐藏重复 Y 轴标签与 yticklabels
        assert ax_r.get_ylabel() == ""
        assert all((not t.get_visible()) or (not t.get_text())
                   for t in ax_r.get_yticklabels())
        # 左子图保留 Y 轴标签
        assert ax_l.get_ylabel() != ""

        def _visible_boxes(ax):
            items = [ax.title, ax.xaxis.label, ax.yaxis.label]
            items += list(ax.get_xticklabels()) + list(ax.get_yticklabels())
            out = []
            for t in items:
                if not t.get_visible() or not t.get_text():
                    continue
                bb = t.get_window_extent(renderer)
                if bb.width <= 0 or bb.height <= 0:
                    continue
                out.append((t.get_text(), bb))
            return out

        boxes_l = _visible_boxes(ax_l)
        boxes_r = _visible_boxes(ax_r)
        assert boxes_l and boxes_r
        for text_l, bl in boxes_l:
            for text_r, br in boxes_r:
                assert not bl.overlaps(br), (
                    "并排左右子图文字重叠：左 %r %s vs 右 %r %s"
                    % (text_l, bl.bounds, text_r, br.bounds))

        # 标题经过短标题处理，不会长到侵入右侧子图
        assert ax_l.get_title() != "单日带云海温观测（含云洞）"
        assert len(ax_l.get_title()) <= 14
        view.deleteLater()


class TestDiffMismatch:
    def test_形状不一致给出中文提示不崩溃(self, app, fields, tmp_path):
        from ncsight.core.detect import AxisRole
        from ncsight.core.reader import FieldData
        from ncsight.gui.compare_view import CompareView
        fd_a, fd_b = fields
        lat = np.linspace(60.0, -60.0, 12).astype("f4")
        lon = np.linspace(-170.0, 170.0, 24).astype("f4")
        small = FieldData(name="sst", values=np.ones((12, 24), dtype="f4"),
                          x=lon, y=lat, x_name="lon", y_name="lat",
                          x_role=AxisRole.LON, y_role=AxisRole.LAT,
                          long_name="Sea Surface Temperature",
                          units="degree_C")
        view = CompareView()
        view.set_pair(fd_a, small, label_a="图 A", label_b="图 B")
        view.set_compare_mode("diff")            # 不应抛异常
        assert view._pix_diff is not None
        assert "形状不一致" in view.diff_message
        assert "无法计算差值图" in view.diff_message
        # 仍可安全导出占位提示图
        p = tmp_path / "diff_mismatch.png"
        view.export_image(str(p), dpi=120)
        assert p.exists() and p.stat().st_size > 500
        # 形状一致但含全 NaN 也不崩溃
        view.set_pair(fd_a, fd_b)
        view.set_compare_mode("diff")
        assert view._pix_diff is not None
        view.deleteLater()


class TestPlotViewInteraction:
    def test_滚轮以光标为中心缩放(self, app):
        from ncsight.gui.plot_view import PlotView
        view = PlotView()
        view.resize(640, 480)
        fig = view.prepare()
        ax = fig.add_subplot(111)
        ax.plot([0.0, 10.0], [0.0, 10.0])
        ax.set_xlim(0.0, 10.0)
        ax.set_ylim(0.0, 10.0)
        view.canvas.draw()

        # 向上滚轮放大 0.8：光标 (2, 7) 数据坐标保持不变
        ev_up = SimpleNamespace(button="up", inaxes=ax, xdata=2.0,
                                ydata=7.0, x=100, y=100)
        view._on_scroll(ev_up)
        x0, x1 = ax.get_xlim()
        y0, y1 = ax.get_ylim()
        assert x1 - x0 == pytest.approx(8.0, rel=1e-6)
        assert y1 - y0 == pytest.approx(8.0, rel=1e-6)
        # 锚点比例不变：2 在 [0.4, 8.4] 中占比 0.2
        assert (2.0 - x0) / (x1 - x0) == pytest.approx(0.2, abs=1e-6)
        assert (7.0 - y0) / (y1 - y0) == pytest.approx(0.7, abs=1e-6)

        # 向下滚轮缩小 1.25：回到原范围
        ev_down = SimpleNamespace(button="down", inaxes=ax, xdata=2.0,
                                  ydata=7.0, x=100, y=100)
        view._on_scroll(ev_down)
        assert ax.get_xlim() == pytest.approx((0.0, 10.0), abs=1e-6)
        assert ax.get_ylim() == pytest.approx((0.0, 10.0), abs=1e-6)

        # 非法按钮与空事件安全忽略
        view._on_scroll(SimpleNamespace(button="other", inaxes=ax))
        view._on_scroll(SimpleNamespace(button="up", inaxes=None,
                                        xdata=None, ydata=None))
        view.deleteLater()

    def test_滚轮缩放钳位经纬度合法边界(self, app):
        from ncsight.core.detect import AxisRole
        from ncsight.core.reader import FieldData
        from ncsight.gui.plot_view import PlotView
        view = PlotView()
        fig = view.prepare()
        ax = fig.add_subplot(111)
        lat = np.linspace(-90.0, 90.0, 19)
        lon = np.linspace(-180.0, 180.0, 37)
        view._data = FieldData(
            name="sst", values=np.zeros((19, 37)), x=lon, y=lat,
            x_role=AxisRole.LON, y_role=AxisRole.LAT)
        ax.set_xlim(-180.0, 180.0)
        ax.set_ylim(-90.0, 90.0)
        view.canvas.draw()
        # 在极点附近缩小：不得超出 [-180,180]/[-90,90]
        view._on_scroll(SimpleNamespace(button="down", inaxes=ax,
                                        xdata=175.0, ydata=88.0))
        x0, x1 = ax.get_xlim()
        y0, y1 = ax.get_ylim()
        assert x0 >= -180.0 - 1e-6 and x1 <= 180.0 + 1e-6
        assert y0 >= -90.0 - 1e-6 and y1 <= 90.0 + 1e-6

        # 兼容 cartopy GeoAxes（PlateCarree）
        pytest.importorskip("cartopy")
        import cartopy.crs as ccrs
        fig2 = view.prepare()
        gax = fig2.add_subplot(111, projection=ccrs.PlateCarree())
        gax.set_extent([-180.0, 180.0, -90.0, 90.0], crs=ccrs.PlateCarree())
        view._on_scroll(SimpleNamespace(button="up", inaxes=gax,
                                        xdata=10.0, ydata=80.0))
        gx0, gx1 = sorted(gax.get_xlim())
        gy0, gy1 = sorted(gax.get_ylim())
        assert gx1 - gx0 < 360.0
        assert gy0 >= -90.0 - 1e-6 and gy1 <= 90.0 + 1e-6
        view.deleteLater()

    def test_swap_canvas后保持模式光标(self, app):
        from PySide6.QtCore import Qt
        from matplotlib.figure import Figure
        from ncsight.gui.plot_view import PlotView
        view = PlotView()
        view.set_mode("pan")
        assert view.canvas.cursor().shape() == Qt.OpenHandCursor
        view._swap_canvas(Figure())
        assert view.canvas.cursor().shape() == Qt.OpenHandCursor
        view.set_mode("zoom")
        assert view.canvas.cursor().shape() == Qt.CrossCursor
        view._swap_canvas(Figure())
        assert view.canvas.cursor().shape() == Qt.CrossCursor
        view.set_mode("pick")
        assert view.canvas.cursor().shape() == Qt.CrossCursor
        view.deleteLater()

    def test_clear与prepare清理状态并断开selector(self, app):
        from ncsight.gui.plot_view import PlotView
        view = PlotView()
        fig = view.prepare()
        ax = fig.add_subplot(111)
        ax.plot([0.0, 1.0], [0.0, 1.0])
        view._install_selector(ax)
        assert view._selector is not None
        selector = view._selector
        view._data = object()
        view._has_plot = True

        view.clear()
        assert view._selector is None
        assert view._data is None
        assert view._has_plot is False
        assert selector.active is False
        assert fig.axes == []

        # prepare 同步清空 _data 与 _has_plot
        fig2 = view.prepare()
        ax2 = fig2.add_subplot(111)
        view._install_selector(ax2)
        view._data = object()
        view._has_plot = True
        view.prepare()
        assert view._selector is None
        assert view._data is None
        assert view._has_plot is False
        assert view.figure.axes == []

        # 手动替换的伪 selector 在 clear 时也会安全断开
        class _FakeSelector:
            active = True

            def __init__(self):
                self.disconnected = False

            def set_active(self, val):
                self.active = bool(val)

            def disconnect_events(self):
                self.disconnected = True

            def set_visible(self, val):
                pass

        fake = _FakeSelector()
        view._selector = fake
        view.clear()
        assert fake.disconnected is True
        assert view._selector is None
        view.deleteLater()

    def test_加载提示层切换(self, app):
        from ncsight.gui.plot_view import PlotView
        view = PlotView()
        view.resize(600, 400)
        view.set_loading(True, "正在渲染…")
        assert view.is_loading is True
        assert view._loading_label is not None
        assert view._loading_label.text() == "正在渲染…"
        assert not view._loading_label.isHidden()
        view.set_loading(True, "正在读取数据…")
        assert view._loading_label.text() == "正在读取数据…"
        view.set_loading(False)
        assert view.is_loading is False
        assert view._loading_label.isHidden()
        # 重建画布不影响提示层引用
        from matplotlib.figure import Figure
        view.set_loading(True, "正在渲染…")
        view._swap_canvas(Figure())
        assert view.is_loading is True
        assert not view._loading_label.isHidden()
        view.set_loading(False)
        view.deleteLater()

    def test_右键菜单信号与复制数值(self, app):
        from PySide6.QtWidgets import QApplication
        from ncsight.gui.plot_view import PlotView
        view = PlotView()
        copy_img, pins, regions = [], [], []
        view.copyImageRequested.connect(lambda: copy_img.append(True))
        view.pinCompareRequested.connect(pins.append)
        view.regionSelected.connect(regions.append)
        view._last_sample = "经度 120.0000°   纬度 30.0000°    sst = 25.3 °C"

        menu = view._create_context_menu()
        texts = [a.text() for a in menu.actions() if not a.isSeparator()]
        for expected in ("复制图像到剪贴板", "复制当前点数值", "重置视图",
                         "设为对比图 A（基准）", "设为对比图 B（对比）"):
            assert expected in texts, texts

        by_text = {a.text(): a for a in menu.actions()
                   if not a.isSeparator()}
        by_text["复制图像到剪贴板"].trigger()
        assert copy_img == [True]

        by_text["复制当前点数值"].trigger()
        assert QApplication.clipboard().text() == view._last_sample

        by_text["重置视图"].trigger()
        assert regions == [[]]

        by_text["设为对比图 A（基准）"].trigger()
        by_text["设为对比图 B（对比）"].trigger()
        assert pins == ["A", "B"]

        # 无有效读数时「复制当前点数值」禁用
        view._last_sample = ""
        menu2 = view._create_context_menu()
        val_act = next(a for a in menu2.actions()
                       if a.text() == "复制当前点数值")
        assert val_act.isEnabled() is False
        view.deleteLater()
