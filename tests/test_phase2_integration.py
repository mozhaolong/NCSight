# -*- coding: utf-8 -*-
"""
Phase 2 P2-T5 主窗口总集成与文档回归测试（离屏）
=============================================
覆盖：
  1. TaskCenterBar 挂载、渲染取消流与中文脱敏错误展示；
  2. 双图卷帘对比 A/B 槽自动切换 CompareView 与退出返回；
  3. 多文件空间合成后台加载到画布、摘要提示与合成场导出；
  4. 时序结果记录到 _last_series/_last_indicators 并导出 CSV 与完整指标报告；
  5. 多面板时序诊断图 check_text_overlaps 返回空列表；
  6. 动画取消/降级 GIF 路径、批量取消与 workers/skip_existing 透传、
     时序面板清空同步主窗口状态。
"""

from __future__ import annotations

import json
import os
import shutil
import threading
import time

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
    from ncsight.gui.main_window import MainWindow
    monkeypatch.setenv("NCSIGHT_CRASH_LOG", str(tmp_path / "crash.log"))
    w = MainWindow()
    w._info = lambda *a, **kw: None
    w._error = lambda *a, **kw: None
    yield w
    try:
        w.close()
    except Exception:                                   # noqa: BLE001
        pass


def _pump(cond, timeout: float = 5.0) -> bool:
    from PySide6.QtWidgets import QApplication
    end = time.time() + timeout
    while time.time() < end:
        QApplication.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    QApplication.processEvents()
    return bool(cond())


def _make_field(seed: int = 3):
    from ncsight.core.detect import AxisRole
    from ncsight.core.reader import FieldData
    rng = np.random.default_rng(seed)
    lat = np.linspace(85.0, -85.0, 18).astype("f4")
    lon = np.linspace(-175.0, 175.0, 36).astype("f4")
    lat2, lon2 = np.meshgrid(lat, lon, indexing="ij")
    vals = (24.0 - 0.2 * np.abs(lat2)
            + 2.5 * np.cos(np.radians(lon2) * 2.0)
            + rng.normal(0, 0.2, size=lat2.shape))
    vals = vals.astype("f4")
    return FieldData(
        name="sst", values=vals, x=lon, y=lat,
        x_name="lon", y_name="lat",
        x_role=AxisRole.LON, y_role=AxisRole.LAT,
        long_name="Sea Surface Temperature", units="degree_C",
        attrs={"display_min": -2.0, "display_max": 45.0},
    )


def _mk_ts(n=36, slope=0.8, amp=3.0, peak=8, seed=1):
    from ncsight.core.series import TimeSeries
    rng = np.random.default_rng(seed)
    months = [(2018 + k // 12, k % 12 + 1) for k in range(n)]
    time = np.array(["%04d-%02d-15" % m for m in months],
                    dtype="datetime64[s]")
    ty = np.arange(n) / 12.0
    m = np.array([mm for _y, mm in months])
    vals = (20.0 + slope * ty
            + amp * np.cos(2 * np.pi * (m - peak) / 12.0)
            + rng.normal(0, 0.3, n))
    return TimeSeries(time=time, values=vals, units="degree_C",
                      variable="sst", label="sst 区域平均",
                      time_source="filename",
                      meta={"n_files": n, "n_ok": n})


# ==========================================================================
# 1. TaskCenterBar 挂载、取消渲染流与脱敏错误
# ==========================================================================
class TestTaskCenterIntegration:
    def test_TaskCenterBar挂载在主画布下方(self, win):
        from ncsight.gui.task_center import TaskCenterBar
        assert isinstance(win.task_bar, TaskCenterBar)
        assert win.task_bar.parent() is not None
        # 默认隐藏，且与合成后台执行器共享同一个 runner
        assert win.task_bar.runner is win.composite_runner

    def test_渲染错误经脱敏后展示在任务条不再吐英文traceback(
            self, win, tmp_path):
        errors = []
        win._error = lambda title, text: errors.append((title, text))
        win._render_seq = 21
        raw = ("Traceback (most recent call last):\n"
               "  File \"map_plot.py\", line 10, in render\n"
               "KeyError: 'sst'\n")
        win._on_render_done(21, None, raw)
        msg = win.task_bar.message_label.text()
        hint = win.hint_label.text()
        assert "变量" in msg, msg
        assert "Traceback" not in msg and "KeyError" not in msg, msg
        assert "Traceback" not in hint and "KeyError" not in hint, hint
        assert "渲染失败" in hint
        assert errors == []                       # 渲染错误不再弹窗打断
        assert (tmp_path / "crash.log").exists()

    def test_渲染进度取消显示已取消且不弹窗(self, win, sample_path,
                                         monkeypatch, tmp_path):
        from ncsight.gui import render_worker as rw
        from ncsight.core.reader import NcSource
        from ncsight.core.plot.base import PlotSpec

        class RenderCancelledError(RuntimeError):
            pass

        entered = threading.Event()

        def fake_render(spec, source, progress=None, on_cancel=None):
            for i in range(200):
                if on_cancel is not None and on_cancel():
                    raise RenderCancelledError("cancelled")
                if progress is not None:
                    progress(i, 200, "步骤 %d" % i)
                if i == 0:
                    entered.set()
                time.sleep(0.01)
            return None

        monkeypatch.setattr(rw, "render", fake_render)
        errors = []
        win._error = lambda title, text: errors.append((title, text))
        win._source = NcSource(sample_path)
        win._spec = PlotSpec(variable="sst", kind="map")
        win._render_seq = 1
        win._do_render()
        assert _pump(lambda: entered.is_set(), 3.0)

        # 渲染期间：任务条可见、加载提示开启、渲染按钮取消走 renderer.cancel_current
        assert win.task_bar.is_active()
        assert not win.task_bar.isHidden()
        assert win.plot_view.is_loading is True
        assert win.renderer.busy
        win.task_bar.cancel_button.click()

        assert _pump(lambda: not win.renderer.busy, 4.0)
        assert _pump(lambda: "取消" in win.task_bar.message_label.text()
                     or "取消" in win.task_bar.title_label.text(), 2.0)
        combined = (win.task_bar.title_label.text() + " "
                    + win.task_bar.message_label.text())
        assert "取消" in combined, combined
        assert errors == []
        assert win.plot_view.is_loading is False
        assert "取消" in win.hint_label.text(), win.hint_label.text()


# ==========================================================================
# 2. 双图卷帘对比
# ==========================================================================
class TestCompareIntegration:
    def test_AB槽自动切换卷帘对比与退出返回主画布(self, win):
        from ncsight.core.plot.base import PlotSpec
        fd_a = _make_field(1)
        fd_b = _make_field(2)
        win._spec = PlotSpec(variable="sst", kind="map", title="单日带云 SST")
        win._last_data = fd_a
        assert win.pin_compare_slot("A") is True
        assert win.center_stack.currentWidget() is win.plot_view

        win._spec = PlotSpec(variable="sst", kind="map", title="8日去云合成")
        win._last_data = fd_b
        assert win.pin_compare_slot("B") is True
        assert win.center_stack.currentWidget() is win.compare_view
        assert win.compare_view.data_a is fd_a
        assert win.compare_view.data_b is fd_b
        assert "单日带云" in win.compare_view.label_a
        assert "8日去云" in win.compare_view.label_b
        assert win.compare_view.compare_mode == "swipe"

        # 菜单/工具栏入口与信号存在
        assert win.act_compare.text() == "双图卷帘对比"
        assert win.tb_compare is not None

        # 点击「退出对比」返回主画布
        win.compare_view.btn_exit.click()
        assert win.center_stack.currentWidget() is win.plot_view

        # 非法槽位不污染状态
        assert win.pin_compare_slot("X") is False

    def test_右键菜单设为对比槽信号直连主窗口(self, win):
        from ncsight.core.plot.base import PlotSpec
        win._spec = PlotSpec(variable="sst", kind="map", title="图A")
        win._last_data = _make_field(4)
        win.plot_view.pinCompareRequested.emit("A")
        win._spec = PlotSpec(variable="sst", kind="map", title="图B")
        win._last_data = _make_field(5)
        win.plot_view.pinCompareRequested.emit("B")
        assert win.center_stack.currentWidget() is win.compare_view
        assert win.compare_view.data_a is not win.compare_view.data_b


# ==========================================================================
# 3. 空间合成加载与导出
# ==========================================================================
class TestCompositeIntegration:
    def test_后台空间合成加载到画布并摘要提示与导出合成场(
            self, win, sample_path, tmp_path, monkeypatch):
        from ncsight.core.reader import NcSource
        from ncsight.gui import main_window as mw

        nc_dir = tmp_path / "nc"
        nc_dir.mkdir()
        paths = []
        for day in ("20180104", "20180105"):
            dst = nc_dir / ("TEST_SST_%s.L3m.nc" % day)
            shutil.copyfile(sample_path, dst)
            paths.append(str(dst))
        win._datasets = list(paths)
        win._source = NcSource(paths[0])
        win._spec = __import__(
            "ncsight.core.plot.base", fromlist=["PlotSpec"]).PlotSpec(
                variable="sst", kind="map")

        params = {
            "period": "8d", "stat": "mean", "variable": "sst",
            "quality_var": None, "quality_accept": "0:1",
            "min_count": 1, "use_bbox": False, "bbox": None,
        }
        assert win.start_composite(params) is True
        assert _pump(lambda: (win._last_composite is not None
                              and not win.composite_runner.busy), 15.0)
        res = win._last_composite
        assert res is not None
        assert res.n_files == 2 and res.n_ok == 2
        assert win._composite_active is True
        assert win.plot_view.has_plot is True
        assert win._last_data is res.field

        summary = win.warnings_label.text()
        assert "8日合成完成" in summary, summary
        assert "有效覆盖率" in summary and "2/2 文件" in summary, summary
        assert win.warnings_label.isHidden() is False
        # 顶部提示条同步显示
        assert "合成完成" in win.hint_label.text()

        # 导出合成场 CSV（走导出数据对话框闭环）
        csv_path = tmp_path / "comp.csv"
        captured = {}

        class _FakeDataDialog:
            Accepted = 1

            def __init__(self, parent=None, default_dir="", has_series=False,
                         has_composite=False):
                captured["has_series"] = has_series
                captured["has_composite"] = has_composite

            def exec(self):
                return 1

            def values(self):
                return {"what": "composite_csv", "path": str(csv_path)}

        monkeypatch.setattr(mw.dialogs, "ExportDataDialog", _FakeDataDialog)
        win.export_data()
        assert captured == {"has_series": False, "has_composite": True}
        assert csv_path.exists() and csv_path.stat().st_size > 0
        first = csv_path.read_text(encoding="utf-8-sig").splitlines()[0]
        assert "sst" in first

        # 导出合成场 NPZ：内容必须来自 _last_composite.field 而非回退单文件原场
        npz_path = tmp_path / "comp.npz"
        win._export_data_values({"what": "composite_npz",
                                 "path": str(npz_path)})
        loaded = np.load(str(npz_path))
        assert loaded["values"].shape == res.field.values.shape
        assert loaded["name"].item() == res.field.name

        # 导出合成场图像（全分辨率同步渲染）
        png_path = tmp_path / "comp.png"

        class _FakeImageDialog:
            Accepted = 1

            def __init__(self, parent=None, default_path=""):
                pass

            def exec(self):
                return 1

            def values(self):
                return {"path": str(png_path), "format": "png",
                        "dpi": 72, "transparent": False}

        monkeypatch.setattr(mw.dialogs, "ExportImageDialog",
                            _FakeImageDialog)
        win.export_image()
        assert png_path.exists() and png_path.stat().st_size > 500
        assert png_path.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


# ==========================================================================
# 4. 时序结果记录与导出
# ==========================================================================
class TestSeriesIntegration:
    def test_时序结果记录并导出CSV与指标JSON(self, win, tmp_path):
        from ncsight.core.plot.base import PlotSpec, render
        from ncsight.gui import main_window as mw

        ts = _mk_ts(36)
        spec = PlotSpec(kind="series", variable="sst",
                        indicators=["trend", "summary", "mk"])
        res = render(spec, ts)
        win._render_seq = 5
        win._on_render_done(5, res, "")
        assert win._last_series is res.series
        assert win._last_indicators == res.indicators
        assert len(win._last_indicators) == 3
        assert win.plot_view.has_plot is True

        out_csv = tmp_path / "series.csv"
        win._export_data_values({"what": "series_csv",
                                 "path": str(out_csv)})
        assert out_csv.exists()
        lines = out_csv.read_text(encoding="utf-8-sig").splitlines()
        assert lines[0] == "time,value,valid_fraction"
        assert len(lines) >= 2

        out_json = tmp_path / "indicators.json"
        win._export_data_values({"what": "indicators_json",
                                 "path": str(out_json)})
        payload = json.loads(out_json.read_text(encoding="utf-8"))
        assert len(payload["indicators"]) == 3
        keys = {item["key"] for item in payload["indicators"]}
        assert keys == {"trend", "summary", "mk"}

        # 导出数据对话框收到 has_series 标记
        captured = {}
        csv_report = tmp_path / "report.csv"

        class _FakeDialog:
            Accepted = 1

            def __init__(self, parent=None, default_dir="", has_series=False,
                         has_composite=False):
                captured["has_series"] = has_series
                captured["has_composite"] = has_composite

            def exec(self):
                return 1

            def values(self):
                return {"what": "indicators_csv",
                        "path": str(csv_report)}

        mw.dialogs.ExportDataDialog, old = _FakeDialog, mw.dialogs.ExportDataDialog
        try:
            win.export_data()
        finally:
            mw.dialogs.ExportDataDialog = old
        assert captured == {"has_series": True, "has_composite": False}
        assert csv_report.exists() and csv_report.stat().st_size > 0

    def test_时序面板清空同步清理主窗口状态(self, win, sample_path):
        win._datasets = [sample_path]
        win._series_paths = [sample_path]
        win._last_series = _mk_ts(12)
        win._last_indicators = [object()]
        win._series_panel.set_paths([sample_path])
        win._series_panel._clear()
        assert win._datasets == []
        assert win._series_paths == []
        assert win._last_series is None
        assert win._last_indicators == []
        assert win._source is None


# ==========================================================================
# 5. 多面板时序诊断图防重叠
# ==========================================================================
class TestSeriesDiagnosticLayout:
    def test_多面板诊断图零文字重叠(self):
        from matplotlib import pyplot as plt
        from ncsight.core.plot.base import (PlotSpec, check_text_overlaps,
                                            render)
        ts = _mk_ts(36)
        spec = PlotSpec(
            kind="series", variable="sst", dpi=150,
            indicators=["trend", "running", "anomaly", "seasonal",
                        "spectrum", "summary", "mk", "sen", "variability"],
        )
        res = render(spec, ts)
        try:
            assert len(res.fig.axes) >= 8
            overlaps = check_text_overlaps(res.fig)
            assert overlaps == [], "检测到文字黏连：%r" % (overlaps[:10],)
        finally:
            plt.close(res.fig)

    def test_文档截图存在且非空(self):
        img = os.path.join("docs", "images", "series-diagnostic.png")
        assert os.path.isfile(img)
        assert os.path.getsize(img) > 20_000
        assert open(img, "rb").read(8) == b"\x89PNG\r\n\x1a\n"


# ==========================================================================
# 6. 动画 / 批量取消与参数透传
# ==========================================================================
class TestExportCancellationIntegration:
    def test_动画取消提示任务已取消且降级GIF展示真实路径(
            self, win, sample_path, monkeypatch, tmp_path):
        from ncsight.core import animate as anim_mod
        from ncsight.core.reader import NcSource
        from ncsight.core.plot.base import PlotSpec
        from ncsight.gui import main_window as mw

        win._source = NcSource(sample_path)
        win._spec = PlotSpec(variable="sst", kind="map")
        monkeypatch.setattr(anim_mod, "animatable_dims",
                            lambda spec, src: [("time", 2)])
        monkeypatch.setattr(anim_mod, "ffmpeg_available", lambda: False)

        class _Dialog:
            def __init__(self, *a, **kw):
                self.Accepted = 1

            def exec(self):
                return 1

            def values(self):
                return {"dim": "time", "start": 0, "stop": None,
                        "step": 1, "fps": 2,
                        "path": str(tmp_path / "a.mp4")}

        class _Prog:
            def __init__(self, *a, **kw):
                pass

            def set_progress(self, *a, **kw):
                pass

            def cancelled(self):
                return False

            def finish(self):
                pass

        monkeypatch.setattr(mw.dialogs, "AnimationDialog", _Dialog)
        monkeypatch.setattr(mw.dialogs, "ProgressDialog", _Prog)
        infos = []
        win._info = lambda title, text, **kw: infos.append((title, text))

        # 取消：不再伪报成功
        def _cancel(*a, **kw):
            raise anim_mod.AnimationCancelledError("cancelled")

        monkeypatch.setattr(anim_mod, "animate", _cancel)
        win.export_animation()
        assert infos and "取消" in infos[-1][0], infos
        assert "取消" in win.hint_label.text()
        assert "成功" not in infos[-1][0] and "已导出" not in infos[-1][0]

        # MP4 降级 GIF：展示 animate() 返回的真实 .gif 路径
        gif_path = str(tmp_path / "a.gif")
        infos.clear()
        monkeypatch.setattr(anim_mod, "animate",
                            lambda *a, **kw: gif_path)
        win.export_animation()
        assert infos and infos[-1][0] == "动画已导出"
        assert infos[-1][1].endswith(".gif")
        assert gif_path in win.hint_label.text()

    def test_批量取消不伪报成功且透传workers与skip_existing(
            self, win, tmp_path, monkeypatch):
        from ncsight.core import batch as batch_mod
        from ncsight.gui import main_window as mw

        data_dir = tmp_path / "data"
        data_dir.mkdir()
        (data_dir / "a.nc").write_bytes(b"x")
        out_dir = tmp_path / "out"
        seen = {}

        class _BatchDialog:
            Accepted = 1

            def __init__(self, *a, **kw):
                pass

            def exec(self):
                return 1

            def values(self):
                return {"input": str(data_dir), "out": str(out_dir),
                        "pattern": "{stem}_{var}", "format": "png",
                        "dpi": 72, "recursive": True, "over_dim": None,
                        "workers": 3, "skip_existing": True}

        class _Prog:
            def __init__(self, *a, **kw):
                pass

            def set_progress(self, *a, **kw):
                pass

            def cancelled(self):
                return True

            def finish(self):
                pass

        result = batch_mod.BatchResult(cancelled=True, skipped_existing=2)

        def fake_batch_run(paths, spec, **kw):
            seen.update(kw)
            return result

        monkeypatch.setattr(mw.dialogs, "BatchDialog", _BatchDialog)
        monkeypatch.setattr(mw.dialogs, "ProgressDialog", _Prog)
        monkeypatch.setattr(batch_mod, "batch_run", fake_batch_run)
        monkeypatch.setattr(batch_mod, "find_datasets",
                            lambda folder, recursive=True: [str(data_dir / "a.nc")])
        monkeypatch.setattr(batch_mod, "write_batch_report",
                            lambda res, path: path)
        infos = []
        win._info = lambda title, text, **kw: infos.append((title, text))
        win.batch_plot()
        assert seen.get("workers") == 3
        assert seen.get("skip_existing") is True
        assert infos and "取消" in infos[-1][0], infos
        assert "成功" not in infos[-1][0] and "完成" not in infos[-1][0]
        assert "取消" in win.hint_label.text()
