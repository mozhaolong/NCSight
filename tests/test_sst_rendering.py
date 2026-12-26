# -*- coding: utf-8 -*-
"""SST 渲染脱胎换骨回归测试（T2）。

构造带云洞（约 80% NaN）、display_min=-2/display_max=45、实际海温约 -1~31℃、
内嵌 (3, 256) OBPG 调色板的迷你 VIIRS SST 文件，验证：
  1. 竖直色标标题不压主图经度刻度、不超出画布右边界；
  2. 异常偏宽建议范围自动收敛，fit_data=True 强制贴合 1%~99%；
  3. 等距圆柱地理图等比例且刻度带 °E/°W/°N/°S；
  4. coarsen_nanmean 在稀疏云洞场上覆盖率显著高于 stride 抽稀；
  5. 自适应海岸线分辨率与离线降级 warning；
  6. RenderResult.warnings 记录掩膜异常/底图降级；
  7. 海温默认智能色表与 embedded 显式色表、圆整刻度、陆云分层。
"""

from __future__ import annotations

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt
import netCDF4 as nc
import numpy as np
import pytest

from ncsight import style
from ncsight.core import FieldData, PlotSpec, render
from ncsight.core.detect import AxisRole
from ncsight.core.grid import coarsen_field, coarsen_nanmean
from ncsight.core.overlay import OverlaySpec, resolve_resolution
from ncsight.core.plot.base import (_format_units, compute_range,
                                    format_caption)


NC_FILL = -32767
SCALE = 0.005


def _make_palette() -> np.ndarray:
    """构造 (3, 256) 的交错存储 OBPG 风格调色板。"""
    n = 256
    t = np.linspace(0, 1, n)
    r = np.clip(255 * t, 0, 255)
    g = np.clip(255 * (1 - np.abs(2 * t - 1)), 0, 255)
    b = np.clip(255 * (1 - t), 0, 255)
    rgb = np.stack([r, g, b], axis=1).astype(np.uint8)
    inter = np.empty_like(rgb)
    inter[0::3], inter[1::3], inter[2::3] = rgb[:86], rgb[86:171], rgb[171:]
    return inter.T


@pytest.fixture(scope="module")
def mini_viirs_path(tmp_path_factory) -> str:
    d = tmp_path_factory.mktemp("t2_sst")
    path = str(d / "mini_viirs_sst_cloudy.nc")

    nlat, nlon = 90, 180
    lat = np.linspace(89.0, -89.0, nlat).astype("f4")
    lon = np.linspace(-179.0, 179.0, nlon).astype("f4")
    lat2, lon2 = np.meshgrid(lat, lon, indexing="ij")

    # 实际海温约 -1.1~31℃：赤道暖、极地冷，叠加局部暖池
    field = 26.0 - 0.26 * np.abs(lat2) + 4.0 * np.cos(np.radians(lon2) * 2.0)
    field += 1.2 * np.exp(-((lat2 - 5.0) ** 2 + (lon2 - 140.0) ** 2) / 900.0)

    rng = np.random.default_rng(42)
    cloudy = rng.random((nlat, nlon)) < 0.80        # 约 80% 云洞缺测
    # 一块模拟陆地的连续缺测区
    land = (np.abs(lat2 - 30.0) < 10.0) & (np.abs(lon2 - 60.0) < 20.0)
    field = np.where(cloudy | land, np.nan, field)

    with nc.Dataset(path, "w", format="NETCDF4") as ds:
        ds.title = "MINI VIIRS SST with cloud holes"
        ds.instrument = "VIIRS"
        ds.map_projection = "Equidistant Cylindrical"
        ds.createDimension("lat", nlat)
        ds.createDimension("lon", nlon)
        ds.createDimension("rgb", 3)
        ds.createDimension("eightbitcolor", 256)

        la = ds.createVariable("lat", "f4", ("lat",))
        la.units = "degrees_north"
        la.standard_name = "latitude"
        la[:] = lat

        lo = ds.createVariable("lon", "f4", ("lon",))
        lo.units = "degrees_east"
        lo.standard_name = "longitude"
        lo[:] = lon

        sst = ds.createVariable("sst", "i2", ("lat", "lon"),
                                fill_value=NC_FILL)
        sst.long_name = "Sea Surface Temperature"
        sst.units = "degree_C"
        sst.standard_name = "sea_surface_temperature"
        sst.valid_min = -1000
        sst.valid_max = 10000
        sst.display_min = -2.0
        sst.display_max = 45.0
        sst.suggested_image_scaling_minimum = -2.0
        sst.suggested_image_scaling_maximum = 45.0
        packed = np.where(np.isnan(field), float(NC_FILL),
                          np.round(field / SCALE))
        sst[:] = packed.astype("i2")
        sst.scale_factor = SCALE
        sst.add_offset = 0.0

        pal = ds.createVariable("palette", "u1", ("rgb", "eightbitcolor"))
        pal[:] = _make_palette()
    return path


@pytest.fixture()
def mini_source(mini_viirs_path):
    from ncsight.core import NcSource
    src = NcSource(mini_viirs_path)
    yield src
    src.close()


def _render_draw(spec, source):
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    res = render(spec, source)
    # style.new_figure 直接构造 Figure（非 pyplot），这里挂一个 Agg canvas 以便量 bbox
    FigureCanvasAgg(res.fig)
    res.fig.canvas.draw()
    return res


def _finite_fraction(arr) -> float:
    a = np.asarray(arr, dtype="float64")
    return float(np.count_nonzero(np.isfinite(a))) / float(a.size)


class TestColorbarLayout:
    def test_竖直色标标题不与主图经度刻度重叠且不超出右边界(self, mini_source):
        spec = PlotSpec(variable="sst", kind="map", preset="single")
        res = _render_draw(spec, mini_source)
        try:
            cbar_ax = res.fig.axes[-1]
            label = cbar_ax.yaxis.label
            assert label.get_text(), "竖直色标应有标题"
            assert "°C" in label.get_text()
            # 默认侧置旋转 90°，而不是横排压在色标底部
            assert abs(float(label.get_rotation()) - 90.0) < 1e-6
            assert cbar_ax.get_xlabel() == ""

            renderer = res.fig.canvas.get_renderer()
            lb = label.get_window_extent(renderer)
            fig_box = res.fig.bbox
            assert lb.x1 <= fig_box.x1 + 1.0, "色标标题超出画布右边界被截断"
            assert lb.x0 >= fig_box.x0 - 1.0
            for tick in res.ax.get_xticklabels():
                if not tick.get_text():
                    continue
                tb = tick.get_window_extent(renderer)
                assert not lb.overlaps(tb), (
                    "色标标题与主图经度刻度标签重叠：%r vs %r"
                    % (lb.bounds, tb.bounds))
        finally:
            plt.close(res.fig)

    def test_clean样式带极细浅灰外框(self, mini_source):
        spec = PlotSpec(variable="sst", kind="map", preset="single")
        res = _render_draw(spec, mini_source)
        try:
            cbar = res.mappable.colorbar
            assert cbar is not None
            assert float(cbar.outline.get_linewidth()) == pytest.approx(0.5)
            rgba = cbar.outline.get_edgecolor()
            expected = matplotlib.colors.to_rgba("#cbd5e1")
            assert np.allclose(rgba, expected, atol=1e-3)
        finally:
            plt.close(res.fig)


class TestRangeAndTicks:
    def test_异常偏宽建议范围自动收敛并写入warning(self, mini_source):
        fd = mini_source.read_field("sst")
        valid = np.asarray(fd.values, dtype="float64")
        valid = valid[np.isfinite(valid)]
        p1, p99 = np.percentile(valid, 1), np.percentile(valid, 99)

        spec = PlotSpec(variable="sst", kind="map", preset="single")
        res = _render_draw(spec, mini_source)
        try:
            norm = res.mappable.norm
            assert norm.vmax < 36.0, "display_max=45 应被自动收敛"
            assert norm.vmax >= p99 - 1e-6
            assert norm.vmin <= p1 + 1e-6
            assert any(("收敛" in w or "建议上限" in w)
                       for w in res.warnings), res.warnings
            assert any("°C" in w for w in res.warnings)
        finally:
            plt.close(res.fig)

    def test_fit_data强制贴合1到99分位(self, mini_source):
        fd = mini_source.read_field("sst")
        valid = np.asarray(fd.values, dtype="float64")
        valid = valid[np.isfinite(valid)]
        p1, p99 = np.percentile(valid, 1), np.percentile(valid, 99)

        warnings = []
        lo, hi = compute_range(fd, PlotSpec(variable="sst", fit_data=True),
                               warnings=warnings)
        assert lo == pytest.approx(p1, rel=1e-6, abs=1e-6)
        assert hi == pytest.approx(p99, rel=1e-6, abs=1e-6)
        assert warnings, "忽略文件建议范围应写入 warning"

        spec = PlotSpec(variable="sst", kind="map", fit_data=True,
                        preset="single")
        res = _render_draw(spec, mini_source)
        try:
            assert res.mappable.norm.vmin == pytest.approx(p1, rel=1e-6, abs=1e-6)
            assert res.mappable.norm.vmax == pytest.approx(p99, rel=1e-6, abs=1e-6)
        finally:
            plt.close(res.fig)

    def test_默认刻度圆整而非零碎bin边界(self, mini_source):
        spec = PlotSpec(variable="sst", kind="map", preset="single")
        res = _render_draw(spec, mini_source)
        try:
            ticks = np.asarray(res.mappable.colorbar.get_ticks(), dtype="float64")
            assert ticks.size >= 3
            # 默认范围约 -2~32，刻度应为 0/5/10/… 这样的圆整值
            assert np.all(np.abs(ticks / 5.0 - np.round(ticks / 5.0)) < 1e-6), ticks
        finally:
            plt.close(res.fig)


class TestGeoAndLayering:
    def test_PlateCarree等比例且经纬度刻度含度数符号(self, mini_source):
        spec = PlotSpec(variable="sst", kind="map", preset="single")
        res = _render_draw(spec, mini_source)
        try:
            assert res.ax.get_aspect() == pytest.approx(1.0)
            xlabels = [t.get_text() for t in res.ax.get_xticklabels()
                       if t.get_text()]
            ylabels = [t.get_text() for t in res.ax.get_yticklabels()
                       if t.get_text()]
            assert any("°" in s for s in xlabels), xlabels
            assert any("°" in s for s in ylabels), ylabels
            assert any(s.endswith(("E", "W")) or s == "0°" for s in xlabels)
            assert any(s.endswith(("N", "S")) or s == "0°" for s in ylabels)
        finally:
            plt.close(res.fig)

    def test_陆地海洋云洞清晰分层(self, mini_source):
        assert style.COLORS["land"] != style.COLORS["ocean"]
        assert style.COLORS["ocean"] != "#ffffff"
        spec = PlotSpec(variable="sst", kind="map", preset="single")
        res = _render_draw(spec, mini_source)
        try:
            # 地图底色为极淡冷灰，而不是纯白
            face = matplotlib.colors.to_rgba(res.ax.get_facecolor())
            white = matplotlib.colors.to_rgba("#ffffff")
            assert not np.allclose(face, white, atol=1e-3)
            # 陆地多边形存在且位于数据层（zorder=3）下方
            from matplotlib.collections import PolyCollection
            polys = [c for c in res.ax.collections
                     if isinstance(c, PolyCollection)]
            assert polys, "默认应绘制陆地填色多边形"
            assert all(c.get_zorder() < 3 for c in polys)
            # 地图路径下数据缺测透明，让陆地/海洋底色透出
            bad = res.mappable.cmap.get_bad()
            assert bad[3] == pytest.approx(0.0)
        finally:
            plt.close(res.fig)

    def test_智能色表推荐与embedded显式选择(self, mini_source):
        auto_spec = PlotSpec(variable="sst", kind="map", preset="single")
        res = _render_draw(auto_spec, mini_source)
        try:
            name = res.mappable.cmap.name
            assert name in ("thermal", "inferno", "plasma"), name
            assert name != "OBPG_palette"
        finally:
            plt.close(res.fig)

        emb_spec = PlotSpec(variable="sst", kind="map", cmap="embedded",
                            preset="single")
        res = _render_draw(emb_spec, mini_source)
        try:
            assert res.mappable.cmap.name == "OBPG_palette"
        finally:
            plt.close(res.fig)


class TestCoarsenNanmean:
    def test_稀疏云洞场有效像元覆盖率显著高于stride(self):
        rng = np.random.default_rng(7)
        ny, nx = 256, 512
        values = rng.normal(20.0, 4.0, size=(ny, nx))
        values[rng.random((ny, nx)) < 0.80] = np.nan
        fd = FieldData(
            "sst", values,
            x=np.linspace(-179.0, 179.0, nx),
            y=np.linspace(89.0, -89.0, ny),
            x_name="lon", y_name="lat",
            x_role=AxisRole.LON, y_role=AxisRole.LAT,
            units="degree_C",
        )
        limit = 4096
        stride_fd = coarsen_field(fd, limit, method="stride")
        nan_fd = coarsen_nanmean(fd, limit)

        assert nan_fd.values.shape == stride_fd.values.shape
        assert nan_fd.values.shape[0] * nan_fd.values.shape[1] <= limit
        assert nan_fd.values.shape == (nan_fd.y.size, nan_fd.x.size)
        assert nan_fd.x[0] > nan_fd.x[-1] or nan_fd.x[0] < nan_fd.x[-1]
        assert nan_fd.y[0] > nan_fd.y[-1], "递减纬度方向应保持"

        cov_nan = _finite_fraction(nan_fd.values)
        cov_stride = _finite_fraction(stride_fd.values)
        assert cov_nan > cov_stride * 1.4, (
            "nanmean 覆盖率 %.3f 应显著高于 stride %.3f" % (cov_nan, cov_stride))
        # 聚合值应落在原始有效值合理区间
        finite = nan_fd.values[np.isfinite(nan_fd.values)]
        assert finite.min() >= np.nanmin(values) - 1e-6
        assert finite.max() <= np.nanmax(values) + 1e-6

    def test_全缺测块保持NaN(self):
        values = np.ones((20, 20), dtype="float64") * 10.0
        values[:10, :] = np.nan
        fd = FieldData("sst", values, x=np.arange(20.0), y=np.arange(20.0))
        out = coarsen_nanmean(fd, max_cells=25)
        assert np.isnan(out.values[0, :]).all(), "无有效数据的块必须保持 NaN"
        assert np.allclose(out.values[-1, :], 10.0)


class TestResolutionAndWarnings:
    def test_自适应分辨率按跨度选择(self):
        assert OverlaySpec().resolution == "auto"
        assert OverlaySpec().land is True
        assert resolve_resolution("auto", [0, 120, -10, 10]) == "110m"
        assert resolve_resolution("auto", None) == "110m"
        assert resolve_resolution("auto", [100, 160, 0, 30]) == "50m"
        assert resolve_resolution("auto", [120, 140, 10, 30]) == "10m"
        # 显式精度保持兼容
        assert resolve_resolution("50m", [120, 140, 10, 30]) == "50m"
        assert resolve_resolution("10m", [0, 180, -90, 90]) == "10m"

    def test_离线缓存缺失高精度时降级并告警(self, monkeypatch):
        from ncsight.core import overlay as ov_mod
        monkeypatch.setattr(ov_mod, "has_offline_basemap",
                            lambda r="110m": r == "50m")
        warnings = []
        res = resolve_resolution("auto", [120, 140, 10, 30],
                                 warnings=warnings)
        assert res == "50m"
        assert warnings and "降级" in warnings[0]

    def test_warnings记录掩膜异常(self, mini_source, monkeypatch):
        from ncsight.core import mask as mask_mod

        def _boom(*args, **kwargs):
            raise RuntimeError("mask boom")

        monkeypatch.setattr(mask_mod, "land_mask", _boom)
        spec = PlotSpec(variable="sst", kind="map", mask_land=True,
                        preset="single")
        res = _render_draw(spec, mini_source)
        try:
            assert any(("陆地掩膜" in w and "mask boom" in w)
                       for w in res.warnings), res.warnings
        finally:
            plt.close(res.fig)

    def test_warnings记录底图缺失降级(self, mini_source, monkeypatch):
        from ncsight.core import overlay as ov_mod
        monkeypatch.setattr(ov_mod, "natural_earth_segments",
                            lambda *a, **k: [])
        spec = PlotSpec(variable="sst", kind="map", preset="single")
        res = _render_draw(spec, mini_source)
        try:
            assert any("未能加载" in w for w in res.warnings), res.warnings
        finally:
            plt.close(res.fig)

    def test_单位与标题格式化(self):
        assert _format_units("degree_C") == "°C"
        assert _format_units("degrees_C") == "°C"
        assert _format_units("degC") == "°C"
        assert _format_units("degrees_celsius") == "°C"
        assert _format_units("degrees_north") == "°N"
        assert _format_units("degrees_east") == "°E"
        assert _format_units("m") == "m"
        fd = FieldData("sst", np.zeros((2, 2)), x=np.arange(2.0),
                       y=np.arange(2.0), long_name="Sea Surface Temperature",
                       units="degree_C")
        assert format_caption(fd) == "Sea Surface Temperature (°C)"
