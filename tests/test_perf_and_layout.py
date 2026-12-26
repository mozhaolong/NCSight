# -*- coding: utf-8 -*-
"""P2-T1 性能与布局回归测试。

覆盖：
  1. 规则 1D 等距网格精准判定与 imshow 快车道（含递减/递增纬度、递减经度、
     与 pcolormesh 像素坐标一致性、非均匀网格安全回退）；
  2. 线程安全 FieldCache 命中率、LRU/字节驱逐、缓存隔离与文件变化失效；
  3. 地图渲染接入缓存后二次改色表零重复读盘、零重复降采样；
  4. 统一取消契约 RenderCancelledError 与 PlotSpec 新字段；
  5. 时序复杂多图（主图 + 距平 + 季节循环 + 功率谱 + 四张统计表）
     的 Y/X 文字零黏连、底部摘要卡片零压轴，以及 FieldData 直接渲染。
"""

from __future__ import annotations

import os

import matplotlib

matplotlib.use("Agg")

import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import numpy as np
import pytest

from ncsight.core import FieldData, PlotSpec, render
from ncsight.core.cache import (FieldCache, cache_stats, clear_field_cache,
                                make_field_cache_key)
from ncsight.core.detect import AxisRole
from ncsight.core.plot import map_plot as map_plot_mod
from ncsight.core.plot.base import (RenderCancelledError, check_text_overlaps,
                                    ensure_multi_axes_layout,
                                    layout_multi_axes)
from ncsight.core.plot.map_plot import _is_uniform_1d_grid
from ncsight.core.plot.series_plot import _short_ylabel
from ncsight.core.series import TimeSeries


@pytest.fixture(autouse=True)
def _clean_global_cache():
    """每个测试前后清空全局场缓存，避免跨测试相互干扰。"""
    clear_field_cache()
    yield
    clear_field_cache()


# ----------------------------------------------------------------------
# 构造辅助
# ----------------------------------------------------------------------
def _make_grid_fd(ny=12, nx=24, y_desc=True, x_desc=False,
                  nonuniform=False) -> FieldData:
    x = np.linspace(-172.0, 172.0, nx)
    y = np.linspace(85.0, -85.0, ny) if y_desc else np.linspace(-85.0, 85.0, ny)
    if nonuniform:
        # 人为制造相邻步长 > 5% 的抖动
        x = x + np.linspace(0.0, 6.0, nx) ** 1.5
        x = np.sort(x)
    vals = (np.arange(ny * nx, dtype="float64").reshape(ny, nx) + 1.0)
    if x_desc:
        x = x[::-1].copy()
        vals = vals[:, ::-1].copy()
    return FieldData(
        "sst", vals, x=x, y=y, x_name="lon", y_name="lat",
        x_role=AxisRole.LON, y_role=AxisRole.LAT,
        long_name="Sea Surface Temperature", units="degree_C",
    )


def _mk_ts(n=36, slope=0.8, amp=3.0, peak=8, seed=1) -> TimeSeries:
    rng = np.random.default_rng(seed)
    months = [(2018 + k // 12, k % 12 + 1) for k in range(n)]
    time = np.array([np.datetime64("%04d-%02d-15" % m, "s") for m in months],
                    dtype="datetime64[s]")
    ty = np.arange(n) / 12.0
    m = np.array([mm for _y, mm in months])
    vals = (20.0 + slope * ty
            + amp * np.cos(2 * np.pi * (m - peak) / 12.0)
            + rng.normal(0, 0.3, n))
    return TimeSeries(time=time, values=vals, units="degree_C",
                      variable="sst", label="sst 区域平均",
                      time_source="filename")


# ----------------------------------------------------------------------
# 1. 均匀网格判定
# ----------------------------------------------------------------------
class TestUniformGridDetection:
    def test_均匀递增与递减float32网格通过(self):
        lon = np.linspace(-180.0, 180.0, 720).astype("f4")
        lat_desc = np.linspace(90.0, -90.0, 360).astype("f4")
        lat_asc = lat_desc[::-1]
        assert _is_uniform_1d_grid(lon, lat_desc) is True
        assert _is_uniform_1d_grid(lon, lat_asc) is True
        assert _is_uniform_1d_grid(lon[::-1], lat_desc) is True

    def test_真实VIIRS风格网格容差通过(self):
        # 4320 点 f4 网格压缩到小尺寸，仍保留 float32 舍入抖动特征
        lat = np.linspace(89.97916412, -89.97917175, 300).astype("f4")
        lon = np.linspace(-179.97917175, 179.97917175, 600).astype("f4")
        assert _is_uniform_1d_grid(lon, lat) is True

    def test_非均匀网格被拒绝(self):
        good = np.linspace(0.0, 10.0, 50)
        bad = good.copy()
        bad[25:] += np.linspace(0.0, 0.8, 25)   # 后半段步长显著变宽
        assert _is_uniform_1d_grid(good, bad) is False
        # 相邻差分相对偏差 > 1e-2
        jag = good.copy()
        jag[-1] += 0.5
        assert _is_uniform_1d_grid(good, jag) is False

    def test_2D曲线网格与退化输入被拒绝(self):
        X, Y = np.meshgrid(np.linspace(-10, 10, 20), np.linspace(-10, 10, 15))
        assert _is_uniform_1d_grid(X, Y) is False
        one = np.array([1.0])
        two = np.array([1.0, 2.0])
        assert _is_uniform_1d_grid(two, one) is False
        assert _is_uniform_1d_grid(one, two) is False
        # 非单调（先增后减）
        nonmono = np.array([0.0, 1.0, 2.0, 1.5, 3.0])
        assert _is_uniform_1d_grid(two, nonmono) is False
        # 含 NaN
        nan_axis = np.array([0.0, 1.0, np.nan, 3.0])
        assert _is_uniform_1d_grid(two, nan_axis) is False


# ----------------------------------------------------------------------
# 2. imshow 快车道
# ----------------------------------------------------------------------
class TestImshowFastLane:
    def _render(self, fd, **kw):
        spec = PlotSpec(variable="sst", kind="map", preset="single",
                        cmap="viridis", vmin=0.0, vmax=400.0, **kw)
        return render(spec, fd)

    def test_递减纬度走AxesImage且origin为upper(self):
        fd = _make_grid_fd(y_desc=True)
        res = self._render(fd)
        try:
            assert len(res.ax.images) >= 1, "规则网格应走 imshow（AxesImage）"
            img = res.ax.images[0]
            assert img.origin == "upper"
            ext = img.get_extent()
            xs = np.asarray(fd.x, dtype="float64")
            ys = np.asarray(fd.y, dtype="float64")
            dx = abs(xs[-1] - xs[0]) / (xs.size - 1)
            dy = abs(ys[-1] - ys[0]) / (ys.size - 1)
            expected = [xs.min() - dx / 2, xs.max() + dx / 2,
                        ys.min() - dy / 2, ys.max() + dy / 2]
            assert np.allclose(ext, expected, rtol=1e-9, atol=1e-9)
            arr = np.ma.filled(np.ma.asarray(img.get_array(),
                                             dtype="float64"), np.nan)
            assert np.allclose(arr, fd.values, equal_nan=True)
            # 兼容 get_coordinates 访问
            coords = img.get_coordinates()
            assert coords.shape == (fd.values.shape[0], fd.values.shape[1], 2)
            assert float(coords[..., 0].min()) >= expected[0]
            assert float(coords[..., 0].max()) <= expected[1]
        finally:
            plt.close(res.fig)

    def test_递增纬度origin为lower且数值方向正确(self):
        fd = _make_grid_fd(y_desc=False)
        assert fd.y[0] < fd.y[-1]
        res = self._render(fd)
        try:
            img = res.ax.images[0]
            assert img.origin == "lower"
            arr = np.ma.filled(np.ma.asarray(img.get_array(),
                                             dtype="float64"), np.nan)
            assert np.allclose(arr, fd.values, equal_nan=True)
            # 南侧（较低纬度）位于数值数组第 0 行
            assert arr[0, 0] < arr[-1, 0]
        finally:
            plt.close(res.fig)

    def test_递减经度沿列翻转后像素方向正确(self):
        fd = _make_grid_fd(x_desc=True, y_desc=True)
        assert fd.x[0] > fd.x[-1]
        expected_physical = fd.values[:, ::-1]
        res = self._render(fd)
        try:
            img = res.ax.images[0]
            arr = np.ma.filled(np.ma.asarray(img.get_array(),
                                             dtype="float64"), np.nan)
            # 原始物理场（列0=最西侧）应与翻转后的数据一致
            assert np.allclose(arr, expected_physical, equal_nan=True)
        finally:
            plt.close(res.fig)

    def test_与pcolormesh像素坐标与数值一致(self, monkeypatch):
        fd = _make_grid_fd(y_desc=True, x_desc=False)
        res_img = self._render(fd)
        try:
            assert len(res_img.ax.images) >= 1
            img = res_img.ax.images[0]
            ext = np.asarray(img.get_extent(), dtype="float64")
            arr_img = np.ma.filled(np.ma.asarray(img.get_array(),
                                                 dtype="float64"), np.nan)
        finally:
            plt.close(res_img.fig)

        monkeypatch.setattr(map_plot_mod, "_is_uniform_1d_grid",
                            lambda x, y: False)
        res_mesh = self._render(fd)
        try:
            assert len(res_mesh.ax.images) == 0, "回退路径不应再生成图像"
            assert res_mesh.ax.collections, "回退路径应生成 pcolormesh"
            mesh = res_mesh.mappable
            coords = np.asarray(mesh.get_coordinates(), dtype="float64")
            mesh_ext = np.array([
                coords[..., 0].min(), coords[..., 0].max(),
                coords[..., 1].min(), coords[..., 1].max(),
            ], dtype="float64")
            assert np.allclose(ext, mesh_ext, rtol=1e-6, atol=1e-6)
            # 两路径网格形状与有限值统计应一致
            mesh_arr = np.ma.filled(np.ma.asarray(mesh.get_array(),
                                                  dtype="float64"), np.nan)
            assert mesh_arr.size == arr_img.size
            assert np.isclose(np.nanmin(mesh_arr), np.nanmin(arr_img))
            assert np.isclose(np.nanmax(mesh_arr), np.nanmax(arr_img))
        finally:
            plt.close(res_mesh.fig)

    def test_非均匀网格自动回退pcolormesh(self):
        fd = _make_grid_fd(nonuniform=True)
        assert _is_uniform_1d_grid(fd.x, fd.y) is False
        res = self._render(fd)
        try:
            assert len(res.ax.images) == 0
            assert len(res.ax.collections) >= 1
            assert res.mappable is not None
        finally:
            plt.close(res.fig)

    def test_imshow兼容MaskedArray掩膜缺测(self):
        fd = _make_grid_fd(ny=8, nx=12)
        masked = np.ma.array(fd.values, mask=False)
        masked.mask[2, 3] = True
        fd.values = masked
        res = self._render(fd)
        try:
            assert len(res.ax.images) >= 1
            arr = np.asarray(res.ax.images[0].get_array(), dtype="float64")
            assert np.isnan(arr[2, 3]), "掩膜缺测应转为 NaN"
            assert np.isfinite(arr[0, 0])
        finally:
            plt.close(res.fig)


# ----------------------------------------------------------------------
# 3. FieldCache
# ----------------------------------------------------------------------
class TestFieldCache:
    def test_命中率LRU驱逐与统计(self):
        cache = FieldCache(max_entries=2, max_bytes=10_000_000)
        a = _make_grid_fd(4, 6)
        b = _make_grid_fd(4, 6)
        c = _make_grid_fd(4, 6)
        cache.put("a", a)
        cache.put("b", b)
        assert cache.get("a") is not None
        st = cache.stats()
        assert st["hits"] == 1 and st["misses"] == 0 and st["entries"] == 2
        # 访问过 a 后 b 最旧，写入 c 应驱逐 b
        cache.put("c", c)
        assert cache.get("b") is None
        assert cache.get("a") is not None
        assert cache.get("c") is not None
        st = cache.stats()
        assert st["evictions"] == 1
        assert st["hits"] == 3 and st["misses"] == 1
        assert st["hit_rate"] == pytest.approx(0.75)

    def test_字节上限驱逐(self):
        one = _make_grid_fd(10, 10)
        nbytes = int(np.asarray(one.values).nbytes)
        cache = FieldCache(max_entries=8, max_bytes=nbytes * 2 + 10)
        cache.put("k1", one)
        cache.put("k2", one)
        cache.put("k3", one)
        st = cache.stats()
        assert st["entries"] <= 2
        assert st["bytes"] <= cache.max_bytes
        # 单条本身超过总上限时不入缓存
        tiny = FieldCache(max_entries=8, max_bytes=16)
        tiny.put("big", one)
        assert tiny.stats()["entries"] == 0

    def test_缓存隔离修改返回数组不污染(self):
        cache = FieldCache(max_entries=4, max_bytes=10_000_000)
        fd = _make_grid_fd(5, 7)
        original = fd.values.copy()
        cache.put("k", fd)
        # 写入后修改原对象也不应污染缓存（put 存储独立副本）
        fd.values[0, 0] = -999.0
        fd.attrs["hacked"] = True
        got1 = cache.get("k")
        assert got1 is not None
        assert got1 is not fd
        assert np.allclose(got1.values, original)
        # 修改返回数组 / 坐标 / 元数据均不影响缓存
        got1.values[0, 0] = 123456.0
        got1.x[0] = 999.0
        got1.attrs["hacked"] = True
        got2 = cache.get("k")
        assert got2 is not None
        assert np.allclose(got2.values, original)
        assert float(got2.x[0]) != 999.0
        assert "hacked" not in got2.attrs

    def test_文件变化使缓存键失效(self, tmp_path):
        p = tmp_path / "field.nc"
        p.write_bytes(b"abc")
        k1 = make_field_cache_key(str(p), "sst", select={"time": 0},
                                  bbox=[0, 10, 0, 10], target_cells=1000,
                                  mask_key={"land": False})
        assert len(k1) == 8
        assert k1[0] == os.path.abspath(str(p))
        assert k1[3] == "sst"
        assert k1[6] == 1000
        # 同参数键稳定
        k1b = make_field_cache_key(str(p), "sst", select={"time": 0},
                                   bbox=[0, 10, 0, 10], target_cells=1000,
                                   mask_key={"land": False})
        assert k1 == k1b
        # 文件内容变化（大小/mtime 变化）后键必须变化
        p.write_bytes(b"abcdefghij")
        k2 = make_field_cache_key(str(p), "sst", select={"time": 0},
                                  bbox=[0, 10, 0, 10], target_cells=1000,
                                  mask_key={"land": False})
        assert k2 != k1
        assert k2[1] != k1[1] or k2[2] != k1[2]
        # 不同变量/区域/目标格点/掩膜键也必须区分
        assert make_field_cache_key(str(p), "temp", select={"time": 0},
                                    bbox=[0, 10, 0, 10], target_cells=1000,
                                    mask_key={"land": False}) != k2
        assert make_field_cache_key(str(p), "sst", select={"time": 0},
                                    bbox=[0, 20, 0, 10], target_cells=1000,
                                    mask_key={"land": False}) != k2
        assert make_field_cache_key(str(p), "sst", select={"time": 0},
                                    bbox=[0, 10, 0, 10], target_cells=500,
                                    mask_key={"land": False}) != k2
        assert make_field_cache_key(str(p), "sst", select={"time": 0},
                                    bbox=[0, 10, 0, 10], target_cells=1000,
                                    mask_key={"land": True}) != k2

    def test_地图两次渲染命中缓存零重复读盘降采样(self, sample_path,
                                                     monkeypatch):
        from ncsight.core import NcSource
        with NcSource(sample_path) as src:
            spec1 = PlotSpec(variable="sst", kind="map", preset="single",
                             screen_cells=200, cmap="viridis",
                             vmin=0.0, vmax=30.0, title="第一次")
            res1 = render(spec1, src)
            plt.close(res1.fig)
            assert cache_stats()["entries"] == 1

            def _boom(*args, **kwargs):
                raise AssertionError("缓存命中后不应再次读盘/降采样")

            monkeypatch.setattr(NcSource, "read_field", _boom)
            monkeypatch.setattr(NcSource, "plan_read_window", _boom)
            monkeypatch.setattr(map_plot_mod, "prepare_field", _boom)

            spec2 = PlotSpec(variable="sst", kind="map", preset="single",
                             screen_cells=200, cmap="magma",
                             vmin=5.0, vmax=25.0, title="第二次改色表")
            res2 = render(spec2, src)
            try:
                assert res2.mappable is not None
                assert res2.mappable.cmap.name == "magma"
                assert res2.mappable.norm.vmin == pytest.approx(5.0)
                assert res2.mappable.norm.vmax == pytest.approx(25.0)
                assert len(res2.ax.images) >= 1
                assert cache_stats()["hits"] >= 1
            finally:
                plt.close(res2.fig)


# ----------------------------------------------------------------------
# 4. 取消契约与 FieldData 直通
# ----------------------------------------------------------------------
class TestRenderContract:
    def test_on_cancel立即抛出RenderCancelledError(self, source):
        with pytest.raises(RenderCancelledError, match="渲染已取消"):
            render(PlotSpec(variable="sst", kind="map", preset="single"),
                   source, on_cancel=lambda: True)
        # 时序路径同样在入口立即取消
        with pytest.raises(RenderCancelledError, match="渲染已取消"):
            render(PlotSpec(kind="series", variable="sst",
                            indicators=["summary"]),
                   _mk_ts(12), on_cancel=lambda: True)

    def test_PlotSpec新增字段默认值与往返(self):
        s = PlotSpec()
        assert s.series_quality_var is None
        assert s.series_quality_accept == "0:2"
        assert s.series_min_valid_fraction == 0.0
        assert s.series_workers == 1
        assert s.series_cache_path is None
        assert s.composite_stat == ""
        s2 = PlotSpec(variable="sst", series_quality_var="qual_sst",
                      series_quality_accept="0:1",
                      series_min_valid_fraction=0.2,
                      series_workers=4,
                      series_cache_path="cache.jsonl",
                      composite_stat="median")
        back = PlotSpec.from_dict(s2.to_dict())
        assert back.series_quality_var == "qual_sst"
        assert back.series_quality_accept == "0:1"
        assert back.series_min_valid_fraction == pytest.approx(0.2)
        assert back.series_workers == 4
        assert back.series_cache_path == "cache.jsonl"
        assert back.composite_stat == "median"

    def test_FieldData直接走完整地图渲染链路(self):
        fd = _make_grid_fd(ny=10, nx=20, y_desc=True)
        res = render(PlotSpec(variable="", kind="map", preset="single",
                              cmap="thermal", vmin=0.0, vmax=300.0), fd)
        try:
            assert res.data is not None
            assert res.spec.variable == "sst"
            assert len(res.ax.images) >= 1
            assert res.mappable is not None
            # 底图与色标链路同样完整
            assert any(hasattr(c, "get_paths") for c in res.ax.collections)
            assert res.fig.axes[-1] is not res.ax
        finally:
            plt.close(res.fig)

    def test_FieldData带quality_var显式写入警告不静默(self):
        fd = _make_grid_fd(ny=10, nx=20)
        spec = PlotSpec(variable="sst", kind="map", preset="single",
                        quality_var="qual_sst", quality_accept="0:1")
        res = render(spec, fd)
        try:
            assert res.warnings, "FieldData 直通遇 quality_var 不得静默跳过"
            assert any(("qual_sst" in w and "质量变量" in w)
                       for w in res.warnings), res.warnings
            assert len(res.ax.images) >= 1
        finally:
            plt.close(res.fig)

    def test_mask缓存键纳入shapefile变化(self, tmp_path):
        shp = tmp_path / "mask.shp"
        shp.write_bytes(b"abc")
        spec = PlotSpec(variable="sst", mask_shapefile=str(shp))
        k1 = map_plot_mod._mask_cache_key(spec)
        shp.write_bytes(b"abcdefghij")
        k2 = map_plot_mod._mask_cache_key(spec)
        assert k1[2] == str(shp)
        assert k1[3] != k2[3], "shapefile 内容/大小变化应改变缓存键"


# ----------------------------------------------------------------------
# 5. 屏幕预览与全分辨率导出范围严格一致
# ----------------------------------------------------------------------
class TestRangeConsistency:
    @pytest.mark.parametrize("fit_data", [False, True])
    def test_冷启动缓存命中与全分辨率导出范围一致(self, source, fit_data):
        spec_full = PlotSpec(variable="sst", kind="map", preset="single",
                             cmap="thermal", screen_cells=0,
                             fit_data=fit_data)
        res_full = render(spec_full, source)
        try:
            full_range = (float(res_full.mappable.norm.vmin),
                          float(res_full.mappable.norm.vmax))
            full_size = res_full.data.values.size
        finally:
            plt.close(res_full.fig)

        clear_field_cache()
        spec_screen = PlotSpec(variable="sst", kind="map", preset="single",
                               cmap="thermal", screen_cells=200,
                               fit_data=fit_data)
        res_screen = render(spec_screen, source)
        try:
            screen_range = (float(res_screen.mappable.norm.vmin),
                            float(res_screen.mappable.norm.vmax))
            assert res_screen.data.values.size < full_size, "应实际触发屏幕降采样"
        finally:
            plt.close(res_screen.fig)
        assert screen_range == pytest.approx(full_range, rel=0.0, abs=1e-12)

        # 缓存命中后仅改色表/标题，范围仍须与全分辨率导出一致
        spec_hit = PlotSpec(variable="sst", kind="map", preset="single",
                            cmap="magma", screen_cells=200,
                            fit_data=fit_data, title="缓存命中改色表")
        res_hit = render(spec_hit, source)
        try:
            hit_range = (float(res_hit.mappable.norm.vmin),
                         float(res_hit.mappable.norm.vmax))
        finally:
            plt.close(res_hit.fig)
        assert hit_range == pytest.approx(full_range, rel=0.0, abs=1e-12)
        assert cache_stats()["hits"] >= 1

    @pytest.mark.parametrize("fit_data", [False, True])
    def test_FieldData直通屏幕与全分辨率范围一致(self, fit_data):
        rng = np.random.default_rng(7)
        ny, nx = 40, 80
        vals = rng.normal(20.0, 4.0, size=(ny, nx))
        vals[rng.random((ny, nx)) < 0.25] = np.nan
        fd = FieldData(
            "sst", vals,
            x=np.linspace(-170.0, 170.0, nx),
            y=np.linspace(80.0, -80.0, ny),
            x_name="lon", y_name="lat",
            x_role=AxisRole.LON, y_role=AxisRole.LAT,
            long_name="Sea Surface Temperature", units="degree_C",
            attrs={"display_min": -2.0, "display_max": 45.0},
        )

        def _range(screen_cells):
            spec = PlotSpec(variable="sst", kind="map", preset="single",
                            cmap="thermal", screen_cells=screen_cells,
                            fit_data=fit_data)
            res = render(spec, fd)
            try:
                assert len(res.ax.images) >= 1
                return (float(res.mappable.norm.vmin),
                        float(res.mappable.norm.vmax),
                        res.data.values.size)
            finally:
                plt.close(res.fig)

        full_lo, full_hi, full_size = _range(0)
        scr_lo, scr_hi, scr_size = _range(200)
        assert scr_size < full_size, "FieldData 路径应实际触发降采样"
        assert (scr_lo, scr_hi) == pytest.approx((full_lo, full_hi),
                                                 rel=0.0, abs=1e-12)


# ----------------------------------------------------------------------
# 6. 时序多图排版防重叠
# ----------------------------------------------------------------------
class TestSeriesLayout:
    def test_短标签美化单位并两行折行(self):
        s = _short_ylabel("距平 [degree_C]")
        assert "degree_C" not in s and "°C" in s
        lines = s.splitlines()
        assert len(lines) == 2
        assert lines[0] == "距平" and lines[1] == "(°C)"
        assert _short_ylabel("功率") == "功率"
        long = _short_ylabel("Sea Surface Temperature Anomaly [degree_C]")
        assert "°C" in long
        assert len(long.splitlines()) == 2
        assert all(len(line) <= 30 for line in long.splitlines())

    def test_四子面板全部统计表零文字重叠(self):
        ts = _mk_ts(36)
        spec = PlotSpec(
            kind="series", variable="sst",
            indicators=["summary", "mk", "sen", "variability",
                        "anomaly", "seasonal", "spectrum"],
        )
        res = render(spec, ts)
        try:
            fig = res.fig
            plot_axes = [a for a in fig.axes if a.get_label() != "summary"]
            summary_axes = [a for a in fig.axes if a.get_label() == "summary"]
            # 主子图 + 距平 + 季节循环 + 功率谱 = 4 个绘图面板
            assert len(plot_axes) == 4
            assert len(summary_axes) >= 5
            # 日期轴使用 ConciseDateFormatter
            assert isinstance(
                plot_axes[0].xaxis.get_major_formatter(),
                mdates.ConciseDateFormatter)
            # 主图是共享时间轴的上方面板 → 隐藏 X 刻度标签
            main_visible_xt = [t.get_text() for t in plot_axes[0].get_xticklabels()
                               if t.get_visible() and t.get_text().strip()]
            assert main_visible_xt == []
            # 距平面板下方紧接不同横轴（季节循环）→ 保留 X 标签且可见
            anom_visible_xt = [t.get_text() for t in plot_axes[1].get_xticklabels()
                               if t.get_visible() and t.get_text().strip()]
            assert anom_visible_xt, "紧接不同横轴面板的时间面板应保留自身 X 标签"
            # Y 轴标签均含美化后的 °C 或短名称，且为两行以内
            ylabels = [a.get_ylabel() for a in plot_axes]
            assert all(yl and len(yl.splitlines()) <= 2 for yl in ylabels)
            assert any("°C" in yl for yl in ylabels)
            assert any("功率" in yl for yl in ylabels)
            # 底部摘要卡片包含全部统计表
            summary_text = "\n".join(
                t.get_text() for a in summary_axes for t in a.texts)
            for kw in ("统计摘要", "Mann-Kendall", "Sen", "变率与有效自由度",
                       "数据来源"):
                assert kw in summary_text, kw
            # 核心验收：零文字包围盒重叠
            overlaps = check_text_overlaps(fig)
            assert overlaps == [], "检测到文字黏连/压轴：%r" % (overlaps[:10],)
        finally:
            plt.close(res.fig)

    def test_谱图主面板与进度逐指标回报(self):
        ts = _mk_ts(36)
        calls = []
        spec = PlotSpec(kind="spectrum", variable="sst",
                        indicators=["spectrum", "summary"])
        res = render(spec, ts,
                     progress=lambda d, t, m: calls.append((d, t, m)))
        try:
            assert res.indicators and res.indicators[0].key == "spectrum"
            assert calls, "应回报进度"
            assert calls[-1][0] == calls[-1][1], "最终进度应到达终点"
            assert all(calls[i][0] <= calls[i + 1][0]
                       for i in range(len(calls) - 1)), calls
            msgs = [m for _d, _t, m in calls]
            assert any(m.startswith("完成指标 1/2") for m in msgs), msgs
            assert any(m.startswith("完成指标 2/2") for m in msgs), msgs
            # 不再使用旧的预先假发“计算指标”进度
            assert not any("计算指标" in m for m in msgs)
        finally:
            plt.close(res.fig)

    def test_多轴布局助手可调用且幂等(self):
        fig, axes = plt.subplots(2, 1, figsize=(4, 3))
        axes[0].set_ylabel("很长的纵轴标签 [degree_C]")
        axes[1].set_ylabel("另一条纵轴标签 [degree_C]")
        try:
            ret = ensure_multi_axes_layout(fig, list(axes))
            assert ret is fig
            ret2 = layout_multi_axes(fig, list(axes))
            assert ret2 is fig
        finally:
            plt.close(fig)
