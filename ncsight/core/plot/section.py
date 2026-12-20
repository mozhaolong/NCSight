# -*- coding: utf-8 -*-
"""
垂直剖面（经度-深度 / 纬度-深度）
================================
对应 Panoply 的 `PanLonVertPlot` / `PanLatVertPlot`。

垂向坐标默认自上而下（深度向下），符合海洋学惯例。
"""

from __future__ import annotations

import numpy as np

from ncsight import style
from ..detect import AxisRole
from .base import (PlotSpec, RenderResult, apply_labels, attach_colorbar,
                   get_palette_array, make_cmap_norm, make_figure, prepare_field,
                   stats_annotation)


def render(spec: PlotSpec, source, fig=None, ax=None) -> RenderResult:
    fd = source.read_field(spec.variable, spec.select)

    # 确保垂向在纵轴
    if fd.x_role is AxisRole.VERT and fd.y_role is not AxisRole.VERT:
        from ..reader import FieldData
        fd = FieldData(
            name=fd.name, values=fd.values.T, x=fd.y, y=fd.x,
            x_name=fd.y_name, y_name=fd.x_name,
            x_role=fd.y_role, y_role=fd.x_role,
            long_name=fd.long_name, units=fd.units,
            dims=tuple(reversed(fd.dims)), select=dict(fd.select),
            attrs=dict(fd.attrs),
        )

    palette = get_palette_array(source)
    cmap, norm, (vmin, vmax) = make_cmap_norm(fd, spec, palette)
    fd = prepare_field(fd, spec)   # 屏幕降采样（范围已算完，不受影响）

    if fig is None:
        fig = make_figure(spec)
    if ax is None:
        ax = fig.add_subplot(111)

    mesh = ax.pcolormesh(fd.x, fd.y, np.ma.masked_invalid(fd.values),
                         cmap=cmap, norm=norm, shading="auto",
                         rasterized=True, zorder=3)

    if spec.show_contours:
        try:
            levels = np.linspace(vmin, vmax, max(3, spec.contour_levels))
            cs = ax.contour(fd.x, fd.y, np.ma.masked_invalid(fd.values),
                            levels=levels, colors="#5b6472", linewidths=0.45,
                            alpha=0.7, zorder=5)
            if spec.contour_labels:
                ax.clabel(cs, inline=True, fontsize=max(6.0, spec.fontsize - 2.5),
                          fmt="%.4g")
        except Exception:                               # noqa: BLE001
            pass

    # 海洋学惯例：垂向默认深度向下；spec.invert_y 可反向切换
    if (fd.y_role is AxisRole.VERT) != bool(spec.invert_y):
        ax.invert_yaxis()

    if spec.show_grid:
        ax.grid(True, color=style.COLORS["grid"], linewidth=0.5, alpha=0.9, zorder=1)

    xlabel = spec.xlabel or {AxisRole.LON: "经度", AxisRole.LAT: "纬度",
                             AxisRole.TIME: "时间"}.get(fd.x_role, fd.x_name)
    ylabel = spec.ylabel or fd.y_name
    if fd.y_role is AxisRole.VERT:
        y_axis = source.axes.get(fd.y_name)
        y_units = y_axis.units if y_axis else ""
        if y_units:
            ylabel = "%s [%s]" % (fd.y_name, y_units)
    apply_labels(ax, spec, fd, xlabel, ylabel)
    style.tidy_axes(ax, grid=False, box=True)

    if spec.show_stats:
        ax.text(0.012, 0.015, stats_annotation(fd), transform=ax.transAxes,
                ha="left", va="bottom", fontsize=max(6.0, spec.fontsize - 2),
                linespacing=1.35, color=style.COLORS["fg"],
                bbox=dict(boxstyle="round,pad=0.35", fc="white",
                          ec=style.COLORS["spine"], lw=0.5, alpha=0.9), zorder=20)

    attach_colorbar(fig, ax, mesh, spec, fd.caption)
    return RenderResult(fig=fig, ax=ax, spec=spec, data=fd, mappable=mesh)
