# -*- coding: utf-8 -*-
"""
栅格化 / 降采样 / 区域裁切
==========================
对应 Panoply 的 `NcGridder*` 系列。

这里包含一个**非常重要的工程约束**：
    Cartopy 对非等距圆柱投影是「逐点反算」的。一个 4320x8640 的场有
    3732 万个格点，直接丢给 pcolormesh + transform 会极慢甚至内存爆掉。
    Panoply 是自己实现重采样所以不卡；用 Cartopy 时必须先降采样。
    实测：降采样到百万级以内后，Robinson / 正射等投影可以秒出。
"""

from __future__ import annotations

from typing import Dict, Optional, Sequence, Tuple

import numpy as np

from .reader import FieldData

# 单次交给投影引擎的最大格点数（经验值，可按机器性能调整）
MAX_PROJECT_CELLS = 1_500_000


def coarsen_array(arr: np.ndarray, max_cells: int = MAX_PROJECT_CELLS) -> np.ndarray:
    """按 2 的幂次步长抽样，直到格点数不超过 max_cells。"""
    out = arr
    while out.ndim >= 2 and out.shape[0] * out.shape[1] > max_cells:
        out = out[::2, ::2]
    return out


def coarsen_axis(axis: np.ndarray, n_target: int) -> np.ndarray:
    if axis is None or axis.size <= n_target:
        return axis
    step = max(1, axis.size // n_target)
    return axis[::step]


def coarsen_field(fd: FieldData, max_cells: int = MAX_PROJECT_CELLS) -> FieldData:
    """对二维场做整体降采样，x/y 同步抽样。"""
    ny, nx = fd.values.shape
    if ny * nx <= max_cells:
        return fd
    vals = coarsen_array(fd.values, max_cells)
    ty, tx = vals.shape
    x = coarsen_axis(fd.x, tx) if fd.x is not None else None
    y = coarsen_axis(fd.y, ty) if fd.y is not None else None
    # 保证长度严格对齐（避免 pcolormesh 维度不匹配）
    if x is not None and x.size != tx:
        x = np.linspace(fd.x[0], fd.x[-1], tx)
    if y is not None and y.size != ty:
        y = np.linspace(fd.y[0], fd.y[-1], ty)
    return FieldData(
        name=fd.name, values=vals, x=x, y=y,
        x_name=fd.x_name, y_name=fd.y_name,
        x_role=fd.x_role, y_role=fd.y_role,
        long_name=fd.long_name, units=fd.units,
        dims=fd.dims, select=dict(fd.select), attrs=dict(fd.attrs),
    )


def _index_range(axis: np.ndarray, lo: float, hi: float) -> Tuple[int, int, int]:
    """返回 (start, stop, step)，step 为 ±1，自动适配递减轴。"""
    a = np.asarray(axis, dtype="float64")
    if a.size < 2:
        return 0, a.size, 1
    desc = a[0] > a[-1]
    if desc:
        lo, hi = max(lo, hi), min(lo, hi)
        idx = np.where((a <= lo) & (a >= hi))[0]
    else:
        idx = np.where((a >= lo) & (a <= hi))[0]
    if idx.size == 0:
        return 0, 0, 1
    return int(idx[0]), int(idx[-1]) + 1, 1


def subset_bbox(fd: FieldData,
                bbox: Optional[Sequence[float]]) -> FieldData:
    """
    按 [lon_min, lon_max, lat_min, lat_max] 裁切。

    对 lat/lon 型二维场，自动按角色判断哪根轴是经度；对普通 XY 场，
    则按 x→[0],[1] y→[2],[3] 解释。支持递减轴（如 VIIRS 的 lat 从北到南）。
    """
    if not bbox or len(bbox) != 4:
        return fd
    b0, b1, b2, b3 = [float(v) for v in bbox]

    import numpy as np
    from .detect import AxisRole

    x_is_lon = fd.x_role is AxisRole.LON
    y_is_lon = fd.y_role is AxisRole.LON

    if x_is_lon or y_is_lon:
        lon_axis = fd.x if x_is_lon else fd.y
        lat_axis = fd.y if x_is_lon else fd.x
        lon_lo, lon_hi = b0, b1
        lat_lo, lat_hi = b2, b3
    else:
        lon_axis, lat_axis = fd.x, fd.y
        lon_lo, lon_hi, lat_lo, lat_hi = b0, b1, b2, b3

    if lon_axis is None or lat_axis is None:
        return fd
    if lon_axis.ndim != 1 or lat_axis.ndim != 1:
        return fd        # 曲线网格暂不支持按 bbox 裁切

    # 处理跨 180° 经线的情况
    lon_axis_v = np.asarray(lon_axis, dtype="float64")
    if lon_hi < lon_lo:
        m = (lon_axis_v >= lon_lo) | (lon_axis_v <= lon_hi)
        li = np.where(m)[0]
        if li.size == 0:
            return fd
        l_start, l_stop = int(li[0]), int(li[-1]) + 1
    else:
        l_start, l_stop, _ = _index_range(lon_axis_v, lon_lo, lon_hi)

    a_start, a_stop, _ = _index_range(np.asarray(lat_axis, dtype="float64"),
                                      lat_lo, lat_hi)
    if l_stop <= l_start or a_stop <= a_start:
        return fd

    if x_is_lon:
        vals = fd.values[a_start:a_stop, l_start:l_stop]
        x = fd.x[l_start:l_stop]
        y = fd.y[a_start:a_stop]
    else:
        vals = fd.values[a_start:a_stop, l_start:l_stop]
        x = fd.x[l_start:l_stop]
        y = fd.y[a_start:a_stop]

    if vals.size == 0:
        return fd
    return FieldData(
        name=fd.name, values=vals, x=x, y=y,
        x_name=fd.x_name, y_name=fd.y_name,
        x_role=fd.x_role, y_role=fd.y_role,
        long_name=fd.long_name, units=fd.units,
        dims=fd.dims, select=dict(fd.select), attrs=dict(fd.attrs),
    )


def resample_regular(fd: FieldData, nx: int, ny: int,
                     method: str = "linear") -> FieldData:
    """
    把（可能是曲线网格的）场重采样到 nx×ny 的规则网格。
    使用 scipy.interpolate.griddata，适合中等规模；超大网格请改用 pyresample。
    """
    from scipy.interpolate import griddata

    X, Y = fd.x, fd.y
    if X.ndim == 1 and Y.ndim == 1:
        return fd
    pts = np.column_stack([X.ravel(), Y.ravel()])
    vals = fd.values.ravel()
    ok = np.isfinite(vals)
    xi = np.linspace(np.nanmin(X), np.nanmax(X), nx)
    yi = np.linspace(np.nanmin(Y), np.nanmax(Y), ny)
    XI, YI = np.meshgrid(xi, yi)
    zi = griddata(pts[ok], vals[ok], (XI, YI), method=method)
    return FieldData(
        name=fd.name, values=zi, x=xi, y=yi,
        x_name=fd.x_name, y_name=fd.y_name,
        x_role=fd.x_role, y_role=fd.y_role,
        long_name=fd.long_name, units=fd.units,
        dims=fd.dims, select=dict(fd.select), attrs=dict(fd.attrs),
    )


def apply_mask(fd: FieldData, mask: np.ndarray) -> FieldData:
    """把布尔掩膜（True = 需要保留）作用到场值上。"""
    m = np.asarray(mask, dtype=bool)
    if m.shape != fd.values.shape:
        return fd
    vals = np.where(m, fd.values, np.nan)
    return FieldData(
        name=fd.name, values=vals, x=fd.x, y=fd.y,
        x_name=fd.x_name, y_name=fd.y_name,
        x_role=fd.x_role, y_role=fd.y_role,
        long_name=fd.long_name, units=fd.units,
        dims=fd.dims, select=dict(fd.select), attrs=dict(fd.attrs),
    )
