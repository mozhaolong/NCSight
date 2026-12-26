# -*- coding: utf-8 -*-
"""
主窗口
======
布局（纯白简约风格）：

    ┌─────────────────── 菜单栏 ───────────────────┐
    │ 工具栏：打开/出图/导出/配置 + 交互模式 + 面板开关  │
    ├──────────┬──────────────────────┬───────────┤
    │ 变量树    │      matplotlib      │  绘图控制   │
    │ + 属性    │        画布           │  （可折叠）  │
    ├──────────┴──────────────────────┴───────────┤
    │ 状态栏：鼠标处的经纬度与数值 | 提示 | 版本      │
    └─────────────────────────────────────────────┘

关键机制：
  * 所有面板的改动 → 更新 PlotSpec → **防抖 120ms** 后重渲染
    （拖动滑块时不会把 CPU 打满）
  * 渲染统一走 core.render()，与命令行完全同一套代码
  * 会话（Session）与单图配置（PlotSpec）都能存成 YAML
"""

from __future__ import annotations

import os
from typing import Dict, List, Optional

import numpy as np

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import (QApplication, QComboBox, QFileDialog,
                               QHBoxLayout, QInputDialog, QLabel, QMainWindow,
                               QMenu, QMessageBox, QProgressBar, QPushButton,
                               QSplitter, QStackedWidget, QStatusBar, QToolBar,
                               QVBoxLayout, QWidget)

from ..config import Session, load_prefs, save_prefs
from ..core.plot.base import PlotSpec
from ..core.reader import NcSource, NcSourceError
from ..version import APP_NAME, APP_NAME_CN, version_info, version_string
from . import dialogs, icons
from .panels import CONTROL_PANEL_CLASSES, SourcePanel, scrollable
from .compare_view import CompareView
from .plot_view import MODES, PlotView
from .render_worker import RenderService
from .task_center import (BackgroundTaskRunner, TaskCenterBar,
                          friendly_error_message)
from .theme import UI, install_check_style


class MainWindow(QMainWindow):
    def __init__(self, dataset: Optional[str] = None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("%s · %s" % (APP_NAME, APP_NAME_CN))
        self.setWindowIcon(icons.app_icon())

        self._prefs = load_prefs()
        self._source: Optional[NcSource] = None
        self._session = Session.create()
        self._spec = PlotSpec()
        self._last_error = ""
        self._last_data = None                 # 最近一次成功渲染的 FieldData（供贴合数据用）
        self._last_cmap_name = ""
        self._last_single_data = None          # 最近一次单文件地图场（供合成图卷帘对比）
        self._last_series = None               # 最近一次时序结果 TimeSeries
        self._last_indicators = []             # 最近一次时序指标完整结果
        self._last_composite = None            # 最近一次空间合成结果 CompositeResult
        self._composite_active = False         # 当前主画布显示的是否为合成场
        self._composite_params = {}            # 最近一次空间合成参数
        self._last_composite_summary = ""
        self._compare_slots = {"A": None, "B": None}
        self._task_mode = ""
        self._panels: List = []
        self._datasets: List[str] = []          # 已加载的全部数据集（时序也用它）
        self._series_paths: List[str] = []      # 时序分析用的文件集合
        self._series_panel = None
        self._tree_font_px = 11.5               # 变量树/info 数值字号状态（可连续增减）
        self._preset_names: List[str] = []
        self.setAcceptDrops(True)

        self._render_timer = QTimer(self)
        self._render_timer.setSingleShot(True)
        self._render_timer.setInterval(120)
        self._render_timer.timeout.connect(self._do_render)

        # 渲染跑在独立线程：界面永不冻结（原因见 render_worker.py 的注释）
        self._render_seq = 0            # 请求序号，用于丢弃过期结果
        self._cursor_busy = False
        self._export_pending = None     # 正在等待「全分辨率重绘后再导出」
        self.renderer = RenderService(self)
        self.renderer.done.connect(self._on_render_done)
        self.renderer.busyChanged.connect(self._on_render_busy)
        self.renderer.progress.connect(self._on_render_progress)
        self.renderer.cancelled.connect(self._on_render_cancelled)
        self.composite_runner = BackgroundTaskRunner(self)
        self._composite_runner = self.composite_runner
        self._task_runner = self.composite_runner

        self._build_ui()
        self._build_menus()
        self._build_toolbar()
        self._build_statusbar()
        self._restore_geometry()
        install_check_style()
        self._refresh_presets()
        self._refresh_recent_menu()
        self._update_action_states()

        if dataset:
            QTimer.singleShot(60, lambda: self.open_dataset(dataset))

    # ==================================================================
    # 界面构建
    # ==================================================================
    def _build_ui(self) -> None:
        splitter = QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.setHandleWidth(1)

        # 左：变量树
        self.source_panel = SourcePanel()
        self.source_panel.setMinimumWidth(210)
        self.source_panel.variableSelected.connect(self._on_variable_selected)
        self.source_panel.plotRequested.connect(self._on_plot_requested)
        # 数据集列表（多文件）—— 批量分析的入口
        self.source_panel.openFilesRequested.connect(self.open_file)
        self.source_panel.openDirRequested.connect(self.open_folder)
        self.source_panel.datasetActivated.connect(self._on_dataset_activated)
        self.source_panel.datasetsRemoved.connect(self._on_datasets_removed)

        # 中：画布（上方为场景预设栏 + 诊断提示条）
        self.plot_view = PlotView()
        self.plot_view.coordsChanged.connect(self._on_coords)
        self.plot_view.regionSelected.connect(self._on_region)
        self.plot_view.modeChanged.connect(lambda _m: self._sync_mode_buttons())
        self.plot_view.copyImageRequested.connect(self.copy_image)
        self.plot_view.pinCompareRequested.connect(self.pin_compare_slot)
        self.center_host = self._build_center_host()

        # 右：控制面板
        self.controls_host = QWidget()
        self.controls_host.setObjectName("Panel")
        ch = QVBoxLayout(self.controls_host)
        ch.setContentsMargins(0, 0, 0, 0)
        ch.setSpacing(0)
        head = QLabel("绘图控制")
        head.setStyleSheet(
            "padding:9px 12px;font-size:12.5px;color:%s;"
            "border-bottom:1px solid %s;background:%s;"
            % (UI["text"], UI["border"], UI["panel"]))
        ch.addWidget(head)

        inner = QWidget()
        inner.setObjectName("PanelBody")
        il = QVBoxLayout(inner)
        il.setContentsMargins(0, 0, 0, 0)
        il.setSpacing(0)
        for cls in CONTROL_PANEL_CLASSES:
            panel = cls()
            panel.changed.connect(self._on_panel_changed)
            # 时序面板有额外的 runSeries 信号，就地接上最稳 ——
            # 放到循环外面用 findChildren 找，时机上容易踩空。
            # ★ 用面板**独有**的属性判断 ★
            # runSeries 定义在 PanelBase 上，所有面板都有，用它判断会误伤。
            if hasattr(panel, "addFilesRequested"):
                panel.runSeries.connect(self._on_run_series)
                panel.addFilesRequested.connect(self.open_file)
                panel.addDirRequested.connect(self.open_folder)
                panel.clearRequested.connect(self._on_series_clear_requested)
                self._series_panel = panel
            # 色标面板需要读取最近渲染的真实数据来计算 1%~99% 分位数
            if hasattr(panel, "set_data_provider"):
                panel.set_data_provider(self._current_scale_data)
            self._panels.append(panel)
            il.addWidget(panel)
        il.addStretch(1)
        ch.addWidget(scrollable(inner), 1)
        self.controls_host.setMinimumWidth(250)
        self.controls_host.setMaximumWidth(420)

        splitter.addWidget(self.source_panel)
        splitter.addWidget(self.center_host)
        splitter.addWidget(self.controls_host)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setStretchFactor(2, 0)
        splitter.setSizes([250, 820, 300])
        self.splitter = splitter
        self.setCentralWidget(splitter)

    # ------------------------------------------------------------------
    def _build_center_host(self) -> QWidget:
        """主画布上方：场景预设一键栏 + 诊断警告轻提示条。"""
        host = QWidget()
        lay = QVBoxLayout(host)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        bar = QWidget()
        bar.setObjectName("PresetBar")
        bar.setStyleSheet(
            "QWidget#PresetBar{background:%s;border-bottom:1px solid %s;}"
            % (UI["window"], UI["border"]))
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(8, 5, 8, 5)
        bl.setSpacing(6)
        lbl = QLabel("场景预设")
        lbl.setStyleSheet("color:%s;font-size:12px;" % UI["text_muted"])
        bl.addWidget(lbl)

        self.preset_combo = QComboBox()
        self.preset_combo.setMinimumWidth(220)
        self.preset_combo.setSizeAdjustPolicy(
            QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.preset_combo.setMinimumContentsLength(22)
        self.preset_combo.setToolTip(
            "选择内置/用户场景预设，选中即应用到当前数据集（保留当前变量与切片）")
        self.preset_combo.activated.connect(self._apply_selected_preset)
        bl.addWidget(self.preset_combo, 1)

        self.preset_apply_btn = QPushButton("应用")
        self.preset_apply_btn.setToolTip("把所选场景预设的视觉参数应用到当前图")
        self.preset_apply_btn.clicked.connect(
            lambda _=False: self._apply_selected_preset())
        bl.addWidget(self.preset_apply_btn)

        self.preset_save_btn = QPushButton("存为预设…")
        self.preset_save_btn.setToolTip("把当前绘图参数保存为可复用的用户场景预设")
        self.preset_save_btn.clicked.connect(
            lambda _=False: self._save_current_as_preset())
        bl.addWidget(self.preset_save_btn)
        lay.addWidget(bar)

        self.warnings_label = QLabel("")
        self.warnings_label.setWordWrap(True)
        self.warnings_label.setVisible(False)
        self.warnings_label.setStyleSheet(
            "QLabel{background:#fffbeb;color:#92400e;border-bottom:1px solid #fde68a;"
            "padding:5px 10px;font-size:12px;}")
        lay.addWidget(self.warnings_label)

        # 中央区升级为堆叠页：页 0 主画布，页 1 双图卷帘对比工作台
        self.compare_view = CompareView()
        self.compare_view.exitRequested.connect(self.exit_compare_view)
        self.compare_view.exportRequested.connect(self._on_compare_exported)
        self.center_stack = QStackedWidget()
        self.center_stack.addWidget(self.plot_view)
        self.center_stack.addWidget(self.compare_view)
        self.center_stack.setCurrentWidget(self.plot_view)
        self.view_stack = self.center_stack
        lay.addWidget(self.center_stack, 1)

        # 主画布下方嵌入非模态可取消任务中心
        self.task_bar = TaskCenterBar(self, runner=self.composite_runner)
        self.task_bar.cancelRequested.connect(self._on_task_cancel_requested)
        lay.addWidget(self.task_bar)
        self.composite_runner.finished.connect(self._on_composite_done)
        self.composite_runner.cancelled.connect(self._on_composite_cancelled)
        self.composite_runner.failed.connect(self._on_composite_failed)
        return host

    def _refresh_presets(self) -> None:
        """从 ncsight.presets 刷新场景预设下拉列表（内置 + 用户自定义）。"""
        try:
            from ..presets import list_presets, PRESET_DESCRIPTIONS
        except Exception:                                   # noqa: BLE001
            return
        try:
            items = list_presets()
        except Exception:                                   # noqa: BLE001
            items = []
        self.preset_combo.blockSignals(True)
        try:
            self.preset_combo.clear()
            self._preset_names = []
            for name, desc, path in items:
                desc = desc or PRESET_DESCRIPTIONS.get(name, "")
                label = "%s  —  %s" % (name, desc) if desc else name
                self.preset_combo.addItem(label, name)
                idx = self.preset_combo.count() - 1
                tip = desc or PRESET_DESCRIPTIONS.get(name, "用户场景预设")
                self.preset_combo.setItemData(idx, tip, Qt.ToolTipRole)
                self.preset_combo.setItemData(
                    idx, path, Qt.UserRole + 1)
                self._preset_names.append(name)
            if not self._preset_names:
                self.preset_combo.addItem("（暂无可用预设）", "")
            else:
                self.preset_combo.setCurrentIndex(0)
        finally:
            self.preset_combo.blockSignals(False)

    @staticmethod
    def _leading_except_plot(vi) -> List[str]:
        if vi is None:
            return []
        dims = list(getattr(vi, "dims", ()) or ())
        n_plot = min(2, len(dims))
        return dims[:max(0, len(dims) - n_plot)]

    @staticmethod
    def _label_matches_variable(label: str, variable: str, vi=None) -> bool:
        """判断预设里硬编码的 colorbar_label 是否与当前变量匹配。"""
        if not label:
            return True
        if not variable:
            return False
        text = str(label).strip().lower()
        names = [str(variable).strip().lower()]
        if vi is not None:
            for attr in ("name", "long_name", "standard_name", "label"):
                val = getattr(vi, attr, "") or ""
                if val:
                    names.append(str(val).strip().lower())
        # 已知硬编码 SST 标签：仅匹配海温变量
        if "sst" in text or "海温" in label or "sea surface temp" in text:
            return any(("sst" in n or "sea_surface_temperature" in n
                        or "海温" in n or "sea surface temperature" in n)
                       for n in names)
        # 其它硬编码标签：若首词与变量名明显不同则视为不匹配
        token = text.split()[0].strip("[]()（）") if text.split() else ""
        if token and any(n == token or token in n or n in token for n in names):
            return True
        return not any(ch.isalpha() for ch in token) or token in ("", "sst")

    def _apply_selected_preset(self, index=None) -> None:
        if not isinstance(index, int) or index < 0:
            index = self.preset_combo.currentIndex()
        name = self.preset_combo.itemData(index) or ""
        if not name:
            self.hint_label.setText("请选择一个场景预设")
            return
        self.apply_preset(name)

    def apply_preset(self, name: str) -> None:
        """应用一套场景预设：只覆盖视觉/投影/掩膜/版式字段，保留数据与变量。"""
        try:
            from ..presets import load_preset
            preset = load_preset(name)
        except Exception as exc:                            # noqa: BLE001
            self._error("载入预设失败", str(exc))
            return
        current = self._spec
        new = preset.clone() if preset is not None else PlotSpec()
        variable = current.variable or ""
        vi = None
        if self._source is not None and variable:
            vi = self._source.variables.get(variable)
        # 1) 保留当前变量与已打开数据集
        new.variable = variable or new.variable
        # 2) 保留当前图型（若对当前变量有效）
        cur_kind = current.kind or new.kind
        if vi is not None and getattr(vi, "plot_options", None):
            if cur_kind in vi.plot_options:
                new.kind = cur_kind
            elif new.kind not in vi.plot_options:
                new.kind = vi.plot_options[0]
        else:
            new.kind = cur_kind or new.kind
        # 3) select：仅合并当前变量兼容的维度，并优先保留当前切片
        leading = set(self._leading_except_plot(vi))
        merged = {}
        psel = getattr(preset, "select", None)
        if isinstance(psel, dict):
            for k, v in psel.items():
                if vi is None or k in leading:
                    merged[k] = v
        csel = getattr(current, "select", None)
        if isinstance(csel, dict):
            for k, v in csel.items():
                if vi is None or k in leading:
                    merged[k] = v
        # 逐维校验范围，避免越界索引
        if vi is not None:
            dims = list(getattr(vi, "dims", ()) or ())
            shape = list(getattr(vi, "shape", ()) or ())
            for k in list(merged.keys()):
                if k not in leading:
                    del merged[k]
                    continue
                val = merged[k]
                if isinstance(val, str):
                    continue
                try:
                    size = int(shape[dims.index(k)])
                    iv = int(val)
                except Exception:                           # noqa: BLE001
                    del merged[k]
                    continue
                if iv < 0:
                    iv += size
                if iv < 0 or iv >= size:
                    iv = 0
                merged[k] = iv
        new.select = merged
        # 4) 预设硬编码色标标题若不匹配当前变量，清掉避免污染
        if getattr(new, "colorbar_label", None) and not self._label_matches_variable(
                new.colorbar_label, new.variable, vi):
            new.colorbar_label = None
        # 5) 保留当前矢量配对与导出路径
        new.vector_variable = (getattr(current, "vector_variable", "") or
                               getattr(preset, "vector_variable", "") or "")
        new.outfile = getattr(current, "outfile", None)
        self._spec = new
        self._sync_panels_from_spec()
        self.hint_label.setText("已应用场景预设：%s" % name)
        self.request_render()

    def _save_current_as_preset(self) -> None:
        name, ok = QInputDialog.getText(self, "存为预设", "预设名称：")
        if not ok:
            return
        name = (name or "").strip()
        if not name:
            self._error("预设名称无效", "预设名称不能为空。")
            return
        try:
            from ..presets import save_preset
            spec = self._collect_spec().clone()
            save_preset(name, spec)
        except Exception as exc:                            # noqa: BLE001
            self._error("保存预设失败", str(exc))
            return
        self._refresh_presets()
        idx = self.preset_combo.findData(name)
        if idx >= 0:
            self.preset_combo.setCurrentIndex(idx)
        self.hint_label.setText("已存为场景预设：%s" % name)

    # ------------------------------------------------------------------
    def _build_menus(self) -> None:
        mb = self.menuBar()

        m = mb.addMenu("文件(&F)")
        self._act(m, "打开数据集…（可多选）", self.open_file, QKeySequence.Open)
        self._act(m, "打开文件夹（批量加入 nc）…", self.open_folder)
        self.recent_menu = QMenu("打开最近的数据", self)
        m.addMenu(self.recent_menu)
        m.addSeparator()
        self.act_export_image = self._act(
            m, "保存图像…", self.export_image, QKeySequence.Save)
        self.act_copy_image = self._act(m, "复制图像到剪贴板", self.copy_image)
        m.addSeparator()
        self.act_export_data = self._act(m, "导出数据…", self.export_data)
        self.act_export_animation = self._act(
            m, "导出动画…", self.export_animation)
        self._act(m, "批量出图…", self.batch_plot)
        m.addSeparator()
        self.act_save_spec = self._act(
            m, "保存绘图配置…", self.save_spec, "Ctrl+Shift+S")
        self._act(m, "载入绘图配置…", self.load_spec)
        m.addSeparator()
        self.act_save_session = self._act(m, "保存会话…", self.save_session)
        self._act(m, "打开会话…", self.load_session)
        m.addSeparator()
        self._act(m, "退出", self.close, QKeySequence.Quit)
        self.menu_file = m

        m = mb.addMenu("视图(&V)")
        self.act_reset_view = self._act(m, "重置视图", self.reset_view, "Ctrl+0")
        self.act_compare = self._act(m, "双图卷帘对比", self.open_compare_view)
        m.addSeparator()
        self.act_show_left = self._act(m, "显示变量面板", self._toggle_left,
                                       "Ctrl+Alt+L", checkable=True, checked=True)
        self.act_show_right = self._act(m, "显示绘图控制面板", self._toggle_right,
                                        "Ctrl+Alt+R", checkable=True, checked=True)
        m.addSeparator()
        self._act(m, "变量过滤：只显示可制图", lambda: self._set_filter("plottable"))
        self._act(m, "变量过滤：只显示地理变量", lambda: self._set_filter("geo"))
        self._act(m, "变量过滤：显示全部", lambda: self._set_filter("all"))
        m.addSeparator()
        self._act(m, "放大变量树字号", lambda: self._bump_font(1))
        self._act(m, "缩小变量树字号", lambda: self._bump_font(-1))
        self.menu_view = m

        m = mb.addMenu("绘图(&P)")
        self._act(m, "重新出图", self.request_render, "F5")
        m.addSeparator()
        self._act(m, "快捷：距平图", lambda: self.apply_quick("anomaly"))
        self._act(m, "快捷：矢量场", lambda: self.apply_quick("vector"))
        self._act(m, "快捷：纬向平均", lambda: self.apply_quick("zonal"))
        self._act(m, "快捷：Hovmöller", lambda: self.apply_quick("hov"))
        self._act(m, "快捷：叠加等值线", lambda: self.apply_quick("contour"))
        m.addSeparator()
        self._act(m, "色标贴合数据", lambda: self._quick_scale("fit"))
        self._act(m, "色标居中于零", lambda: self._quick_scale("zero"))
        self.menu_plot = m

        m = mb.addMenu("分析(&A)")
        self.act_analyze_anomaly = self._act(
            m, "计算距平（相对时间平均）", self.analyze_anomaly)
        self.act_analyze_region = self._act(
            m, "区域平均时间序列", self.analyze_region_series)
        self.act_analyze_vector = self._act(
            m, "矢量合成（U/V → 大小）", self.analyze_vector_magnitude)
        m.addSeparator()
        self.act_composite = self._act(
            m, "多日合成去云…", self.open_composite_dialog)
        self.menu_analysis = m

        m = mb.addMenu("帮助(&H)")
        self._act(m, "关于 %s" % APP_NAME, self.show_about)
        self._act(m, "命令行用法提示", self.show_cli_help)
        self.menu_help = m

    def _act(self, menu, text: str, slot, shortcut=None,
             checkable: bool = False, checked: bool = False) -> QAction:
        a = QAction(text, self)
        if shortcut:
            a.setShortcut(shortcut if isinstance(shortcut, QKeySequence)
                          else QKeySequence(shortcut))
        a.setCheckable(checkable)
        a.setChecked(checked)
        if checkable:
            a.toggled.connect(slot)
        else:
            a.triggered.connect(lambda _=False, s=slot: s())
        menu.addAction(a)
        return a

    # ------------------------------------------------------------------
    def _build_toolbar(self) -> None:
        tb = QToolBar("主工具栏")
        tb.setMovable(False)
        tb.setIconSize(tb.iconSize())
        self.addToolBar(tb)
        self.toolbar = tb

        def add(name, tip, slot, text=None, checkable=False,
                checked=False):
            a = QAction(icons.line_icon(name), text or tip, self)
            a.setToolTip(tip)
            a.setCheckable(bool(checkable))
            if checkable:
                a.setChecked(bool(checked))
                if slot is not None:
                    a.toggled.connect(slot)
            else:
                a.triggered.connect(lambda _=False, s=slot: s())
            tb.addAction(a)
            return a

        add("open", "打开 netCDF 数据集（Ctrl+O，可多选）", self.open_file, "打开")
        add("folder", "打开文件夹，批量加入 nc 文件", self.open_folder, "文件夹")
        add("chart", "重新出图（F5）", self.request_render, "出图")
        tb.addSeparator()
        self.tb_export_image = add(
            "export", "导出图像（PNG/PDF/SVG…）", self.export_image, "导出图")
        self.tb_export_data = add(
            "table", "导出数据（CSV/NPZ）", self.export_data, "导出数据")
        self.tb_export_animation = add(
            "animation", "导出动画", self.export_animation, "动画")
        add("batch", "批量出图", self.batch_plot, "批量")
        self.tb_composite = add(
            "mask", "多文件空间合成去云（8日/月平均，可在任务条取消）",
            self.open_composite_dialog, "多日合成去云…")
        self.tb_compare = add(
            "panel", "双图卷帘对比（swipe / 并排 / 差值）",
            self.open_compare_view, "双图卷帘对比")
        tb.addSeparator()
        self.tb_save_spec = add(
            "save", "保存绘图配置（可复现）", self.save_spec, "存配置")
        add("open", "载入绘图配置", self.load_spec, "读配置")
        tb.addSeparator()

        # 交互模式
        lbl = QLabel("  模式 ")
        lbl.setStyleSheet("color:%s;font-size:12px;" % UI["text_muted"])
        tb.addWidget(lbl)
        self.mode_buttons: Dict[str, QAction] = {}
        icon_for = {"pick": "info", "zoom": "zoomin", "pan": "map", "region": "mask"}
        for key, text in MODES:
            a = QAction(icons.line_icon(icon_for.get(key, "chart")), text, self)
            a.setCheckable(True)
            a.setChecked(key == "pick")
            a.setToolTip("%s模式" % text)
            a.triggered.connect(lambda _=False, k=key: self.plot_view.set_mode(k))
            tb.addAction(a)
            self.mode_buttons[key] = a
        tb.addSeparator()
        self.tb_reset_view = add(
            "fit", "重置视图（Ctrl+0）", self.reset_view, "重置")
        tb.addSeparator()
        # 最后两个面板开关用短文案并同步选中态，避免长 tooltip 当按钮文字把工具栏撑溢出
        self.tb_show_left = add(
            "panel", "显示/隐藏变量面板（Ctrl+Alt+L）",
            self._toggle_left, "变量", checkable=True, checked=True)
        self.tb_show_right = add(
            "settings", "显示/隐藏绘图控制面板（Ctrl+Alt+R）",
            self._toggle_right, "控制", checkable=True, checked=True)

    def _build_statusbar(self) -> None:
        sb = QStatusBar()
        self.setStatusBar(sb)
        self.coord_label = QLabel("")
        self.coord_label.setMinimumWidth(420)
        self.coord_label.setStyleSheet("color:%s;font-size:12px;" % UI["text"])
        sb.addWidget(self.coord_label, 1)

        # 进度条：算几百个文件的时序指标时要让用户看到「到哪了」，
        # 否则界面只是安静地卡着，完全无法判断是在干活还是死了。
        self.progress_label = QLabel("")
        self.progress_label.setStyleSheet(
            "color:%s;font-size:12px;" % UI["text_muted"])
        self.progress_label.setVisible(False)
        sb.addPermanentWidget(self.progress_label)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(True)
        self.progress_bar.setFixedWidth(190)
        self.progress_bar.setFixedHeight(16)
        self.progress_bar.setStyleSheet(
            "QProgressBar{border:1px solid %s;border-radius:3px;"
            "background:%s;color:%s;font-size:11px;text-align:center;}"
            "QProgressBar::chunk{background:%s;border-radius:2px;}"
            % (UI["border"], UI["panel"], UI["text"], UI["accent"]))
        self.progress_bar.setVisible(False)
        sb.addPermanentWidget(self.progress_bar)

        self.hint_label = QLabel("")
        self.hint_label.setStyleSheet("color:%s;font-size:12px;" % UI["text_muted"])
        sb.addPermanentWidget(self.hint_label)
        v = QLabel(version_string())
        v.setStyleSheet("color:%s;font-size:12px;padding-right:8px;" % UI["text_muted"])
        v.setToolTip(version_info()["milestone"])
        sb.addPermanentWidget(v)

    # ------------------------------------------------------------------
    def _on_render_progress(self, done: int, total: int, msg: str = "") -> None:
        """刷新进度条。没有进度信息的渲染（地图等）走不确定模式。"""
        try:
            bar = getattr(self, "task_bar", None)
            if bar is not None and bar.is_active() and self._task_mode == "render":
                bar.set_progress(done, total, msg)
            if total <= 0:
                self.progress_bar.setRange(0, 0)        # 不确定：滚动条动画
                self.progress_bar.setTextVisible(False)
            else:
                self.progress_bar.setRange(0, int(total))
                self.progress_bar.setValue(max(0, min(int(done), int(total))))
                self.progress_bar.setTextVisible(True)
                self.progress_bar.setFormat("%p%  %v/%m")
            if msg:
                self.progress_label.setText(msg)
            if self._series_panel is not None and total > 0:
                self._series_panel.report_progress(done, total, msg)
        except Exception:                               # noqa: BLE001
            pass

    def _show_progress(self, on: bool, indeterminate: bool = True) -> None:
        try:
            self.progress_bar.setVisible(bool(on))
            self.progress_label.setVisible(bool(on))
            if on and indeterminate and self.progress_bar.maximum() == 0:
                pass
            if not on:
                self.progress_bar.setRange(0, 100)
                self.progress_bar.setValue(0)
                self.progress_bar.setTextVisible(True)
                self.progress_label.setText("")
        except Exception:                               # noqa: BLE001
            pass

    def _restore_geometry(self) -> None:
        w = self._prefs.get("window") or {}
        self.resize(int(w.get("w", 1360)), int(w.get("h", 860)))

    # ==================================================================
    # 数据集
    # ==================================================================
    def open_file(self) -> None:
        """
        打开数据集 —— **支持一次选多个**。

        批量处理的第一入口。以前这里用的是单选对话框，用户从主菜单进来
        永远只能开一个文件，会以为软件不支持批量；多选能力藏在「时序分析」
        面板里，等于没做。现在主入口本身就是多选。
        """
        start = self._prefs.get("last_dir") or ""
        paths, _ = QFileDialog.getOpenFileNames(
            self, "打开 netCDF / GRIB 数据集（可按住 Ctrl / Shift 多选）", start,
            "数据文件 (*.nc *.nc4 *.cdf *.grib *.grib2 *.grb *.grb2 *.hdf *.h5);;"
            "所有文件 (*)")
        if paths:
            self.add_datasets(paths, activate_first=True)

    def open_folder(self) -> None:
        """把一个目录下所有 nc 一次性加进来（逐日产品最常用）。"""
        start = self._prefs.get("last_dir") or ""
        d = QFileDialog.getExistingDirectory(self, "选择包含 nc 文件的文件夹", start)
        if not d:
            return
        from ..core.series import SeriesBuilder
        found = SeriesBuilder.expand([d])
        if not found:
            self._info("没有找到数据文件",
                       "该文件夹里没有 .nc / .nc4 文件：\n%s" % d)
            return
        self.add_datasets(found, activate_first=True)
        if len(found) > 1:
            self.hint_label.setText(
                "已加入 %d 个文件 —— 到右侧「时序分析」面板勾选指标，即可批量出图"
                % len(found))

    # ------------------------------------------------------------------
    def add_datasets(self, paths, activate_first: bool = False) -> None:
        """把若干文件加进数据集列表；不重复添加。"""
        exist = {os.path.abspath(p) for p in self._datasets}
        added = []
        for p in paths:
            ap = os.path.abspath(p)
            if ap not in exist:
                exist.add(ap)
                self._datasets.append(ap)
                added.append(ap)
        if not added:
            self._refresh_datasets()
            return

        # 时序面板用的是同一份清单，不再各记一套
        if self._series_panel is not None:
            try:
                self._series_panel.set_paths(list(self._datasets))
            except Exception:                           # noqa: BLE001
                pass

        if activate_first or self._source is None:
            self._refresh_datasets()
            self.open_dataset(added[0])
        else:
            self._refresh_datasets()

    def _refresh_datasets(self) -> None:
        active = self._source.path if self._source is not None else ""
        self.source_panel.set_datasets(self._datasets, active)
        n = len(self._datasets)
        if n > 1:
            self.hint_label.setText(
                "已加载 %d 个数据集 —— 右侧「时序分析」面板可批量算指标" % n)

    def _on_dataset_activated(self, path: str) -> None:
        if path and (self._source is None or path != self._source.path):
            self.open_dataset(path)

    def _on_datasets_removed(self, paths) -> None:
        if not paths:
            if self._datasets:
                ask = QMessageBox.question(
                    self, "清空数据集",
                    "移除全部 %d 个数据集？" % len(self._datasets),
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
                if ask != QMessageBox.Yes:
                    return
            self._datasets = []
        else:
            drop = {os.path.abspath(p) for p in paths}
            self._datasets = [p for p in self._datasets if p not in drop]
        if self._series_panel is not None:
            try:
                self._series_panel.set_paths(list(self._datasets))
            except Exception:                           # noqa: BLE001
                pass
        # 当前激活的若被移除，换到第一个；一个不剩就清空界面
        if self._source is not None and self._source.path not in self._datasets:
            try:
                self._source.close()
            except Exception:                           # noqa: BLE001
                pass
            self._source = None
        if self._datasets:
            self._refresh_datasets()
            self.open_dataset(self._datasets[0])
        else:
            self.source_panel.set_source(None)
            self.source_panel.set_datasets([], "")
            self._last_data = None
            self._last_cmap_name = ""
            self.plot_view.clear()
            self._show_warnings(None)
            self.setWindowTitle("%s · %s" % (APP_NAME, APP_NAME_CN))
            self._update_action_states()

    def _on_series_clear_requested(self) -> None:
        """时序面板点击「清空」：同步清理主窗口数据集与时序结果状态。"""
        self._render_timer.stop()
        self._series_paths = []
        self._datasets = []
        self._last_series = None
        self._last_indicators = []
        self._last_data = None
        self._last_single_data = None
        self._last_cmap_name = ""
        self._composite_active = False
        if self._source is not None:
            try:
                self._source.close()
            except Exception:                               # noqa: BLE001
                pass
            self._source = None
        try:
            self.source_panel.set_source(None)
            self.source_panel.set_datasets([], "")
        except Exception:                                   # noqa: BLE001
            pass
        if self._series_panel is not None:
            try:
                self._series_panel.set_paths([])
            except Exception:                               # noqa: BLE001
                pass
        try:
            self.plot_view.clear()
        except Exception:                                   # noqa: BLE001
            pass
        self._show_warnings(None)
        self.hint_label.setText("已清空数据集与时序清单")
        self._update_action_states()

    # ------------------------------------------------------------------
    def open_dataset(self, path: str) -> None:
        try:
            src = NcSource(path)
        except NcSourceError as exc:
            self._error("无法打开数据集", str(exc))
            return
        if self._source is not None:
            self._source.close()

        self._source = src
        self._last_data = None
        self._last_cmap_name = ""
        if os.path.abspath(path) not in {os.path.abspath(p)
                                         for p in self._datasets}:
            self._datasets.append(os.path.abspath(path))
        self._prefs["last_dir"] = os.path.dirname(path)
        recent = [p for p in self._prefs.get("recent_files", []) if p != path]
        self._prefs["recent_files"] = [path] + recent[:9]
        save_prefs(self._prefs)
        self._refresh_recent_menu()

        self.source_panel.set_source(src)
        self._last_composite = None
        self._composite_active = False
        self._last_composite_summary = ""
        for p in self._panels:
            p.set_source(src)
        self._refresh_datasets()

        fields = src.plottable()
        if fields:
            primary = src.primary_field()
            self._spec = PlotSpec(
                variable=(primary.name if primary else fields[0].name),
                preset=self._prefs.get("preset", "double"),
                cmap=self._prefs.get("cmap", "auto"))
            vi = src.variables.get(self._spec.variable)
            if vi and vi.plot_options:
                self._spec.kind = vi.plot_options[0]
            self.source_panel.select_variable(self._spec.variable)
            self._sync_panels_from_spec()
            self.request_render()
        else:
            self.hint_label.setText("该数据集没有可制图的变量")
        self.setWindowTitle("%s · %s — %s" % (APP_NAME, APP_NAME_CN,
                                              os.path.basename(path)))
        self._update_action_states()

    def _reopen_last(self) -> None:
        files = self._prefs.get("recent_files") or []
        if not files:
            self._info("没有历史记录", "还没有打开过任何数据集。")
            return
        if os.path.exists(files[0]):
            self.open_dataset(files[0])
        else:
            self._error("文件不存在", files[0])

    # ------------------------------------------------------------------
    # 最近文件子菜单
    # ------------------------------------------------------------------
    def _refresh_recent_menu(self) -> None:
        menu = getattr(self, "recent_menu", None)
        if menu is None:
            return
        menu.clear()
        raw = self._prefs.get("recent_files") or []
        files = [p for p in raw if isinstance(p, str) and os.path.exists(p)]
        files = files[:10]
        if not files:
            act = menu.addAction("（暂无最近文件）")
            act.setEnabled(False)
        else:
            for path in files:
                act = menu.addAction(os.path.basename(path))
                act.setToolTip(path)
                act.triggered.connect(
                    lambda _=False, p=path: self.open_dataset(p))
        menu.addSeparator()
        clear = menu.addAction("清空最近记录")
        clear.setEnabled(bool(raw))
        clear.triggered.connect(lambda _=False: self._clear_recent_files())

    def _clear_recent_files(self) -> None:
        self._prefs["recent_files"] = []
        save_prefs(self._prefs)
        self._refresh_recent_menu()
        self.hint_label.setText("已清空最近记录")

    # ------------------------------------------------------------------
    # 全局拖拽打开文件 / 文件夹
    # ------------------------------------------------------------------
    SUPPORTED_DROP_EXTS = (".nc", ".nc4", ".hdf", ".h5", ".cdf")

    def _drop_paths(self, mime, require_exists: bool = True) -> List[str]:
        """从拖拽 MIME 中解析支持的数据文件/文件夹。"""
        paths: List[str] = []
        try:
            if mime is None or not mime.hasUrls():
                return paths
        except Exception:                                   # noqa: BLE001
            return paths
        for url in mime.urls():
            try:
                if not url.isLocalFile():
                    continue
                p = url.toLocalFile()
            except Exception:                               # noqa: BLE001
                continue
            if not p:
                continue
            if os.path.isdir(p):
                try:
                    from ..core.batch import find_datasets
                    paths.extend(find_datasets(p, recursive=True))
                except Exception:                           # noqa: BLE001
                    from ..core.series import SeriesBuilder
                    paths.extend(SeriesBuilder.expand([p]))
                continue
            if p.lower().endswith(self.SUPPORTED_DROP_EXTS):
                if require_exists and not os.path.isfile(p):
                    continue
                paths.append(p)
        seen = set()
        out: List[str] = []
        for p in paths:
            ap = os.path.abspath(p)
            if ap not in seen:
                seen.add(ap)
                out.append(ap)
        return out

    def dragEnterEvent(self, event) -> None:
        try:
            if self._drop_paths(event.mimeData(), require_exists=False):
                event.acceptProposedAction()
            else:
                event.ignore()
        except Exception:                                   # noqa: BLE001
            event.ignore()

    def dragMoveEvent(self, event) -> None:
        self.dragEnterEvent(event)

    def dropEvent(self, event) -> None:
        try:
            paths = self._drop_paths(event.mimeData(), require_exists=True)
        except Exception:                                   # noqa: BLE001
            paths = []
        if not paths:
            event.ignore()
            return
        event.acceptProposedAction()
        self.add_datasets(paths, activate_first=True)

    # ------------------------------------------------------------------
    # 动作启用/禁用状态
    # ------------------------------------------------------------------
    def _update_action_states(self) -> None:
        """无数据集/无图时禁用导出、保存、分析等动作，避免静默无反馈。"""
        has_data = self._source is not None
        has_any = (has_data or self._last_composite is not None
                   or self._last_series is not None)
        has_plot = bool(getattr(self.plot_view, "has_plot", False))
        need_plot = ((has_data or self._composite_active) and has_plot)
        for name in ("act_export_image", "tb_export_image",
                     "act_copy_image", "act_reset_view", "tb_reset_view"):
            act = getattr(self, name, None)
            if act is not None:
                act.setEnabled(need_plot)
        for name in ("act_export_data", "tb_export_data",
                     "act_export_animation", "tb_export_animation",
                     "act_save_spec", "tb_save_spec",
                     "act_save_session"):
            act = getattr(self, name, None)
            if act is not None:
                act.setEnabled(has_any if "export_data" in name else has_data)
        for name in ("act_analyze_anomaly", "act_analyze_region",
                     "act_analyze_vector"):
            act = getattr(self, name, None)
            if act is not None:
                act.setEnabled(has_data)
        menu = getattr(self, "menu_analysis", None)
        if menu is not None:
            menu.setEnabled(has_data)
            try:
                menu.menuAction().setEnabled(has_data)
            except Exception:                               # noqa: BLE001
                pass

    def _leave_series_mode(self) -> None:
        """用户去点变量 / 改地图参数 = 想回到普通出图，退出时序模式。"""
        if self._series_panel is not None:
            try:
                self._series_panel.set_mode(False)
            except Exception:                           # noqa: BLE001
                pass

    def _on_variable_selected(self, name: str) -> None:
        self._leave_series_mode()
        if self._source is None:
            return
        self._spec.variable = name
        vi = self._source.variables.get(name)
        if vi and vi.plot_options and self._spec.kind not in vi.plot_options:
            self._spec.kind = vi.plot_options[0]
        self._sync_panels_from_spec()
        self.request_render()

    def _on_plot_requested(self, name: str) -> None:
        self._on_variable_selected(name)

    def _set_filter(self, key: str) -> None:
        combo = self.source_panel.filter_combo
        idx = combo.findData(key)
        if idx >= 0:
            combo.setCurrentIndex(idx)

    def _bump_font(self, delta: int) -> None:
        """基于数值字号状态连续调大/调小变量树与信息区字号（10~18px）。"""
        cur = float(getattr(self, "_tree_font_px", 11.5))
        size = max(10.0, min(18.0, cur + float(delta)))
        self._tree_font_px = size
        tree = self.source_panel.tree
        f = tree.font()
        f.setPointSizeF(max(7.0, size - 2.0))
        tree.setFont(f)
        self.source_panel.info.setStyleSheet(
            "QPlainTextEdit{border:none;border-top:1px solid %s;background:%s;"
            "font-family:Consolas,'Cascadia Mono',monospace;"
            "font-size:%.1fpx;color:%s;padding:8px;}"
            % (UI["border"], UI["panel"], self._tree_font_px, UI["text"]))

    # ==================================================================
    # 渲染
    # ==================================================================
    def request_render(self) -> None:
        self._render_timer.start()

    def _sync_panels_from_spec(self) -> None:
        for p in self._panels:
            p.bind(self._spec)

    def _collect_spec(self) -> PlotSpec:
        spec = self._spec
        for p in self._panels:
            p.apply(spec)
        return spec

    def _do_render(self) -> None:
        """
        提交一次渲染请求。

        ★ 这里是卡顿的根治点 ★
        原来是在这里直接调用 core.render()，而一张全球 4320x8640 的场
        光建网格就要 13.4 秒 —— 全部堵在 Qt 主线程上，界面完全无响应。

        现在做两件事：
          1. 按画布像素数降采样（screen_cells），13.4 秒 → 0.25 秒；
             屏幕上根本画不出比像素更细的细节，不损失观感。
          2. 把渲染丢到工作线程，主线程立刻返回，界面始终可交互。
        """
        if self._source is None:
            return
        # 导出全分辨率渲染进行中时，不要用预览请求抢占/覆盖导出任务
        if self._export_pending is not None:
            return
        spec = self._collect_spec()
        spec = spec.clone(screen_cells=self._screen_cells(spec))
        self._render_seq += 1
        # 时序/谱：数据源是一批文件；其余图型用当前激活的那个数据集
        if spec.kind in ("series", "spectrum") and self._series_paths:
            target = list(self._series_paths)
        elif self._source is not None:
            target = self._source.path
        else:
            return
        # 提交普通渲染请求即退出「合成场展示」态
        self._composite_active = False
        self._task_mode = "render"
        self.renderer.submit(self._render_seq, target, spec)

    # ------------------------------------------------------------------
    # 时序分析（多文件）
    # ------------------------------------------------------------------
    def _on_run_series(self, paths: list, changes: dict) -> None:
        """时序面板请求：用这批文件、按这些参数渲染。"""
        # 先把挂起的防抖重绘停掉，否则它随后会用地图 kind 覆盖掉时序结果
        self._render_timer.stop()
        self._series_paths = list(paths or [])
        if not self._series_paths:
            self._hint("时序分析需要先添加 nc 文件")
            return
        spec = self._collect_spec()
        for k, v in (changes or {}).items():
            try:
                setattr(spec, k, v)
            except Exception:                           # noqa: BLE001
                pass
        # 时序图不做屏幕降采样（点的数量本来就少，降采样反而丢信息）
        spec = spec.clone(screen_cells=0)
        self._spec = spec
        self._render_seq += 1
        self.hint_label.setText("正在计算时序指标（%d 个文件）…"
                                % len(self._series_paths))
        self.renderer.submit(self._render_seq, list(self._series_paths), spec)

    def _hint(self, text: str) -> None:
        try:
            self.hint_label.setText(text)
        except Exception:                               # noqa: BLE001
            pass

    def _screen_cells(self, spec=None) -> int:
        """
        屏幕渲染的格点上限 ≈ 0.8 × 画布像素数。

        「每格点约 1.25 个屏幕像素」是刻意的取舍：屏幕上看不出更细的差别，
        但格点数直接决定建网格与重绘的耗时。实测 908 万档降到 60 万档，
        建网格从 13.4 秒到 0.2 秒，重绘也会跟着快一截。

        下限 25 万：窗口刚创建、布局还没完成时画布尺寸可能只有几十像素，
        照着算会得到一张过分粗糙的图。
        """
        w, h = self.plot_view.canvas_size()
        budget = max(250_000, int(w * h * 0.8))
        # 投影图里每个格点的四个角都要经 cartopy 做一次投影变换，
        # 单位格点的代价比等距圆柱高好几倍（实测 2~6 秒 vs 0.5 秒）。
        # 所以投影图把预算收紧 —— 视觉上看不出差别，但能省掉几秒等待。
        proj = getattr(spec, "projection", "") or ""
        if proj not in ("", "PlateCarree"):
            budget = max(150_000, int(budget * 0.45))
        return budget

    def _on_render_busy(self, busy: bool) -> None:
        if busy:
            self.hint_label.setText("正在渲染…")
            self._show_progress(True)
            self.plot_view.set_loading(True, "正在渲染…")
            try:
                self._task_mode = "render"
                self.task_bar.start_task("渲染图表", total=0)
            except Exception:                               # noqa: BLE001
                pass
        else:
            self._show_progress(False)
            self.plot_view.set_loading(False)
        try:
            if busy and not self._cursor_busy:
                QApplication.setOverrideCursor(Qt.BusyCursor)
                self._cursor_busy = True
            elif not busy and self._cursor_busy:
                QApplication.restoreOverrideCursor()
                self._cursor_busy = False
        except Exception:                               # noqa: BLE001
            self._cursor_busy = False

    def _on_render_cancelled(self, req_id: int = -1) -> None:
        """渲染协作取消：显示「已取消」，绝不弹窗报错。"""
        try:
            self._export_pending = None
            self.plot_view.set_loading(False)
            self.hint_label.setText("已取消当前渲染")
            if self.task_bar.is_active() or self._task_mode == "render":
                self.task_bar.show_cancelled("渲染已取消")
        except Exception:                                   # noqa: BLE001
            pass
        finally:
            self._task_mode = ""
            try:
                self._update_action_states()
            except Exception:                               # noqa: BLE001
                pass

    def _on_render_done(self, req_id: int, result, error: str) -> None:
        # 过期结果（期间用户又改了参数）直接丢弃，避免画面来回跳
        if req_id != self._render_seq:
            return

        if error:
            self._last_error = error
            reason, suggestion = friendly_error_message(error)
            self.hint_label.setText("渲染失败：%s" % reason)
            try:
                self.task_bar.show_error(reason, suggestion)
            except Exception:                               # noqa: BLE001
                pass
            self._task_mode = ""
            if self._export_pending is not None:
                self._export_pending = None
                self._error("导出失败",
                            "全分辨率渲染失败：%s\n建议：%s" % (reason, suggestion))
            return

        self._last_error = ""
        # 时序结果留档：供「导出数据」导出时序 CSV 与完整指标报告
        series = getattr(result, "series", None)
        if series is not None:
            self._last_series = series
            self._last_indicators = list(
                getattr(result, "indicators", None) or [])

        # 渲染诊断警告（如掩膜/底图降级）必须可见，绝不静默丢失
        warnings = getattr(result, "warnings", None)
        self._show_warnings(warnings)

        # 这次渲染是不是为了「导出全分辨率图」？
        if self._export_pending is not None:
            job, self._export_pending = self._export_pending, None
            if isinstance(job, tuple) and len(job) >= 1:
                job = job[0]
            self._save_export(result, job)
            try:
                if self.task_bar.is_active() or self._task_mode == "render":
                    self.task_bar.finish(None, "导出完成")
            except Exception:                               # noqa: BLE001
                pass
            self._task_mode = ""
            self.plot_view.set_loading(False)
            return

        d = self._display_result(result)
        if d is not None and series is None:
            self._last_single_data = d
        if series is not None and d is None:
            self._composite_active = False
            label = (getattr(series, "label", "")
                     or getattr(series, "variable", "") or "时序")
            try:
                n = int(len(series.values))
            except Exception:                               # noqa: BLE001
                n = 0
            self.hint_label.setText(
                "已生成时序诊断图：%s（%d 个样本）" % (label, n))
        try:
            if self.task_bar.is_active() or self._task_mode == "render":
                self.task_bar.finish(None, "渲染完成")
        except Exception:                                   # noqa: BLE001
            pass
        self._task_mode = ""
        self.plot_view.set_loading(False)
        self._update_action_states()

    def _display_result(self, result):
        """把渲染结果挂到主画布并同步色标范围与提示。"""
        self.plot_view.adopt(result)
        d = getattr(result, "data", None)
        self._last_data = d
        if d is not None:
            try:
                from ..core.plot.base import compute_range
                spec_eff = getattr(result, "spec", None) or self._spec
                lo, hi = compute_range(d, spec_eff)
                cmap_name = self._cmap_name_from_result(result, spec_eff)
                self._last_cmap_name = cmap_name
                for p in self._panels:
                    if hasattr(p, "set_effective_range"):
                        p.set_effective_range(lo, hi)
                        if hasattr(p, "set_effective_cmap"):
                            p.set_effective_cmap(cmap_name, lo, hi)
                        break
            except Exception:                               # noqa: BLE001
                pass
            s = d.stats()
            self.hint_label.setText(
                "%s · %s  |  n=%s  min=%.4g  max=%.4g  mean=%.4g"
                % (result.spec.kind, d.name, s.get("n", 0), s.get("min", 0),
                   s.get("max", 0), s.get("mean", 0)))
        return d

    def _show_warnings(self, warnings) -> None:
        """在画布顶部轻提示条展示渲染诊断警告，不再静默丢失。"""
        label = getattr(self, "warnings_label", None)
        if label is None:
            return
        if isinstance(warnings, str):
            items = [warnings]
        elif warnings:
            try:
                items = list(warnings)
            except TypeError:
                items = [warnings]
        else:
            items = []
        texts = [str(w).strip() for w in items if str(w).strip()]
        if texts:
            label.setText("诊断提示：" + "；".join(texts))
            label.setVisible(True)
        else:
            label.setText("")
            label.setVisible(False)

    @staticmethod
    def _cmap_name_from_result(result, spec) -> str:
        """取实际生效的色表名（去掉离散分箱的 _nbins 后缀）。"""
        mappable = getattr(result, "mappable", None)
        cmap_obj = getattr(mappable, "cmap", None)
        name = str(getattr(cmap_obj, "name", "") or "")
        if name and spec is not None:
            try:
                if getattr(spec, "discrete", False) and not getattr(spec, "log", False):
                    suffix = "_%d" % int(getattr(spec, "nbins", 0) or 0)
                    if int(getattr(spec, "nbins", 0) or 0) > 0 and name.endswith(suffix):
                        name = name[:-len(suffix)]
            except Exception:                           # noqa: BLE001
                pass
        if not name and spec is not None:
            try:
                from ..core.colormap import resolve_colormap
                cm = resolve_colormap(getattr(spec, "cmap", "auto") or "auto",
                                      table_path=getattr(spec, "table_path", None),
                                      reverse=bool(getattr(spec, "reverse", False)))
                name = str(getattr(cm, "name", "") or "")
            except Exception:                           # noqa: BLE001
                name = ""
        return name

    def _current_scale_data(self):
        """返回当前已渲染的真实 FieldData，供色标面板贴合数据使用。"""
        if self._last_data is not None:
            return self._last_data
        return getattr(self.plot_view, "_data", None)


    def _on_panel_changed(self) -> None:
        # 分析面板的「快捷按钮」不改 spec，而是触发一次动作
        for p in self._panels:
            if hasattr(p, "take_quick"):
                key = p.take_quick()
                if key:
                    self.apply_quick(key)
                    return
        self.request_render()

    def _on_coords(self, text: str) -> None:
        self.coord_label.setText(text)

    def _on_region(self, bbox: List[float]) -> None:
        if not bbox:
            self.reset_view()
            return
        for p in self._panels:
            if hasattr(p, "lon_min"):
                p.bbox_check.setChecked(True)
                p.lon_min.setValue(round(bbox[0], 4))
                p.lon_max.setValue(round(bbox[1], 4))
                p.lat_min.setValue(round(bbox[2], 4))
                p.lat_max.setValue(round(bbox[3], 4))
                break
        self.request_render()

    def reset_view(self) -> None:
        if self._source is None:
            return
        for p in self._panels:
            if hasattr(p, "bbox_check"):
                p.bbox_check.setChecked(False)
                break
        self.request_render()

    def _sync_mode_buttons(self) -> None:
        mode = self.plot_view.mode
        for key, act in self.mode_buttons.items():
            act.setChecked(key == mode)

    # ==================================================================
    # 快捷动作
    # ==================================================================
    def apply_quick(self, key: str) -> None:
        spec = self._collect_spec()
        if key == "anomaly":
            spec.center_zero = True
            spec.cmap = "balance"
            if hasattr(spec, "nbins"):
                spec.nbins = max(13, spec.nbins)
        elif key == "thermal":
            spec.cmap = "thermal"
        elif key == "vector":
            vi = self._source.variables.get(spec.variable) if self._source else None
            if vi is not None and vi.vector_partner:
                spec.kind = "vector"
                spec.vector_variable = vi.vector_partner
            else:
                self._info("没有找到矢量配对",
                           "变量 %s 没有配对的 U/V 分量。\n"
                           "请先在「数据」面板的「矢量配对」里手动指定。" % spec.variable)
                return
        elif key == "zonal":
            spec.kind = "zonal"
        elif key == "hov":
            spec.kind = "hovmoller"
        elif key == "contour":
            spec.show_contours = True
        else:
            return
        self._spec = spec
        self._sync_panels_from_spec()
        self.request_render()

    def _quick_scale(self, key: str) -> None:
        for p in self._panels:
            if not hasattr(p, "auto_check"):
                continue
            if key == "fit":
                # 与面板「贴合数据（1%~99%）」按钮同源，避免被 display_max 劫持
                if hasattr(p, "_fit_data"):
                    p._fit_data()
                    return
                p.auto_check.setChecked(True)
            elif key == "zero":
                p.zero_check.setChecked(True)
            break
        self.request_render()

    # ==================================================================
    # 后台任务中心 / 多文件空间合成 / 双图卷帘对比
    # ==================================================================
    def _on_task_cancel_requested(self) -> None:
        """任务条「取消」按钮：渲染走 RenderService 协作取消，合成走后台线程取消。"""
        try:
            self.renderer.cancel_current()
        except Exception:                                   # noqa: BLE001
            pass
        try:
            if self.composite_runner.busy:
                self.composite_runner.cancel()
        except Exception:                                   # noqa: BLE001
            pass

    def _composite_period_cn(self, period: str = "") -> str:
        key = str(period or self._composite_params.get("period") or "all").lower()
        return {"8d": "8日", "monthly": "月度", "all": "多文件"}.get(key, key)

    def _composite_label(self) -> str:
        period = self._composite_params.get("period", "all")
        stat = self._composite_params.get("stat", "mean")
        return "%s去云合成（%s）" % (self._composite_period_cn(period), stat)

    def _single_label(self) -> str:
        data = self._last_single_data
        label = getattr(self._spec, "title", None) or ""
        if not label and data is not None:
            label = (getattr(data, "long_name", "")
                     or getattr(data, "name", "") or "单日场")
        return str(label or "单日场")

    def open_composite_dialog(self) -> None:
        """菜单/工具栏入口：弹出多文件空间合成去云配置对话框。"""
        if self._source is None and not self._datasets:
            self._info("还没有数据", "请先打开数据集或文件夹后再做空间合成。")
            return
        spec = self._collect_spec()
        paths = list(self._datasets)
        if not paths and self._source is not None:
            paths = [self._source.path]
        dlg = dialogs.CompositeDialog(self, self._source,
                                      default_bbox=spec.bbox, paths=paths)
        if dlg.exec() != dlg.Accepted:
            return
        self.start_composite(dlg.values())

    def start_composite(self, params: dict) -> bool:
        """用 BackgroundTaskRunner 后台执行 spatial_composite（可取消）。"""
        v = dict(params or {})
        paths = list(self._datasets)
        if not paths and self._source is not None:
            paths = [self._source.path]
        if not paths:
            self._info("还没有数据", "请先打开数据集或文件夹后再做空间合成。")
            return False
        if self.composite_runner.busy:
            self.hint_label.setText("已有空间合成任务在运行，请稍候或先取消")
            return False
        period = str(v.get("period") or v.get("mode") or "all")
        variable = str(v.get("variable") or "")
        stat = str(v.get("stat") or "mean")
        bbox = v.get("bbox")
        if v.get("use_bbox") is False:
            bbox = None
        quality_var = v.get("quality_var")
        quality_accept = str(v.get("quality_accept") or "0:2")
        min_count = int(v.get("min_count", 1) or 1)
        spec_cur = self._collect_spec()
        select = dict(getattr(spec_cur, "select", None) or {})
        max_cells = int(getattr(spec_cur, "max_cells", 0) or 0)
        try:
            from ..core.composite import group_paths_by_period
            groups = group_paths_by_period(paths, period)
        except Exception as exc:                            # noqa: BLE001
            reason, suggestion = friendly_error_message(exc)
            self._error("空间合成失败", "%s\n建议：%s" % (reason, suggestion))
            return False
        if not groups:
            self._info("没有可用数据", "当前文件清单为空，无法进行空间合成。")
            return False
        group_label, group_paths = groups[-1]
        if self._source is not None:
            active = os.path.abspath(self._source.path)
            for lab, ps in groups:
                if active in {os.path.abspath(p) for p in ps}:
                    group_label, group_paths = lab, ps
                    break
        self._composite_params = {
            "period": period, "stat": stat, "variable": variable,
            "quality_var": quality_var, "quality_accept": quality_accept,
            "min_count": min_count, "bbox": bbox,
            "group_label": group_label, "n_paths": len(group_paths),
        }

        def job(progress_cb, is_cancelled):
            from ..core.composite import spatial_composite
            return spatial_composite(
                list(group_paths), variable=variable, stat=stat, bbox=bbox,
                select=select, quality_var=quality_var,
                quality_accept=quality_accept, max_cells=max_cells,
                min_count=min_count, progress=progress_cb,
                on_cancel=is_cancelled)

        try:
            self.task_bar.begin_task("多文件空间合成", len(group_paths))
            self._task_mode = "composite"
            ok = self.composite_runner.run(job, "多文件空间合成")
        except Exception as exc:                            # noqa: BLE001
            reason, suggestion = friendly_error_message(exc)
            self.hint_label.setText("空间合成失败：%s" % reason)
            self.task_bar.show_error(reason, suggestion)
            self._task_mode = ""
            return False
        if not ok:
            self.task_bar.dismiss()
            self._task_mode = ""
            return False
        self.hint_label.setText(
            "正在后台做空间合成（%s，%d 个文件）…" % (group_label, len(group_paths)))
        return True

    def _composite_summary(self, res) -> str:
        arr = np.asarray(res.field.values, dtype="float64")
        size = int(arr.size)
        cov = 100.0 * float(np.count_nonzero(np.isfinite(arr))) / size if size else 0.0
        text = ("%s合成完成：有效覆盖率 %.1f%%（%d/%d 文件）"
                % (self._composite_period_cn(), cov, res.n_ok, res.n_files))
        warns = list(getattr(res, "warnings", None) or [])
        if warns:
            text += "；诊断提示：" + "；".join(warns[:3])
        return text

    def _on_composite_done(self, res) -> None:
        if res is None or getattr(res, "field", None) is None:
            self._on_composite_failed("空间合成未返回有效结果",
                                      "请检查输入文件是否包含目标变量后重试。")
            return
        self._task_mode = ""
        self._last_composite = res
        if not self._composite_params:
            plabel = str(getattr(res, "period_label", "") or "")
            period = ("8d" if "8日" in plabel
                      else ("monthly" if "月合成" in plabel else "all"))
            self._composite_params = {
                "period": period,
                "stat": getattr(res, "stat", "mean") or "mean",
            }
        # 保留进入合成前的单日场，供一键卷帘对比
        prev = self._last_data
        if prev is not None and prev is not res.field:
            self._last_single_data = prev
        try:
            self._render_timer.stop()
            self._leave_series_mode()
            spec = self._collect_spec()
            field = res.field
            spec = spec.clone(kind="map", variable=(field.name or spec.variable),
                              screen_cells=self._screen_cells(spec))
            self._spec = spec
            self._sync_panels_from_spec()
            from ..core.plot.base import render
            result = render(spec, field)
            self._display_result(result)
            self._show_warnings(None)
            self._composite_active = True
        except Exception as exc:                            # noqa: BLE001
            self._composite_active = False
            reason, suggestion = friendly_error_message(exc)
            self.hint_label.setText("绘制合成场失败：%s" % reason)
            try:
                self.task_bar.show_error(reason, suggestion)
            except Exception:                               # noqa: BLE001
                pass
            return
        summary = self._composite_summary(res)
        self._last_composite_summary = summary
        self.warnings_label.setText(summary)
        self.warnings_label.setVisible(True)
        self.hint_label.setText(summary)
        try:
            self.task_bar.finish(None, "空间合成完成")
        except Exception:                                   # noqa: BLE001
            pass
        self._update_action_states()

    def _on_composite_cancelled(self) -> None:
        self._task_mode = ""
        self.hint_label.setText("任务已取消：空间合成")
        try:
            self.task_bar.show_cancelled("空间合成已取消")
        except Exception:                                   # noqa: BLE001
            pass

    def _on_composite_failed(self, reason: str, suggestion: str) -> None:
        self._task_mode = ""
        self.hint_label.setText("空间合成失败：%s" % (reason or "未知错误"))
        try:
            self.task_bar.show_error(reason or "空间合成失败",
                                     suggestion or "请检查输入文件与变量后重试。")
        except Exception:                                   # noqa: BLE001
            pass

    # ------------------------------------------------------------------
    # 双图卷帘对比
    # ------------------------------------------------------------------
    def _compare_current_field(self):
        """当前画布可参与对比的二维场与标签。"""
        if self._composite_active and self._last_composite is not None:
            return self._last_composite.field, self._composite_label()
        data = self._last_data
        if data is None:
            data = getattr(self.plot_view, "_data", None)
        if data is None or getattr(data, "values", None) is None:
            return None, ""
        try:
            if np.ndim(data.values) < 2:
                return None, ""
        except Exception:                                   # noqa: BLE001
            return None, ""
        label = getattr(self._spec, "title", None) or ""
        if not label:
            label = (getattr(data, "long_name", "")
                     or getattr(data, "name", "") or "当前场")
        return data, str(label)

    def _show_compare_pair(self) -> bool:
        a = self._compare_slots.get("A")
        b = self._compare_slots.get("B")
        if not a and not b:
            return False
        spec = self._spec.clone(kind="map") if self._spec is not None else PlotSpec()
        self.compare_view.set_pair(
            a["data"] if a else None, b["data"] if b else None,
            label_a=(a["label"] if a else "图 A"),
            label_b=(b["label"] if b else "图 B"),
            spec=spec)
        self.center_stack.setCurrentWidget(self.compare_view)
        if a and b:
            self.hint_label.setText("双图卷帘对比：图 A「%s」/ 图 B「%s」"
                                    % (a["label"], b["label"]))
        else:
            self.hint_label.setText("双图卷帘对比：再设置另一幅即可左右卷帘对比")
        return True

    def pin_compare_slot(self, slot: str) -> bool:
        """把当前渲染的 FieldData 与标签保存为对比图 A 或 B 槽。"""
        slot = str(slot or "").strip().upper()
        if slot not in ("A", "B"):
            return False
        data, label = self._compare_current_field()
        if data is None:
            self.hint_label.setText("当前画布还没有可对比的二维场")
            return False
        self._compare_slots[slot] = {"data": data, "label": label}
        if all(self._compare_slots.get(k) for k in ("A", "B")):
            return self._show_compare_pair()
        self.hint_label.setText(
            "已设为对比图 %s，再设置另一幅即可自动进入卷帘对比" % slot)
        return True

    def open_compare_view(self) -> bool:
        """菜单/工具栏入口：进入双图卷帘对比工作台。"""
        if (self._compare_slots.get("A") is None
                and self._compare_slots.get("B") is None):
            if self._last_single_data is not None and self._last_composite is not None:
                self._compare_slots["A"] = {
                    "data": self._last_single_data, "label": self._single_label()}
                self._compare_slots["B"] = {
                    "data": self._last_composite.field,
                    "label": self._composite_label()}
            else:
                data, label = self._compare_current_field()
                if data is not None:
                    self._compare_slots["A"] = {"data": data, "label": label}
        if self._show_compare_pair():
            return True
        spec = self._spec.clone(kind="map") if self._spec is not None else PlotSpec()
        self.compare_view.set_pair(None, None, label_a="图 A", label_b="图 B",
                                   spec=spec)
        self.center_stack.setCurrentWidget(self.compare_view)
        self.hint_label.setText("双图卷帘对比：右键画布可把当前场设为对比图 A / B")
        return True

    def compare_composite_with_current(self) -> bool:
        """把当前单日场与刚算出的空间合成图一键放入卷帘对比。"""
        if self._last_composite is None:
            self._info("还没有合成图", "请先到「分析 → 多日合成去云…」生成合成场。")
            return False
        cur = self._last_single_data
        if cur is None:
            cand = getattr(self.plot_view, "_data", None)
            if cand is not None and cand is not self._last_composite.field:
                cur = cand
        if cur is None:
            self._info("缺少单日对比图", "请先查看一张单日地图，再与空间合成图卷帘对比。")
            return False
        self._last_single_data = cur
        self._compare_slots["A"] = {"data": cur, "label": self._single_label()}
        self._compare_slots["B"] = {"data": self._last_composite.field,
                                    "label": self._composite_label()}
        return self._show_compare_pair()

    #: 语义别名
    compare_with_composite = compare_composite_with_current
    open_compare_with_composite = compare_composite_with_current
    compare_single_with_composite = compare_composite_with_current

    def exit_compare_view(self) -> None:
        """退出双图对比并切回主画布。"""
        self.center_stack.setCurrentWidget(self.plot_view)
        self.hint_label.setText("已退出双图卷帘对比，返回主画布")

    def _on_compare_exported(self, path: str) -> None:
        self.hint_label.setText("对比图已导出 %s" % path)

    close_compare_view = exit_compare_view

    # ==================================================================
    # 导出 / 配置
    # ==================================================================
    def export_image(self) -> None:
        spec = self._collect_spec()
        is_series = spec.kind in ("series", "spectrum") and bool(self._series_paths)
        use_composite = bool(
            self._last_composite is not None
            and (self._composite_active
                 or (self._source is None and self.plot_view.has_plot)))
        if ((not is_series and self._source is None and not use_composite)
                or not self.plot_view.has_plot):
            self._info("还没有图", "请先打开数据集并出图。")
            return
        if is_series:
            ref_path = self._series_paths[0]
        elif use_composite and self._source is None:
            ref_path = (self._datasets[0] if self._datasets else "composite.nc")
        else:
            ref_path = self._source.path
        stem = os.path.splitext(os.path.basename(ref_path))[0]
        if use_composite:
            stem = "%s_%s" % (stem, self._composite_params.get("stat", "mean"))
        base_dir = self._prefs.get("last_dir", "")
        if not base_dir or not os.path.isdir(base_dir):
            base_dir = os.path.dirname(ref_path) or os.path.expanduser("~")
        default = os.path.join(base_dir,
                               "%s_%s.png" % (stem, spec.variable or spec.kind))
        dlg = dialogs.ExportImageDialog(self, default)
        if dlg.exec() != dlg.Accepted:
            return
        v = dlg.values()
        if not v.get("path"):
            self._error("导出失败", "保存路径不能为空。")
            return

        # 停掉挂起的防抖重绘，避免预览请求把导出 req_id 抢占掉导致静默丢弃
        self._render_timer.stop()

        # ★ 不能直接保存屏幕上那张 ★
        # 屏幕渲染是按画布像素降采样过的（不这么做交互就会卡死十几秒），
        # 直接存下来等于丢细节。这里用全分辨率（screen_cells=0）重新渲染一遍
        # 再保存 —— 「屏幕快、导出真」。
        export_spec = spec.clone(screen_cells=0, dpi=int(v["dpi"]))
        if use_composite:
            try:
                from ..core.plot.base import render
                self.hint_label.setText("正在按全分辨率渲染合成场…")
                result = render(export_spec, self._last_composite.field)
                self._save_export(result, v)
            except Exception as exc:                    # noqa: BLE001
                reason, suggestion = friendly_error_message(exc)
                self._error("导出失败", "%s\n建议：%s" % (reason, suggestion))
            return
        self._export_pending = v
        self._render_seq += 1
        self.hint_label.setText("正在按全分辨率渲染，请稍候…")
        target = list(self._series_paths) if is_series else self._source.path
        self.renderer.submit(self._render_seq, target, export_spec)

    def _save_export(self, result, job: dict) -> None:
        try:
            from ..core.export import save_figure
            path = save_figure(result.fig, job["path"], fmt=job["format"],
                               dpi=int(job["dpi"]),
                               transparent=bool(job["transparent"]))
            out_dir = os.path.dirname(path)
            if out_dir:
                self._prefs["last_dir"] = out_dir
            d = result.data
            n = d.values.size if d is not None else 0
            self.hint_label.setText("已导出 %s" % path)
            self._info("导出成功",
                       "图像已保存到：\n%s\n\n本次为全分辨率渲染（%s 个格点），"
                       "不是屏幕上的降采样预览。" % (path, format(n, ",")),
                       icon="info")
        except Exception as exc:                        # noqa: BLE001
            self._error("导出失败", str(exc))

    def copy_image(self) -> None:
        if not self.plot_view.has_plot:
            return
        from ..core.export import copy_to_clipboard
        ok = copy_to_clipboard(self.plot_view.figure, dpi=200)
        self.hint_label.setText("已复制到剪贴板" if ok else "复制失败（需要 Qt 剪贴板支持）")

    def export_data(self) -> None:
        has_series = self._last_series is not None
        has_composite = self._last_composite is not None
        if self._source is None and not has_series and not has_composite:
            return
        if self._source is not None:
            stem = os.path.splitext(os.path.basename(self._source.path))[0]
            var = self._spec.variable or "data"
        elif has_series:
            stem, var = "series", "timeseries"
        else:
            stem, var = "composite", "composite"
        default = os.path.join(self._prefs.get("last_dir", ""),
                               "%s_%s.csv" % (stem, var))
        try:
            dlg = dialogs.ExportDataDialog(
                self, default, has_series=has_series,
                has_composite=has_composite)
        except TypeError:
            dlg = dialogs.ExportDataDialog(self, default)
        if dlg.exec() != dlg.Accepted:
            return
        self._export_data_values(dlg.values())

    def _export_data_values(self, v: dict) -> None:
        try:
            path = str((v or {}).get("path") or "").strip()
            what = (v or {}).get("what")
            if not path:
                self._error("导出失败", "保存路径不能为空。")
                return
            from ..core import export as ex
            if what == "series_csv":
                if self._last_series is None:
                    raise ValueError("当前没有可导出的时序结果")
                path = ex.export_series_csv(self._last_series, path)
            elif what in ("indicators_csv", "indicators_json",
                          "indicators_md"):
                if self._last_series is None:
                    raise ValueError("当前没有可导出的时序结果")
                path = ex.export_indicators_report(
                    self._last_series, self._last_indicators, path)
            elif what in ("composite_csv", "composite_npz"):
                if self._last_composite is None:
                    raise ValueError("当前没有可导出的空间合成场")
                field = self._last_composite.field
                if what == "composite_csv":
                    path = ex.export_grid_csv(field, path)
                else:
                    path = ex.export_grid_npz(field, path)
            elif what == "overview":
                if self._source is None:
                    raise ValueError("当前没有已打开的数据集")
                path = ex.export_overview(self._source, path)
            else:
                if self._source is None:
                    raise ValueError("当前没有已打开的数据集")
                spec = self._collect_spec()
                fd = self._source.read_field(spec.variable, spec.select)
                from ..core.grid import subset_bbox
                from ..core.plot.map_plot import _apply_data_masks
                fd = subset_bbox(fd, spec.bbox)
                fd = _apply_data_masks(fd, spec, self._source)
                if what == "grid_npz":
                    path = ex.export_grid_npz(fd, path)
                else:
                    path = ex.export_grid_csv(fd, path)
            self.hint_label.setText("已导出 %s" % path)
            self._info("导出成功", "数据已保存到：\n%s" % path, icon="info")
        except Exception as exc:                        # noqa: BLE001
            reason, suggestion = friendly_error_message(exc)
            self._error("导出失败", "%s\n建议：%s" % (reason, suggestion))

    def export_animation(self) -> None:
        if self._source is None:
            return
        from ..core.animate import animatable_dims, ffmpeg_available
        spec = self._collect_spec()
        dims = animatable_dims(spec, self._source)
        if not dims:
            self._info("无法导出动画",
                       "变量 %s 没有可遍历的维度。\n"
                       "动画要求变量至少三维（前几维才能逐帧遍历）。" % spec.variable)
            return
        stem = os.path.splitext(os.path.basename(self._source.path))[0]
        dlg = dialogs.AnimationDialog(self, dims,
                                      os.path.join(self._prefs.get("last_dir", ""),
                                                   "%s_%s.mp4" % (stem, spec.variable)),
                                      ffmpeg_available())
        if dlg.exec() != dlg.Accepted:
            return
        v = dlg.values()
        prog = dialogs.ProgressDialog(self, "导出动画")
        try:
            from ..core.animate import AnimationCancelledError, animate
            path = animate(spec, self._source, dim=v["dim"], out_path=v["path"],
                           fps=v["fps"], start=v["start"], stop=v["stop"],
                           step=v["step"],
                           progress=lambda d, t: prog.set_progress(d, t, "渲染 %d/%d" % (d, t)),
                           on_cancel=prog.cancelled)
            actual = str(path)
            prog.set_progress(1, 1, "完成")
            self.hint_label.setText("动画已导出 %s" % actual)
            self._info("动画已导出", actual, icon="info")
        except AnimationCancelledError:
            self.hint_label.setText("任务已取消：动画导出")
            self._info("任务已取消", "动画导出已取消，未生成完整输出文件。", icon="info")
        except Exception as exc:                        # noqa: BLE001
            reason, suggestion = friendly_error_message(exc)
            self.hint_label.setText("导出动画失败：%s" % reason)
            self._error("导出动画失败", "%s\n建议：%s" % (reason, suggestion))
        finally:
            prog.finish()

    def batch_plot(self) -> None:
        dlg = dialogs.BatchDialog(self, self._prefs.get("last_dir", ""),
                                  os.path.join(self._prefs.get("last_dir", ""), "figures"))
        if dlg.exec() != dlg.Accepted:
            return
        v = dlg.values()
        if not v["input"] or not os.path.exists(v["input"]):
            self._error("路径无效", "请选择一个存在的数据目录或文件。")
            return
        from ..core.batch import batch_run, find_datasets, write_batch_report
        paths = [v["input"]] if os.path.isfile(v["input"]) else \
            find_datasets(v["input"], recursive=v["recursive"])
        if not paths:
            self._info("没有找到数据", "该目录下没有可识别的数据文件。")
            return

        spec = self._collect_spec()
        prog = dialogs.ProgressDialog(self, "批量出图")
        try:
            result = batch_run(paths, spec, out_dir=v["out"], pattern=v["pattern"],
                               fmt=v["format"], dpi=v["dpi"], over_dim=v["over_dim"],
                               progress=lambda d, t, n: prog.set_progress(d, t, n),
                               stop_flag=prog.cancelled,
                               workers=int(v.get("workers", 1) or 1),
                               skip_existing=bool(v.get("skip_existing", False)))
            report = write_batch_report(result, os.path.join(v["out"], "_batch_report.txt"))
            if result.cancelled:
                self.hint_label.setText("任务已取消：批量出图")
                self._info("任务已取消",
                           "批量出图已取消（已成功 %d / 失败 %d，跳过已存在 %d）\n报告：%s"
                           % (result.n_ok, result.n_fail,
                              int(getattr(result, "skipped_existing", 0) or 0),
                              report), icon="info")
            else:
                self.hint_label.setText("批量出图完成：成功 %d / 失败 %d"
                                        % (result.n_ok, result.n_fail))
                self._info("批量完成",
                           "成功 %d / 失败 %d\n报告：%s"
                           % (result.n_ok, result.n_fail, report), icon="info")
        except Exception as exc:                        # noqa: BLE001
            reason, suggestion = friendly_error_message(exc)
            self.hint_label.setText("批量出图失败：%s" % reason)
            self._error("批量出图失败", "%s\n建议：%s" % (reason, suggestion))
        finally:
            prog.finish()

    def save_spec(self) -> None:
        if self._source is None:
            return
        default = os.path.join(self._prefs.get("last_dir", ""),
                               "%s.plot.yaml" % self._spec.variable)
        path, _ = QFileDialog.getSaveFileName(self, "保存绘图配置", default,
                                              "YAML (*.yaml);;JSON (*.json)")
        if not path:
            return
        try:
            self._collect_spec().save(path)
            self.hint_label.setText("配置已保存 %s" % path)
        except Exception as exc:                        # noqa: BLE001
            self._error("保存失败", str(exc))

    def load_spec(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "载入绘图配置", self._prefs.get("last_dir", ""),
            "配置文件 (*.yaml *.yml *.json);;所有文件 (*)")
        if not path:
            return
        try:
            spec = PlotSpec.load(path)
        except Exception as exc:                        # noqa: BLE001
            self._error("载入失败", str(exc))
            return
        if self._source is None:
            self._spec = spec
            return
        if spec.variable and spec.variable not in self._source.variables:
            self._info("变量不存在",
                       "配置里的变量「%s」不在当前数据集中。" % spec.variable)
            return
        self._spec = spec
        self.source_panel.select_variable(spec.variable)
        self._sync_panels_from_spec()
        self.request_render()

    def save_session(self) -> None:
        if self._source is None:
            return
        default = os.path.join(self._prefs.get("last_dir", ""), "session.ncs.yaml")
        path, _ = QFileDialog.getSaveFileName(self, "保存会话", default,
                                              "NCSight 会话 (*.ncs.yaml);;所有文件 (*)")
        if not path:
            return
        self._session = Session.create(self._source.path)
        self._session.add(self._collect_spec())
        try:
            self._session.save(path)
            self.hint_label.setText("会话已保存 %s" % path)
        except Exception as exc:                        # noqa: BLE001
            self._error("保存失败", str(exc))

    def load_session(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "打开会话", self._prefs.get("last_dir", ""),
            "NCSight 会话 (*.ncs.yaml *.yaml *.json);;所有文件 (*)")
        if not path:
            return
        try:
            sess = Session.load(path)
        except Exception as exc:                        # noqa: BLE001
            self._error("打开失败", str(exc))
            return
        self._session = sess
        if sess.dataset and os.path.exists(sess.dataset):
            self.open_dataset(sess.dataset)
        cur = sess.current()
        if cur is not None:
            self._spec = cur
            self.source_panel.select_variable(cur.variable)
            self._sync_panels_from_spec()
            self.request_render()

    # ==================================================================
    # 分析（M3）
    # ==================================================================
    def analyze_anomaly(self) -> None:
        if self._source is None:
            return
        from ..core.analyze import Analyzer
        spec = self._collect_spec()
        vi = self._source.variables.get(spec.variable)
        if vi is None or vi.ndim < 2:
            self._info("无法计算距平", "该变量没有可用于平均的维度。")
            return
        dim = vi.dims[0] if vi.ndim > 2 else "time"
        if "time" in vi.dims:
            dim = "time"
        elif vi.ndim < 3:
            self._info("无法计算距平",
                       "变量 %s 没有时间维或更高维，无法求平均作为参考。" % spec.variable)
            return
        try:
            an = Analyzer(self._source)
            clim = an.composite(spec.variable, dim, "mean")
            anom = an.anomaly(spec.variable, clim, spec.select)
        except Exception as exc:                        # noqa: BLE001
            self._error("计算失败", str(exc))
            return

        # 用距平作为新的绘图数据（直接画在画布上，不改 spec 的变量）
        self._render_custom(anom, spec, title="%s 距平（相对 %s 维平均）"
                            % (anom.label, dim))

    def analyze_region_series(self) -> None:
        if self._source is None:
            return
        # 导出全分辨率渲染进行中时，不要用预览请求抢占/覆盖导出任务
        if self._export_pending is not None:
            return
        spec = self._collect_spec()
        vi = self._source.variables.get(spec.variable)
        if vi is None or vi.ndim < 3:
            self._info("无法提取时间序列",
                       "变量 %s 需要至少三维（含时间维）才能做区域平均序列。"
                       % spec.variable)
            return
        bbox = spec.bbox
        if not bbox:
            self._info("请先设定区域",
                       "请先用「圈选区域」模式在图上拉一个框，"
                       "或在「区域范围」里输入经纬度后重试。")
            return
        try:
            from ..core.analyze import Analyzer
            an = Analyzer(self._source)
            x, y = an.region_mean_series(spec.variable, bbox)
        except Exception as exc:                        # noqa: BLE001
            self._error("计算失败", str(exc))
            return

        self._show_series(x, y, "%s 区域平均（%s）" % (spec.variable, bbox),
                          spec.variable, vi.units)

    def _show_series(self, x, y, title: str, name: str, units: str) -> None:
        from PySide6.QtWidgets import QDialog, QVBoxLayout
        from matplotlib.figure import Figure
        from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
        import numpy as np
        from .. import style

        style.apply_theme(base_fontsize=9)
        d = QDialog(self)
        d.setWindowTitle(title)
        d.resize(760, 420)
        lay = QVBoxLayout(d)
        fig = Figure(figsize=(7.2, 3.6), dpi=110, facecolor="#ffffff")
        ax = fig.add_subplot(111)
        m = np.isfinite(y)
        ax.plot(x[m], y[m], color=style.COLORS["accent"], linewidth=1.2)
        ax.set_xlabel("序号 / 时间")
        ax.set_ylabel("%s [%s]" % (name, units) if units else name)
        ax.set_title(title, loc="left")
        style.tidy_axes(ax, grid=True)
        canvas = FigureCanvasQTAgg(fig)
        lay.addWidget(canvas)
        canvas.draw()
        d.exec()

    def analyze_vector_magnitude(self) -> None:
        if self._source is None:
            return
        # 导出全分辨率渲染进行中时，不要用预览请求抢占/覆盖导出任务
        if self._export_pending is not None:
            return
        spec = self._collect_spec()
        vi = self._source.variables.get(spec.variable)
        if vi is None or not vi.vector_partner:
            self._info("没有矢量配对",
                       "变量 %s 未找到配对的 U/V 分量。\n"
                       "可在「数据」面板的「矢量配对」里手动指定后重试。" % spec.variable)
            return
        try:
            from ..core.analyze import Analyzer
            mag = Analyzer(self._source).vector_magnitude(
                spec.variable, vi.vector_partner, spec.select)
        except Exception as exc:                        # noqa: BLE001
            self._error("计算失败", str(exc))
            return
        self._render_custom(mag, spec, title="%s / %s 矢量大小"
                            % (spec.variable, vi.vector_partner))

    def _render_custom(self, fd, spec, title: str = "") -> None:
        """直接用一份算好的 FieldData 画图（绕过变量读取）。"""
        from ..core.plot.base import (make_cmap_norm, attach_colorbar, get_palette_array)
        from .. import style
        import numpy as np

        style.apply_theme(base_fontsize=spec.fontsize)
        spec2 = spec.clone(title=title or spec.title)
        palette = get_palette_array(self._source)
        cmap, norm, _ = make_cmap_norm(fd, spec2, palette)

        fig = self.plot_view.prepare()
        ax = fig.add_subplot(111)
        mesh = ax.pcolormesh(fd.x, fd.y, np.ma.masked_invalid(fd.values),
                             cmap=cmap, norm=norm, shading="auto", rasterized=True)
        from ..core.overlay import add_overlays_plain
        add_overlays_plain(ax, spec2.overlays)
        ax.set_xlabel("经度")
        ax.set_ylabel("纬度")
        ax.set_title(title, loc="left")
        style.tidy_axes(ax, box=True)
        attach_colorbar(fig, ax, mesh, spec2, fd.caption)

        from ..core.plot.base import RenderResult
        self.plot_view.finished(RenderResult(fig=fig, ax=ax, spec=spec2,
                                             data=fd, mappable=mesh))
        self._last_data = fd
        self._last_single_data = fd
        self._composite_active = False
        self.hint_label.setText("已显示：%s" % title)
        self._update_action_states()

    # ==================================================================
    # 其他
    # ==================================================================
    def _sync_panel_toggle_actions(self, side: str, checked: bool) -> None:
        names = (("act_show_left", "tb_show_left") if side == "left"
                 else ("act_show_right", "tb_show_right"))
        for name in names:
            act = getattr(self, name, None)
            if act is None or act.isChecked() == bool(checked):
                continue
            act.blockSignals(True)
            try:
                act.setChecked(bool(checked))
            finally:
                act.blockSignals(False)

    def _toggle_left(self, checked: bool) -> None:
        checked = bool(checked)
        self.source_panel.setVisible(checked)
        self._sync_panel_toggle_actions("left", checked)

    def _toggle_right(self, checked: bool) -> None:
        checked = bool(checked)
        self.controls_host.setVisible(checked)
        self._sync_panel_toggle_actions("right", checked)

    def show_about(self) -> None:
        runtime = {}
        import sys
        runtime["Python"] = sys.version.split()[0]
        for mod in ("numpy", "matplotlib", "netCDF4", "xarray", "cartopy",
                    "pyproj", "scipy", "PySide6", "cmocean", "cmcrameri"):
            try:
                m = __import__(mod)
                runtime[mod] = str(getattr(m, "__version__", "?"))
            except Exception:                           # noqa: BLE001
                runtime[mod] = "未安装"
        dialogs.AboutDialog(self, runtime)

    def show_cli_help(self) -> None:
        text = (
            "命令行与图形界面共用同一套渲染内核，所以同一张图两种方式都能出。\n\n"
            "  ncsight info  data.nc\n"
            "  ncsight plot  data.nc -v sst --projection Robinson -o sst.png\n"
            "  ncsight plot  data.nc --spec sst.plot.yaml\n"
            "  ncsight batch ./ncdata -o ./figures --format pdf\n"
            "  ncsight animate data.nc -v sst --dim time -o loop.mp4\n\n"
            "图形界面里保存的「绘图配置」(.plot.yaml) 可以直接\n"
            "用 ncsight plot --spec 复现，方便进 git 做版本管理。")
        self._info("命令行用法", text, icon="info")

    def _info(self, title: str, text: str, icon: str = "info") -> None:
        box = QMessageBox(self)
        box.setWindowTitle(title)
        box.setText(text)
        box.setIcon(QMessageBox.Information if icon == "info" else QMessageBox.Warning)
        box.exec()

    def _error(self, title: str, text: str) -> None:
        box = QMessageBox(self)
        box.setWindowTitle(title)
        box.setText(text)
        box.setIcon(QMessageBox.Warning)
        box.exec()

    # ------------------------------------------------------------------
    def closeEvent(self, event) -> None:
        try:
            g = self.geometry()
            self._prefs["window"] = {"w": g.width(), "h": g.height()}
            save_prefs(self._prefs)
            # 先停渲染线程（它会 close 掉工作线程自己持有的数据集句柄），
            # 再关主线程的数据集
            try:
                self.renderer.shutdown()
            except Exception:                           # noqa: BLE001
                pass
            try:
                self.composite_runner.cancel()
                self.composite_runner.wait(300)
            except Exception:                           # noqa: BLE001
                pass
            if self._source is not None:
                self._source.close()
        except Exception:                               # noqa: BLE001
            pass
        super().closeEvent(event)
