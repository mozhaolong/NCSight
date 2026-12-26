# -*- coding: utf-8 -*-
"""
对话框集合
==========
关于 / 导出图像 / 导出数据 / 动画 / 批量出图 / 距平分析。
全部用代码构建，不依赖 .ui 文件，方便进版本管理。
"""

from __future__ import annotations

import os
from typing import Dict, List, Optional, Tuple

from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox,
                               QFileDialog, QFormLayout, QHBoxLayout,
                               QLabel, QLineEdit, QPlainTextEdit, QPushButton,
                               QSpinBox, QVBoxLayout, QWidget)

from ..core import export as ex
from ..version import (APP_NAME, APP_NAME_CN, APP_SLOGAN, version_info)
from .theme import UI


def _setup_dialog(d: QDialog, title: str, width: int = 460) -> QVBoxLayout:
    d.setWindowTitle(title)
    d.setMinimumWidth(width)
    lay = QVBoxLayout(d)
    lay.setContentsMargins(16, 16, 16, 14)
    lay.setSpacing(12)
    return lay


def _buttons(d: QDialog, ok_text: str = "确定") -> QDialogButtonBox:
    bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    bb.button(QDialogButtonBox.Ok).setText(ok_text)
    bb.button(QDialogButtonBox.Cancel).setText("取消")
    bb.accepted.connect(d.accept)
    bb.rejected.connect(d.reject)
    return bb


# --------------------------------------------------------------------------
class AboutDialog(QDialog):
    def __init__(self, parent=None, runtime: Optional[Dict[str, str]] = None,
                 auto_exec: bool = True):
        super().__init__(parent)
        lay = _setup_dialog(self, "关于 %s" % APP_NAME, 500)
        vi = version_info()

        title = QLabel("%s · %s" % (APP_NAME, APP_NAME_CN))
        title.setStyleSheet("font-size:17px;font-weight:500;color:%s;" % UI["text"])
        lay.addWidget(title)
        lay.addWidget(QLabel(APP_SLOGAN))

        info = QPlainTextEdit()
        info.setReadOnly(True)
        info.setMinimumHeight(220)
        lines = [
            "版本      : %s" % vi["string"],
            "阶段      : %s" % vi["stage"],
            "里程碑    : %s" % vi["milestone"],
            "发布日期  : %s" % vi["release_date"],
            "",
            "设计蓝本  : NASA Panoply 5.7.1",
            "定位      : 面向海洋遥感的 netCDF 可视化工作台",
            "",
            "── 运行环境 ──",
        ]
        for k, v in (runtime or {}).items():
            lines.append("%-10s: %s" % (k, v))
        info.setPlainText("\n".join(lines))
        info.setStyleSheet(
            "QPlainTextEdit{border:1px solid %s;border-radius:6px;background:%s;"
            "font-family:Consolas,monospace;font-size:12px;padding:8px;}"
            % (UI["border"], UI["panel"]))
        lay.addWidget(info)

        bb = QDialogButtonBox(QDialogButtonBox.Ok)
        bb.button(QDialogButtonBox.Ok).setText("关闭")
        bb.accepted.connect(self.accept)
        lay.addWidget(bb)
        if auto_exec:
            self.exec()


# --------------------------------------------------------------------------
class ExportImageDialog(QDialog):
    """导出图像：格式 / DPI / 路径。"""

    def __init__(self, parent=None, default_path: str = "ncsight.png"):
        super().__init__(parent)
        lay = _setup_dialog(self, "导出图像")

        form = QFormLayout()
        form.setSpacing(9)

        self.path_edit = QLineEdit(default_path)
        browse = QPushButton("浏览…")
        browse.setProperty("flat", "true")
        browse.clicked.connect(self._browse)
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(6)
        h.addWidget(self.path_edit, 1)
        h.addWidget(browse)
        form.addRow("保存到", row)

        self.fmt_combo = QComboBox()
        for k, label in ex.FORMAT_LABELS.items():
            self.fmt_combo.addItem("%s — %s" % (k.upper(), label), k)
        self.fmt_combo.currentIndexChanged.connect(self._sync_ext)
        form.addRow("格式", self.fmt_combo)

        self.dpi_spin = QSpinBox()
        self.dpi_spin.setRange(50, 1200)
        self.dpi_spin.setValue(300)
        self.dpi_spin.setSingleStep(50)
        form.addRow("DPI（位图）", self.dpi_spin)

        self.transparent = QCheckBox("透明背景（仅矢量格式有效）")
        form.addRow("", self.transparent)
        self.fmt_combo.currentIndexChanged.connect(self._update_transparent_state)
        self._update_transparent_state()

        lay.addLayout(form)
        lay.addWidget(_muted(lay))
        lay.addWidget(_buttons(self, "导出"))

    def _browse(self) -> None:
        fmt = self.fmt_combo.currentData()
        path, _ = QFileDialog.getSaveFileName(
            self, "保存图像", self.path_edit.text(),
            "%s (*.%s);;所有文件 (*)" % (fmt.upper(), fmt))
        if path:
            self.path_edit.setText(path)
            self._sync_ext()

    def _sync_ext(self, *_args) -> None:
        """把路径扩展名与当前所选格式严格同步（接受前也会强制校验）。"""
        fmt = self.fmt_combo.currentData() or "png"
        raw = self.path_edit.text().strip()
        if not raw:
            return
        stem = os.path.splitext(raw)[0]
        if not stem:
            stem = "ncsight"
        self.path_edit.setText("%s.%s" % (stem, fmt))

    def _update_transparent_state(self, *_args) -> None:
        """位图（PNG/JPG/TIFF）禁用透明背景；矢量（PDF/SVG/EPS）启用。"""
        fmt = str(self.fmt_combo.currentData() or "png").lower()
        is_raster = fmt in ex.RASTER_FORMATS
        self.transparent.setEnabled(not is_raster)
        if is_raster:
            self.transparent.setToolTip("位图格式不支持透明背景，如需透明请选择 PDF / SVG / EPS。")
        else:
            self.transparent.setToolTip("矢量格式支持透明背景与无损缩放。")

    def accept(self) -> None:
        # 接受前强校验：路径扩展名与所选格式必须一致
        self._sync_ext()
        super().accept()

    def values(self) -> Dict[str, object]:
        fmt = self.fmt_combo.currentData() or "png"
        path = self.path_edit.text().strip()
        if path:
            stem = os.path.splitext(path)[0] or "ncsight"
            expect = "%s.%s" % (stem, fmt)
            if expect != path:
                path = expect
                self.path_edit.setText(path)
        transparent = bool(self.transparent.isChecked()) if self.transparent.isEnabled() else False
        return {
            "path": path,
            "format": fmt,
            "dpi": int(self.dpi_spin.value()),
            "transparent": transparent,
        }


def _muted(lay) -> QLabel:
    lb = QLabel("提示：投稿插图请选 PDF 或 SVG —— 矢量、无损缩放、文字可编辑。")
    lb.setWordWrap(True)
    lb.setStyleSheet("color:%s;font-size:11.5px;" % UI["text_muted"])
    return lb


# --------------------------------------------------------------------------
class ExportDataDialog(QDialog):
    """导出数据：CSV / NPZ / 文本；时序/合成视图额外开放时序 CSV 与指标报告。"""

    #: 导出项 -> 自动同步的扩展名
    WHAT_EXT = {
        "grid_csv": ".csv",
        "grid_npz": ".npz",
        "overview": ".txt",
        "series_csv": ".csv",
        "indicators_csv": ".csv",
        "indicators_json": ".json",
        "indicators_md": ".md",
        "composite_csv": ".csv",
        "composite_npz": ".npz",
    }

    def __init__(self, parent=None, default_dir: str = "",
                 has_series: bool = False, has_composite: bool = False):
        super().__init__(parent)
        self.has_series = bool(has_series)
        self.has_composite = bool(has_composite)
        lay = _setup_dialog(self, "导出数据")
        form = QFormLayout()
        form.setSpacing(9)

        self.what_combo = QComboBox()
        self.what_combo.addItem("当前绘制的二维网格 → CSV", "grid_csv")
        self.what_combo.addItem("当前绘制的二维网格 → NPZ（保留形状）", "grid_npz")
        self.what_combo.addItem("整份数据集的结构说明 → TXT", "overview")
        if self.has_series:
            self.what_combo.addItem(
                "当前时序原始数据 → CSV（时间 / 数值 / 有效覆盖率）", "series_csv")
            self.what_combo.addItem(
                "科学指标报告（完整 14 项）→ CSV", "indicators_csv")
            self.what_combo.addItem(
                "科学指标报告（完整 14 项）→ JSON", "indicators_json")
            self.what_combo.addItem(
                "科学指标报告（完整 14 项）→ Markdown", "indicators_md")
        if self.has_composite:
            self.what_combo.addItem("当前空间合成场 → CSV", "composite_csv")
            self.what_combo.addItem("当前空间合成场 → NPZ（保留形状）", "composite_npz")
        form.addRow("导出内容", self.what_combo)

        self.path_edit = QLineEdit(default_dir)
        browse = QPushButton("浏览…")
        browse.setProperty("flat", "true")
        browse.clicked.connect(self._browse)
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 0, 0, 0)
        h.addWidget(self.path_edit, 1)
        h.addWidget(browse)
        form.addRow("保存到", row)

        lay.addLayout(form)
        lay.addWidget(_muted(lay))
        lay.addWidget(_buttons(self, "导出"))

        # 切换导出项时自动联动修改路径扩展名
        self.what_combo.currentIndexChanged.connect(self._sync_ext)
        self._sync_ext()

    def _current_ext(self) -> str:
        what = self.what_combo.currentData() or "grid_csv"
        return self.WHAT_EXT.get(what, ".csv")

    def _sync_ext(self, *_args) -> None:
        ext = self._current_ext()
        raw = self.path_edit.text().strip()
        if not raw:
            return
        stem = os.path.splitext(raw)[0]
        if not stem:
            stem = "export"
        self.path_edit.setText("%s%s" % (stem, ext))

    def _browse(self) -> None:
        ext = self._current_ext()
        path, _ = QFileDialog.getSaveFileName(
            self, "保存数据", self.path_edit.text(),
            "%s (*%s);;所有文件 (*)" % (ext.lstrip(".").upper(), ext))
        if path:
            self.path_edit.setText(path)
            self._sync_ext()

    def values(self) -> Dict[str, object]:
        self._sync_ext()
        return {"what": self.what_combo.currentData(),
                "path": self.path_edit.text().strip()}


# --------------------------------------------------------------------------
class AnimationDialog(QDialog):
    """导出动画：维度 / 帧范围 / 帧率 / 输出。"""

    def __init__(self, parent=None, dims: Optional[List[Tuple[str, int]]] = None,
                 default_dir: str = "animation.mp4", has_ffmpeg: bool = True):
        super().__init__(parent)
        lay = _setup_dialog(self, "导出动画")
        form = QFormLayout()
        form.setSpacing(9)

        self.dim_combo = QComboBox()
        for name, size in (dims or []):
            self.dim_combo.addItem("%s（共 %d 帧）" % (name, size), (name, size))
        form.addRow("遍历维度", self.dim_combo)

        self.start_spin = QSpinBox()
        self.start_spin.setRange(0, 100000)
        self.stop_spin = QSpinBox()
        self.stop_spin.setRange(0, 100000)
        self.stop_spin.setValue(0)
        self.stop_spin.setSpecialValueText("到末尾")
        form.addRow("起始帧", self.start_spin)
        form.addRow("结束帧", self.stop_spin)

        self.step_spin = QSpinBox()
        self.step_spin.setRange(1, 1000)
        self.step_spin.setValue(1)
        form.addRow("步长", self.step_spin)

        self.fps_spin = QSpinBox()
        self.fps_spin.setRange(1, 60)
        self.fps_spin.setValue(8)
        form.addRow("帧率 fps", self.fps_spin)

        self.path_edit = QLineEdit(default_dir)
        browse = QPushButton("浏览…")
        browse.setProperty("flat", "true")
        browse.clicked.connect(self._browse)
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 0, 0, 0)
        h.addWidget(self.path_edit, 1)
        h.addWidget(browse)
        form.addRow("保存到", row)

        lay.addLayout(form)
        tip = ("未检测到 ffmpeg，将自动导出为 GIF。" if not has_ffmpeg
               else "MP4 需要 ffmpeg；GIF 不依赖外部程序。")
        lb = QLabel(tip)
        lb.setWordWrap(True)
        lb.setStyleSheet("color:%s;font-size:11.5px;" % UI["text_muted"])
        lay.addWidget(lb)
        lay.addWidget(_buttons(self, "开始导出"))

    def _browse(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "保存动画", self.path_edit.text(),
            "MP4 (*.mp4);;GIF (*.gif);;所有文件 (*)")
        if path:
            self.path_edit.setText(path)

    def values(self) -> Dict[str, object]:
        dim = self.dim_combo.currentData() or ("time", 0)
        return {
            "dim": dim[0],
            "start": int(self.start_spin.value()),
            "stop": int(self.stop_spin.value()) or None,
            "step": int(self.step_spin.value()),
            "fps": int(self.fps_spin.value()),
            "path": self.path_edit.text().strip(),
        }


# --------------------------------------------------------------------------
class BatchDialog(QDialog):
    """批量出图：输入目录 / 输出目录 / 命名模板。"""

    def __init__(self, parent=None, default_in: str = "", default_out: str = "figures"):
        super().__init__(parent)
        lay = _setup_dialog(self, "批量出图", 520)
        form = QFormLayout()
        form.setSpacing(9)

        self.in_edit = QLineEdit(default_in)
        form.addRow("输入", self._row(self.in_edit, self._pick_in))

        self.out_edit = QLineEdit(default_out)
        form.addRow("输出目录", self._row(self.out_edit, self._pick_out))

        self.pattern_edit = QLineEdit("{stem}_{var}")
        form.addRow("命名模板", self.pattern_edit)

        self.fmt_combo = QComboBox()
        for k in ("png", "pdf", "svg", "jpg", "tiff"):
            self.fmt_combo.addItem(k.upper(), k)
        form.addRow("格式", self.fmt_combo)

        self.dpi_spin = QSpinBox()
        self.dpi_spin.setRange(50, 1200)
        self.dpi_spin.setValue(300)
        form.addRow("DPI", self.dpi_spin)

        self.recursive = QCheckBox("递归子目录")
        self.recursive.setChecked(True)
        form.addRow("", self.recursive)

        self.overdim_edit = QLineEdit()
        self.overdim_edit.setPlaceholderText("如 time（留空则只出一张）")
        form.addRow("沿维度遍历", self.overdim_edit)

        cpu = max(1, int(os.cpu_count() or 1))
        self.workers_spin = QSpinBox()
        self.workers_spin.setRange(1, cpu)
        self.workers_spin.setValue(min(4, cpu))
        self.workers_spin.setToolTip(
            "并行进程数（1 ~ %d）：多核并行可显著加速大批量出图" % cpu)
        form.addRow("并行进程数", self.workers_spin)

        self.skip_existing = QCheckBox("跳过已存在输出文件（断点续跑）")
        self.skip_existing.setChecked(False)
        self.skip_existing.setToolTip("勾选后已存在的输出文件不再重画，适合中断后继续跑")
        form.addRow("", self.skip_existing)
        # 常见别名，方便调用方按语义取用
        self.workers = self.workers_spin
        self.skip_existing_check = self.skip_existing

        lay.addLayout(form)
        lb = QLabel("命名模板占位符：{stem} 源文件名 · {var} 变量名 · {index} 序号 · "
                    "{dim} 维度名 · {dimval} 维度取值")
        lb.setWordWrap(True)
        lb.setStyleSheet("color:%s;font-size:11.5px;" % UI["text_muted"])
        lay.addWidget(lb)
        lay.addWidget(_buttons(self, "开始批量"))

    def _row(self, edit: QLineEdit, cb) -> QWidget:
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(6)
        h.addWidget(edit, 1)
        b = QPushButton("浏览…")
        b.setProperty("flat", "true")
        b.clicked.connect(cb)
        h.addWidget(b)
        return w

    def _pick_in(self) -> None:
        p = QFileDialog.getExistingDirectory(self, "选择数据目录", self.in_edit.text())
        if p:
            self.in_edit.setText(p)

    def _pick_out(self) -> None:
        p = QFileDialog.getExistingDirectory(self, "选择输出目录", self.out_edit.text())
        if p:
            self.out_edit.setText(p)

    def values(self) -> Dict[str, object]:
        return {
            "input": self.in_edit.text().strip(),
            "out": self.out_edit.text().strip(),
            "pattern": self.pattern_edit.text().strip() or "{stem}_{var}",
            "format": self.fmt_combo.currentData(),
            "dpi": int(self.dpi_spin.value()),
            "recursive": self.recursive.isChecked(),
            "over_dim": self.overdim_edit.text().strip() or None,
            "workers": int(self.workers_spin.value()),
            "skip_existing": bool(self.skip_existing.isChecked()),
        }


# --------------------------------------------------------------------------
class CompositeDialog(QDialog):
    """多文件空间合成去云配置对话框。"""

    def __init__(self, parent=None, source=None,
                 default_bbox: Optional[List[float]] = None,
                 paths: Optional[List[str]] = None,
                 bbox: Optional[List[float]] = None):
        super().__init__(parent)
        if default_bbox is None and bbox is not None:
            default_bbox = bbox

        # 从当前源（或文件列表首个可读文件）探测变量与质量标记
        names: List[str] = []
        primary = ""
        qual_names: List[str] = []
        probe_src = source
        tmp_src = None
        try:
            if isinstance(probe_src, (list, tuple)):
                paths = list(probe_src)
                probe_src = None
            if probe_src is None and paths:
                for p in paths:
                    if p and os.path.isfile(p):
                        from ..core.reader import NcSource
                        tmp_src = NcSource(p)
                        probe_src = tmp_src
                        break
            elif isinstance(probe_src, str) and os.path.isfile(probe_src):
                from ..core.reader import NcSource
                tmp_src = NcSource(probe_src)
                probe_src = tmp_src
            if probe_src is not None:
                try:
                    primary = probe_src.primary_field().name
                except Exception:                           # noqa: BLE001
                    primary = ""
                try:
                    plottable = [v.name for v in probe_src.plottable()]
                except Exception:                           # noqa: BLE001
                    plottable = []
                try:
                    all_names = list(probe_src.variables.keys())
                except Exception:                           # noqa: BLE001
                    all_names = list(getattr(getattr(probe_src, "ds", None),
                                             "variables", {}) or {})
                names = plottable or [n for n in all_names if not str(n).startswith("qual_")]
                qual_names = [n for n in all_names if str(n).startswith("qual_")]
        except Exception:                                   # noqa: BLE001
            names, primary, qual_names = [], "", []
        finally:
            if tmp_src is not None:
                try:
                    tmp_src.close()
                except Exception:                           # noqa: BLE001
                    pass

        self._bbox = [float(v) for v in default_bbox] if default_bbox and len(default_bbox) == 4 else None

        lay = _setup_dialog(self, "多文件空间合成（去云）", 500)
        form = QFormLayout()
        form.setSpacing(9)

        self.mode_combo = QComboBox()
        self.mode_combo.addItem("8 日平均（8d）", "8d")
        self.mode_combo.addItem("月平均（monthly）", "monthly")
        self.mode_combo.addItem("全部已加载文件合成（all）", "all")
        form.addRow("时间窗口", self.mode_combo)

        self.stat_combo = QComboBox()
        for key, label in (
            ("mean", "去云平均（mean）"),
            ("median", "中位数（median）"),
            ("min", "最小值（min）"),
            ("max", "最大值（max）"),
            ("std", "标准差（std）"),
            ("count", "有效观测天数（count）"),
        ):
            self.stat_combo.addItem(label, key)
        form.addRow("统计方法", self.stat_combo)

        self.var_combo = QComboBox()
        self.var_combo.setEditable(True)
        for n in sorted(set(names)):
            self.var_combo.addItem(n)
        if primary:
            idx = self.var_combo.findText(primary)
            if idx >= 0:
                self.var_combo.setCurrentIndex(idx)
            else:
                self.var_combo.setCurrentText(primary)
        elif self.var_combo.count():
            self.var_combo.setCurrentIndex(0)
        form.addRow("主变量", self.var_combo)

        self.qual_combo = QComboBox()
        self.qual_combo.addItem("（不过滤）", "")
        for n in sorted(set(qual_names)):
            self.qual_combo.addItem(n, n)
        form.addRow("质量标记变量", self.qual_combo)

        self.qual_accept_edit = QLineEdit("0:1")
        self.qual_accept_edit.setPlaceholderText("如 0:1（接受等级范围）")
        self.qual_accept_edit.setToolTip("仅使用该质量等级范围内的像元，格式如 0:1 或 0:2")
        form.addRow("接受等级", self.qual_accept_edit)

        self.min_count_spin = QSpinBox()
        self.min_count_spin.setRange(0, 10000)
        self.min_count_spin.setValue(1)
        self.min_count_spin.setToolTip("窗口内至少有多少个有效观测才输出，其余视为缺测")
        form.addRow("最少有效天数", self.min_count_spin)

        self.bbox_check = QCheckBox("应用当前区域范围")
        if self._bbox is not None:
            self.bbox_check.setChecked(True)
            self.bbox_check.setToolTip(
                "当前范围：经度 %.2f ~ %.2f，纬度 %.2f ~ %.2f"
                % (self._bbox[0], self._bbox[1], self._bbox[2], self._bbox[3]))
        else:
            self.bbox_check.setChecked(False)
            self.bbox_check.setToolTip("当前未设置区域范围，将合成全球/全图")
        form.addRow("", self.bbox_check)

        # 常见别名
        self.var_combo_primary = self.var_combo
        self.min_count = self.min_count_spin
        self.use_bbox_check = self.bbox_check

        lay.addLayout(form)
        tip = QLabel("多个文件的缺测/云洞会按像元逐一剔除后统计；选择「有效观测天数」"
                     "可检查合成窗口内的有效样本覆盖。")
        tip.setWordWrap(True)
        tip.setStyleSheet("color:%s;font-size:11.5px;" % UI["text_muted"])
        lay.addWidget(tip)
        lay.addWidget(_buttons(self, "开始合成"))

    def values(self) -> Dict[str, object]:
        period = self.mode_combo.currentData() or "8d"
        use_bbox = bool(self.bbox_check.isChecked())
        bbox = list(self._bbox) if (use_bbox and self._bbox) else None
        qv = self.qual_combo.currentData() or ""
        return {
            "period": period,
            "mode": period,
            "stat": self.stat_combo.currentData() or "mean",
            "variable": self.var_combo.currentText().strip(),
            "quality_var": qv or None,
            "quality_accept": self.qual_accept_edit.text().strip() or "0:1",
            "min_count": int(self.min_count_spin.value()),
            "use_bbox": use_bbox,
            "bbox": bbox,
        }


# --------------------------------------------------------------------------
class ProgressDialog(QDialog):
    """带进度与取消的模态对话框（批量/动画共用）。"""

    def __init__(self, parent=None, title: str = "处理中", cancellable: bool = True,
                 auto_show: bool = True):
        super().__init__(parent)
        lay = _setup_dialog(self, title, 420)
        self.setModal(True)
        self._cancelled = False
        self._cancellable = bool(cancellable)
        self._finished = False

        self.label = QLabel("准备中…")
        self.label.setWordWrap(True)
        lay.addWidget(self.label)

        from PySide6.QtWidgets import QProgressBar
        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        lay.addWidget(self.bar)

        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 0, 0, 0)
        h.addStretch(1)
        self._cancel_btn = None
        self.cancel_button = None
        self.cancel_btn = None
        if cancellable:
            b = QPushButton("取消")
            b.clicked.connect(self._cancel)
            h.addWidget(b)
            self._cancel_btn = b
            self.cancel_button = b
            self.cancel_btn = b
        lay.addWidget(row)
        if auto_show:
            self.show()

    def _request_cancel(self) -> None:
        """真正置位取消标记，禁用按钮并提示正在取消。"""
        if self._cancelled:
            return
        self._cancelled = True
        self.label.setText("正在取消，请稍候…")
        if self._cancel_btn is not None:
            self._cancel_btn.setEnabled(False)
            self._cancel_btn.setText("正在取消…")
            self._cancel_btn.setToolTip("已请求取消，等待当前步骤安全收尾")

    def _cancel(self) -> None:
        self._request_cancel()

    def reject(self) -> None:
        """按 Esc 或调用 reject()：取消任务而不是悄悄关掉对话框。"""
        if not self._finished and self._cancellable:
            self._request_cancel()
            return
        super().reject()

    def closeEvent(self, event) -> None:
        """点右上角 X：同样真正触发取消，并在任务收尾前不关闭对话框。"""
        if not self._finished and self._cancellable:
            self._request_cancel()
            event.ignore()
            return
        super().closeEvent(event)

    def cancelled(self) -> bool:
        return self._cancelled

    def set_progress(self, done: int, total: int, text: str = "") -> None:
        self.bar.setRange(0, max(1, total))
        self.bar.setValue(done)
        self.label.setText(text or ("%d / %d" % (done, total)))
        from PySide6.QtWidgets import QApplication
        QApplication.processEvents()

    def finish(self) -> None:
        self._finished = True
        self.accept()
