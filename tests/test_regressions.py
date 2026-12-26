# -*- coding: utf-8 -*-
"""Regression tests for P0 crashes and P1 numerical/logic bugs."""

from __future__ import annotations

import os
import sys

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt
import netCDF4 as nc
import numpy as np
import pytest

from ncsight.core.analyze import Analyzer
from ncsight.core.animate import animate
from ncsight.core.colormap import read_cpt, resolve_colormap
from ncsight.core.detect import AxisRole, find_vector_partner
from ncsight.core.grid import subset_bbox
from ncsight.core.indicators import compute
from ncsight.core.overlay import OverlaySpec, add_overlays_plain
from ncsight.core.plot.base import PlotSpec, render
from ncsight.core.reader import FieldData, NcSource
from ncsight.core.series import TimeSeries, parse_date_from_name


def _make_3d_nc(path: str) -> str:
    with nc.Dataset(path, "w") as ds:
        ds.createDimension("time", 5)
        ds.createDimension("lat", 10)
        ds.createDimension("lon", 20)
        t = ds.createVariable("time", "f4", ("time",))
        t.units = "days since 2020-01-01"
        t[:] = np.arange(5, dtype="f4")
        la = ds.createVariable("lat", "f4", ("lat",))
        la.units = "degrees_north"
        la[:] = np.linspace(-45, 45, 10, dtype="f4")
        lo = ds.createVariable("lon", "f4", ("lon",))
        lo.units = "degrees_east"
        lo[:] = np.linspace(-100, 100, 20, dtype="f4")
        v = ds.createVariable("sst", "f4", ("time", "lat", "lon"))
        v.units = "degC"
        v[:] = (np.arange(5, dtype="f4")[:, None, None] * 10.0) + np.ones((5, 10, 20), dtype="f4")
    return path


class TestP0Fixes:
    def test_analyzer_composite_and_anomaly_3d(self, tmp_path):
        p = _make_3d_nc(str(tmp_path / "t3d.nc"))
        with NcSource(p) as src:
            an = Analyzer(src)
            clim = an.composite("sst", "time", "mean")
            assert clim.values.shape == (10, 20)
            assert np.allclose(clim.values, 21.0)
            anom = an.anomaly("sst", clim, select={"time": 0})
            assert anom.values.shape == (10, 20)
            assert np.allclose(anom.values, -20.0)

    def test_resolve_colormap_uses_table_path(self, tmp_path):
        rgb = tmp_path / "custom.rgb"
        rgb.write_text("255 0 0\n0 255 0\n0 0 255\n", encoding="utf-8")
        cm = resolve_colormap("auto", table_path=str(rgb))
        assert cm.name == "custom"

    def test_read_cpt_descending_order(self, tmp_path):
        cpt = tmp_path / "desc.cpt"
        cpt.write_text(
            "COLOR_MODEL = RGB\n"
            "100 0 0 255 50 0 255 0\n"
            "50 0 255 0 0 255 0 0\n",
            encoding="utf-8",
        )
        cm = read_cpt(str(cpt))
        assert cm is not None
        assert cm.range == (0.0, 100.0)

    def test_animate_agg_and_no_colorbar_stacking(self, tmp_path):
        p = _make_3d_nc(str(tmp_path / "anim.nc"))
        out = str(tmp_path / "loop.gif")
        seen_axes = []
        orig_close = plt.close

        def _spy_close(fig=None):
            if fig is not None and hasattr(fig, "axes"):
                seen_axes.append(len(fig.axes))
            return orig_close(fig)

        plt.close = _spy_close
        try:
            with NcSource(p) as src:
                path = animate(PlotSpec(variable="sst", kind="map"), src,
                               dim="time", out_path=out, fps=2)
        finally:
            plt.close = orig_close
        assert os.path.exists(path)
        assert seen_axes and seen_axes[0] <= 2

    def test_export_image_pending_job_dict(self, tmp_path):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from ncsight.gui.main_window import MainWindow

        _app = QApplication.instance() or QApplication(sys.argv[:1])
        win = MainWindow()
        try:
            fig = plt.figure(figsize=(2, 2))
            ax = fig.add_subplot(111)
            ax.plot([0, 1], [0, 1])
            from ncsight.core.plot.base import RenderResult
            res = RenderResult(fig=fig, ax=ax, spec=PlotSpec(), data=None, mappable=None)
            out = str(tmp_path / "exported.png")
            win._info = lambda *a, **kw: None
            win._error = lambda *a, **kw: pytest.fail("export failed: %s" % (a,))
            win._save_export(res, {"path": out, "format": "png", "dpi": 72, "transparent": False})
            assert os.path.exists(out)
            plt.close(fig)
        finally:
            win.close()

    def test_export_pending_blocks_preview_override_and_reports_error(self, tmp_path):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from ncsight.gui.main_window import MainWindow

        _app = QApplication.instance() or QApplication(sys.argv[:1])
        win = MainWindow()
        try:
            errors = []
            win._error = lambda title, msg: errors.append((title, msg))
            win._source = object()
            win._export_pending = {"path": str(tmp_path / "x.png"), "format": "png",
                                   "dpi": 100, "transparent": False}
            seq_before = win._render_seq
            # 导出进行中时 _do_render 不得递增 _render_seq 抢占导出结果
            win._do_render()
            assert win._render_seq == seq_before
            # 导出阶段渲染报错必须弹窗提示而非静默吞掉
            win._on_render_done(seq_before, None, "MemoryError: boom")
            assert win._export_pending is None
            assert errors and "导出失败" in errors[0][0]
        finally:
            win.close()


class TestP1Fixes:
    def test_parse_date_19xx(self):
        d = parse_date_from_name("oisst.19980715.nc")
        assert d is not None
        assert str(d)[:10] == "1998-07-15"

    def test_subdaily_spectrum_period_in_hours(self):
        t = np.arange(0, 72) * np.timedelta64(1, "h") + np.datetime64("2020-01-01T00:00:00", "s")
        y = np.sin(2.0 * np.pi * np.arange(72) / 12.0) + 10.0
        ts = TimeSeries(time=t, values=y, units="m", variable="ssh")
        res = compute("spectrum", ts)
        assert "小时" in res.annotation
        assert "12." in res.annotation

    def test_variability_neff_deseasonalized(self):
        months = [(2018 + k // 12, k % 12 + 1) for k in range(36)]
        t = np.array([np.datetime64("%04d-%02d-15" % m, "s") for m in months])
        rng = np.random.default_rng(0)
        y = 20.0 + 5.0 * np.sin(2.0 * np.pi * np.arange(36) / 12.0) + rng.normal(0, 0.3, 36)
        ts = TimeSeries(time=t, values=y, units="degC", variable="sst")
        res = compute("variability", ts)
        neff_str = dict(res.table)["有效自由度"]
        neff_val = float(neff_str.split("（")[0])
        assert neff_val > 20.0

    def test_non_coord_1d_wave_height_is_plottable(self, tmp_path):
        p = str(tmp_path / "wave.nc")
        with nc.Dataset(p, "w") as ds:
            ds.createDimension("time", 10)
            t = ds.createVariable("time", "f4", ("time",))
            t.units = "days since 2020-01-01"
            t[:] = np.arange(10)
            w = ds.createVariable("swh", "f4", ("time",))
            w.units = "m"
            w[:] = np.ones(10)
        with NcSource(p) as src:
            assert "swh" in [v.name for v in src.plottable()]
            assert not src.variables["swh"].is_coordinate

    def test_find_vector_partner_case_insensitive_no_false_positive(self):
        assert find_vector_partner("U10", ["U10", "V10"]) == "V10"
        assert find_vector_partner("tau", ["tau", "tav"]) is None

    def test_subset_bbox_transposed_and_antimeridian(self):
        fd_tr = FieldData(
            "sst",
            np.zeros((20, 10)),
            x=np.linspace(-45, 45, 10),
            y=np.linspace(0, 180, 20),
            x_name="lat",
            y_name="lon",
            x_role=AxisRole.LAT,
            y_role=AxisRole.LON,
        )
        sub = subset_bbox(fd_tr, [100, 140, -10, 10])
        assert sub.values.shape[0] < 10
        assert sub.values.shape[1] < 6

        fd_wrap = FieldData(
            "sst",
            np.arange(36, dtype="float64").reshape(1, 36),
            x=np.linspace(-175, 175, 36),
            y=np.array([0.0]),
            x_name="lon",
            y_name="lat",
            x_role=AxisRole.LON,
            y_role=AxisRole.LAT,
        )
        w = subset_bbox(fd_wrap, [160, -160, -10, 10])
        assert w.values.shape[1] == 4

    def test_utm_zone_and_southern_hemisphere(self):
        from ncsight.core.plot.map_plot import _cartopy_projection
        utm_w = _cartopy_projection("UTM", -120.0, 35.0)
        assert utm_w.proj4_params.get("zone") == 11
        utm_s = _cartopy_projection("UTM", 120.0, -35.0)
        assert "south" in utm_s.proj4_params
        utm_n = _cartopy_projection("UTM", 120.0, 35.0)
        assert "south" not in utm_n.proj4_params

    def test_vector_projected_single_quiver(self, tmp_path):
        from matplotlib.quiver import Quiver
        p = str(tmp_path / "uv.nc")
        with nc.Dataset(p, "w") as ds:
            ds.createDimension("lat", 12)
            ds.createDimension("lon", 24)
            la = ds.createVariable("lat", "f4", ("lat",))
            la.units = "degrees_north"
            la[:] = np.linspace(-60, 60, 12)
            lo = ds.createVariable("lon", "f4", ("lon",))
            lo.units = "degrees_east"
            lo[:] = np.linspace(-175, 175, 24)
            u = ds.createVariable("u", "f4", ("lat", "lon"))
            u[:] = np.ones((12, 24))
            v = ds.createVariable("v", "f4", ("lat", "lon"))
            v[:] = np.zeros((12, 24))
        with NcSource(p) as src:
            res = render(PlotSpec(variable="u", kind="vector", projection="Robinson", vector_step=4), src)
            n_q = sum(1 for c in res.ax.collections if isinstance(c, Quiver))
            plt.close(res.fig)
            assert n_q == 1

    def test_section_axis_units_and_invert_toggle(self, tmp_path):
        p = str(tmp_path / "sec.nc")
        with nc.Dataset(p, "w") as ds:
            ds.createDimension("depth", 6)
            ds.createDimension("lon", 8)
            d = ds.createVariable("depth", "f4", ("depth",))
            d.units = "m"
            d[:] = np.array([0, 10, 50, 100, 200, 500], dtype="f4")
            lo = ds.createVariable("lon", "f4", ("lon",))
            lo.units = "degrees_east"
            lo[:] = np.linspace(120, 140, 8, dtype="f4")
            t = ds.createVariable("temp", "f4", ("depth", "lon"))
            t.units = "degC"
            t[:] = np.ones((6, 8), dtype="f4") * 15.0
        with NcSource(p) as src:
            r1 = render(PlotSpec(variable="temp", kind="section", invert_y=False), src)
            assert r1.ax.get_ylabel() == "depth [m]"
            assert bool(r1.ax.yaxis_inverted()) is True
            plt.close(r1.fig)

            r2 = render(PlotSpec(variable="temp", kind="section", invert_y=True), src)
            assert bool(r2.ax.yaxis_inverted()) is False
            plt.close(r2.fig)

    def test_robinson_180_boundary_does_not_crash(self, tmp_path):
        p = str(tmp_path / "edge180.nc")
        with nc.Dataset(p, "w") as ds:
            ds.createDimension("lat", 10)
            ds.createDimension("lon", 20)
            la = ds.createVariable("lat", "f4", ("lat",))
            la.units = "degrees_north"
            la[:] = np.linspace(-45, 45, 10)
            lo = ds.createVariable("lon", "f4", ("lon",))
            lo.units = "degrees_east"
            lo[:] = np.linspace(0, 180, 20)
            v = ds.createVariable("sst", "f4", ("lat", "lon"))
            v[:] = np.ones((10, 20))
        with NcSource(p) as src:
            res = render(PlotSpec(variable="sst", kind="map", projection="Robinson"), src)
            assert res.mappable is not None
            plt.close(res.fig)

    def test_overlay_only_lakes_renders(self, monkeypatch):
        from ncsight.core import overlay as ov_mod
        called = []

        def _fake_segs(res, cat, name):
            called.append((res, cat, name))
            return [np.array([[0.0, 0.0], [10.0, 10.0]])]

        monkeypatch.setattr(ov_mod, "natural_earth_segments", _fake_segs)
        fig = plt.figure()
        ax = fig.add_subplot(111)
        add_overlays_plain(ax, OverlaySpec(coastline=False, borders=False, lakes=True, rivers=False))
        plt.close(fig)
        assert called == [("110m", "physical", "lakes")]
        assert len(ax.collections) >= 1


class TestAdvisorFixes:
    def test_all_six_dialogs_initialize_properly(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from ncsight.gui import dialogs

        _app = QApplication.instance() or QApplication(sys.argv[:1])
        d_about = dialogs.AboutDialog(None, {"Python": "3.10"}, auto_exec=False)
        assert d_about.windowTitle()
        d_img = dialogs.ExportImageDialog(None, "a.png")
        assert d_img.values()["format"] == "png"
        d_data = dialogs.ExportDataDialog(None, "a.csv")
        assert d_data.values()["what"] == "grid_csv"
        d_anim = dialogs.AnimationDialog(None, [("time", 5)], "a.mp4", has_ffmpeg=False)
        assert d_anim.values()["dim"] == "time"
        d_batch = dialogs.BatchDialog(None, ".", "out")
        assert d_batch.values()["format"] == "png"
        d_prog = dialogs.ProgressDialog(None, "测试", auto_show=False)
        d_prog.set_progress(1, 2, "half")
        d_prog.finish()
        for d in (d_about, d_img, d_data, d_anim, d_batch, d_prog):
            d.close()

    def test_colorbar_label_position_uses_valid_fg_color(self, source):
        from ncsight.core.colorbar import ColorbarSpec
        spec = PlotSpec(
            variable="sst", kind="map",
            colorbar=ColorbarSpec(label="海温 [°C]", label_position="top"),
        )
        res = render(spec, source)
        cbar_ax = res.fig.axes[-1]
        assert cbar_ax.get_title(loc="center") == "海温 / °C"
        plt.close(res.fig)

    def test_norm_sf_without_scipy_uses_math_erfc(self, monkeypatch):
        import ncsight.core.indicators as ind
        monkeypatch.setattr(ind, "_st", None)
        p = ind._norm_sf(1.959963984540054)
        assert abs(p - 0.025) < 1e-4

    def test_save_preset_writes_to_user_dir(self, monkeypatch, tmp_path):
        from ncsight import _runtime, presets
        target_dir = tmp_path / "ncsight_user"
        monkeypatch.setattr(_runtime, "user_data_dir", lambda: str(target_dir))
        p = presets.save_preset("advisor_test_preset", PlotSpec(variable="sst", nbins=15))
        assert str(target_dir) in p
        assert os.path.exists(p)
        assert presets.load_preset("advisor_test_preset").nbins == 15

    def test_prefs_path_uses_user_data_dir(self, monkeypatch, tmp_path):
        from ncsight import _runtime, config
        target_dir = tmp_path / "prefs_home"
        monkeypatch.setattr(_runtime, "user_data_dir", lambda: str(target_dir))
        assert os.path.dirname(config.prefs_path()) == str(target_dir)

    def test_overlay_vectors_handles_2d_curvilinear_coords(self):
        from ncsight.core.plot.map_plot import overlay_vectors
        X, Y = np.meshgrid(np.linspace(100, 120, 6), np.linspace(10, 30, 5))
        u = FieldData("u", np.ones((5, 6)), x=X, y=Y, x_role=AxisRole.LON, y_role=AxisRole.LAT)
        v = FieldData("v", np.zeros((5, 6)), x=X, y=Y, x_role=AxisRole.LON, y_role=AxisRole.LAT)
        fig = plt.figure()
        ax = fig.add_subplot(111)
        q = overlay_vectors(ax, None, PlotSpec(vector_step=2), u, v)
        assert q is not None
        plt.close(fig)

    def test_plan_read_window_skips_antimeridian_bbox(self, tmp_path):
        p = _make_3d_nc(str(tmp_path / "anti.nc"))
        with nc.Dataset(p, "a") as ds:
            ds.variables["lon"][:] = np.linspace(-175, 175, 20, dtype="f4")
        with NcSource(p) as src:
            assert src.plan_read_window("sst", [160, -160, -20, 20]) is None

    def test_series_builder_expands_multistep_time_file(self, tmp_path):
        from ncsight.core.series import SeriesBuilder
        p = _make_3d_nc(str(tmp_path / "multi_t.nc"))
        ts = SeriesBuilder([p], variable="sst").build()
        assert len(ts) == 5
        assert np.allclose(ts.values, [1.0, 11.0, 21.0, 31.0, 41.0])

    def test_smooth_normalized_convolution_no_nan_bias(self):
        from ncsight.core.analyze import smooth
        vals = np.full((10, 10), 20.0)
        vals[:3, :] = np.nan
        # 边缘处若用全局均值填补会无偏差，换成局部梯度场可区分：右侧值 10，左侧 30，邻近 NaN 为 30
        vals = np.tile(np.linspace(30.0, 10.0, 10), (10, 1))
        vals[:, 0] = np.nan
        fd = FieldData("sst", vals, x=np.arange(10.0), y=np.arange(10.0))
        sm = smooth(fd, sigma=1.2)
        assert np.isnan(sm.values[:, 0]).all()
        # 若用全局均值(≈19)填补列0，列1会被拉低到远低于26；归一化卷积应接近列1/2局部均值(>26)
        assert float(sm.values[5, 1]) > 26.0

    def test_empty_series_indicators_do_not_crash(self):
        empty_ts = TimeSeries(
            time=np.array([], dtype="datetime64[s]"),
            values=np.array([], dtype="float64"),
        )
        for key in ("anomaly", "cum_anomaly", "monthly_anomaly", "extreme"):
            res = compute(key, empty_ts)
            assert res.note == "没有有效样本"

    def test_quality_mask_with_bbox(self, source):
        from ncsight.core import mask as _mask
        from ncsight.core.grid import subset_bbox
        bbox = [-100, 100, -40, 40]
        fd = subset_bbox(source.read_field("sst"), bbox)
        masked = _mask.quality_mask(fd, "qual_sst", "0:0", source=source, bbox=bbox)
        assert 0 < masked.valid_count < fd.valid_count


class TestPhase1Integration:
    """Phase 1 端到端轻量集成测试：预设解析 → 真实渲染链路 → 诊断输出。"""

    def test_区域预设名经resolve_preset_spec渲染成功(self, source):
        from ncsight.presets import resolve_preset_spec
        spec = resolve_preset_spec("区域_西北太平洋.yaml")
        spec.variable = "sst"
        res = render(spec, source)
        try:
            assert res.mappable is not None
            assert res.data is not None
            assert isinstance(res.warnings, list)
            assert res.spec.bbox == [100.0, 170.0, -5.0, 45.0]
        finally:
            plt.close(res.fig)

    def test_默认SST渲染输出warnings列表并收敛异常range(self, source):
        spec = PlotSpec(variable="sst", kind="map")
        res = render(spec, source)
        try:
            assert res.mappable is not None
            assert isinstance(res.warnings, list)
            assert any("收敛" in w for w in res.warnings), res.warnings
            assert float(res.mappable.norm.vmax) < 45.0
            assert float(res.mappable.norm.vmin) > -2.0
        finally:
            plt.close(res.fig)
