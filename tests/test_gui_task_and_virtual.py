# -*- coding: utf-8 -*-
"""
Phase 2 P2-T3 GUI 回归测试（离屏）
=================================
覆盖：
  * DatasetListModel + SourcePanel 3,000 文件虚拟化加载与激活/移除
  * TaskCenterBar 显示/进度/取消/脱敏错误提示
  * BackgroundTaskRunner 进度、完成与协作取消
  * friendly_error_message 多类英文异常翻译与 traceback 屏蔽
  * RenderService 协作取消、过期进度隔离、非阻塞 shutdown
  * ProgressDialog 关闭/Esc 真取消
  * ExportImageDialog 扩展名强同步与位图禁用透明
  * ExportDataDialog 时序/合成导出选项与扩展名联动
  * BatchDialog workers / skip_existing
  * CompositeDialog 返回参数
  * TimeSeriesPanel 状态机：通知、地图色标恢复、质量/缺失率/并发/缓存写入
"""

from __future__ import annotations

import os
import threading
import time
from types import SimpleNamespace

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


def _pump(cond, timeout: float = 4.0) -> bool:
    """处理 Qt 事件直到条件成立或超时。"""
    from PySide6.QtWidgets import QApplication
    end = time.time() + timeout
    while time.time() < end:
        QApplication.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    QApplication.processEvents()
    return bool(cond())


# ==========================================================================
# 脱敏错误翻译
# ==========================================================================
class TestFriendlyError:
    def test_多类英文异常翻译为中文且屏蔽traceback(self, app, monkeypatch, tmp_path):
        from ncsight.gui.task_center import friendly_error_message
        log_path = tmp_path / "crash.log"
        monkeypatch.setenv("NCSIGHT_CRASH_LOG", str(log_path))

        cases = [
            (FileNotFoundError("No such file or directory: 'a.nc'"),
             ("找不到",), ("路径",)),
            (PermissionError("[Errno 13] Permission denied: 'b.nc'"),
             ("权限",), ("占用", "输出目录")),
            (MemoryError("Unable to allocate 2.0 GiB"),
             ("内存",), ("区域", "内存")),
            (KeyError("sst"), ("变量",), ("重新选择", "变量")),
            (ValueError("Invalid bbox coordinate range"),
             ("坐标", "范围"), ("经纬度", "范围")),
            (IndexError("index 150 out of range"),
             ("索引",), ("切片", "索引")),
            (OSError("NetCDF: HDF error while reading file"),
             ("损坏", "NetCDF"), ("文件", "ncdump")),
            ("ModuleNotFoundError: No module named 'cartopy'",
             ("cartopy",), ("cartopy", "底图")),
            ("FileNotFoundError: ffmpeg executable not found",
             ("ffmpeg",), ("ffmpeg", "GIF")),
        ]
        for payload, reason_keys, sug_keys in cases:
            reason, suggestion = friendly_error_message(payload)
            assert isinstance(reason, str) and reason
            assert isinstance(suggestion, str) and suggestion
            assert any(k in reason for k in reason_keys), (payload, reason)
            assert any(k in suggestion for k in sug_keys), (payload, suggestion)
            combined = reason + suggestion
            assert "Traceback" not in combined, combined
            assert "File \"" not in combined, combined
            assert "No such file" not in combined, combined

        # traceback 文本输入：只返回中文原因，完整堆栈落盘
        raw = ("Traceback (most recent call last):\n"
               "  File \"x.py\", line 1, in <module>\n"
               "    raise KeyError('sst')\n"
               "KeyError: 'sst'\n")
        reason, suggestion = friendly_error_message(raw)
        assert "Traceback" not in reason and "Traceback" not in suggestion
        assert "KeyError" not in reason and "sst" not in reason
        assert log_path.exists()
        logged = log_path.read_text(encoding="utf-8")
        assert "Traceback" in logged and "KeyError" in logged

    def test_取消异常给出中文说明(self, app, tmp_path):
        from ncsight.gui.task_center import friendly_error_message
        class RenderCancelledError(RuntimeError):
            pass
        reason, suggestion = friendly_error_message(
            RenderCancelledError("cancelled"), log_path=str(tmp_path / "c.log"))
        assert "取消" in reason
        assert "重新运行" in suggestion


# ==========================================================================
# 虚拟化列表与 SourcePanel
# ==========================================================================
class TestVirtualizedList:
    def test_模型按需返回显示文本与tooltip(self, app):
        from PySide6.QtCore import Qt
        from ncsight.gui.task_center import DatasetListModel

        paths = ["C:/fake/data/file_%04d.nc" % i for i in range(3000)]
        model = DatasetListModel(paths, active=paths[0])
        assert model.rowCount() == 3000
        assert model.paths() == paths
        assert model.path_at(7) == paths[7]
        idx0 = model.index(0, 0)
        assert model.data(idx0, Qt.DisplayRole) == "● file_0000.nc"
        assert model.data(idx0, Qt.ToolTipRole) == paths[0]
        assert model.data(idx0, Qt.FontRole).bold() is True
        idx1 = model.index(1, 0)
        assert model.data(idx1, Qt.DisplayRole) == "file_0001.nc"
        assert model.data(idx1, Qt.ToolTipRole) == paths[1]
        assert model.data(idx1, Qt.FontRole) is None
        model.set_active(paths[5])
        assert model.data(model.index(5, 0), Qt.DisplayRole).startswith("● ")
        assert not model.data(model.index(0, 0), Qt.DisplayRole).startswith("● ")

    def test_SourcePanel加载3000文件毫秒级且激活移除正常(self, app):
        from ncsight.gui.panels.source_panel import SourcePanel

        paths = ["C:/fake/dir/file_%04d.nc" % i for i in range(3000)]
        sp = SourcePanel()
        t0 = time.perf_counter()
        sp.set_datasets(paths, active=paths[3])
        elapsed = time.perf_counter() - t0
        assert elapsed < 0.5, "3000 文件加载耗时 %.3fs 超过 0.5s" % elapsed
        assert sp.ds_list.count() == 3000
        assert sp.ds_list.model() is not None
        assert sp.datasets() == paths
        assert sp.active_dataset() == paths[3]
        assert sp.ds_title.text() == "数据集（3000）"
        assert not sp.btn_remove.isEnabled()

        # 激活信号
        got = []
        sp.datasetActivated.connect(got.append)
        sp.ds_list.clicked.emit(sp.ds_list.model().index(7, 0))
        assert got == [paths[7]]

        # 无选中不触发清空，选中后仅移除该路径
        removed = []
        sp.datasetsRemoved.connect(removed.append)
        sp._remove_selected()
        assert removed == []
        sp.ds_list.item(2).setSelected(True)
        assert sp.btn_remove.isEnabled()
        sp._remove_selected()
        assert removed and removed[-1] == [paths[2]]


# ==========================================================================
# 任务中心与后台执行器
# ==========================================================================
class TestTaskCenter:
    def test_TaskCenterBar显示进度取消与脱敏错误(self, app, monkeypatch, tmp_path):
        from ncsight.gui.task_center import TaskCenterBar
        monkeypatch.setenv("NCSIGHT_CRASH_LOG", str(tmp_path / "crash.log"))

        bar = TaskCenterBar()
        assert bar.isHidden()
        cancel_seen = []
        bar.cancelRequested.connect(lambda: cancel_seen.append(True))

        bar.start_task("空间合成", total=40)
        assert not bar.isHidden()
        assert "空间合成" in bar.title_label.text()
        assert bar.cancel_button.isEnabled()
        assert bar.cancel_button.isVisible()

        bar.set_progress(10, 40, "读取 10/40")
        assert bar.progress_bar.maximum() == 40
        assert bar.progress_bar.value() == 10
        assert bar.percent_label.text() == "25%"
        assert "10/40" in bar.message_label.text()

        bar.cancel_button.click()
        assert cancel_seen == [True]
        assert not bar.cancel_button.isEnabled()
        assert "正在取消" in bar.cancel_button.text()

        bar.show_cancelled()
        assert bar.is_active() is False
        assert "取消" in (bar.title_label.text() + bar.message_label.text())

        # 脱敏错误展示
        bar.start_task("导出", total=10)
        reason, suggestion = bar.show_error(
            "Traceback (most recent call last):\n"
            "  File \"x.py\", line 1\n"
            "RuntimeError: boom")
        assert reason and suggestion
        assert "Traceback" not in bar.message_label.text()
        assert "RuntimeError" not in bar.message_label.text()
        assert not bar.close_button.isHidden()
        bar._on_details_clicked()
        assert not bar.detail_label.isHidden()
        assert "建议" in bar.detail_label.text()
        assert suggestion in bar.detail_label.text()
        bar.close_button.click()
        assert bar.isHidden()

    def test_TaskCenterBar驱动BackgroundTaskRunner(self, app):
        from ncsight.gui.task_center import TaskCenterBar

        bar = TaskCenterBar()

        def job(progress_cb, is_cancelled):
            for i in range(4):
                if is_cancelled():
                    return None
                progress_cb(i + 1, 4, "步骤 %d" % (i + 1))
                time.sleep(0.01)
            return "ok-result"

        assert bar.start_task("后台导出", fn=job) is True
        assert not bar.isHidden()
        assert _pump(lambda: "任务完成" in bar.message_label.text(), 3.0)
        assert bar.percent_label.text() == "100%" or bar.percent_label.text() == ""
        assert bar.is_active() is False

    def test_BackgroundTaskRunner进度完成与协作取消(self, app):
        from ncsight.gui.task_center import BackgroundTaskRunner

        runner = BackgroundTaskRunner()
        progresses, finished, cancelled = [], [], []
        runner.progress.connect(lambda d, t, m: progresses.append((d, t, m)))
        runner.finished.connect(finished.append)
        runner.cancelled.connect(lambda: cancelled.append(True))

        def job(progress_cb, is_cancelled):
            for i in range(3):
                if is_cancelled():
                    return None
                progress_cb(i + 1, 3, "step")
            return 42

        assert runner.run(job, "测试") is True
        assert _pump(lambda: bool(finished), 3.0)
        assert finished[-1] == 42
        assert progresses and progresses[-1][0] == 3
        assert runner.wait(1000) is True

        runner2 = BackgroundTaskRunner()
        started = threading.Event()
        cancel_done = []

        def slow(progress_cb, is_cancelled):
            started.set()
            for i in range(400):
                if is_cancelled():
                    return None
                progress_cb(i, 400, "run")
                time.sleep(0.01)
            return "done"

        runner2.cancelled.connect(lambda: cancel_done.append(True))
        assert runner2.run(slow, "慢任务") is True
        assert _pump(lambda: started.is_set(), 2.0)
        assert runner2.cancel() is True
        assert _pump(lambda: bool(cancel_done), 3.0)
        assert runner2.wait(1000) is True


# ==========================================================================
# RenderService 取消与安全关闭
# ==========================================================================
class TestRenderServiceCancel:
    def test_空闲cancel与shutdown非阻塞(self, app):
        from ncsight.gui.render_worker import RenderService
        svc = RenderService()
        assert svc.cancel_current() is False
        t0 = time.perf_counter()
        svc.shutdown()
        assert time.perf_counter() - t0 < 1.0

    def test_协作取消清空pending且不按报错回调(self, app, monkeypatch):
        from ncsight.gui import render_worker as rw_mod
        from ncsight.gui.render_worker import RenderService
        from ncsight.core.plot.base import PlotSpec

        entered = threading.Event()

        def fake_render(spec, source, progress=None, on_cancel=None):
            for i in range(80):
                if on_cancel is not None and on_cancel():
                    class RenderCancelledError(RuntimeError):
                        pass
                    raise RenderCancelledError("cancelled")
                if progress is not None:
                    progress(i, 80, "步骤 %d" % i)
                if i == 0:
                    entered.set()
                time.sleep(0.015)
            return SimpleNamespace(warnings=[])

        monkeypatch.setattr(rw_mod, "render", fake_render)
        svc = RenderService()
        done, cancelled, progress = [], [], []
        svc.done.connect(lambda rid, res, err: done.append((rid, res, err)))
        svc.cancelled.connect(cancelled.append)
        svc.progress.connect(lambda d, t, m: progress.append((d, t, m)))

        spec = PlotSpec(variable="sst", kind="series")
        svc.submit(1, ["a.nc"], spec)
        assert svc.busy
        assert _pump(lambda: entered.is_set(), 2.0)

        # 排队请求被 cancel_current 清空
        svc.submit(2, ["b.nc"], spec)
        assert svc.has_pending() is True
        assert svc.cancel_current() is True
        assert svc.has_pending() is False
        assert _pump(lambda: bool(cancelled), 3.0)
        assert cancelled[-1] == 1
        assert done == []
        assert svc.busy is False

        # 新请求的过期进度不会污染
        progress.clear()
        svc.submit(5, ["c.nc"], spec)
        assert _pump(lambda: svc.busy, 1.0)
        svc._on_progress(4, 9, 10, "过期任务")
        assert not any(m == "过期任务" for _d, _t, m in progress)
        assert svc.cancel_current() is True
        assert _pump(lambda: len(cancelled) >= 2, 2.0)
        t0 = time.perf_counter()
        svc.shutdown()
        assert time.perf_counter() - t0 < 1.0

    def test_不响应取消的慢渲染shutdown也不阻塞主线程(self, app, monkeypatch):
        from ncsight.gui import render_worker as rw_mod
        from ncsight.gui.render_worker import RenderService
        from ncsight.core.plot.base import PlotSpec

        slow_entered = threading.Event()

        def stubborn_render(spec, source, progress=None, on_cancel=None):
            slow_entered.set()
            time.sleep(0.8)
            return SimpleNamespace(warnings=[])

        monkeypatch.setattr(rw_mod, "render", stubborn_render)
        svc = RenderService()
        svc.submit(1, ["x.nc"], PlotSpec(variable="sst", kind="series"))
        assert _pump(lambda: slow_entered.is_set(), 2.0)
        t0 = time.perf_counter()
        svc.shutdown()
        elapsed = time.perf_counter() - t0
        assert elapsed < 0.75, "shutdown 阻塞了 %.3fs" % elapsed
        # 等后台线程自然收尾，避免影响后续用例
        time.sleep(0.9)
        _pump(lambda: True, 0.2)


# ==========================================================================
# 对话框闭环
# ==========================================================================
class TestDialogs:
    def test_ProgressDialog关闭与Esc触发取消(self, app):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from ncsight.gui.dialogs import ProgressDialog

        d1 = ProgressDialog(None, "测试", auto_show=False)
        d1.show()
        assert not d1.cancelled()
        QTest.keyClick(d1, Qt.Key_Escape)
        app.processEvents()
        assert d1.cancelled() is True
        assert "正在取消" in d1.label.text()
        assert d1._cancel_btn is not None and not d1._cancel_btn.isEnabled()
        assert "正在取消" in d1._cancel_btn.text()
        assert d1.isVisible()
        d1.finish()

        d2 = ProgressDialog(None, "测试2", auto_show=False)
        d2.show()
        d2.close()
        app.processEvents()
        assert d2.cancelled() is True
        assert d2.isVisible()
        d2.finish()

    def test_ExportImageDialog扩展名同步与位图禁用透明(self, app):
        from ncsight.gui.dialogs import ExportImageDialog

        d = ExportImageDialog(None, "out.png")
        assert d.values()["format"] == "png"
        assert not d.transparent.isEnabled()

        d.fmt_combo.setCurrentIndex(d.fmt_combo.findData("pdf"))
        assert d.path_edit.text() == "out.pdf"
        assert d.transparent.isEnabled()

        d.fmt_combo.setCurrentIndex(d.fmt_combo.findData("svg"))
        assert d.path_edit.text() == "out.svg"
        assert d.transparent.isEnabled()

        d.fmt_combo.setCurrentIndex(d.fmt_combo.findData("jpg"))
        assert d.path_edit.text() == "out.jpg"
        assert not d.transparent.isEnabled()

        # 手动输入不一致扩展名，accept 前强制同步修正
        d.fmt_combo.setCurrentIndex(d.fmt_combo.findData("pdf"))
        d.path_edit.setText("report.png")
        d.transparent.setChecked(True)
        d.accept()
        assert d.path_edit.text() == "report.pdf"
        v = d.values()
        assert v["path"] == "report.pdf"
        assert v["format"] == "pdf"
        assert v["transparent"] is True

        # 位图即使勾选也不输出 transparent
        d2 = ExportImageDialog(None, "a.png")
        d2.transparent.setChecked(True)
        assert d2.values()["transparent"] is False

    def test_ExportDataDialog时序与合成导出选项及扩展名联动(self, app):
        from ncsight.gui.dialogs import ExportDataDialog

        base = ExportDataDialog(None, "out.csv")
        assert base.values() == {"what": "grid_csv", "path": "out.csv"}

        d = ExportDataDialog(None, "out.csv", has_series=True)
        whats = [d.what_combo.itemData(i) for i in range(d.what_combo.count())]
        for key in ("series_csv", "indicators_csv", "indicators_json",
                    "indicators_md"):
            assert key in whats, whats

        d.what_combo.setCurrentIndex(d.what_combo.findData("indicators_json"))
        assert d.values()["path"] == "out.json"
        d.what_combo.setCurrentIndex(d.what_combo.findData("indicators_md"))
        assert d.values()["path"] == "out.md"
        d.what_combo.setCurrentIndex(d.what_combo.findData("indicators_csv"))
        assert d.values()["path"] == "out.csv"
        d.what_combo.setCurrentIndex(d.what_combo.findData("series_csv"))
        assert d.values()["path"] == "out.csv"
        d.what_combo.setCurrentIndex(d.what_combo.findData("grid_npz"))
        assert d.values()["path"] == "out.npz"
        d.what_combo.setCurrentIndex(d.what_combo.findData("overview"))
        assert d.values()["path"] == "out.txt"

        dc = ExportDataDialog(None, "out.csv", has_composite=True)
        whats_c = [dc.what_combo.itemData(i) for i in range(dc.what_combo.count())]
        assert "composite_csv" in whats_c
        dboth = ExportDataDialog(None, "out.csv", has_series=True,
                                 has_composite=True)
        assert dboth.what_combo.findData("series_csv") >= 0
        assert dboth.what_combo.findData("composite_csv") >= 0

    def test_BatchDialog并发与断点续跑(self, app):
        from ncsight.gui.dialogs import BatchDialog

        d = BatchDialog(None, ".", "out")
        v = d.values()
        cpu = max(1, os.cpu_count() or 1)
        assert d.workers_spin.minimum() == 1
        assert d.workers_spin.maximum() == cpu
        assert 1 <= v["workers"] <= cpu
        assert v["skip_existing"] is False
        d.workers_spin.setValue(2)
        d.skip_existing.setChecked(True)
        v2 = d.values()
        assert v2["workers"] == 2
        assert v2["skip_existing"] is True

    def test_CompositeDialog返回干净参数字典(self, app, source):
        from ncsight.gui.dialogs import CompositeDialog

        dlg = CompositeDialog(None, source,
                              default_bbox=[100.0, 130.0, -10.0, 10.0])
        names = [dlg.var_combo.itemText(i) for i in range(dlg.var_combo.count())]
        assert "sst" in names
        assert dlg.var_combo.currentText() == "sst"
        quals = [dlg.qual_combo.itemData(i) for i in range(dlg.qual_combo.count())]
        assert "qual_sst" in quals

        dlg.mode_combo.setCurrentIndex(dlg.mode_combo.findData("monthly"))
        dlg.stat_combo.setCurrentIndex(dlg.stat_combo.findData("median"))
        dlg.qual_combo.setCurrentIndex(dlg.qual_combo.findData("qual_sst"))
        dlg.qual_accept_edit.setText("0:2")
        dlg.min_count_spin.setValue(3)
        v = dlg.values()
        assert v["period"] == "monthly"
        assert v["mode"] == "monthly"
        assert v["stat"] == "median"
        assert v["variable"] == "sst"
        assert v["quality_var"] == "qual_sst"
        assert v["quality_accept"] == "0:2"
        assert v["min_count"] == 3
        assert v["use_bbox"] is True
        assert v["bbox"] == [100.0, 130.0, -10.0, 10.0]

        dlg.bbox_check.setChecked(False)
        v2 = dlg.values()
        assert v2["use_bbox"] is False
        assert v2["bbox"] is None

        dlg2 = CompositeDialog(None, source)
        v3 = dlg2.values()
        assert v3["period"] == "8d"
        assert v3["stat"] == "mean"
        assert v3["quality_var"] is None
        assert v3["quality_accept"] == "0:1"
        assert v3["bbox"] is None


# ==========================================================================
# TimeSeriesPanel 状态机
# ==========================================================================
class TestTimeSeriesPanelState:
    def test_模式切换通知与地图色标恢复(self, app, sample_path):
        from ncsight.core.plot.base import PlotSpec
        from ncsight.gui.panels.timeseries_panel import TimeSeriesPanel

        panel = TimeSeriesPanel()
        panel.set_paths([sample_path])
        assert panel.var_combo.findText("sst") >= 0
        assert panel.qual_combo.findData("qual_sst") >= 0

        # Bug 1：勾选/取消变更立即 notify
        changes = []
        panel.changed.connect(lambda: changes.append(True))
        panel.mode_check.setChecked(True)
        n1 = len(changes)
        assert n1 >= 1
        panel.mode_check.setChecked(False)
        assert len(changes) > n1

        # 进入时序前备份地图色标，退出后完整恢复
        spec = PlotSpec(variable="sst", kind="map",
                        vmin=-2.0, vmax=30.0, log=True, center_zero=True)
        panel.bind(spec)
        panel.mode_check.setChecked(True)
        panel.apply(spec)
        assert spec.kind == "series"
        assert spec.vmin is None and spec.vmax is None
        assert spec.log is False and spec.center_zero is False

        panel.mode_check.setChecked(False)
        panel.apply(spec)
        assert spec.vmin == -2.0 and spec.vmax == 30.0
        assert spec.log is True and spec.center_zero is True

    def test_质量缺失率并发缓存写入spec(self, app, sample_path):
        from ncsight.core.plot.base import PlotSpec
        from ncsight.gui.panels.timeseries_panel import TimeSeriesPanel

        panel = TimeSeriesPanel()
        panel.set_paths([sample_path])
        panel.qual_combo.setCurrentIndex(panel.qual_combo.findData("qual_sst"))
        panel.qual_accept_edit.setText("0:2")
        panel.min_cov_spin.setValue(30)
        panel.workers_spin.setValue(2)
        panel.cache_check.setChecked(True)
        panel.mode_check.setChecked(True)

        spec = PlotSpec(variable="sst", kind="map", vmin=1.0, vmax=5.0)
        panel.apply(spec)
        assert spec.kind == "series"
        assert getattr(spec, "series_quality_var") == "qual_sst"
        assert getattr(spec, "series_quality_accept") == "0:2"
        assert abs(float(getattr(spec, "series_min_valid_fraction")) - 0.30) < 1e-9
        assert int(getattr(spec, "series_workers")) == 2
        assert getattr(spec, "series_cache_path")

        # 关闭缓存后写入 None
        panel.cache_check.setChecked(False)
        spec_nc = PlotSpec(variable="sst", kind="map")
        panel.apply(spec_nc)
        assert getattr(spec_nc, "series_cache_path") is None

    def test_bind同步全部时序控件(self, app, sample_path):
        from ncsight.core.plot.base import PlotSpec
        from ncsight.gui.panels.timeseries_panel import TimeSeriesPanel

        panel = TimeSeriesPanel()
        panel.set_paths([sample_path])
        spec = PlotSpec(variable="sst", kind="series",
                        series_variable="sst", series_stat="median",
                        indicators=["spectrum", "summary"])
        spec.series_quality_var = "qual_sst"
        spec.series_quality_accept = "0:3"
        spec.series_min_valid_fraction = 0.45
        spec.series_workers = 3
        spec.series_cache_path = os.path.join(os.path.expanduser("~"),
                                              ".ncsight", "cache.jsonl")
        panel.bind(spec)
        assert panel.mode_check.isChecked() is True
        assert panel.var_combo.currentText() == "sst"
        assert panel.stat_combo.currentData() == "median"
        assert panel.qual_combo.currentData() == "qual_sst"
        assert panel.qual_accept_edit.text() == "0:3"
        assert panel.min_cov_spin.value() == 45
        assert panel.workers_spin.value() == 3
        assert panel.cache_check.isChecked() is True
        assert set(panel.selected_indicators()) == {"spectrum", "summary"}

    def test_只画功率谱与全部指标不被apply覆盖且清空发信号(self, app, sample_path):
        from ncsight.core.plot.base import PlotSpec
        from ncsight.gui.panels.timeseries_panel import TimeSeriesPanel

        panel = TimeSeriesPanel()
        panel.set_paths([sample_path])
        payloads = []
        panel.runSeries.connect(
            lambda paths, changes: payloads.append((list(paths), dict(changes))))

        panel._run_spectrum()
        assert payloads and payloads[-1][1]["kind"] == "spectrum"
        assert payloads[-1][1]["indicators"] == ["spectrum", "summary"]
        assert set(panel.selected_indicators()) == {"spectrum", "summary"}
        spec = PlotSpec(variable="sst", kind="series")
        panel.apply(spec)
        assert spec.kind == "spectrum"
        assert spec.indicators == ["spectrum", "summary"]
        assert "trend" not in spec.indicators

        panel._run_all()
        assert len(payloads[-1][1]["indicators"]) == 14
        assert len(panel.selected_indicators()) == 14
        spec2 = PlotSpec(variable="sst", kind="series")
        panel.apply(spec2)
        assert len(spec2.indicators) == 14

        cleared = []
        panel.clearRequested.connect(lambda: cleared.append(True))
        panel._clear()
        assert cleared == [True]
        assert panel.file_list.count() == 0
