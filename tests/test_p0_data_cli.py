# -*- coding: utf-8 -*-
"""T3 P0 修复回归测试：数据读取、坐标识别、时序 NaT、批量与 CLI 预设。"""

from __future__ import annotations

import glob
import os
import shutil

import matplotlib

matplotlib.use("Agg")
import netCDF4 as nc
import numpy as np
import pytest

from ncsight.cli import main
from ncsight.core import PlotSpec
from ncsight.core.batch import _render_name, batch_run, write_batch_report
from ncsight.core.detect import (AxisRole, VarKind, classify_axis,
                                 classify_variable, detect_suggested_range)
from ncsight.core.reader import NcSource, _index_range
from ncsight.core.series import SeriesBuilder, TimeSeries


# ----------------------------------------------------------------------
# 测试数据构造辅助
# ----------------------------------------------------------------------
def _write_2d_nc(path: str, value: float = 20.0,
                 with_time_var: bool = False, time_days: float = 0.0) -> str:
    """写一个迷你 2D 经纬度场；可选写入 time 变量（不与 sst 共享维度也可）。"""
    with nc.Dataset(path, "w") as ds:
        ds.createDimension("lat", 4)
        ds.createDimension("lon", 8)
        la = ds.createVariable("lat", "f4", ("lat",))
        la.units = "degrees_north"
        la.standard_name = "latitude"
        la[:] = np.linspace(60.0, -60.0, 4, dtype="f4")
        lo = ds.createVariable("lon", "f4", ("lon",))
        lo.units = "degrees_east"
        lo.standard_name = "longitude"
        lo[:] = np.linspace(-175.0, 175.0, 8, dtype="f4")
        if with_time_var:
            ds.createDimension("time", 1)
            tv = ds.createVariable("time", "f4", ("time",))
            tv.units = "days since 2020-01-01"
            tv[:] = np.array([time_days], dtype="f4")
        sst = ds.createVariable("sst", "f4", ("lat", "lon"))
        sst.units = "degree_C"
        sst.long_name = "Sea Surface Temperature"
        sst[:] = np.full((4, 8), value, dtype="f4")
    return path


def _write_time_stack_nc(path: str) -> str:
    """写一个 (time, lat, lon) 三维场，用于批量 --over-dim 与动画预设测试。"""
    with nc.Dataset(path, "w") as ds:
        ds.createDimension("time", 3)
        ds.createDimension("lat", 6)
        ds.createDimension("lon", 12)
        tv = ds.createVariable("time", "f4", ("time",))
        tv.units = "days since 2020-01-01"
        tv.standard_name = "time"
        tv[:] = np.array([10.0, 20.0, 30.0], dtype="f4")
        la = ds.createVariable("lat", "f4", ("lat",))
        la.units = "degrees_north"
        la[:] = np.linspace(60.0, -60.0, 6, dtype="f4")
        lo = ds.createVariable("lon", "f4", ("lon",))
        lo.units = "degrees_east"
        lo[:] = np.linspace(-150.0, 150.0, 12, dtype="f4")
        sst = ds.createVariable("sst", "f4", ("time", "lat", "lon"))
        sst.units = "degree_C"
        sst[:] = np.arange(3, dtype="f4")[:, None, None] * 5.0 + 15.0
    return path


# ----------------------------------------------------------------------
# 1. detect：packed valid 范围解包 + 坐标防误判
# ----------------------------------------------------------------------
class TestDetectFixes:
    def test_packed_valid_min_max_按CF解包(self):
        attrs = {
            "valid_min": 0,
            "valid_max": 1000,
            "scale_factor": 0.01,
            "add_offset": -5.0,
        }
        assert detect_suggested_range(attrs) == pytest.approx((-5.0, 5.0))
        assert detect_suggested_range(attrs, dtype="int16") == pytest.approx((-5.0, 5.0))
        assert detect_suggested_range(attrs, dtype="float32") == (0.0, 1000.0)

    def test_display_范围是物理值不重复解包(self):
        attrs = {
            "display_min": -2.0,
            "display_max": 45.0,
            "valid_min": 0,
            "valid_max": 1000,
            "scale_factor": 0.01,
            "add_offset": 0.0,
        }
        assert detect_suggested_range(attrs, dtype="int16") == (-2.0, 45.0)

    def test_reader集成_仅valid范围也解包(self, tmp_path):
        p = str(tmp_path / "packed_valid.nc")
        with nc.Dataset(p, "w") as ds:
            ds.createDimension("y", 3)
            ds.createDimension("x", 4)
            y = ds.createVariable("y", "f4", ("y",))
            y.units = "degrees_north"
            y[:] = [10.0, 0.0, -10.0]
            x = ds.createVariable("x", "f4", ("x",))
            x.units = "degrees_east"
            x[:] = [100.0, 110.0, 120.0, 130.0]
            v = ds.createVariable("temp", "i2", ("y", "x"))
            v[:] = np.zeros((3, 4), dtype="i2")
            v.valid_min = -1000
            v.valid_max = 10000
            v.scale_factor = 0.01
            v.add_offset = 20.0
        with NcSource(p) as src:
            assert src.variables["temp"].suggested_range == pytest.approx((10.0, 120.0))

    def test_投影米制xy不误判为经纬度(self):
        assert classify_axis("x", units="m").role is AxisRole.OTHER
        assert classify_axis("y", units="meters").role is AxisRole.OTHER
        assert classify_axis("x", units="km").role is AxisRole.OTHER
        assert classify_axis("x", standard_name="projection_x_coordinate",
                             units="m").role is AxisRole.OTHER
        assert classify_axis("y", axis="Y", units="meter").role is AxisRole.OTHER
        # 明确经纬度单位仍然正确识别
        assert classify_axis("x", units="degrees_east").role is AxisRole.LON
        assert classify_axis("y", units="degree_N").role is AxisRole.LAT

    def test_salt不被alt子串误判为垂向(self):
        assert classify_axis("salt", units="psu").role is AxisRole.OTHER
        assert classify_axis("salinity", units="1e-3").role is AxisRole.OTHER
        assert classify_axis("z", units="").role is AxisRole.VERT
        assert classify_axis("altitude", units="m").role is AxisRole.VERT
        assert classify_axis("ocean_depth", units="").role is AxisRole.VERT

    def test_普通二维矩阵不误判为经纬场(self):
        assert classify_variable("mat", [AxisRole.OTHER, AxisRole.OTHER], 2, {}) \
            is VarKind.UNKNOWN


# ----------------------------------------------------------------------
# 2. reader：越界区间不静默回退全轴 + read_axis 恢复状态
# ----------------------------------------------------------------------
class TestReaderFixes:
    def test_index_range越界抛ValueError(self):
        a = np.linspace(0.0, 10.0, 11)
        assert _index_range(a, 2, 4) == (2, 5)
        with pytest.raises(ValueError):
            _index_range(a, 100, 200)

    def test_plan_read_window越界抛ValueError而跨日界线仍返回None(self, tmp_path):
        from tests.test_regressions import _make_3d_nc
        p = _make_3d_nc(str(tmp_path / "window.nc"))
        with NcSource(p) as src:
            with pytest.raises(ValueError):
                src.plan_read_window("sst", [120, 150, -10, 10])
            with pytest.raises(ValueError):
                src.plan_read_window("sst", [-10, 10, 60, 80])
            assert src.plan_read_window("sst", [160, -160, -20, 20]) is None

    def test_read_axis异常后恢复auto_maskandscale(self):
        class _FakeVar:
            def __init__(self, initial=True):
                self.auto = initial
                self.calls = []

            def get_auto_maskandscale(self):
                return self.auto

            def set_auto_maskandscale(self, flag):
                self.auto = bool(flag)
                self.calls.append(bool(flag))

            def __getitem__(self, key):
                raise RuntimeError("boom")

        class _FakeDS:
            def __init__(self, var):
                self.variables = {"lat": var}

        src = object.__new__(NcSource)
        fv = _FakeVar(True)
        src.ds = _FakeDS(fv)
        with pytest.raises(RuntimeError):
            src.read_axis("lat")
        assert fv.auto is True
        assert fv.calls == [False, True]

        fv2 = _FakeVar(False)
        src.ds = _FakeDS(fv2)
        with pytest.raises(RuntimeError):
            src.read_axis("lat")
        assert fv2.auto is False
        assert fv2.calls == [False, False]


# ----------------------------------------------------------------------
# 3. series：NaT 清除、混合无时间文件、单点原始分辨率
# ----------------------------------------------------------------------
class TestSeriesFixes:
    def test_clean剔除NaT且t_days不再产生极小负值(self):
        t = np.array(["2020-01-01", "NaT", "2020-01-03"], dtype="datetime64[s]")
        ts = TimeSeries(time=t, values=np.array([1.0, 2.0, 3.0]))
        c = ts.clean()
        assert len(c) == 2
        assert not np.any(np.isnat(c.time))
        assert np.all(np.isfinite(c.t_days()))
        assert np.all(c.t_days() > 0)
        # 未 clean 时 NaT 也必须是 NaN 而不是 int64 极小值
        assert np.isnan(ts.t_days()[1])

    def test_混合无时间文件跳过并记录但不产生NaT(self, tmp_path):
        p1 = _write_2d_nc(str(tmp_path / "mix_20200101.nc"), 10.0,
                          with_time_var=True, time_days=0.0)
        p2 = _write_2d_nc(str(tmp_path / "mix_20200102.nc"), 20.0,
                          with_time_var=True, time_days=1.0)
        p3 = _write_2d_nc(str(tmp_path / "nodate_mix.nc"), 999.0)
        ts = SeriesBuilder([p1, p2, p3], variable="sst").build()
        assert len(ts) == 2
        assert not np.any(np.isnat(ts.time))
        assert np.allclose(ts.values, [10.0, 20.0])
        assert "nodate_mix.nc" in (ts.meta.get("skipped_no_time") or [])
        assert any("nodate_mix.nc" in w for w in (ts.meta.get("warnings") or []))
        assert len(ts.clean()) == 2

    def test_全部无时间时才兜底样本序号(self, tmp_path):
        p1 = _write_2d_nc(str(tmp_path / "alpha.nc"), 1.0)
        p2 = _write_2d_nc(str(tmp_path / "beta.nc"), 2.0)
        ts = SeriesBuilder([p1, p2], variable="sst").build()
        assert len(ts) == 2
        assert ts.time_source == "index"
        assert not np.any(np.isnat(ts.time))
        assert np.allclose(ts.values, [1.0, 2.0])
        assert any("样本序号" in w for w in (ts.meta.get("warnings") or []))

    def test_单点模式按原始分辨率读取(self, tmp_path):
        p = str(tmp_path / "point_20200101.nc")
        lon = np.arange(0.0, 10.0 + 0.25, 0.25)
        lat = np.arange(0.0, 10.0 + 0.25, 0.25)
        vals = np.full((lat.size, lon.size), 10.0, dtype="f4")
        iy = int(np.argmin(np.abs(lat - 5.0)))
        ix = int(np.argmin(np.abs(lon - 5.0)))
        vals[iy, ix] = 999.0
        with nc.Dataset(p, "w") as ds:
            ds.createDimension("lat", lat.size)
            ds.createDimension("lon", lon.size)
            la = ds.createVariable("lat", "f4", ("lat",))
            la.units = "degrees_north"
            la[:] = lat.astype("f4")
            lo = ds.createVariable("lon", "f4", ("lon",))
            lo.units = "degrees_east"
            lo[:] = lon.astype("f4")
            v = ds.createVariable("sst", "f4", ("lat", "lon"))
            v.units = "degree_C"
            v[:] = vals
        ts = SeriesBuilder([p], variable="sst", point=(5.0, 5.0),
                           max_cells=50).build()
        assert len(ts) == 1
        assert ts.values[0] == pytest.approx(999.0)


# ----------------------------------------------------------------------
# 4. batch：--over-dim 防覆盖、真实 dimval、重复路径去重、报告建目录
# ----------------------------------------------------------------------
class TestBatchFixes:
    def test_over_dim自动追加维值与防覆盖(self, tmp_path):
        p = _write_time_stack_nc(str(tmp_path / "stack.nc"))
        out_dir = str(tmp_path / "figs")
        spec = PlotSpec(variable="sst", kind="map", preset="single")
        res = batch_run([p], spec, out_dir, pattern="{stem}_{var}",
                        fmt="png", dpi=60, over_dim="time")
        assert res.n_ok == 3 and res.n_fail == 0
        names = sorted(os.listdir(out_dir))
        assert names == [
            "stack_sst_time_10.png",
            "stack_sst_time_20.png",
            "stack_sst_time_30.png",
        ]
        for name in names:
            assert os.path.getsize(os.path.join(out_dir, name)) > 500

    def test_重复输出路径自动追加序号(self, tmp_path):
        p = _write_time_stack_nc(str(tmp_path / "dup.nc"))
        d1 = tmp_path / "d1"
        d2 = tmp_path / "d2"
        d1.mkdir()
        d2.mkdir()
        p1 = str(d1 / "same.nc")
        p2 = str(d2 / "same.nc")
        shutil.copy(p, p1)
        shutil.copy(p, p2)
        out_dir = str(tmp_path / "dup_figs")
        spec = PlotSpec(variable="sst", kind="map", preset="single")
        res = batch_run([p1, p2], spec, out_dir, pattern="{stem}",
                        fmt="png", dpi=50)
        assert res.n_ok == 2
        paths = [it.out_path for it in res.items]
        assert len(set(paths)) == 2
        assert sorted(os.path.basename(x) for x in paths) == [
            "same.png", "same_001.png"]

    def test_write_batch_report自动创建父目录(self, tmp_path):
        p = _write_2d_nc(str(tmp_path / "rep.nc"), 18.0)
        out_dir = str(tmp_path / "rep_figs")
        spec = PlotSpec(variable="sst", kind="map", preset="single")
        res = batch_run([p], spec, out_dir, pattern="{stem}", fmt="png", dpi=50)
        report = str(tmp_path / "nested" / "deep" / "report.txt")
        got = write_batch_report(res, report)
        assert got == report and os.path.isfile(report)
        assert "批量完成" in open(report, encoding="utf-8").read()

    def test_render_name非法花括号不崩溃(self):
        assert _render_name("{stem}_{bad", stem="x") == "{stem}_{bad"
        assert _render_name("{stem}_{var}", stem="a", var="b") == "a_b"


# ----------------------------------------------------------------------
# 5. CLI：--preset / --spec 回退预设名、统一错误处理、预设 YAML 清理
# ----------------------------------------------------------------------
class TestCliAndPresets:
    def test_spec直接使用内置预设名可跑通(self, sample_path, tmp_path):
        out = str(tmp_path / "preset_spec.png")
        assert main(["plot", sample_path, "-o", out,
                     "--spec", "区域_西北太平洋.yaml", "--dpi", "80"]) == 0
        assert os.path.exists(out) and os.path.getsize(out) > 500

    def test_preset参数接受场景预设名(self, sample_path, tmp_path):
        out = str(tmp_path / "preset_arg.png")
        assert main(["plot", sample_path, "-o", out,
                     "--preset", "区域_西北太平洋", "--dpi", "80"]) == 0
        assert os.path.exists(out) and os.path.getsize(out) > 500

    def test_preset参数仍兼容图幅版式(self, sample_path, tmp_path):
        out = str(tmp_path / "preset_layout.png")
        assert main(["plot", sample_path, "-o", out,
                     "--preset", "single", "--dpi", "80"]) == 0
        assert os.path.exists(out)

    def test_batch也支持预设名(self, sample_path, tmp_path):
        out_dir = str(tmp_path / "batch_preset")
        assert main(["batch", sample_path, "-o", out_dir,
                     "--preset", "区域_西北太平洋", "-v", "sst",
                     "--dpi", "60"]) == 0
        pngs = [f for f in os.listdir(out_dir) if f.endswith(".png")]
        assert len(pngs) == 1

    def test_animate识别场景预设名而非未知预设(self, sample_path, tmp_path, capsys):
        rc = main(["animate", sample_path, "-o", str(tmp_path / "a.gif"),
                   "--preset", "区域_西北太平洋"])
        assert rc != 0
        err = capsys.readouterr().err
        assert "未知的预设" not in err
        assert "≥3 维" in err

    def test_非法spec与预设返回非零且无traceback(self, sample_path, tmp_path, capsys):
        rc = main(["plot", sample_path, "--spec", "根本不存在.yaml",
                   "-o", str(tmp_path / "x.png")])
        assert rc != 0
        err = capsys.readouterr().err
        assert "错误" in err and "Traceback" not in err

        rc2 = main(["batch", sample_path, "-o", str(tmp_path / "b"),
                    "--spec", "根本不存在.yaml"])
        assert rc2 != 0
        err2 = capsys.readouterr().err
        assert "错误" in err2 and "Traceback" not in err2

        rc3 = main(["animate", sample_path, "--spec", "根本不存在.yaml",
                    "-o", str(tmp_path / "a.gif")])
        assert rc3 != 0
        err3 = capsys.readouterr().err
        assert "错误" in err3 and "Traceback" not in err3

    def test_export写盘失败返回中文错误(self, sample_path, tmp_path, capsys):
        # 用普通文件占住父目录位置，必然在写盘前失败；应统一捕获而不是裸 traceback
        blocker = tmp_path / "blocker"
        blocker.write_text("x", encoding="utf-8")
        out = str(blocker / "out.csv")
        rc = main(["export", sample_path, "-v", "sst", "--format", "csv",
                   "-o", out])
        assert rc != 0
        err = capsys.readouterr().err
        assert "错误" in err and "Traceback" not in err

    def test_内置预设不再硬编码SST标签(self):
        from ncsight import presets
        paths = glob.glob(os.path.join(presets.PRESET_DIR, "*.yaml"))
        assert len(paths) >= 5
        for p in paths:
            text = open(p, encoding="utf-8").read()
            assert "SST [degree_C]" not in text
            assert "SST 距平" not in text
            spec = presets.resolve_preset_spec(os.path.basename(p))
            assert spec.colorbar_label is None
        spec = presets.resolve_preset_spec("区域_西北太平洋.yaml")
        assert spec.bbox == [100.0, 170.0, -5.0, 45.0]
        spec2 = presets.resolve_preset_spec("区域_西北太平洋")
        assert spec2.to_dict() == spec.to_dict()
