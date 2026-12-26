# -*- coding: utf-8 -*-
"""
控制面板 · 数据（Array(s)）
==========================
对应 Panoply 的 Array(s) 面板：选变量、多功能维切片、划区域。
"""

from __future__ import annotations

from typing import List

from PySide6.QtWidgets import (QVBoxLayout)

from ...core.plot.base import PLOT_KINDS
from ..theme import UI
from .base import PanelBase, Section, button, check, combo, label, spin, two_col


class DataPanel(PanelBase):
    title = "数据"

    def _build(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        # 当前切片控件对应的变量名（用于检测切换变量并重建切片控件）
        self._slice_var = None

        # ---------- 变量与图型 ----------
        s = Section("变量与图型", expanded=True)
        self.var_combo = combo([], None)
        # 变量切换要重建维度切片控件，不能只做通用 notify
        self.var_combo.currentIndexChanged.connect(self._on_var_combo_changed)
        s.add_row("变量", self.var_combo)

        self.kind_combo = combo([(k, v) for k, v in PLOT_KINDS.items()], "map")
        self.hook(self.kind_combo, "currentIndexChanged")
        s.add_row("图型", self.kind_combo)

        self.pair_combo = combo([], None)
        self.hook(self.pair_combo, "currentIndexChanged")
        s.add_row("矢量配对", self.pair_combo)
        lay.addWidget(s)
        self.section_var = s

        # ---------- 切片 ----------
        self.slice_section = Section("维度切片", expanded=True)
        lay.addWidget(self.slice_section)

        # ---------- 区域 ----------
        s3 = Section("区域范围（经纬度）", expanded=False)
        self.lon_min = spin(-360, 360, 0, 1, 2)
        self.lon_max = spin(-360, 360, 0, 1, 2)
        self.lat_min = spin(-90, 90, 0, 1, 2)
        self.lat_max = spin(-90, 90, 0, 1, 2)
        for w in (self.lon_min, self.lon_max, self.lat_min, self.lat_max):
            self.hook(w, "valueChanged")
            w.valueChanged.connect(self._refresh_bbox_hint)
        s3.add_row("经度 起", self.lon_min)
        s3.add_row("经度 止", self.lon_max)
        s3.add_row("纬度 起", self.lat_min)
        s3.add_row("纬度 止", self.lat_max)
        self.bbox_check = check("启用区域裁切", False)
        self.hook(self.bbox_check, "toggled")
        self.bbox_check.toggled.connect(self._refresh_bbox_hint)
        s3.add_row("", self.bbox_check)
        self.bbox_hint = label("", wrap=True)
        self.bbox_hint.setVisible(False)
        s3.add_widget(self.bbox_hint)
        b1 = button("用整幅范围填充", self._fill_full_extent, flat=True)
        b2 = button("清空", self._clear_bbox, flat=True)
        s3.add_widget(two_col(b1, b2))
        s3.add_widget(label("提示：先在图上框选区域后点「填入」，可自动带回坐标。",
                            wrap=True))
        lay.addWidget(s3)
        self.section_bbox = s3
        self._slice_widgets: List = []
        lay.addStretch(1)

    # ------------------------------------------------------------------
    def _fill_full_extent(self) -> None:
        if self._source is None:
            return
        lat_ax, lon_ax = self._source.lonlat_axes()
        if lon_ax is None or lat_ax is None:
            return
        self.lon_min.setValue(min(lon_ax.values))
        self.lon_max.setValue(max(lon_ax.values))
        self.lat_min.setValue(min(lat_ax.values))
        self.lat_max.setValue(max(lat_ax.values))
        self.bbox_check.setChecked(True)
        self.notify()

    def _clear_bbox(self) -> None:
        self.bbox_check.setChecked(False)
        self._show_bbox_hint("")
        self.notify()

    # ------------------------------------------------------------------
    def _show_bbox_hint(self, msg: str) -> None:
        if not hasattr(self, "bbox_hint"):
            return
        if msg:
            self.bbox_hint.setText(msg)
            self.bbox_hint.setStyleSheet(
                "color:%s;font-size:12px;font-weight:600;" % UI["bad"])
            self.bbox_hint.setVisible(True)
        else:
            self.bbox_hint.setText("")
            self.bbox_hint.setVisible(False)

    def _bbox_is_invalid(self) -> bool:
        return (self.lon_min.value() >= self.lon_max.value()
                or self.lat_min.value() >= self.lat_max.value())

    def _refresh_bbox_hint(self, *_args) -> None:
        """勾选区域裁切且范围非法时立即给出内联提示，不再静默忽略。"""
        if not hasattr(self, "bbox_hint"):
            return
        if self.bbox_check.isChecked() and self._bbox_is_invalid():
            self._show_bbox_hint(
                "区域范围无效：经度起必须小于经度止、纬度起必须小于纬度止；"
                "当前不会执行裁切，请修正后重试。")
        else:
            self._show_bbox_hint("")

    # ------------------------------------------------------------------
    @staticmethod
    def _slice_dims(vi) -> List[str]:
        """变量用于切片的非绘图维度（最后两维是绘图平面）。"""
        if vi is None:
            return []
        dims = list(getattr(vi, "dims", ()) or ())
        n_plot = min(2, len(dims))
        return dims[:max(0, len(dims) - n_plot)]

    @staticmethod
    def _dim_size(vi, dim: str) -> int:
        try:
            if vi is None:
                return 0
            dims = list(getattr(vi, "dims", ()) or ())
            shape = list(getattr(vi, "shape", ()) or ())
            i = dims.index(dim)
            return int(shape[i]) if 0 <= i < len(shape) else 0
        except Exception:                                   # noqa: BLE001
            return 0

    @staticmethod
    def _safe_slice_index(raw, size: int) -> int:
        """把 select 值安全转成切片索引（兼容字符串选择器，不抛 ValueError）。"""
        size = int(size or 0)
        if size <= 0:
            return 0
        if isinstance(raw, str):
            key = raw.strip().lower()
            if key in ("max", "last"):
                return size - 1
            if key in ("mean", "median"):
                return size // 2
            if key in ("", "min", "first"):
                return 0
            try:
                raw = int(float(key))
            except (TypeError, ValueError):
                return 0
        try:
            idx = int(raw)
        except (TypeError, ValueError):
            return 0
        if idx < 0:
            idx += size
        return max(0, min(size - 1, idx))

    def _sanitize_select(self, spec, vi) -> None:
        """清理当前变量不兼容或越界的 spec.select 键，防止 read_raw 越界。"""
        if not isinstance(getattr(spec, "select", None), dict):
            spec.select = {}
        if vi is None:
            return
        allowed = set(self._slice_dims(vi))
        sel = spec.select
        for key in list(sel.keys()):
            if key not in allowed:
                del sel[key]
                continue
            size = self._dim_size(vi, key)
            val = sel[key]
            if isinstance(val, str):
                if val.strip().lower() not in ("min", "max", "mean", "median"):
                    del sel[key]
                continue
            try:
                iv = int(val)
            except (TypeError, ValueError):
                del sel[key]
                continue
            if iv < 0:
                iv += size
            if size <= 0 or iv < 0 or iv >= size:
                iv = 0
            sel[key] = iv

    def set_source(self, source) -> None:
        super().set_source(source)
        self.var_combo.blockSignals(True)
        self.var_combo.clear()
        if source is not None:
            for v in source.plottable():
                self.var_combo.addItem("%s  ·  %s" % (v.name, v.kind.value), v.name)
        self.var_combo.blockSignals(False)
        self._rebuild_slice_controls()

    def _current_var(self):
        if self._source is None:
            return None
        return self._source.variables.get(self.var_combo.currentData() or "")

    def _on_var_combo_changed(self, *_args) -> None:
        """用户在下拉框切换变量：重建维度切片控件并通知重渲染。"""
        if self._blocked:
            return
        if self._source is None:
            return
        new_var = self.var_combo.currentData() or ""
        if new_var != self._slice_var:
            self._rebuild_slice_controls()
            self._refresh_bbox_hint()
        self.notify()

    def _rebuild_slice_controls(self) -> None:
        """按当前变量的维度重建切片控件。"""
        # 清空旧控件
        while self.slice_section.form.count():
            item = self.slice_section.form.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self.slice_section._row = 0
        self._slice_widgets = []

        vi = self._current_var()
        self._slice_var = vi.name if vi is not None else None
        if vi is None:
            self.slice_section.add_widget(label("先打开数据集"))
            return
        extra = self._slice_dims(vi)
        if not extra:
            self.slice_section.add_widget(
                label("该变量是二维场，无需切片。"))
            return
        for i, dim in enumerate(extra):
            size = self._dim_size(vi, dim)
            if size <= 0:
                size = 1
            w = spin(0, max(0, size - 1), 0, 1)
            w.setToolTip("沿 %s 维取第几层（共 %d 层）" % (dim, size))
            self.hook(w, "valueChanged")
            self.slice_section.add_row("%s (0-%d)" % (dim, size - 1), w)
            self._slice_widgets.append((dim, w))

    # ------------------------------------------------------------------
    def _bind(self, spec) -> None:
        if spec.variable:
            idx = self.var_combo.findData(spec.variable)
            if idx >= 0 and self.var_combo.currentIndex() != idx:
                self.var_combo.setCurrentIndex(idx)
        target_var = self._current_var()
        # 变量切换（含外部 _bind 绑定新变量）时重建切片控件
        if target_var is not None and self._slice_var != target_var.name:
            self._rebuild_slice_controls()

        # 清理不兼容旧维度的 select 键（原地修改 spec，避免残留越界索引）
        self._sanitize_select(spec, self._current_var())

        self._rebuild_pair_combo(spec)
        idx = self.kind_combo.findData(spec.kind)
        if idx >= 0:
            self.kind_combo.setCurrentIndex(idx)
        else:
            self.kind_combo.setCurrentIndex(0)

        for dim, w in self._slice_widgets:
            size = int(w.maximum()) + 1
            raw = spec.select.get(dim, 0) if isinstance(spec.select, dict) else 0
            val = self._safe_slice_index(raw, size)
            w.blockSignals(True)
            try:
                w.setValue(val)
            except (TypeError, ValueError):
                w.setValue(0)
            finally:
                w.blockSignals(False)

        if spec.bbox and len(spec.bbox) == 4:
            self.bbox_check.setChecked(True)
            self.lon_min.setValue(spec.bbox[0])
            self.lon_max.setValue(spec.bbox[1])
            self.lat_min.setValue(spec.bbox[2])
            self.lat_max.setValue(spec.bbox[3])
        else:
            self.bbox_check.setChecked(False)
        self._refresh_bbox_hint()

    def _rebuild_pair_combo(self, spec) -> None:
        self.pair_combo.blockSignals(True)
        self.pair_combo.clear()
        self.pair_combo.addItem("（无）", "")
        if self._source is not None:
            vi = self._source.variables.get(spec.variable)
            for name, v in self._source.variables.items():
                if name != spec.variable and v.is_plottable:
                    self.pair_combo.addItem(name, name)
            if vi and vi.vector_partner:
                idx = self.pair_combo.findData(vi.vector_partner)
                if idx >= 0:
                    self.pair_combo.setCurrentIndex(idx)
        idx = self.pair_combo.findData(spec.vector_variable or "")
        if idx >= 0:
            self.pair_combo.setCurrentIndex(idx)
        self.pair_combo.blockSignals(False)

    def _apply(self, spec) -> None:
        spec.variable = self.var_combo.currentData() or spec.variable
        spec.kind = self.kind_combo.currentData() or spec.kind
        spec.vector_variable = self.pair_combo.currentData() or ""

        vi = None
        if self._source is not None:
            vi = self._source.variables.get(spec.variable)
        self._sanitize_select(spec, vi)
        for dim, w in self._slice_widgets:
            spec.select[dim] = int(w.value())

        if self.bbox_check.isChecked():
            bbox = [self.lon_min.value(), self.lon_max.value(),
                    self.lat_min.value(), self.lat_max.value()]
            if bbox[0] >= bbox[1] or bbox[2] >= bbox[3]:
                spec.bbox = None
                self._show_bbox_hint(
                    "区域范围无效：经度起必须小于经度止、纬度起必须小于纬度止；"
                    "当前不会执行裁切，请修正后重试。")
            else:
                spec.bbox = bbox
                self._show_bbox_hint("")
        else:
            spec.bbox = None
            self._show_bbox_hint("")
