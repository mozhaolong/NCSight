# -*- coding: utf-8 -*-
"""Phase 2 P2-T2 回归：空间合成、时序工业化、完整导出、并行批量与动画修复。"""

from __future__ import annotations

import csv
import json
import os
import shutil

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import netCDF4 as nc
import numpy as np
import pytest

from ncsight.cli import main
from ncsight.core import PlotSpec, export as ex
from ncsight.core import indicators as I
from ncsight.core.animate import AnimationCancelledError, animate
from ncsight.core.batch import batch_run
from ncsight.core.composite import (CompositeCancelledError, group_paths_by_period,
                                    spatial_composite)
from ncsight.core.reader import NcSource
from ncsight.core.series import (SeriesBuilder, SeriesCancelledError,
                                 TimeSeries)


FILL = -9999.0


def _write_field_nc(path: str, values, qual=None, lat=None, lon=None,
                    time_days=None) -> str:
    """写一个带 lat/lon 与可选 qual_sst 的迷你二维场。"""
    arr = np.asarray(values, dtype="float64")
    ny, nx = arr.shape
    if lat is None:
        lat = np.linspace(30.0, -30.0, ny)
    if lon is None:
        lon = np.linspace(-60.0, 60.0, nx)
    with nc.Dataset(path, "w") as ds:
        ds.createDimension("lat", ny)
        ds.createDimension("lon", nx)
        if time_days is not None:
            ds.createDimension("time", 1)
            tv = ds.createVariable("time", "f4", ("time",))
            tv.units = "days since 2018-01-01"
            tv[:] = np.array([time_days], dtype="f4")
        la = ds.createVariable("lat", "f4", ("lat",))
        la.units = "degrees_north"
        la.standard_name = "latitude"
        la[:] = np.asarray(lat, dtype="f4")
        lo = ds.createVariable("lon", "f4", ("lon",))
        lo.units = "degrees_east"
        lo.standard_name = "longitude"
        lo[:] = np.asarray(lon, dtype="f4")
        v = ds.createVariable("sst", "f4", ("lat", "lon"), fill_value=FILL)
        v.units = "degree_C"
        v.long_name = "Sea Surface Temperature"
        v.standard_name = "sea_surface_temperature"
        v[:] = np.where(np.isfinite(arr), arr, FILL).astype("f4")
        if qual is not None:
            q = ds.createVariable("qual_sst", "u1", ("lat", "lon"),
                                  fill_value=255)
            q.units = "1"
            q[:] = np.asarray(qual, dtype="u1")
    return str(path)


def _write_multistep_nc(path: str) -> str:
    """写一个 (time=2, lat, lon) 文件：第 1 步全覆盖、第 2 步低覆盖（用于缓存元信息）。"""
    with nc.Dataset(path, "w") as ds:
        ds.createDimension("time", 2)
        ds.createDimension("lat", 3)
        ds.createDimension("lon", 4)
        tv = ds.createVariable("time", "f4", ("time",))
        tv.units = "days since 2018-01-01"
        tv.standard_name = "time"
        tv[:] = np.array([0.0, 1.0], dtype="f4")
        la = ds.createVariable("lat", "f4", ("lat",))
        la.units = "degrees_north"
        la[:] = [20.0, 0.0, -20.0]
        lo = ds.createVariable("lon", "f4", ("lon",))
        lo.units = "degrees_east"
        lo[:] = [-30.0, -10.0, 10.0, 30.0]
        v = ds.createVariable("sst", "f4", ("time", "lat", "lon"),
                              fill_value=FILL)
        v.units = "degree_C"
        v.long_name = "Sea Surface Temperature"
        arr = np.full((2, 3, 4), FILL, dtype="f4")
        arr[0] = 20.0
        arr[1, 0, 0] = 99.0          # 有效覆盖率 1/12 < 0.5，应被跳过并计数
        v[:] = arr
    return str(path)


def _write_time_stack_nc(path: str, ntime: int = 4) -> str:
    """写一个 (time, lat, lon) 三维场，用于动画与 CLI 动画测试。"""
    with nc.Dataset(path, "w") as ds:
        ds.createDimension("time", ntime)
        ds.createDimension("lat", 6)
        ds.createDimension("lon", 10)
        tv = ds.createVariable("time", "f4", ("time",))
        tv.units = "days since 2020-01-01"
        tv.standard_name = "time"
        tv[:] = np.arange(ntime, dtype="f4")
        la = ds.createVariable("lat", "f4", ("lat",))
        la.units = "degrees_north"
        la[:] = np.linspace(40.0, -40.0, 6, dtype="f4")
        lo = ds.createVariable("lon", "f4", ("lon",))
        lo.units = "degrees_east"
        lo[:] = np.linspace(-90.0, 90.0, 10, dtype="f4")
        v = ds.createVariable("sst", "f4", ("time", "lat", "lon"))
        v.units = "degree_C"
        v.long_name = "Sea Surface Temperature"
        base = np.arange(ntime, dtype="f4")[:, None, None] * 3.0 + 15.0
        v[:] = base + np.ones((ntime, 6, 10), dtype="f4")
    return str(path)


def _make_day_files(tmp_path, n: int = 4, shape=(5, 7), prefix="VIIRS",
                    start_day: int = 1):
    rng = np.random.default_rng(2024)
    paths = []
    for i in range(n):
        day = start_day + i
        p = str(tmp_path / ("%s.201801%02d.L3m.nc" % (prefix, day)))
        _write_field_nc(p, rng.normal(20.0, 2.0, shape),
                        qual=np.zeros(shape, dtype="u1"))
        paths.append(p)
    return paths


# ----------------------------------------------------------------------
# 1. 空间合成
# ----------------------------------------------------------------------
class TestCompositeGrouping:
    def test_8day_窗口与月分组(self):
        names = ["VIIRS.201801%02d.L3m.nc" % d for d in range(1, 17)]
        g8 = group_paths_by_period(names, "8d")
        assert len(g8) == 2
        assert len(g8[0][1]) == 8 and len(g8[1][1]) == 8
        assert "8日合成" in g8[0][0]

        months = ["VIIRS.20180115.L3m.nc", "VIIRS.20180102.L3m.nc",
                  "VIIRS.20180203.L3m.nc"]
        gm = group_paths_by_period(months, "monthly")
        assert len(gm) == 2
        assert gm[0][0].startswith("2018-01") and gm[0][1][0].endswith("20180102.L3m.nc")
        assert gm[1][0].startswith("2018-02")

        ga = group_paths_by_period(months, "all")
        assert len(ga) == 1 and len(ga[0][1]) == 3
        with pytest.raises(ValueError):
            group_paths_by_period(months, "bad")

    def test_坏文件与形状不一致进入skipped并告警(self, tmp_path):
        shape = (4, 6)
        p1 = _write_field_nc(str(tmp_path / "A.20180101.nc"),
                             np.ones(shape) * 20.0)
        p2 = _write_field_nc(str(tmp_path / "A.20180102.nc"),
                             np.ones(shape) * 22.0)
        p3 = _write_field_nc(str(tmp_path / "A.20180103.nc"),
                             np.ones((3, 4)) * 25.0)
        p4 = str(tmp_path / "A.20180104.nc")
        with open(p4, "wb") as fh:
            fh.write(b"not a netcdf file")
        res = spatial_composite([p1, p2, p3, p4], variable="sst", stat="mean")
        assert res.n_files == 4 and res.n_ok == 2
        skipped_names = {os.path.basename(p) for p, _r in res.skipped}
        assert "A.20180103.nc" in skipped_names
        assert "A.20180104.nc" in skipped_names
        assert res.warnings
        assert np.allclose(res.field.values, 21.0)


class TestCompositeStreaming:
    def test_去云覆盖率提升且各统计量数值精确(self, tmp_path):
        rng = np.random.default_rng(7)
        shape = (6, 8)
        stack = []
        paths = []
        for i in range(4):
            arr = rng.normal(18.0 + i, 1.5, shape)
            # 每天只保留不同象限，模拟云洞互补
            mask = np.zeros(shape, dtype=bool)
            mask[:shape[0] // 2 if i < 2 else shape[0] // 2, :] = True
            if i % 2 == 0:
                mask[:, :shape[1] // 2] = True
            else:
                mask[:, shape[1] // 2:] = True
            arr = np.where(mask, arr, np.nan)
            p = str(tmp_path / ("VIIRS.201801%02d.L3m.nc" % (i + 1)))
            _write_field_nc(p, arr)
            paths.append(p)
            stack.append(arr)
        st = np.stack(stack, axis=0)
        cnt = np.sum(np.isfinite(st), axis=0)
        single_cover = float(np.isfinite(stack[0]).mean())
        with np.errstate(all="ignore"):
            expect = {
                "mean": np.where(cnt > 0, np.nansum(st, 0) / np.maximum(cnt, 1), np.nan),
                "min": np.where(cnt > 0, np.nanmin(np.where(np.isfinite(st), st, np.inf), 0), np.nan),
                "max": np.where(cnt > 0, np.nanmax(np.where(np.isfinite(st), st, -np.inf), 0), np.nan),
                "std": np.where(cnt > 0, np.nanstd(st, 0), np.nan),
                "median": np.where(cnt > 0, np.nanmedian(st, 0), np.nan),
                "count": np.where(cnt > 0, cnt.astype(float), np.nan),
            }
        for stat in ("mean", "min", "max", "std", "median", "count"):
            res = spatial_composite(paths, variable="sst", stat=stat)
            assert res.stat == stat and res.n_ok == 4 and res.n_files == 4
            assert "2018-01-01" in res.period_label and "2018-01-04" in res.period_label
            got = res.field.values
            np.testing.assert_allclose(got, expect[stat], rtol=1e-5, atol=1e-5,
                                       equal_nan=True)
            assert np.array_equal(res.valid_count.values,
                                  cnt.astype("float64"))
        res_mean = spatial_composite(paths, variable="sst", stat="mean")
        comp_cover = float(np.isfinite(res_mean.field.values).mean())
        assert comp_cover > single_cover + 0.2
        assert comp_cover == pytest.approx(1.0)

    def test_count统计与有效次数场使用独立元数据(self, tmp_path):
        paths = _make_day_files(tmp_path, n=2, shape=(4, 5))
        res = spatial_composite(paths, variable="sst", stat="count")
        for fd in (res.field, res.valid_count):
            assert fd.name.endswith("_count")
            assert "有效观测次数" in fd.long_name
            assert fd.units == "次"
        assert res.field.name == "sst_count"
        assert res.valid_count.name == "sst_count"
        assert np.allclose(res.field.values, 2.0)
        assert np.allclose(res.valid_count.values, 2.0)

    def test_min_count过滤稀疏格点(self, tmp_path):
        arr1 = np.array([[10.0, np.nan], [np.nan, np.nan]])
        p1 = _write_field_nc(str(tmp_path / "V.20180101.nc"), arr1)
        p2 = _write_field_nc(str(tmp_path / "V.20180102.nc"),
                             np.full((2, 2), 30.0))
        res = spatial_composite([p1, p2], variable="sst", min_count=2)
        assert res.field.values[0, 0] == pytest.approx(20.0)
        assert np.isnan(res.field.values[0, 1])
        assert np.isnan(res.field.values[1, 0])
        assert np.isnan(res.field.values[1, 1])
        assert res.valid_count.values[0, 0] == 2
        assert res.valid_count.values[0, 1] == 1
        assert res.valid_count.values[1, 1] == 1
        res2 = spatial_composite([p1], variable="sst", min_count=2)
        assert np.all(np.isnan(res2.field.values))

    def test_质量过滤与取消(self, tmp_path):
        vals = np.full((3, 4), 25.0)
        qual1 = np.zeros((3, 4), dtype="u1")
        qual1[:, 2:] = 3
        p1 = _write_field_nc(str(tmp_path / "Q.20180101.nc"), vals, qual=qual1)
        qual2 = np.zeros((3, 4), dtype="u1")
        qual2[:, :2] = 3
        qual2[:, 2:] = 1
        p2 = _write_field_nc(str(tmp_path / "Q.20180102.nc"), vals + 2, qual=qual2)
        res = spatial_composite([p1, p2], variable="sst", stat="mean",
                                quality_var="qual_sst", quality_accept="0:1")
        # 左半：仅第一个文件合格；右半：仅第二个文件合格
        got = res.field.values
        assert np.allclose(got[:, :2], 25.0)
        assert np.allclose(got[:, 2:], 27.0)

        calls = {"n": 0}

        def _cancel():
            calls["n"] += 1
            return calls["n"] >= 2

        with pytest.raises(CompositeCancelledError):
            spatial_composite([p1, p2], variable="sst", on_cancel=_cancel)


# ----------------------------------------------------------------------
# 2. 时序引擎工业化
# ----------------------------------------------------------------------
class TestSeriesIndustrial:
    def test_质量过滤与缺失率阈值及coverage切片(self, tmp_path):
        # 3 天：day1 全有效；day2 仅 1 格有效（覆盖率低）；day3 大部分有效
        p1 = _write_field_nc(str(tmp_path / "S.20180101.nc"),
                             np.full((4, 5), 20.0))
        arr2 = np.full((4, 5), np.nan)
        arr2[0, 0] = 99.0
        p2 = _write_field_nc(str(tmp_path / "S.20180102.nc"), arr2)
        arr3 = np.full((4, 5), 22.0)
        arr3[0, :] = np.nan
        p3 = _write_field_nc(str(tmp_path / "S.20180103.nc"), arr3)
        ts = SeriesBuilder([p1, p2, p3], variable="sst",
                           min_valid_fraction=0.5).build()
        assert len(ts) == 2
        assert np.allclose(ts.values, [20.0, 22.0])
        assert ts.valid_fraction is not None
        assert np.allclose(ts.valid_fraction, [1.0, 0.75])
        assert ts.meta["skipped_low_coverage"] == 1
        # clean() 同步过滤 valid_fraction
        ts.values[0] = np.nan
        c = ts.clean()
        assert len(c) == 1 and len(c.valid_fraction) == 1
        assert c.valid_fraction[0] == pytest.approx(0.75)

    def test_quality_var过滤生效(self, tmp_path):
        vals = np.full((4, 4), 20.0)
        vals[:, 2:] = 30.0
        qual = np.zeros((4, 4), dtype="u1")
        qual[:, 2:] = 3
        p1 = _write_field_nc(str(tmp_path / "G.20180101.nc"), vals, qual=qual)
        ts = SeriesBuilder([p1], variable="sst", quality_var="qual_sst",
                           quality_accept="0:2").build()
        assert ts.values[0] == pytest.approx(20.0)
        assert ts.valid_fraction[0] == pytest.approx(0.5)

    def test_多进程与单进程结果一致(self, tmp_path):
        rng = np.random.default_rng(11)
        paths = []
        for i in range(4):
            arr = rng.normal(22.0, 2.0, (5, 6))
            arr[rng.random((5, 6)) < 0.25] = np.nan
            p = str(tmp_path / ("W.201801%02d.nc" % (i + 1)))
            _write_field_nc(p, arr)
            paths.append(p)
        t1 = SeriesBuilder(paths, variable="sst", workers=1,
                           min_valid_fraction=0.1).build()
        t2 = SeriesBuilder(paths, variable="sst", workers=2,
                           min_valid_fraction=0.1).build()
        assert np.array_equal(t1.time, t2.time)
        np.testing.assert_allclose(t1.values, t2.values, rtol=1e-10)
        np.testing.assert_allclose(t1.valid_fraction, t2.valid_fraction,
                                   rtol=1e-10)
        assert len(t1) == 4

    def test_JSONL缓存二次命中跳过读盘(self, tmp_path, monkeypatch):
        paths = _make_day_files(tmp_path, n=4)
        cache = str(tmp_path / "series_cache.jsonl")
        t1 = SeriesBuilder(paths, variable="sst", cache_path=cache).build()
        assert os.path.isfile(cache)
        lines = [ln for ln in open(cache, encoding="utf-8").read().splitlines() if ln.strip()]
        assert len(lines) == 4
        rec = json.loads(lines[0])
        assert set(["key", "path", "records"]).issubset(rec.keys())
        assert "skipped_low_coverage" in rec and "time_source" in rec
        assert len(rec["key"]) == 64

        # 即使底层读取完全不可用，命中缓存也应秒续
        def _boom(*a, **kw):
            raise AssertionError("不应重新读取文件")

        monkeypatch.setattr("ncsight.core.series.NcSource", _boom)
        t2 = SeriesBuilder(paths, variable="sst", cache_path=cache).build()
        assert t2.meta["cache_hits"] == 4
        assert np.array_equal(t1.time, t2.time)
        np.testing.assert_allclose(t1.values, t2.values)

    def test_缓存恢复time_source与skipped_low_coverage(self, tmp_path,
                                                       monkeypatch):
        p_multi = _write_multistep_nc(str(tmp_path / "M.20180101.nc"))
        paths = [p_multi]
        for i in range(2, 5):
            p = str(tmp_path / ("M.201801%02d.nc" % i))
            _write_field_nc(p, np.full((3, 4), 20.0 + i), time_days=float(i - 1))
            paths.append(p)
        cache = str(tmp_path / "meta_cache.jsonl")
        t1 = SeriesBuilder(paths, variable="sst", min_valid_fraction=0.5,
                           cache_path=cache).build()
        assert t1.time_source == "variable"
        assert t1.meta["skipped_low_coverage"] == 1

        def _boom(*a, **kw):
            raise AssertionError("不应重新读取文件")

        monkeypatch.setattr("ncsight.core.series.NcSource", _boom)
        t2 = SeriesBuilder(paths, variable="sst", min_valid_fraction=0.5,
                           cache_path=cache).build()
        assert t2.meta["cache_hits"] == 4
        assert t2.time_source == t1.time_source == "variable"
        assert t2.meta["skipped_low_coverage"] == 1
        assert np.array_equal(t1.time, t2.time)
        np.testing.assert_allclose(t1.values, t2.values)

    def test_取消回调抛出可读异常(self, tmp_path):
        paths = _make_day_files(tmp_path, n=2)
        with pytest.raises(SeriesCancelledError):
            SeriesBuilder(paths, variable="sst",
                          on_cancel=lambda: True).build()


# ----------------------------------------------------------------------
# 3. 导出
# ----------------------------------------------------------------------
class TestExportPhase2:
    def _mk_ts(self):
        t = np.array(["2018-01-%02d" % d for d in range(1, 13)],
                     dtype="datetime64[s]")
        vals = np.linspace(20.0, 24.0, 12)
        frac = np.linspace(0.2, 0.9, 12)
        return TimeSeries(time=t, values=vals, label="SST", units="degree_C",
                          variable="sst", stat="mean", time_source="filename",
                          meta={"n_files": 12, "n_ok": 12,
                                "warnings": ["测试告警"],
                                "builder_warnings": ["构建告警"]},
                          valid_fraction=frac)

    def test_export_series_csv新老调用(self, tmp_path):
        ts = self._mk_ts()
        p = ex.export_series_csv(ts, str(tmp_path / "ts.csv"))
        raw = open(p, "rb").read()
        assert raw.startswith(b"\xef\xbb\xbf")
        lines = raw.decode("utf-8-sig").strip().splitlines()
        assert lines[0] == "time,value,valid_fraction"
        rows = list(csv.reader(lines))
        assert len(rows) == 13
        assert rows[1][0].startswith("2018-01-01")
        assert float(rows[1][2]) == pytest.approx(0.2)
        p2 = ex.export_series_csv(ts, str(tmp_path / "ts_meta.csv"),
                                  include_meta=True)
        meta_text = open(p2, encoding="utf-8-sig").read()
        assert "# variable=sst" in meta_text
        assert "time,value,valid_fraction" in meta_text

        p3 = ex.export_series_csv([1.0, 2.0], [3.0, 4.0],
                                  str(tmp_path / "old.csv"),
                                  xlabel="a", ylabel="b")
        old_rows = open(p3, encoding="utf-8-sig").read().strip().splitlines()
        assert old_rows[0] == "a,b" and len(old_rows) == 3

    def test_export_indicators_report三种格式完整无截断(self, tmp_path):
        ts = self._mk_ts()
        inds = I.compute_many(list(I.ALL_INDICATORS), ts)
        assert len(inds) >= 14
        paths = {}
        for fmt in ("csv", "json", "md"):
            p = str(tmp_path / ("report_%s.%s" % (fmt, fmt)))
            paths[fmt] = ex.export_indicators_report(ts, inds, p, fmt=fmt)
            assert os.path.isfile(p) and os.path.getsize(p) > 100
        # CSV 全量表格与元信息
        csv_text = open(paths["csv"], encoding="utf-8-sig").read()
        assert "有效覆盖率均值" in csv_text and "时间跨度" in csv_text
        assert "测试告警" in csv_text and "构建告警" in csv_text
        for r in inds:
            assert r.title in csv_text
            for k, v in (r.table or []):
                assert str(k) in csv_text and str(v) in csv_text
        # JSON 结构化完整
        data = json.loads(open(paths["json"], encoding="utf-8").read())
        assert len(data["indicators"]) == len(inds)
        for src, got in zip(inds, data["indicators"]):
            assert got["key"] == src.key
            assert len(got["table"]) == len(src.table or [])
        # Markdown 包含全部 14 项与深表行
        md_text = open(paths["md"], encoding="utf-8").read()
        assert "共 %d 项" % len(inds) in md_text
        assert "第 12 月均值" in md_text or "最小值" in md_text
        assert "有效覆盖率均值" in md_text
        with pytest.raises(ValueError):
            ex.export_indicators_report(ts, inds, str(tmp_path / "x.txt"), fmt="txt")

    def test_export_grid_csv保留8位有效数字(self, tmp_path):
        arr = np.array([[20.123456789, np.nan], [1.0, 2.0]])
        p = str(tmp_path / "g.csv")
        _write_field_nc(p.replace("g.csv", "g.nc"), arr)
        with NcSource(p.replace("g.csv", "g.nc")) as src:
            fd = src.read_field("sst")
        out = ex.export_grid_csv(fd, str(tmp_path / "grid.csv"))
        text = open(out, encoding="utf-8-sig").read()
        assert "20.123457" in text
        # 旧六位精度会得到 20.1235，不应回退
        assert "20.1235," not in text


# ----------------------------------------------------------------------
# 4. 批量并行 & 动画修复
# ----------------------------------------------------------------------
class TestBatchAndAnimate:
    def test_batch多进程与跳过已存在(self, sample_path, tmp_path):
        data_dir = tmp_path / "data"
        data_dir.mkdir()
        paths = []
        for i in range(3):
            p = str(data_dir / ("b%d.nc" % i))
            shutil.copy(sample_path, p)
            paths.append(p)
        out_dir = str(tmp_path / "figs")
        spec = PlotSpec(variable="sst", kind="map", preset="single")
        res = batch_run(paths, spec, out_dir, pattern="{stem}", fmt="png",
                        dpi=50, workers=2)
        assert res.n_ok == 3 and res.n_fail == 0 and not res.cancelled
        files = sorted(os.listdir(out_dir))
        assert len(files) == 3
        mtimes = {f: os.path.getmtime(os.path.join(out_dir, f)) for f in files}
        res2 = batch_run(paths, spec, out_dir, pattern="{stem}", fmt="png",
                         dpi=50, workers=2, skip_existing=True)
        assert res2.skipped_existing == 3
        assert res2.n_fail == 0
        for f in files:
            assert os.path.getmtime(os.path.join(out_dir, f)) == mtimes[f]

    @pytest.mark.parametrize("workers", [1, 2])
    def test_batch含损坏文件保留打开失败项(self, sample_path, tmp_path,
                                        workers):
        data_dir = tmp_path / ("bad_data_%d" % workers)
        data_dir.mkdir()
        good1 = str(data_dir / "good1.nc")
        good2 = str(data_dir / "good2.nc")
        shutil.copy(sample_path, good1)
        shutil.copy(sample_path, good2)
        bad = str(data_dir / "broken.nc")
        with open(bad, "wb") as fh:
            fh.write(b"this is not a netcdf file")
        spec = PlotSpec(variable="sst", kind="map", preset="single")
        res = batch_run([good1, bad, good2], spec,
                        str(tmp_path / ("bad_figs_%d" % workers)),
                        pattern="{stem}", fmt="png", dpi=40, workers=workers)
        assert res.n_ok == 2 and res.n_fail == 1
        assert len(res.items) == 3
        errs = [it for it in res.items if not it.ok]
        assert len(errs) == 1
        assert errs[0].source_path == bad
        assert "打开失败" in errs[0].error

    def test_cli_batch损坏文件返回非零(self, tmp_path, capsys):
        bad = str(tmp_path / "broken.nc")
        with open(bad, "wb") as fh:
            fh.write(b"not netcdf")
        rc = main(["batch", bad, "-o", str(tmp_path / "out"),
                   "-v", "sst", "--dpi", "40"])
        assert rc == 1
        assert "失败 1" in capsys.readouterr().out

    def test_batch取消标记cancelled(self, sample_path, tmp_path):
        data_dir = tmp_path / "d2"
        data_dir.mkdir()
        paths = []
        for i in range(2):
            p = str(data_dir / ("c%d.nc" % i))
            shutil.copy(sample_path, p)
            paths.append(p)
        spec = PlotSpec(variable="sst", kind="map", preset="single")
        stop = {"flag": False}

        def _prog(done, total, name):
            if done >= 1:
                stop["flag"] = True

        res = batch_run(paths, spec, str(tmp_path / "figs2"),
                        pattern="{stem}", fmt="png", dpi=40,
                        progress=_prog, stop_flag=lambda: stop["flag"])
        assert res.cancelled is True
        assert res.n_ok == 1

    def test_animate拒绝空间维与取消清理与MP4降级真实路径(self, tmp_path, monkeypatch):
        p = _write_time_stack_nc(str(tmp_path / "anim.nc"), ntime=3)
        spec = PlotSpec(variable="sst", kind="map", preset="single")
        n_figs_before = len(plt.get_fignums())
        with NcSource(p) as src:
            with pytest.raises(ValueError):
                animate(spec, src, dim="lat", out_path=str(tmp_path / "x.gif"))
        assert len(plt.get_fignums()) == n_figs_before

        with NcSource(p) as src:
            with pytest.raises(AnimationCancelledError):
                animate(spec, src, dim="time",
                        out_path=str(tmp_path / "cancel.gif"),
                        on_cancel=lambda: True)
        # 异常路径必须关闭 Figure，不能泄漏
        assert len(plt.get_fignums()) == n_figs_before

        # 强制走 MP4 分支并让 ffmpeg 启动失败 → 降级 GIF 且返回真实 .gif 路径
        monkeypatch.setattr("ncsight.core.animate.ffmpeg_available",
                            lambda: True)
        import subprocess

        def _fail_popen(*a, **kw):
            raise OSError("no ffmpeg")

        monkeypatch.setattr(subprocess, "Popen", _fail_popen)
        with NcSource(p) as src:
            real = animate(spec, src, dim="time",
                           out_path=str(tmp_path / "fallback.mp4"),
                           start=0, stop=2, fps=2)
        assert real.lower().endswith(".gif")
        assert os.path.isfile(real) and os.path.getsize(real) > 100
        assert len(plt.get_fignums()) == n_figs_before


# ----------------------------------------------------------------------
# 5. CLI 全面接入
# ----------------------------------------------------------------------
class TestCliPhase2:
    def test_cli_composite与npz和有效天数图(self, tmp_path, capsys):
        paths = _make_day_files(tmp_path, n=4, shape=(5, 7), start_day=1)
        out_png = str(tmp_path / "comp.png")
        out_npz = str(tmp_path / "comp.npz")
        out_cnt = str(tmp_path / "count.png")
        rc = main(["composite", *paths, "-v", "sst", "--stat", "mean",
                   "--period", "8d", "--quality-var", "qual_sst",
                   "--quality-accept", "0:1", "-o", out_png,
                   "--out-npz", out_npz, "--out-count", out_cnt,
                   "--preset", "single", "--dpi", "60"])
        assert rc == 0
        assert os.path.getsize(out_png) > 200
        assert os.path.getsize(out_cnt) > 200
        d = np.load(out_npz)
        assert d["values"].shape == (5, 7)
        out = capsys.readouterr().out
        assert "合成时段" in out and "2018-01-01" in out

    def test_cli_composite_spec(self, tmp_path):
        paths = _make_day_files(tmp_path, n=2, shape=(4, 5))
        sp = str(tmp_path / "comp.yaml")
        PlotSpec(variable="sst", bbox=[-50, 50, -20, 20], preset="single").save(sp)
        out = str(tmp_path / "comp2.png")
        rc = main(["composite", *paths, "--spec", sp, "--dpi", "50",
                   "-o", out, "--out-npz", str(tmp_path / "c2.npz")])
        assert rc == 0 and os.path.getsize(out) > 200

    def test_cli_composite_spec三维切片与max_cells透传(self, tmp_path):
        p = _write_time_stack_nc(str(tmp_path / "V.20180101.nc"), ntime=3)
        # helper 数值：time=2 → 15 + 2*3 + 1 = 22
        sp = str(tmp_path / "slice.yaml")
        PlotSpec(variable="sst", select={"time": 2}, max_cells=10,
                 preset="single").save(sp)
        out = str(tmp_path / "slice.png")
        npz = str(tmp_path / "slice.npz")
        rc = main(["composite", p, "--spec", sp, "--dpi", "40",
                   "-o", out, "--out-npz", npz])
        assert rc == 0 and os.path.getsize(out) > 200
        d = np.load(npz)
        assert d["values"].shape == (2, 4)     # max_cells=10 触发统一降采样
        assert np.allclose(d["values"], 22.0)

    def test_cli_composite_count元数据与计数图色标重置(self, tmp_path,
                                                    monkeypatch):
        paths = _make_day_files(tmp_path, n=2, shape=(4, 5))
        sp = str(tmp_path / "count_spec.yaml")
        PlotSpec(variable="sst", preset="single", vmin=-2.0, vmax=45.0,
                 center_zero=True, log=True, cmap="thermal",
                 colorbar_label="SST").save(sp)
        out_map = str(tmp_path / "count_map.png")
        out_days = str(tmp_path / "count_days.png")
        out_npz = str(tmp_path / "count.npz")

        import ncsight.cli as cli_mod
        orig_render = cli_mod.render
        seen = []

        def _spy_render(spec, source, *a, **kw):
            seen.append(spec)
            return orig_render(spec, source, *a, **kw)

        monkeypatch.setattr(cli_mod, "render", _spy_render)
        rc = main(["composite", *paths, "--spec", sp, "--stat", "count",
                   "-o", out_map, "--out-count", out_days,
                   "--out-npz", out_npz, "--dpi", "40"])
        assert rc == 0
        assert os.path.getsize(out_map) > 200
        assert os.path.getsize(out_days) > 200
        assert len(seen) >= 2
        for sp_used in seen:
            if sp_used.variable.endswith("_count"):
                assert sp_used.vmin is None and sp_used.vmax is None
                assert sp_used.center_zero is False
                assert sp_used.log is False
                assert sp_used.colorbar_label is None
                assert sp_used.cmap == "viridis"
        d = np.load(out_npz)
        assert str(d["units"]) == "次"
        assert str(d["name"]).endswith("_count")
        assert "有效观测次数" in str(d["long_name"])

    def test_cli_timeseries_max_cells透传(self, tmp_path, monkeypatch):
        paths = _make_day_files(tmp_path, n=4, shape=(4, 5))
        from ncsight.core import series as series_mod
        captured = {}
        orig_init = series_mod.SeriesBuilder.__init__

        def _spy_init(self, *a, **kw):
            captured.update(kw)
            return orig_init(self, *a, **kw)

        monkeypatch.setattr(series_mod.SeriesBuilder, "__init__", _spy_init)
        rc = main(["timeseries", *paths, "-v", "sst",
                   "-o", str(tmp_path / "ts_max.png"), "--dpi", "40"])
        assert rc == 0
        assert captured.get("max_cells") == 1_500_000

    def test_cli_timeseries导出CSV与报告并行缓存(self, tmp_path, capsys):
        paths = _make_day_files(tmp_path, n=4, shape=(5, 6))
        out_img = str(tmp_path / "ts.png")
        out_csv = str(tmp_path / "ts.csv")
        out_rep = str(tmp_path / "ts_report.md")
        cache = str(tmp_path / "ts_cache.jsonl")
        rc = main(["timeseries", *paths, "-v", "sst", "-o", out_img,
                   "--quality-var", "qual_sst", "--quality-accept", "0:2",
                   "--min-valid-fraction", "0.05", "--workers", "2",
                   "--cache", cache, "--out-csv", out_csv,
                   "--out-report", out_rep, "--dpi", "70",
                   "--indicators", "summary,trend,mk,sen"])
        assert rc == 0
        assert os.path.getsize(out_img) > 200
        assert os.path.isfile(cache) and os.path.getsize(cache) > 0
        lines = open(out_csv, encoding="utf-8-sig").read().strip().splitlines()
        assert lines[0] == "time,value,valid_fraction"
        rep = open(out_rep, encoding="utf-8").read()
        assert "统计摘要" in rep and "线性趋势" in rep and "Mann-Kendall" in rep
        assert "每十年" in rep and "极差" in rep
        out = capsys.readouterr().out
        assert "完整指标报告已导出" in out and "时序 CSV 已导出" in out

    def test_cli_batch_skip_existing与动画start_stop(self, sample_path,
                                                    tmp_path, capsys):
        out_dir = str(tmp_path / "bf")
        assert main(["batch", sample_path, "-o", out_dir, "-v", "sst",
                     "--dpi", "50", "--workers", "1"]) == 0
        assert main(["batch", sample_path, "-o", out_dir, "-v", "sst",
                     "--dpi", "50", "--workers", "1",
                     "--skip-existing"]) == 0
        out = capsys.readouterr().out
        assert "已存在跳过 1" in out

        # 动画 --start/--stop
        p = _write_time_stack_nc(str(tmp_path / "a3.nc"), ntime=4)
        gif = str(tmp_path / "slice.gif")
        rc = main(["animate", p, "-v", "sst", "--dim", "time",
                   "--start", "1", "--stop", "3", "-o", gif,
                   "--fps", "2", "--preset", "single"])
        assert rc == 0 and os.path.isfile(gif) and os.path.getsize(gif) > 100
