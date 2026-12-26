# -*- coding: utf-8 -*-
"""
时序分析面板
============
把「一个变量 + 很多天的卫星数据」变成一条时间序列，并一键算出科学指标。

这是本软件对科研流程提升最大的一块：以前要写脚本循环读几百个文件、
算区域平均、拼时间轴、再逐个算趋势/谱/季节循环；现在选好文件点一下就行。

面板里能做：
  * 添加多个 nc 文件（支持多选、也支持直接加整个文件夹，虚拟化列表毫秒级刷新）
  * 选变量、选区域统计方式（区域平均/最大/最小/中位数/分位数…）
  * 质量标记过滤、最低有效覆盖率阈值、并行进程数与断点续跑缓存
  * 勾选要算的科学指标（趋势、MK 检验、Sen 斜率、季节循环、功率谱、自相关…）
  * 一键出「诊断图」或只出「功率谱」/「全部指标 + 谱」
"""

from __future__ import annotations

import os

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QCheckBox, QComboBox, QGridLayout,
                               QHBoxLayout, QLineEdit, QSpinBox, QVBoxLayout,
                               QWidget)

from ...core.indicators import INDICATOR_CATALOG
from ...core.series import STATS
from ..task_center import DatasetListView
from ..theme import UI
from .base import PanelBase, Section, button, label, two_col


class TimeSeriesPanel(PanelBase):
    title = "时序分析"
    icon_name = "series"

    #: 请求主窗口弹文件对话框 —— 数据集清单由主窗口统一持有，
    #: 面板不自己维护一份副本，避免两处状态不一致。
    addFilesRequested = Signal()
    addDirRequested = Signal()
    #: 用户点击「清空」时通知主窗口保持数据集清单同步
    clearRequested = Signal()

    def _build(self) -> None:
        self._paths: list[str] = []
        self._built = False
        self._want_spectrum = False
        self._last_spec = None
        self._map_style_backup = None
        self._series_active = False
        self._explicit_indicators = None
        self._qual_probed = False

        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 10)
        lay.setSpacing(8)

        # ---------- 数据文件 ----------
        s = Section("数据文件", expanded=True)
        self.count_label = label("尚未添加文件", wrap=True)
        s.add_widget(self.count_label)

        b_add = button("＋ 添加 nc 文件…", self._add_files)
        b_dir = button("添加整个文件夹…", self._add_dir)
        s.add_widget(two_col(b_add, b_dir))

        # QListView + DatasetListModel 虚拟化：2,580+ 文件毫秒级刷新
        self.file_list = DatasetListView()
        self.file_model = self.file_list.dataset_model()
        self.file_list.setMaximumHeight(112)
        self.file_list.setStyleSheet(
            "QListView{background:%s;border:1px solid %s;border-radius:5px;"
            "font-size:11px;outline:0;}" % (UI["panel"], UI["border"]))
        s.add_widget(self.file_list)

        b_clear = button("清空", self._clear)
        b_hint = button("说明", self._show_help)
        s.add_widget(two_col(b_clear, b_hint))
        lay.addWidget(s)

        # ---------- 统计口径 ----------
        s2 = Section("统计口径", expanded=True)
        self.var_combo = QComboBox()
        self.var_combo.setEditable(True)
        s2.add_row("变量", self.var_combo)

        self.stat_combo = QComboBox()
        for key, name in STATS:
            self.stat_combo.addItem(name, key)
        s2.add_row("空间统计", self.stat_combo)
        self.stat_combo.currentIndexChanged.connect(self.notify)

        # 质量过滤：默认不过滤；文件含 qual_* 时自动填充
        self.qual_combo = QComboBox()
        self.qual_combo.addItem("（不过滤）", "")
        self.qual_combo.setToolTip("选择质量标记变量（如 qual_sst）；选「不过滤」则使用全部有效像元")
        self.qual_accept_edit = QLineEdit("0:1")
        self.qual_accept_edit.setPlaceholderText("如 0:1")
        self.qual_accept_edit.setToolTip("接受的质量等级范围，如 0:1 表示 0 与 1 级为有效")
        s2.add_row("质量变量 / 等级", two_col(self.qual_combo,
                                              self.qual_accept_edit))

        self.min_cov_spin = QSpinBox()
        self.min_cov_spin.setRange(0, 95)
        self.min_cov_spin.setValue(0)
        self.min_cov_spin.setSuffix("%")
        self.min_cov_spin.setToolTip(
            "单个时次有效像元占比低于该阈值的区域被视为缺测（0%~95%）")
        s2.add_row("最低有效覆盖率", self.min_cov_spin)

        cpu = max(1, int(os.cpu_count() or 1))
        self.workers_spin = QSpinBox()
        self.workers_spin.setRange(1, cpu)
        self.workers_spin.setValue(min(4, cpu))
        self.workers_spin.setToolTip("并行读取与统计的进程数（1 ~ %d）" % cpu)
        self.cache_check = QCheckBox("启用断点续跑缓存")
        self.cache_check.setChecked(False)
        self.cache_check.setToolTip("把每个文件的时序统计结果持久化，任务中断后可续跑")
        s2.add_row("并行进程 / 缓存", two_col(self.workers_spin,
                                              self.cache_check))

        s2.add_widget(label(
            "区域平均默认按 cos(纬度) 加权。区域范围沿用「数据」面板里的设置；"
            "也可以在那里用「圈选区域」模式在图上拉框。", wrap=True))
        lay.addWidget(s2)

        # 所有统计口径控件改动立即触发重绘
        self.qual_combo.currentIndexChanged.connect(self.notify)
        self.qual_accept_edit.textChanged.connect(self.notify)
        self.min_cov_spin.valueChanged.connect(self.notify)
        self.workers_spin.valueChanged.connect(self.notify)
        self.cache_check.toggled.connect(self.notify)
        self.var_combo.currentIndexChanged.connect(self.notify)
        self.var_combo.editTextChanged.connect(self.notify)

        # ---------- 指标 ----------
        s3 = Section("科学指标", expanded=True)
        self._checks: dict[str, QCheckBox] = {}
        default_on = {"trend", "running", "summary", "mk", "sen"}
        for group, items in INDICATOR_CATALOG.items():
            head = label("<b>%s</b>" % group)
            head.setTextFormat(Qt.RichText)
            s3.add_widget(head)
            grid = QWidget()
            g = QGridLayout(grid)
            g.setContentsMargins(4, 0, 0, 6)
            g.setSpacing(3)
            for i, (key, name, desc) in enumerate(items):
                cb = QCheckBox(name)
                cb.setChecked(key in default_on)
                cb.setToolTip(desc)
                cb.toggled.connect(self.notify)
                self._checks[key] = cb
                g.addWidget(cb, i // 2, i % 2)
            s3.add_widget(grid)

        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 2, 0, 0)
        h.setSpacing(4)
        b_all = button("全选", lambda: self._set_all(True))
        b_none = button("全不选", lambda: self._set_all(False))
        h.addWidget(b_all)
        h.addWidget(b_none)
        s3.add_widget(row)
        lay.addWidget(s3)

        # ---------- 执行 ----------
        s4 = Section("出图", expanded=True)
        # ★ 显式的模式开关 ★
        # 时序面板必须参与 _collect_spec()，否则任何一个防抖重绘都会把
        # 「时序」结果覆盖回地图。用一个开关表达"现在处于时序模式"。
        self.mode_check = QCheckBox("用时序模式出图")
        self.mode_check.setToolTip(
            "勾上后，画布显示时序诊断图；取消勾选或点左侧变量即回到地图模式")
        # 状态机修复 1：勾选/取消变更立即 notify 触发重绘
        self.mode_check.toggled.connect(self._on_mode_toggled)
        s4.add_widget(self.mode_check)

        b_run = button("计算并绘制诊断图", self._run)
        b_run.setObjectName("primaryButton")
        s4.add_widget(b_run)
        b_spec = button("只画功率谱", self._run_spectrum)
        b_all = button("全部指标 + 谱", self._run_all)
        s4.add_widget(two_col(b_spec, b_all))
        self.status = label("", wrap=True)
        s4.add_widget(self.status)
        lay.addWidget(s4)

        self._placeholder = label(
            "先添加文件，再点「计算并绘制」。\n"
            "时间轴优先读文件里的 time 变量，读不到就从文件名的日期"
            "（如 20180105）解析，都没有才退回序号。", wrap=True)
        lay.addWidget(self._placeholder)

    # ------------------------------------------------------------------
    # 模式切换与地图色标备份
    # ------------------------------------------------------------------
    def _on_mode_toggled(self, checked: bool) -> None:
        if not self._blocked and not checked:
            # 退出时序模式：把进入前备份的地图色标参数完整恢复
            self._restore_map_style(self._last_spec)
        self.notify()

    def _restore_map_style(self, spec=None) -> None:
        """把进入时序模式前备份的地图 vmin/vmax/log/center_zero 恢复到 spec。"""
        backup = self._map_style_backup
        self._series_active = False
        if not backup:
            return
        target = spec if spec is not None else self._last_spec
        if target is not None:
            for k in ("vmin", "vmax", "log", "center_zero"):
                if k in backup:
                    try:
                        setattr(target, k, backup[k])
                    except Exception:                       # noqa: BLE001
                        pass
        self._map_style_backup = None

    # ------------------------------------------------------------------
    # 文件管理
    # ------------------------------------------------------------------
    def _refresh_list(self) -> None:
        # 虚拟化模型一次性重置，不为 2,580+ 文件逐个建控件
        self.file_list.set_datasets(self._paths, "")
        n = len(self._paths)
        if n == 0:
            self.count_label.setText("尚未添加文件")
        else:
            self.count_label.setText("已添加 <b>%d</b> 个文件" % n)
            self.count_label.setTextFormat(Qt.RichText)
        self._built = False
        if self._paths:
            self._probe_variables()

    def _add_files(self) -> None:
        # 交给主窗口统一处理：清单只有一份
        self.addFilesRequested.emit()

    def _add_dir(self) -> None:
        self.addDirRequested.emit()

    def set_paths(self, paths) -> None:
        """主窗口把数据集清单推过来（清单的唯一持有者是主窗口）。"""
        ap = []
        seen = set()
        for p in (paths or []):
            p = os.path.abspath(p)
            if p not in seen:
                seen.add(p)
                ap.append(p)
        if ap == self._paths:
            return
        self._paths = ap
        self.var_combo.clear()
        self._qual_probed = False
        self._refresh_list()

    def _extend(self, paths) -> None:
        seen = set(os.path.abspath(p) for p in self._paths)
        added = 0
        for p in paths:
            ap = os.path.abspath(p)
            if ap not in seen:
                seen.add(ap)
                self._paths.append(ap)
                added += 1
        self._refresh_list()
        self.status.setText("新增 %d 个文件" % added)

    def _clear(self) -> None:
        self._paths = []
        self.var_combo.clear()
        self._qual_probed = False
        self._refresh_list()
        self.status.setText("已清空")
        # 状态机修复 3：通知主窗口保持数据集清单同步
        self.clearRequested.emit()

    def _populate_quality_vars(self, names) -> None:
        """从变量名中自动探测 qual_* 质量标记变量并填充下拉框。"""
        current = self.qual_combo.currentData() or ""
        quals = sorted({str(n) for n in (names or [])
                        if str(n).startswith("qual_")})
        self.qual_combo.blockSignals(True)
        try:
            self.qual_combo.clear()
            self.qual_combo.addItem("（不过滤）", "")
            for n in quals:
                self.qual_combo.addItem(n, n)
            if current:
                idx = self.qual_combo.findData(current)
                if idx >= 0:
                    self.qual_combo.setCurrentIndex(idx)
        finally:
            self.qual_combo.blockSignals(False)
        self._qual_probed = True

    def _probe_variables(self) -> None:
        """从第一个文件里读出可制图变量与质量标记，填进下拉框。"""
        if not self._paths:
            return
        if self.var_combo.count() and self._qual_probed:
            return
        try:
            from ...core.reader import NcSource
            src = NcSource(self._paths[0])
            try:
                names = [v.name for v in src.plottable()]
                all_names = list(src.variables.keys())
            finally:
                try:
                    src.close()
                except Exception:                       # noqa: BLE001
                    pass
            if not self.var_combo.count():
                for n in names:
                    self.var_combo.addItem(n)
            self._populate_quality_vars(all_names)
            self._built = True
        except Exception as exc:                        # noqa: BLE001
            self.status.setText("读取变量列表失败：%s" % exc)

    def set_source(self, source) -> None:
        super().set_source(source)
        if source is None:
            return
        try:
            all_names = list(source.variables.keys())
            self._populate_quality_vars(all_names)
            if not self.var_combo.count():
                for v in source.plottable():
                    self.var_combo.addItem(v.name)
        except Exception:                               # noqa: BLE001
            pass

    # ------------------------------------------------------------------
    def _set_all(self, on: bool) -> None:
        self._explicit_indicators = None
        for cb in self._checks.values():
            cb.blockSignals(True)
            cb.setChecked(on)
            cb.blockSignals(False)
        self.notify()

    def _set_selected_indicators(self, indicators) -> None:
        """同步勾选框状态（屏蔽单项信号，避免循环通知）。"""
        want = set(indicators or [])
        for key, cb in self._checks.items():
            cb.blockSignals(True)
            cb.setChecked(key in want)
            cb.blockSignals(False)

    def selected_indicators(self) -> list:
        return [k for k, cb in self._checks.items() if cb.isChecked()]

    def _show_help(self) -> None:
        self.status.setText(
            "时间轴识别顺序：① 文件里的 time 变量 → ② 文件名中的日期 → ③ 样本序号。")

    # ------------------------------------------------------------------
    # 状态机同步
    # ------------------------------------------------------------------
    def _bind(self, spec) -> None:
        """用 PlotSpec 的时序参数回填控件（主窗口同步面板状态）。"""
        self._last_spec = spec
        kind = getattr(spec, "kind", "map")
        is_series = kind in ("series", "spectrum")
        if not is_series:
            # 新的地图 spec 具备权威地图色标；丢弃旧文件的备份避免跨文件串扰
            self._map_style_backup = None
        self._series_active = is_series
        self._want_spectrum = kind == "spectrum"

        self.mode_check.blockSignals(True)
        try:
            self.mode_check.setChecked(is_series)
        finally:
            self.mode_check.blockSignals(False)

        var = getattr(spec, "series_variable", "") or getattr(spec, "variable", "")
        if var:
            self.var_combo.setCurrentText(str(var))
        stat = getattr(spec, "series_stat", "mean") or "mean"
        idx = self.stat_combo.findData(stat)
        if idx >= 0:
            self.stat_combo.setCurrentIndex(idx)

        qv = getattr(spec, "series_quality_var", None)
        if qv:
            qidx = self.qual_combo.findData(str(qv))
            if qidx < 0:
                self.qual_combo.addItem(str(qv), str(qv))
                qidx = self.qual_combo.findData(str(qv))
            self.qual_combo.setCurrentIndex(qidx)
        else:
            self.qual_combo.setCurrentIndex(0)
        accept = getattr(spec, "series_quality_accept", "0:1") or "0:1"
        self.qual_accept_edit.setText(str(accept))
        frac = getattr(spec, "series_min_valid_fraction", 0.0) or 0.0
        try:
            self.min_cov_spin.setValue(
                max(0, min(95, int(round(float(frac) * 100.0)))))
        except Exception:                               # noqa: BLE001
            self.min_cov_spin.setValue(0)
        workers = getattr(spec, "series_workers", self.workers_spin.value()) or 1
        try:
            self.workers_spin.setValue(max(
                1, min(self.workers_spin.maximum(), int(workers))))
        except Exception:                               # noqa: BLE001
            pass
        self.cache_check.setChecked(bool(getattr(spec, "series_cache_path", None)))

        inds = getattr(spec, "indicators", None)
        if is_series and inds:
            self._set_selected_indicators(inds)
            self._explicit_indicators = list(inds)
        else:
            self._explicit_indicators = None

    # ------------------------------------------------------------------
    # 触发主窗口渲染
    # ------------------------------------------------------------------
    def _emit(self, kind: str, indicators: list) -> None:
        if hasattr(self, "mode_check") and not self.mode_check.isChecked():
            self.mode_check.blockSignals(True)
            try:
                self.mode_check.setChecked(True)
            finally:
                self.mode_check.blockSignals(False)
        if not self._paths:
            self._status_error("请先添加 nc 文件")
            return
        inds = indicators if indicators else self.selected_indicators()
        if not inds:
            self._status_error("请至少勾选一个指标")
            return
        var = self.var_combo.currentText().strip()
        self.status.setText("正在计算 %d 个文件 × %d 个指标…"
                            % (len(self._paths), len(inds)))
        changes = {
            "kind": kind,
            "indicators": list(inds),
            "series_stat": self.stat_combo.currentData() or "mean",
            "series_variable": var,
            "variable": var,
        }
        self.runSeries.emit(list(self._paths), changes)

    def _status_error(self, msg: str) -> None:
        self.status.setText(msg)

    def _run(self) -> None:
        self._want_spectrum = False
        self._explicit_indicators = None
        self._emit("series", [])

    def _run_spectrum(self) -> None:
        self._want_spectrum = True
        inds = ["spectrum", "summary"]
        self._explicit_indicators = list(inds)
        # 状态机修复 2：同步勾选框，避免 _apply 覆盖回默认子集
        self._set_selected_indicators(inds)
        self._emit("spectrum", inds)

    def _run_series_mode(self) -> None:
        self._want_spectrum = False

    def _run_all(self) -> None:
        self._want_spectrum = False
        # 全部指标（完整 14 项）+ 功率谱
        inds = list(self._checks.keys())
        self._explicit_indicators = list(inds)
        self._set_selected_indicators(inds)
        self._emit("series", inds)

    # ------------------------------------------------------------------
    # 参与 PlotSpec 的收集：勾了时序模式才改 spec
    def _apply(self, spec) -> None:
        self._last_spec = spec
        if not (hasattr(self, "mode_check") and self.mode_check.isChecked()):
            # 退出时序模式：恢复进入前备份的地图色标参数
            if self._map_style_backup is not None:
                self._restore_map_style(spec)
            else:
                self._series_active = False
            return
        if not self._paths:
            return
        # 进入时序模式前备份地图色标设置，退出时完整恢复
        if not self._series_active:
            if self._map_style_backup is None:
                self._map_style_backup = {
                    k: getattr(spec, k, None)
                    for k in ("vmin", "vmax", "log", "center_zero")
                }
            self._series_active = True

        inds = self.selected_indicators()
        if self._explicit_indicators is not None:
            # 用户显式点了「只画功率谱」/「全部指标 + 谱」且勾选框未被改动
            if set(inds) == set(self._explicit_indicators):
                inds = list(self._explicit_indicators)
            else:
                self._explicit_indicators = None
        spec.kind = "spectrum" if getattr(self, "_want_spectrum", False) else "series"
        if inds:
            spec.indicators = list(inds)
        spec.series_stat = self.stat_combo.currentData() or "mean"
        var = self.var_combo.currentText().strip()
        if var:
            spec.series_variable = var
        spec.screen_cells = 0            # 时序点少，不做降采样

        # 质量过滤 / 最低有效覆盖率 / 并行与断点续跑缓存（兼容尚未合入的字段）
        spec.series_quality_var = self.qual_combo.currentData() or None
        spec.series_quality_accept = self.qual_accept_edit.text().strip() or "0:1"
        spec.series_min_valid_fraction = float(self.min_cov_spin.value()) / 100.0
        spec.series_workers = int(self.workers_spin.value())
        if self.cache_check.isChecked():
            cache_path = getattr(spec, "series_cache_path", None)
            if not cache_path:
                try:
                    from ..._runtime import user_data_dir
                    cache_path = os.path.join(user_data_dir(), "series_cache.jsonl")
                except Exception:                       # noqa: BLE001
                    cache_path = os.path.join(
                        os.path.expanduser("~"), ".ncsight", "series_cache.jsonl")
            spec.series_cache_path = cache_path
        else:
            spec.series_cache_path = None

        # 清掉「色标」面板残留的 vmin/vmax / 对数轴等设置：
        # 那些是给地图色标用的，套到时序曲线上会把纵轴拉得离谱。
        spec.vmin = None
        spec.vmax = None
        spec.log = False
        spec.center_zero = False

    def set_mode(self, on: bool) -> None:
        """外部（主窗口）切换时序模式。"""
        if hasattr(self, "mode_check"):
            self.mode_check.setChecked(bool(on))

    def report(self, text: str) -> None:
        self.status.setText(text)

    def report_progress(self, done: int, total: int, msg: str = "") -> None:
        """把主窗口收到的进度也回显到面板上 —— 面板离眼睛更近。"""
        if total > 0:
            self.status.setText("%s  （%d/%d，%.0f%%）"
                                % (msg, done, total,
                                   100.0 * done / max(1, total)))
        else:
            self.status.setText(msg)
