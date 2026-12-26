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

import math
from typing import Optional, Sequence, Tuple

import numpy as np

from .reader import FieldData

# 单次交给投影引擎的最大格点数（经验值，可按机器性能调整）
MAX_PROJECT_CELLS = 1_500_000


def coarsen_strides(ny: int, nx: int, max_cells: int) -> Tuple[int, int]:
    """
    算出一对行列抽样步长，使抽样后的格点数**尽量贴近但不超出** max_cells。

    为什么不沿用「反复折半」的老做法：那是按 2 的幂次跳，
    目标 50 万格点时 3732 万会被一路折到 14.6 万（差 3.4 倍），
    白白丢掉细节。按步长算可以得到 46 万，同样快但清楚得多。
    """
    if max_cells <= 0 or ny * nx <= max_cells:
        return 1, 1

    s = max(1, int(math.ceil(math.sqrt((ny * nx) / float(max_cells)))))
    limit = max(1, max(ny, nx))
    while s <= limit:
        cy = (ny + s - 1) // s
        cx = (nx + s - 1) // s
        if cy * cx <= max_cells:
            return s, s
        s += 1
    return s, s


def coarsen_array(arr: np.ndarray, max_cells: int = MAX_PROJECT_CELLS) -> np.ndarray:
    """按算出的步长抽样，直到格点数不超过 max_cells。"""
    if arr.ndim < 2:
        return arr
    sy, sx = coarsen_strides(arr.shape[0], arr.shape[1], max_cells)
    if (sy, sx) == (1, 1):
        return arr
    return arr[::sy, ::sx]


def coarsen_axis(axis: np.ndarray, n_target: int) -> np.ndarray:
    """按目标长度对一维坐标抽样（保留首元素，末尾可能少一格）。"""
    if axis is None or axis.size <= n_target or n_target <= 0:
        return axis
    step = max(1, int(math.ceil(axis.size / float(n_target))))
    return axis[::step]


def _block_axis_mean(axis: np.ndarray, step: int, n_out: int) -> np.ndarray:
    """按分块对一维坐标取均值（用于 nanmean 降采样后的坐标）。"""
    a = np.asarray(axis, dtype="float64").ravel()
    if a.size == 0 or n_out <= 0:
        return a
    edges = np.minimum(np.arange(n_out + 1, dtype="int64") * step, a.size)
    cs = np.concatenate(([0.0], np.cumsum(a)))
    counts = np.maximum(1, np.diff(edges))
    return (cs[edges[1:]] - cs[edges[:-1]]) / counts


def _block_mean_2d(arr: np.ndarray, sy: int, sx: int,
                   cy: int, cx: int) -> np.ndarray:
    """对二维坐标数组做分块均值，输出形状 (cy, cx)。"""
    a = np.asarray(arr, dtype="float64")
    ny, nx = a.shape
    out = np.empty((cy, cx), dtype="float64")
    chunk = 64
    pad_w = cx * sx - nx
    for r0 in range(0, cy, chunk):
        r1 = min(cy, r0 + chunk)
        y0, y1 = r0 * sy, min(r1 * sy, ny)
        block = a[y0:y1, :]
        pad_h = (r1 - r0) * sy - block.shape[0]
        if pad_h or pad_w:
            block = np.pad(block, ((0, pad_h), (0, pad_w)),
                           mode="constant", constant_values=np.nan)
        b = block.reshape(r1 - r0, sy, cx, sx)
        valid = np.isfinite(b)
        cnt = valid.sum(axis=(1, 3))
        total = np.where(valid, b, 0.0).sum(axis=(1, 3), dtype=np.float64)
        with np.errstate(invalid="ignore", divide="ignore"):
            out[r0:r1] = np.where(cnt > 0, total / cnt, np.nan)
    return out


def coarsen_nanmean(fd: FieldData, max_cells: int) -> FieldData:
    """
    对超出 max_cells 的二维场做分块 ``nanmean`` 聚合（向量化 + 行分块控制内存）。

    相比 ``[::sy, ::sx]`` 点抽稀，稀疏带云场（如 VIIRS SST）中只要块内
    存在有效像元就能保留，显著提高有效像元覆盖率；无有效数据的块保持 NaN。
    """
    if fd.values.ndim < 2 or max_cells <= 0:
        return fd
    ny, nx = fd.values.shape[:2]
    if ny * nx <= max_cells:
        return fd
    sy, sx = coarsen_strides(ny, nx, max_cells)
    if (sy, sx) == (1, 1):
        return fd

    vals = np.ma.filled(np.ma.asarray(fd.values, dtype="float64"), np.nan)
    if vals.ndim != 2:
        vals = np.asarray(vals, dtype="float64")
    cy = (ny + sy - 1) // sy
    cx = (nx + sx - 1) // sx
    out = np.empty((cy, cx), dtype="float64")
    pad_w = cx * sx - nx
    # 按输出行分块处理，避免给 4320×8640 大场一次性复制多份数组
    chunk = 64
    for r0 in range(0, cy, chunk):
        r1 = min(cy, r0 + chunk)
        y0, y1 = r0 * sy, min(r1 * sy, ny)
        block = vals[y0:y1, :]
        pad_h = (r1 - r0) * sy - block.shape[0]
        if pad_h or pad_w:
            block = np.pad(block, ((0, pad_h), (0, pad_w)),
                           mode="constant", constant_values=np.nan)
        b = block.reshape(r1 - r0, sy, cx, sx)
        valid = np.isfinite(b)
        cnt = valid.sum(axis=(1, 3))
        total = np.where(valid, b, 0.0).sum(axis=(1, 3), dtype=np.float64)
        with np.errstate(invalid="ignore", divide="ignore"):
            out[r0:r1] = np.where(cnt > 0, total / cnt, np.nan)

    x, y = fd.x, fd.y
    if x is not None:
        if np.ndim(x) == 1 and np.asarray(x).size == nx:
            x = _block_axis_mean(x, sx, cx)
        elif np.ndim(x) == 2 and np.asarray(x).shape == (ny, nx):
            x = _block_mean_2d(x, sy, sx, cy, cx)
    if y is not None:
        if np.ndim(y) == 1 and np.asarray(y).size == ny:
            y = _block_axis_mean(y, sy, cy)
        elif np.ndim(y) == 2 and np.asarray(y).shape == (ny, nx):
            y = _block_mean_2d(y, sy, sx, cy, cx)

    return FieldData(
        name=fd.name, values=out, x=x, y=y,
        x_name=fd.x_name, y_name=fd.y_name,
        x_role=fd.x_role, y_role=fd.y_role,
        long_name=fd.long_name, units=fd.units,
        dims=fd.dims, select=dict(fd.select), attrs=dict(fd.attrs),
    )


def coarsen_field(fd: FieldData, max_cells: int = MAX_PROJECT_CELLS,
                  method: str = "stride") -> FieldData:
    """
    对二维场做整体降采样。

    method="stride"   保留原有同步长点抽稀（向后兼容）；
    method="nanmean"  分块 nanmean 聚合，地图预览/大网格优先使用，
                      稀疏云场有效像元保留率显著更高。
    """
    if (method or "stride").lower() == "nanmean":
        return coarsen_nanmean(fd, max_cells)
    ny, nx = fd.values.shape
    if max_cells <= 0 or ny * nx <= max_cells:
        return fd

    sy, sx = coarsen_strides(ny, nx, max_cells)
    if (sy, sx) == (1, 1):
        return fd

    vals = fd.values[::sy, ::sx]
    x = fd.x[::sx] if fd.x is not None and fd.x.ndim == 1 else fd.x
    y = fd.y[::sy] if fd.y is not None and fd.y.ndim == 1 else fd.y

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

    # 处理跨 180° 经线的情况（lon_hi < lon_lo）
    lon_axis_v = np.asarray(lon_axis, dtype="float64")
    lon_wrap = None
    if lon_hi < lon_lo:
        hi_idx = np.where(lon_axis_v >= lon_lo)[0]
        lo_idx = np.where(lon_axis_v <= lon_hi)[0]
        if hi_idx.size == 0 and lo_idx.size == 0:
            return fd
        lon_wrap = np.concatenate([hi_idx, lo_idx])
    else:
        l_start, l_stop, _ = _index_range(lon_axis_v, lon_lo, lon_hi)

    a_start, a_stop, _ = _index_range(np.asarray(lat_axis, dtype="float64"),
                                      lat_lo, lat_hi)
    if (lon_wrap is None and l_stop <= l_start) or a_stop <= a_start:
        return fd

    if x_is_lon or not y_is_lon:
        # 常规 (lat, lon) 或 XY
        if lon_wrap is not None:
            vals = fd.values[a_start:a_stop, :][:, lon_wrap]
            x = fd.x[lon_wrap]
        else:
            vals = fd.values[a_start:a_stop, l_start:l_stop]
            x = fd.x[l_start:l_stop]
        y = fd.y[a_start:a_stop]
    else:
        # 转置 (lon, lat)：y 是经度，x 是纬度
        if lon_wrap is not None:
            vals = fd.values[lon_wrap, :][:, a_start:a_stop]
            y = fd.y[lon_wrap]
        else:
            vals = fd.values[l_start:l_stop, a_start:a_stop]
            y = fd.y[l_start:l_stop]
        x = fd.x[a_start:a_stop]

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
