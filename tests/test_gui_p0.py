# -*- coding: utf-8 -*-
"""
GUI P0 止血回归测试（离屏）
===========================
覆盖 Phase 1 R4 的核心契约：
  * 场景预设栏加载内置 6 套预设并应用（保留当前变量/切片、清理不匹配色标标题）
  * DataPanel 切变量重建维度切片控件、清理不兼容 select、字符串 select 安全兜底
  * 非法 bbox 给出内联提示
  * ScalePanel「贴合数据（1%~99%）」按真实 FieldData 生效，不被 display_max=45 劫持
  * auto 色表/范围回显
  * 无数据时动作禁用、工具栏面板按钮短文案 + checkable 同步
  * SourcePanel 无选中不触发清空全部、两行变量文本不裁切
  * _bump_font 连续调大两次字号递增
  * 全局拖拽接受 .nc URL
"""

from __future__ import annotations

import os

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


@pytest.fixture()
def win(app, monkeypatch, tmp_path):
    from ncsight import _runtime
    user_dir = tmp_path / "userdata"
    monkeypatch.setattr(_runtime, "user_data_dir", lambda: str(user_dir))
    from ncsight.gui.main_window import MainWindow
    w = MainWindow()
    w._info = lambda *a, **k: None
    w._error = lambda *a, **k: None
    try:
        yield w
    finally:
        try:
            w._render_timer.stop()
            w.close()
        except Exception:                                   # noqa: BLE001
            pass


@pytest.fixture()
def multi_nc(tmp_path) -> str:
    """含 3D/2D 多变量的小型 netCDF，用于变量切换与预设应用测试。"""
    import netCDF4 as nc
    path = str(tmp_path / "multi.nc")
    with nc.Dataset(path, "w") as ds:
        ds.createDimension("time", 4)
        ds.createDimension("depth", 3)
        ds.createDimension("lat", 8)
        ds.createDimension("lon", 12)
        t = ds.createVariable("time", "f4", ("time",))
        t.units = "days since 2020-01-01"
        t[:] = np.arange(4, dtype="f4")
        la = ds.createVariable("lat", "f4", ("lat",))
        la.units = "degrees_north"
        la[:] = np.linspace(-35, 35, 8, dtype="f4")
        lo = ds.createVariable("lon", "f4", ("lon",))
        lo.units = "degrees_east"
        lo[:] = np.linspace(110, 150, 12, dtype="f4")

        sst = ds.createVariable("sst", "f4", ("time", "lat", "lon"))
        sst.long_name = "Sea Surface Temperature"
        sst.standard_name = "sea_surface_temperature"
        sst.units = "degree_C"
        sst.display_min = -2.0
        sst.display_max = 45.0
        spatial = np.linspace(0.0, 30.0, 8 * 12, dtype="f4").reshape(8, 12)
        base = np.arange(4)[:, None, None] * 0.5
        sst[:] = base + spatial[None, :, :]

        temp = ds.createVariable("temp", "f4", ("time", "lat", "lon"))
        temp.long_name = "Air Temperature"
        temp.units = "degree_C"
        temp[:] = np.full((4, 8, 12), 15.0, dtype="f4")

        chl = ds.createVariable("chl", "f4", ("time", "lat", "lon"))
        chl.long_name = "Chlorophyll Concentration"
        chl.units = "mg m-3"
        chl[:] = np.full((4, 8, 12), 0.2, dtype="f4")

        sst2d = ds.createVariable("sst2d", "f4", ("lat", "lon"))
        sst2d.long_name = "2D SST"
        sst2d.units = "degree_C"
        sst2d[:] = np.full((8, 12), 20.0, dtype="f4")
    return path


class TestPresetBar:
    def test_加载内置六套预设(self, win):
        from ncsight.presets import PRESET_DESCRIPTIONS
        combo = win.preset_combo
        names = [combo.itemData(i) for i in range(combo.count())]
        assert combo.count() >= 6
        for name in ("海温_全球_论文单栏", "海温_Robinson_演示",
                     "距平图_居中于零", "区域_西北太平洋",
                     "区域_抹掉陆地", "论文_双栏_带等值线"):
            assert name in names, names
        # 中文 tooltip 说明
        from PySide6.QtCore import Qt
        for i in range(combo.count()):
            tip = combo.itemData(i, Qt.ToolTipRole)
            assert tip, (i, combo.itemData(i))
            if i < 6:
                assert tip == PRESET_DESCRIPTIONS.get(combo.itemData(i), tip)

    def test_应用预设保留当前变量与兼容切片(self, win, multi_nc):
        from ncsight.core.plot.base import PlotSpec
        from ncsight.presets import save_preset

        win.open_dataset(multi_nc)
        win._render_timer.stop()
        win._spec.variable = "sst"
        win._spec.select = {"time": 2}
        win._spec.kind = "map"

        win.apply_preset("区域_西北太平洋")
        win._render_timer.stop()
        assert win._spec.variable == "sst"
        assert win._spec.select.get("time") == 2
        assert win._spec.cmap == "thermal"
        assert win._spec.projection == "PlateCarree"
        assert win._spec.bbox == [100.0, 170.0, -5.0, 45.0]
        # T3 已清理预设中硬编码 SST 标题（null），应用后保持自动适配变量
        assert win._spec.colorbar_label is None

        # 构造临时预设含硬编码 SST 标签，验证匹配 sst 保留、不匹配 chl 清空
        save_preset(
            "测试_硬编码SST标签",
            PlotSpec(variable="", kind="map", cmap="thermal",
                     colorbar_label="SST [degree_C]",
                     projection="Mercator"))
        win._refresh_presets()

        win._spec.variable = "sst"
        win._spec.select = {"time": 2}
        win.apply_preset("测试_硬编码SST标签")
        win._render_timer.stop()
        assert win._spec.variable == "sst"
        assert win._spec.select.get("time") == 2
        assert win._spec.colorbar_label == "SST [degree_C]"
        assert win._spec.projection == "Mercator"

        win._spec.variable = "chl"
        win._spec.select = {"time": 1}
        win.apply_preset("测试_硬编码SST标签")
        win._render_timer.stop()
        assert win._spec.variable == "chl"
        assert win._spec.select.get("time") == 1
        assert win._spec.colorbar_label is None

        # 其他预设（已无硬编码标签）套用到不同变量也保持自动标题
        win._spec.variable = "temp"
        win._spec.select = {"time": 1}
        win.apply_preset("距平图_居中于零")
        win._render_timer.stop()
        assert win._spec.variable == "temp"
        assert win._spec.select.get("time") == 1
        assert win._spec.cmap == "balance"
        assert win._spec.center_zero is True
        assert win._spec.colorbar_label is None

    def test_存为预设刷新下拉列表(self, win, monkeypatch):
        from PySide6.QtWidgets import QInputDialog
        monkeypatch.setattr(QInputDialog, "getText",
                            staticmethod(lambda *a, **k: ("我的测试预设", True)))
        before = win.preset_combo.count()
        win._spec.nbins = 17
        win._save_current_as_preset()
        assert win.preset_combo.count() == before + 1
        assert win.preset_combo.findData("我的测试预设") >= 0


class TestDataPanelFixes:
    def test_切变量重建切片控件并清理不兼容select(self, app, multi_nc):
        from ncsight.core.reader import NcSource
        from ncsight.core.plot.base import PlotSpec
        from ncsight.gui.panels.data_panel import DataPanel

        src = NcSource(multi_nc)
        try:
            panel = DataPanel()
            panel.set_source(src)
            spec = PlotSpec(variable="sst", kind="map", select={"time": 2})
            panel.bind(spec)
            assert [d for d, _w in panel._slice_widgets] == ["time"]
            assert panel._slice_widgets[0][1].value() == 2

            # 切到另一个 3D 变量：控件仍随时间维度重建，select 被清理
            idx = panel.var_combo.findData("temp")
            panel.var_combo.setCurrentIndex(idx)
            assert [d for d, _w in panel._slice_widgets] == ["time"]
            spec2 = PlotSpec(variable="temp", kind="map",
                             select={"time": 1, "bogus": 9})
            panel.apply(spec2)
            assert "bogus" not in spec2.select
            assert "time" in spec2.select
            spec2b = PlotSpec(variable="temp", kind="map", select={"time": 1})
            panel.bind(spec2b)
            panel.apply(spec2b)
            assert spec2b.select.get("time") == 1

            # 切到 2D 变量：切片控件被清空，旧 time 键被清理，不再越界
            idx = panel.var_combo.findData("sst2d")
            panel.var_combo.setCurrentIndex(idx)
            assert panel._slice_widgets == []
            spec3 = PlotSpec(variable="sst2d", kind="map", select={"time": 3})
            panel.apply(spec3)
            assert "time" not in spec3.select
            assert not any(w for _d, w in panel._slice_widgets)

            # _bind 遇到字符串 select（如 "mean"）安全兜底不抛 ValueError
            spec4 = PlotSpec(variable="sst", kind="map", select={"time": "mean"})
            panel.bind(spec4)
            assert panel._slice_widgets
            assert panel._slice_widgets[0][1].value() in (0, 1, 2, 3)
        finally:
            src.close()

    def test_非法bbox给出内联提示(self, app, multi_nc):
        from ncsight.core.reader import NcSource
        from ncsight.core.plot.base import PlotSpec
        from ncsight.gui.panels.data_panel import DataPanel

        src = NcSource(multi_nc)
        try:
            panel = DataPanel()
            panel.set_source(src)
            spec = PlotSpec(variable="sst", kind="map")
            panel.bind(spec)
            panel.bbox_check.setChecked(True)
            panel.lon_min.setValue(120.0)
            panel.lon_max.setValue(110.0)
            panel.lat_min.setValue(-10.0)
            panel.lat_max.setValue(10.0)
            assert panel.bbox_hint.text()
            assert "无效" in panel.bbox_hint.text()
            assert not panel.bbox_hint.isHidden()
            spec2 = PlotSpec(variable="sst", kind="map")
            panel.apply(spec2)
            assert spec2.bbox is None
            assert "无效" in panel.bbox_hint.text()

            # 修正为合法范围后提示消失并写入 bbox
            panel.lon_min.setValue(115.0)
            panel.lon_max.setValue(130.0)
            spec3 = PlotSpec(variable="sst", kind="map")
            panel.apply(spec3)
            assert spec3.bbox == [115.0, 130.0, -10.0, 10.0]
            assert panel.bbox_hint.isHidden()
        finally:
            src.close()


class TestScalePanelFixes:
    def test_贴合数据不被display_max劫持(self, win, multi_nc):
        from ncsight.core.plot.base import compute_range
        from ncsight.core.reader import NcSource

        win.open_dataset(multi_nc)
        win._render_timer.stop()
        src = NcSource(multi_nc)
        try:
            fd = src.read_field("sst", {"time": 2})
        finally:
            src.close()
        # 让数据具有明显不同的真实分位数
        vals = np.asarray(fd.values, dtype="float64")
        lo_exp, hi_exp = np.percentile(vals[np.isfinite(vals)], [1, 99])
        win._last_data = fd

        scale = next(p for p in win._panels if hasattr(p, "auto_check"))
        assert scale.auto_check.isChecked()
        scale._fit_data()
        win._render_timer.stop()

        assert not scale.auto_check.isChecked()
        assert abs(scale.vmin.value() - round(float(lo_exp), 4)) < 1e-3
        assert abs(scale.vmax.value() - round(float(hi_exp), 4)) < 1e-3
        assert scale.vmax.value() < 40.0  # 绝不再是 display_max=45
        spec = win._collect_spec()
        assert spec.vmin is not None and spec.vmax is not None
        lo, hi = compute_range(fd, spec)
        assert hi < 40.0
        assert abs(hi - round(float(hi_exp), 4)) < 1e-3

    def test_auto色表与实际范围回显(self, win):
        scale = next(p for p in win._panels if hasattr(p, "cmap_info_label"))
        scale.set_effective_cmap("thermal", -0.4, 30.7)
        text = scale.cmap_info_label.text()
        assert "thermal" in text
        assert "-0.4" in text and "30.7" in text
        assert text.startswith("当前：")


class TestMainWindowP0:
    def test_无数据时相关动作禁用(self, win):
        for act in (win.act_export_image, win.act_copy_image,
                    win.act_reset_view, win.tb_export_image,
                    win.tb_reset_view, win.act_export_data,
                    win.tb_export_data, win.act_export_animation,
                    win.tb_export_animation, win.act_save_spec,
                    win.tb_save_spec, win.act_save_session,
                    win.act_analyze_anomaly, win.act_analyze_region,
                    win.act_analyze_vector):
            assert not act.isEnabled(), act.text()
        assert not win.menu_analysis.isEnabled()

    def test_工具栏面板按钮短文案且checkable同步(self, win):
        assert win.tb_show_left.text() == "变量"
        assert win.tb_show_right.text() == "控制"
        assert win.tb_show_left.isCheckable()
        assert win.tb_show_right.isCheckable()
        assert win.tb_show_left.isChecked()
        assert win.tb_show_right.isChecked()
        win.tb_show_left.setChecked(False)
        assert win.source_panel.isHidden()
        assert not win.act_show_left.isChecked()
        win.tb_show_left.setChecked(True)
        assert not win.source_panel.isHidden()
        assert win.act_show_left.isChecked()
        win.act_show_right.setChecked(False)
        assert win.controls_host.isHidden()
        assert not win.tb_show_right.isChecked()
        win.tb_show_right.setChecked(True)
        assert not win.controls_host.isHidden()

    def test_bump字体连续两次递增(self, win):
        start = win._tree_font_px
        win._bump_font(1)
        once = win._tree_font_px
        win._bump_font(1)
        twice = win._tree_font_px
        assert twice > once > start
        assert ("font-size:%.1fpx" % twice) in win.source_panel.info.styleSheet()

    def test_SourcePanel无选中不触发清空全部(self, app, multi_nc, tmp_path):
        from ncsight.gui.panels.source_panel import SourcePanel
        sp = SourcePanel()
        p1 = str(tmp_path / "a.nc")
        p2 = str(tmp_path / "b.nc")
        sp.set_datasets([p1, p2], active=p1)
        assert sp.tree.uniformRowHeights() is False
        emitted = []
        sp.datasetsRemoved.connect(lambda paths: emitted.append(paths))
        assert not sp.btn_remove.isEnabled()
        sp._remove_selected()
        assert emitted == []

        # 选中一项后按钮启用，并只移除该路径而不是发空列表
        sp.ds_list.item(0).setSelected(True)
        assert sp.btn_remove.isEnabled()
        sp._remove_selected()
        assert emitted and emitted[-1] == [p1]

    def test_全局拖拽接受nc文件URL(self, win, multi_nc):
        from PySide6.QtCore import QMimeData, QPoint, QPointF, Qt, QUrl
        from PySide6.QtGui import QDragEnterEvent, QDropEvent

        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(multi_nc)])
        enter = QDragEnterEvent(QPoint(8, 8), Qt.CopyAction, mime,
                                Qt.LeftButton, Qt.NoModifier)
        win.dragEnterEvent(enter)
        assert enter.isAccepted()

        # 不支持的扩展名应拒绝
        bad_mime = QMimeData()
        bad_mime.setUrls([QUrl.fromLocalFile(str(multi_nc) + ".txt")])
        bad = QDragEnterEvent(QPoint(8, 8), Qt.CopyAction, bad_mime,
                              Qt.LeftButton, Qt.NoModifier)
        win.dragEnterEvent(bad)
        assert not bad.isAccepted()

        # drop 会调用 add_datasets 并激活首个文件
        called = []
        win.add_datasets = lambda paths, activate_first=False: called.append(
            (list(paths), activate_first))
        drop = QDropEvent(QPointF(8, 8), Qt.CopyAction, mime,
                          Qt.LeftButton, Qt.NoModifier)
        win.dropEvent(drop)
        assert drop.isAccepted()
        assert called and called[0][0][0] == os.path.abspath(multi_nc)
        assert called[0][1] is True

    def test_渲染诊断警告可见(self, win):
        from types import SimpleNamespace
        result = SimpleNamespace(
            fig=win.plot_view.figure, ax=None, spec=win._spec,
            data=None, mappable=None,
            warnings=["底图缺失，已降级为简化海岸线"])
        win._render_seq = 7
        win._on_render_done(7, result, "")
        assert not win.warnings_label.isHidden()
        assert "底图缺失" in win.warnings_label.text()
        result.warnings = []
        win._on_render_done(7, result, "")
        assert win.warnings_label.isHidden()

    def test_复选框代理样式已安装且QSS不吞勾号(self, app):
        from ncsight.gui.theme import (CheckMarkProxyStyle, build_stylesheet,
                                      install_check_style)
        qss = build_stylesheet("Microsoft YaHei")
        assert "QCheckBox::indicator:checked" not in qss
        assert install_check_style() is True
        # 离屏渲染一个选中复选框，应出现强调色底与白色勾号像素
        from PySide6.QtWidgets import QCheckBox, QWidget, QVBoxLayout
        w = QWidget()
        w.resize(90, 32)
        lay = QVBoxLayout(w)
        cb = QCheckBox("勾选")
        cb.setChecked(True)
        lay.addWidget(cb)
        w.show()
        app.processEvents()
        img = w.grab().toImage()
        colors = {img.pixelColor(x, y).name().lower()
                  for x in range(img.width()) for y in range(img.height())}
        w.close()
        assert "#2563eb" in colors
        assert "#ffffff" in colors
        assert CheckMarkProxyStyle is not None

    def test_最近文件子菜单列出存在文件并可清空(self, win, multi_nc, monkeypatch):
        from ncsight.gui import main_window as mw
        monkeypatch.setattr(mw, "save_prefs", lambda prefs: "")
        win._prefs["recent_files"] = [multi_nc, multi_nc + ".missing.nc"]
        win._refresh_recent_menu()
        texts = [a.text() for a in win.recent_menu.actions() if not a.isSeparator()]
        assert os.path.basename(multi_nc) in texts
        assert "清空最近记录" in texts
        assert not any(t.endswith(".missing.nc") for t in texts)
        win._clear_recent_files()
        assert win._prefs["recent_files"] == []
