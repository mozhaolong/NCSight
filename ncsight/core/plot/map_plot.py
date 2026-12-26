# -*- coding: utf-8 -*-
"""
经纬度地图（核心图型）
=====================
对应 Panoply 的 `PanLonLatPlot`。

两条渲染路径：
  1. PlateCarree（等距圆柱）→ 用普通 matplotlib Axes，**最快最精确**，
     因为不需要做任何投影变换。
  2. 其他投影 → 用 cartopy GeoAxes，但**必须先降采样**。
     Cartopy 对非等距圆柱投影是逐点反算的；4320x8640 的场有 3732 万点，
     直接丢进去会极慢甚至爆内存。这是实测踩过的坑。

所以：屏幕上交互预览时用降采样数据（快），导出成品时可放宽 max_cells。
"""

from __future__ import annotations

import os
import threading
from typing import Any, List, Optional

import numpy as np

from ncsight import style
from ..cache import FIELD_CACHE, make_field_cache_key
from ..detect import AxisRole
from ..grid import coarsen_field, subset_bbox
from ..overlay import (add_land_ocean_polys, add_overlays_plain,
                       add_overlays_projected, cartopy_available,
                       resolve_resolution)
from ..reader import FieldData
from .base import (PlotSpec, RenderResult, apply_labels, attach_colorbar,
                   check_cancel, compute_field_stats, format_caption,
                   get_palette_array, make_cmap_norm, make_figure,
                   prepare_field, stats_annotation)


def _add_warning(warnings: Optional[List[str]], msg: str) -> None:
    """把诊断提示写入 warnings（去重），不再静默吞掉降级/异常。"""
    if warnings is not None and msg and msg not in warnings:
        warnings.append(msg)


def _cartopy_projection(name: str, lon0: float, lat0: float, extent=None):
    """把投影名映射为 cartopy 的 CRS 对象。"""
    import cartopy.crs as ccrs

    lon0 = float(lon0 or 0.0)
    lat0 = float(lat0 or 0.0)
    table = {
        "PlateCarree": lambda: ccrs.PlateCarree(central_longitude=lon0),
        "Robinson": lambda: ccrs.Robinson(central_longitude=lon0),
        "Mollweide": lambda: ccrs.Mollweide(central_longitude=lon0),
        "EqualEarth": lambda: ccrs.EqualEarth(central_longitude=lon0),
        "Orthographic": lambda: ccrs.Orthographic(central_longitude=lon0,
                                                  central_latitude=lat0 or 30.0),
        "NorthPolarStereo": lambda: ccrs.NorthPolarStereo(central_longitude=lon0),
        "SouthPolarStereo": lambda: ccrs.SouthPolarStereo(central_longitude=lon0),
        "Mercator": lambda: ccrs.Mercator(central_longitude=lon0),
        "LambertConformal": lambda: ccrs.LambertConformal(central_longitude=lon0,
                                                          central_latitude=lat0 or 45.0,
                                                          standard_parallels=(30.0, 60.0)),
        "AlbersEqualArea": lambda: ccrs.AlbersEqualArea(central_longitude=lon0,
                                                        central_latitude=lat0 or 45.0,
                                                        standard_parallels=(29.5, 45.5)),
        "RotatedPole": lambda: ccrs.RotatedPole(pole_longitude=lon0,
                                                pole_latitude=lat0 or 39.25),
        "TransverseMercator": lambda: ccrs.TransverseMercator(central_longitude=lon0,
                                                              central_latitude=lat0),
        "UTM": lambda: ccrs.UTM(
            zone=int((lon0 + 180.0) // 6.0) % 60 + 1,
            southern_hemisphere=bool(lat0 < 0.0)),
    }
    factory = table.get(name)
    return factory() if factory else ccrs.PlateCarree()


def _is_regular(fd) -> bool:
    return (fd.x is not None and fd.y is not None
            and np.ndim(fd.x) == 1 and np.ndim(fd.y) == 1)


def _axis_is_uniform_1d(axis) -> bool:
    """判断单根坐标轴是否为长度 ≥ 2、严格单调且近似等距的一维轴。"""
    if axis is None:
        return False
    if np.ma.isMaskedArray(axis) and np.any(np.ma.getmaskarray(axis)):
        return False
    try:
        a = np.asarray(axis)
        if a.ndim != 1 or a.size < 2:
            return False
        a = a.astype("float64", copy=False)
    except (TypeError, ValueError):
        return False
    if not np.all(np.isfinite(a)):
        return False
    d = np.diff(a)
    if not (np.all(d > 0.0) or np.all(d < 0.0)):
        return False
    ad = np.abs(d)
    mean_step = float(np.mean(ad))
    if not np.isfinite(mean_step) or mean_step <= 0.0:
        return False
    rel_dev = float(np.max(np.abs(ad - mean_step)) / mean_step)
    return rel_dev < 1e-2


def _is_uniform_1d_grid(x, y) -> bool:
    """
    精准检测规则一维等距网格（imshow 快车道前置条件）。

    x/y 必须均为 1D、长度 ≥ 2、严格单调递增或递减，且相邻差分相对
    平均步长的偏差 < 1e-2（容忍 float32 经纬度网格的舍入抖动）。
    """
    return _axis_is_uniform_1d(x) and _axis_is_uniform_1d(y)


# --------------------------------------------------------------------------
# 内嵌调色板小缓存：命中场数据缓存时也避免重复从磁盘读 palette 变量
# --------------------------------------------------------------------------
_PALETTE_CACHE = {}
_PALETTE_LOCK = threading.Lock()


def _get_palette_cached(source, warnings: Optional[List[str]] = None):
    """带文件 stat 缓存的内嵌调色板读取；FieldData 源无调色板返回 None。"""
    if isinstance(source, FieldData):
        return None
    path = getattr(source, "path", None)
    if not path or str(path).lower().startswith(("http://", "https://", "dods://")):
        return get_palette_array(source)
    try:
        st = os.stat(os.path.abspath(path))
        key = (os.path.abspath(path), int(getattr(st, "st_mtime_ns", 0)),
               int(st.st_size))
    except OSError:
        return get_palette_array(source)
    with _PALETTE_LOCK:
        if key in _PALETTE_CACHE:
            return _PALETTE_CACHE[key]
    try:
        arr = get_palette_array(source)
    except Exception as exc:                            # noqa: BLE001
        _add_warning(warnings, "内嵌调色板读取失败，已忽略：%s: %s"
                     % (type(exc).__name__, exc))
        arr = None
    with _PALETTE_LOCK:
        if len(_PALETTE_CACHE) > 32:
            _PALETTE_CACHE.clear()
        _PALETTE_CACHE[key] = arr
    return arr


def _mask_cache_key(spec: PlotSpec):
    """构造与掩膜配置对应的稳定缓存键片段（含 shapefile 文件 stat）。"""
    ov = getattr(spec, "overlays", None)
    shapefile_key = None
    if spec.mask_shapefile:
        shp = str(spec.mask_shapefile)
        try:
            ap = os.path.abspath(shp)
            st = os.stat(ap)
            shapefile_key = (
                ap,
                int(getattr(st, "st_mtime_ns",
                            int(st.st_mtime * 1_000_000_000))),
                int(st.st_size),
            )
        except OSError:
            shapefile_key = (shp, 0, 0)
    return (
        bool(spec.mask_land),
        spec.mask_polygon,
        spec.mask_shapefile,
        shapefile_key,
        spec.mask_range,
        spec.quality_var,
        spec.quality_accept,
        str(getattr(ov, "resolution", "auto") if ov is not None else "auto"),
    )


def _imshow_coordinates(shape, extent, origin):
    """为 AxesImage 生成像素中心坐标 (ny, nx, 2)，兼容旧 get_coordinates 调用。"""
    ny, nx = int(shape[0]), int(shape[1])
    x = (float(extent[0]) + (np.arange(nx, dtype="float64") + 0.5)
         * (float(extent[1]) - float(extent[0])) / max(1, nx))
    if origin == "upper":
        y = (float(extent[3]) - (np.arange(ny, dtype="float64") + 0.5)
             * (float(extent[3]) - float(extent[2])) / max(1, ny))
    else:
        y = (float(extent[2]) + (np.arange(ny, dtype="float64") + 0.5)
             * (float(extent[3]) - float(extent[2])) / max(1, ny))
    xx, yy = np.meshgrid(x, y)
    return np.stack([xx, yy], axis=-1)


def _progress(progress, done: int, total: int, msg: str) -> None:
    """安全回报渲染阶段进度。"""
    if progress is not None:
        progress(int(done), int(total), msg)


def _apply_data_masks(fd, spec: PlotSpec, source=None,
                      warnings: Optional[List[str]] = None):
    """按 PlotSpec 上的掩膜配置过滤数据（陆地/多边形/阈值/质量标记）。"""
    need = (spec.mask_land or spec.mask_polygon or spec.mask_shapefile
            or spec.mask_range or spec.quality_var)
    if not need:
        return fd
    from .. import mask as _mask
    if spec.quality_var:
        if source is None:
            _add_warning(
                warnings,
                "当前为内存派生/合成场，未在渲染阶段读取质量变量 %s"
                "（请在合成/生成阶段完成质量过滤）" % spec.quality_var)
        else:
            try:
                fd = _mask.quality_mask(fd, spec.quality_var,
                                        spec.quality_accept,
                                        source=source, bbox=spec.bbox)
            except Exception as exc:                    # noqa: BLE001
                _add_warning(warnings, "质量掩膜（%s）应用失败，已跳过：%s: %s"
                             % (spec.quality_var, type(exc).__name__, exc))
    if spec.mask_land:
        try:
            res = resolve_resolution(spec.overlays.resolution, spec.bbox,
                                     warnings=warnings)
            before = fd
            fd = _mask.land_mask(fd, res)
            if fd is before:
                _add_warning(warnings,
                             "陆地掩膜未生效（可能缺少 Natural Earth 陆地底图）")
        except Exception as exc:                        # noqa: BLE001
            _add_warning(warnings, "陆地掩膜应用失败，已跳过：%s: %s"
                         % (type(exc).__name__, exc))
    if spec.mask_polygon:
        try:
            fd = _mask.polygon_mask(fd, spec.mask_polygon)
        except Exception as exc:                        # noqa: BLE001
            _add_warning(warnings, "多边形掩膜应用失败，已跳过：%s: %s"
                         % (type(exc).__name__, exc))
    if spec.mask_shapefile:
        try:
            fd = _mask.shapefile_mask(fd, spec.mask_shapefile)
        except Exception as exc:                        # noqa: BLE001
            _add_warning(warnings, "形状文件掩膜应用失败，已跳过：%s: %s"
                         % (type(exc).__name__, exc))
    if spec.mask_range:
        lo = spec.mask_range[0] if len(spec.mask_range) > 0 else None
        hi = spec.mask_range[1] if len(spec.mask_range) > 1 else None
        try:
            fd = _mask.threshold_mask(fd, lo, hi)
        except Exception as exc:                        # noqa: BLE001
            _add_warning(warnings, "阈值掩膜应用失败，已跳过：%s: %s"
                         % (type(exc).__name__, exc))
    return fd


def _masks_active(spec: PlotSpec) -> bool:
    """是否有掩膜需要读辅助变量（质量标记等）。"""
    return bool(spec.mask_land or spec.mask_polygon or spec.mask_shapefile
                or spec.mask_range or spec.quality_var)


def render(spec: PlotSpec, source,
           fig=None, ax=None, progress=None,
           on_cancel=None) -> RenderResult:
    warnings: List[str] = []
    check_cancel(on_cancel)
    total_steps = 4
    _progress(progress, 0, total_steps, "读取数据…")

    # ★ 只从磁盘读需要的那一块 ★
    # 屏幕渲染前先算「该读哪一块 + 用什么步长」。不做这一步的话，看一个
    # 30°x30° 的小区域也要先把整幅 4320x8640 读进内存（解包后约 300 MB）
    # 再裁掉 —— 既慢又吃内存，是界面卡顿与内存暴涨的主要来源。
    #
    # 开了掩膜就退回全读：掩膜要读质量标记等辅助变量，形状必须与主数据
    # 严格一致，这种地方不做冒险的优化。
    screen_limit = int(spec.screen_cells or 0)
    is_field_source = isinstance(source, FieldData)
    fd = None
    precomputed_stats = None

    if is_field_source:
        fd = source
        if spec.bbox:
            fd = subset_bbox(fd, spec.bbox)
        _progress(progress, 1, total_steps, "应用数据掩膜…")
        check_cancel(on_cancel)
        fd = _apply_data_masks(fd, spec, None, warnings=warnings)
        _progress(progress, 2, total_steps, "准备渲染数据…")
        check_cancel(on_cancel)
        # ★ 在屏幕降采样之前统计未降采样掩膜场，保证范围与全分辨率导出一致
        precomputed_stats = compute_field_stats(fd.values)
        fd = prepare_field(fd, spec)
    else:
        cache_key = None
        path = getattr(source, "path", None)
        can_cache = bool(path) and not str(path).lower().startswith(
            ("http://", "https://", "dods://"))
        if can_cache:
            try:
                cache_key = make_field_cache_key(
                    path, spec.variable, select=spec.select,
                    bbox=spec.bbox, target_cells=screen_limit,
                    mask_key=_mask_cache_key(spec))
            except Exception:                           # noqa: BLE001
                cache_key = None
        cached = None
        cached_meta = {}
        if cache_key is not None:
            cached, cached_meta = FIELD_CACHE.get_entry(cache_key)
        if cached is not None:
            fd = cached
            precomputed_stats = (cached_meta or {}).get("range_stats")
            if precomputed_stats is None:
                # 兼容无元信息旧条目：退化为从缓存场重新统计
                precomputed_stats = compute_field_stats(fd.values)
            _progress(progress, 1, total_steps,
                      "命中缓存（跳过读盘与降采样）")
            _progress(progress, 2, total_steps, "准备渲染数据…")
        else:
            window = None
            if screen_limit > 0 and not _masks_active(spec):
                try:
                    # 读入比屏幕预算细一档的窗口，再用 nanmean 块聚合，
                    # 避免纯 stride 点抽稀在稀疏云洞上制造大量假空洞。
                    read_budget = max(screen_limit * 4, screen_limit)
                    window = source.plan_read_window(
                        spec.variable, spec.bbox, read_budget)
                except Exception as exc:                # noqa: BLE001
                    _add_warning(warnings,
                                 "读取窗口规划失败，已退回整幅读取：%s: %s"
                                 % (type(exc).__name__, exc))
                    window = None
            check_cancel(on_cancel)
            fd = source.read_field(spec.variable, spec.select, window=window)
            if window is None:
                fd = subset_bbox(fd, spec.bbox)
            check_cancel(on_cancel)
            _progress(progress, 1, total_steps, "应用数据掩膜…")
            fd = _apply_data_masks(fd, spec, source, warnings=warnings)
            _progress(progress, 2, total_steps, "准备渲染数据…")
            check_cancel(on_cancel)
            # ★ 在 prepare_field 降采样之前，对未降采样的已掩膜场计算稳健统计，
            #   随缓存条目保存，确保冷启动/缓存命中/全分辨率导出范围严格一致。
            precomputed_stats = compute_field_stats(fd.values)
            # 读盘、掩膜后的屏幕预算聚合统一在此完成并写入缓存
            fd = prepare_field(fd, spec)
            # 仅在读盘/掩膜阶段无降级告警时写入缓存，避免吞掉诊断信息
            if cache_key is not None and not warnings:
                try:
                    FIELD_CACHE.put(cache_key, fd,
                                    meta={"range_stats": precomputed_stats})
                except Exception as exc:                # noqa: BLE001
                    _add_warning(warnings, "场数据缓存写入失败，已跳过：%s: %s"
                                 % (type(exc).__name__, exc))

    check_cancel(on_cancel)

    # 数据可能不在经纬网格上（比如 (time, lat) 被当成 map）— 兜底退回折线
    if not (_is_regular(fd) or fd.values.ndim == 2):
        _add_warning(warnings, "数据不在规则经纬网格上，已回退为折线图渲染")
        if is_field_source:
            raise ValueError("FieldData 源不在规则经纬网格上，无法回退为折线图")
        from . import line_plot
        return line_plot.render(spec, source, fig=fig, ax=ax)

    palette = _get_palette_cached(source, warnings)
    cmap, norm, (vmin, vmax) = make_cmap_norm(
        fd, spec, palette, warnings=warnings,
        precomputed_stats=precomputed_stats)
    # 说明：fd 已完成屏幕预算聚合（缓存项也直接是聚合后的场），无需再降采样。

    geo = fd.x_role is AxisRole.LON or fd.y_role is AxisRole.LAT
    projection = spec.projection or "PlateCarree"
    cartopy_ok = cartopy_available()
    try:
        center_shift = abs(float(spec.lon0 or 0.0)) > 1e-6
    except (TypeError, ValueError):
        center_shift = False
    # PlateCarree 且指定了非零中心经度时，必须交给 cartopy 的
    # ccrs.PlateCarree(central_longitude=lon0) 统一变换数据、陆地与海岸线，
    # 绝不能只回绕数据坐标导致海陆错位。
    use_cartopy = cartopy_ok and (projection != "PlateCarree" or center_shift)

    if use_cartopy:
        result = _render_projected(spec, source, fd, cmap, norm, vmin, vmax,
                                   projection, fig, warnings=warnings,
                                   progress=progress, on_cancel=on_cancel)
    else:
        if not cartopy_ok:
            if projection != "PlateCarree":
                _add_warning(warnings,
                             "未安装 cartopy，投影 %s 已回退为等距圆柱显示"
                             % projection)
            elif center_shift:
                _add_warning(warnings,
                             "中心经度偏移需 cartopy 支持，已保持原始经度显示")
        result = _render_plain(spec, source, fd, cmap, norm, vmin, vmax,
                               geo, fig, ax, warnings=warnings,
                               progress=progress, on_cancel=on_cancel)
    check_cancel(on_cancel)
    _progress(progress, total_steps, total_steps, "渲染完成")
    return result


# --------------------------------------------------------------------------
# 路径 1：等距圆柱 —— 普通 Axes，最快
# --------------------------------------------------------------------------
def _fmt_degree(value, _pos=None, pos_suffix: str = "E",
                neg_suffix: str = "W") -> str:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return ""
    if not np.isfinite(v):
        return ""
    if abs(v) < 1e-9:
        return "0°"
    suf = pos_suffix if v > 0 else neg_suffix
    return "%g°%s" % (abs(v), suf)


def _fmt_lon(value, pos=None) -> str:
    return _fmt_degree(value, pos, "E", "W")


def _fmt_lat(value, pos=None) -> str:
    return _fmt_degree(value, pos, "N", "S")


def _apply_degree_ticks(ax) -> None:
    """经纬度刻度改为 120°E / 60°W / 0° / 30°N / 30°S 形式。"""
    from matplotlib.ticker import FuncFormatter, MaxNLocator
    ax.xaxis.set_major_locator(MaxNLocator(nbins=7, steps=[1, 2, 2.5, 5, 10]))
    ax.yaxis.set_major_locator(MaxNLocator(nbins=5, steps=[1, 2, 2.5, 5, 10]))
    ax.xaxis.set_major_formatter(FuncFormatter(_fmt_lon))
    ax.yaxis.set_major_formatter(FuncFormatter(_fmt_lat))


def _lon_segments(fd, lon0: float, geo: bool):
    """
    返回 [(x, values), ...] 分段列表与 y。

    普通等距圆柱路径始终保留数据原始经度，不做单边回绕——中心经度偏移
    由 cartopy PlateCarree(central_longitude=lon0) 统一处理，确保数据、
    陆地填色、海岸线与刻度天然一致。
    """
    vals = np.ma.masked_invalid(fd.values)
    return [(fd.x, vals)], fd.y


def _render_plain(spec, source, fd, cmap, norm, vmin, vmax, geo, fig, ax,
                  warnings: Optional[List[str]] = None,
                  progress=None, on_cancel=None):
    check_cancel(on_cancel)
    if fig is None:
        fig = make_figure(spec)
    if ax is None:
        ax = fig.add_subplot(111)

    # 地图分层：陆地 zorder=1 位于数据下方；海洋/云洞用极淡冷灰底色；
    # 数据 NaN 透明，陆地处透出中浅灰陆地，海洋云洞透出更浅的冷灰底。
    if geo:
        if spec.overlays.land or spec.overlays.ocean:
            ax.set_facecolor(style.COLORS["ocean"])
        else:
            ax.set_facecolor(style.COLORS["bg"])
        try:
            cmap.set_bad((0.0, 0.0, 0.0, 0.0))
        except Exception:                               # noqa: BLE001
            pass

    segments = None
    y_plot = fd.y

    def _get_segments():
        nonlocal segments, y_plot
        if segments is None:
            segments, y_plot = _lon_segments(fd, spec.lon0, geo)
        return segments

    mesh = None
    # ---- PlateCarree / 普通规则 1D 等距网格：imshow 极速快车道 ----
    values_2d = np.asarray(fd.values).ndim == 2
    can_imshow = (
        values_2d and fd.x is not None and fd.y is not None
        and _is_uniform_1d_grid(fd.x, fd.y)
        and np.asarray(fd.values).shape == (
            np.asarray(fd.y).size, np.asarray(fd.x).size))
    if can_imshow:
        try:
            xs_u = np.asarray(fd.x, dtype="float64")
            ys_u = np.asarray(fd.y, dtype="float64")
            # 用 masked fill + 显式 float64 安全兼容 MaskedArray，NaN 由 Normalize 视为 bad
            vals_u = np.asarray(np.ma.filled(fd.values, np.nan),
                                dtype="float64")
            x_min, x_max = float(np.min(xs_u)), float(np.max(xs_u))
            y_min, y_max = float(np.min(ys_u)), float(np.max(ys_u))
            dx = abs(float(xs_u[-1]) - float(xs_u[0])) / float(xs_u.size - 1)
            dy = abs(float(ys_u[-1]) - float(ys_u[0])) / float(ys_u.size - 1)
            extent = [x_min - dx / 2.0, x_max + dx / 2.0,
                      y_min - dy / 2.0, y_max + dy / 2.0]
            # 经度递减时翻转列，使像素列 0 对应最西侧（extent 左边界）
            if xs_u[0] > xs_u[-1]:
                vals_u = vals_u[:, ::-1]
            # 纬度递减（VIIRS 90 -> -90）时首行对应北侧 → origin="upper"
            origin = "upper" if ys_u[0] > ys_u[-1] else "lower"
            m = ax.imshow(
                vals_u, extent=extent, origin=origin,
                cmap=cmap, norm=norm, interpolation="nearest",
                aspect="equal" if geo else "auto", zorder=3)
            # 兼容既有调用方对 pcolormesh mappable.get_coordinates() 的访问
            try:
                coords_shape = vals_u.shape
                setattr(m, "get_coordinates",
                        lambda _sh=coords_shape, _ext=extent, _org=origin:
                        _imshow_coordinates(_sh, _ext, _org))
            except Exception:                           # noqa: BLE001
                pass
            mesh = m
        except Exception as exc:                        # noqa: BLE001
            _add_warning(
                warnings,
                "规则网格 imshow 快车道绘制失败，已回退 pcolormesh：%s: %s"
                % (type(exc).__name__, exc))
            mesh = None

    check_cancel(on_cancel)
    if mesh is None:
        for xs, vs in _get_segments():
            try:
                m = ax.pcolormesh(xs, y_plot, vs, cmap=cmap, norm=norm,
                                  shading="auto", rasterized=True, zorder=3)
            except Exception as exc:                    # noqa: BLE001
                _add_warning(warnings, "等距圆柱网格绘制失败，已跳过该段：%s: %s"
                             % (type(exc).__name__, exc))
                continue
            if mesh is None:
                mesh = m

    if not geo:
        ax.set_aspect("auto")
    else:
        # 锁定等比例，消除全球图纵向拉伸
        ax.set_aspect("equal", adjustable="box")

    check_cancel(on_cancel)
    if progress is not None:
        progress(3, 4, "叠加底图与坐标刻度…")

    if spec.show_contours:
        try:
            levels = np.linspace(vmin, vmax, max(3, spec.contour_levels))
            for xs, vs in _get_segments():
                cs = ax.contour(xs, y_plot, vs, levels=levels,
                                colors="#5b6472", linewidths=0.5,
                                alpha=0.75, zorder=5)
                if spec.contour_labels:
                    ax.clabel(cs, inline=True,
                              fontsize=max(6.0, spec.fontsize - 2.5),
                              fmt="%.4g")
        except Exception as exc:                        # noqa: BLE001
            _add_warning(warnings, "等值线叠加失败，已跳过：%s: %s"
                         % (type(exc).__name__, exc))

    # 未裁切的全球图（spec.bbox is None）必须传 None，不能用数据经度
    # [0, 360] 去过滤 Natural Earth 的 [-180, 180] 线段而丢掉西半球。
    bbox_eff = list(spec.bbox) if spec.bbox is not None else None

    add_land_ocean_polys(ax, spec.overlays, src_crs=None, bbox=bbox_eff,
                         zorder=1, warnings=warnings)
    add_overlays_plain(ax, spec.overlays, bbox=bbox_eff, warnings=warnings)

    if spec.show_grid and geo:
        ax.grid(True, color=style.COLORS["grid"], linewidth=0.5,
                alpha=0.9, zorder=2)

    xlabel = spec.xlabel or ("经度" if fd.x_role is AxisRole.LON else fd.x_name.title())
    ylabel = spec.ylabel or ("纬度" if fd.y_role is AxisRole.LAT else fd.y_name.title())
    apply_labels(ax, spec, fd, xlabel, ylabel)
    style.tidy_axes(ax, grid=False, box=True)

    if geo:
        try:
            xmin = float(np.nanmin(fd.x))
            xmax = float(np.nanmax(fd.x))
            ax.set_xlim(xmin, xmax)
            ax.set_ylim(float(np.nanmin(fd.y)), float(np.nanmax(fd.y)))
        except Exception as exc:                        # noqa: BLE001
            _add_warning(warnings, "地图范围设置失败，已使用自动范围：%s: %s"
                         % (type(exc).__name__, exc))
        _apply_degree_ticks(ax)
        ax.set_aspect("equal", adjustable="box")

    if spec.show_stats:
        ax.text(0.012, 0.985, stats_annotation(fd), transform=ax.transAxes,
                ha="left", va="top", fontsize=max(6.0, spec.fontsize - 2),
                color=style.COLORS["fg"], linespacing=1.35,
                bbox=dict(boxstyle="round,pad=0.35", fc="white", ec=style.COLORS["spine"],
                          lw=0.5, alpha=0.88), zorder=20)

    if mesh is None:
        # 极端情况下所有分段都失败时给一个空网格占位，避免色标空引用崩溃
        mesh = ax.pcolormesh([0.0, 1.0], [0.0, 1.0], np.ma.masked_all((1, 1)),
                             cmap=cmap, norm=norm, shading="auto", zorder=3)
    attach_colorbar(fig, ax, mesh, spec, fd.caption)
    return RenderResult(fig=fig, ax=ax, spec=spec, data=fd, mappable=mesh,
                        warnings=list(warnings or []))


# --------------------------------------------------------------------------
# 路径 2：投影地图 —— cartopy，必须降采样
# --------------------------------------------------------------------------
def _render_projected(spec, source, fd, cmap, norm, vmin, vmax, projection,
                      fig, warnings: Optional[List[str]] = None,
                      progress=None, on_cancel=None):
    import cartopy.crs as ccrs

    check_cancel(on_cancel)
    # 投影前用 nanmean 块聚合替代纯 stride，显著提高稀疏云场有效像元保留率
    fd = coarsen_field(fd, max_cells=spec.max_cells, method="nanmean")
    check_cancel(on_cancel)
    if fig is None:
        fig = style.new_figure(figsize=tuple(spec.figsize) if spec.figsize
                               else style.figure_preset(spec.preset),
                               dpi=spec.dpi)

    extent = None
    if spec.bbox:
        extent = [spec.bbox[0], spec.bbox[1], spec.bbox[2], spec.bbox[3]]
    elif fd.x_role is AxisRole.LON and fd.y_role is AxisRole.LAT:
        extent = [float(np.nanmin(fd.x)), float(np.nanmax(fd.x)),
                  float(np.nanmin(fd.y)), float(np.nanmax(fd.y))]

    crs = _cartopy_projection(projection, spec.lon0, spec.lat0, extent)
    ax = fig.add_subplot(111, projection=crs)
    if spec.overlays.land or spec.overlays.ocean:
        try:
            ax.set_facecolor(style.COLORS["ocean"])
        except Exception:                               # noqa: BLE001
            pass
    try:
        cmap.set_bad((0.0, 0.0, 0.0, 0.0))
    except Exception:                                   # noqa: BLE001
        pass

    src_crs = ccrs.PlateCarree()
    x_plot, y_plot, v_plot = fd.x, fd.y, np.ma.masked_invalid(fd.values)
    # 避免网格边界恰好落在 ±180° 时触发 cartopy/shapely GeometryCollection 异常
    try:
        mesh = ax.pcolormesh(x_plot, y_plot, v_plot,
                             transform=src_crs, cmap=cmap, norm=norm,
                             shading="auto", rasterized=True, zorder=3)
    except TypeError as exc:
        _add_warning(warnings,
                     "投影网格在 ±180° 边界异常，已裁剪经度到 ±179.99 后重试：%s"
                     % exc)
        if np.ndim(x_plot) == 1 and x_plot.size >= 2:
            x_safe = np.clip(np.asarray(x_plot, dtype="float64"), -179.99, 179.99)
        else:
            x_safe = x_plot
        mesh = ax.pcolormesh(x_safe, y_plot, v_plot,
                             transform=src_crs, cmap=cmap, norm=norm,
                             shading="auto", rasterized=True, zorder=3)

    check_cancel(on_cancel)
    if progress is not None:
        progress(3, 4, "叠加底图与坐标刻度…")
    if spec.show_contours:
        try:
            levels = np.linspace(vmin, vmax, max(3, spec.contour_levels))
            cs = ax.contour(x_plot, y_plot, v_plot,
                            levels=levels, colors="#5b6472",
                            linewidths=0.5, alpha=0.75,
                            transform=src_crs, zorder=5)
            if spec.contour_labels:
                ax.clabel(cs, inline=True, fontsize=max(6.0, spec.fontsize - 2.5),
                          fmt="%.4g")
        except Exception as exc:                        # noqa: BLE001
            _add_warning(warnings, "投影图等值线叠加失败，已跳过：%s: %s"
                         % (type(exc).__name__, exc))

    if extent and (spec.bbox or projection in ("TransverseMercator", "UTM",
                                                "RotatedPole", "LambertConformal",
                                                "AlbersEqualArea", "Mercator")):
        try:
            ax.set_extent(extent, crs=src_crs)
        except Exception as exc:                        # noqa: BLE001
            _add_warning(warnings, "投影图范围设置失败，已使用默认范围：%s: %s"
                         % (type(exc).__name__, exc))
    elif projection in ("NorthPolarStereo", "SouthPolarStereo"):
        try:
            ax.set_extent([-180, 180, 45, 90] if "North" in projection
                          else [-180, 180, -90, -45], crs=src_crs)
        except Exception as exc:                        # noqa: BLE001
            _add_warning(warnings, "极区投影范围设置失败：%s: %s"
                         % (type(exc).__name__, exc))

    # 用 pyshp 折线/多边形集合绘制陆地/海洋与底图，避免在渲染线程创建 pyproj CRS。
    # 未裁切的全球图（spec.bbox is None）必须传 None：0..360 经度场若按
    # [0, 360] 过滤 Natural Earth [-180, 180] 线段会裁掉整个西半球底图。
    bbox_eff = list(spec.bbox) if spec.bbox is not None else None
    try:
        add_land_ocean_polys(ax, spec.overlays, src_crs=src_crs,
                             bbox=bbox_eff, zorder=1, warnings=warnings)
        add_overlays_projected(ax, spec.overlays, src_crs, bbox=bbox_eff,
                               warnings=warnings)
    except Exception as exc:                            # noqa: BLE001
        _add_warning(warnings, "底图叠加失败，已跳过：%s: %s"
                     % (type(exc).__name__, exc))

    if spec.show_grid:
        try:
            gl = ax.gridlines(draw_labels=spec.grid_labels, linewidth=0.4,
                              color=style.COLORS["grid"], alpha=0.85,
                              xlocs=None, ylocs=None)
            if spec.grid_labels:
                gl.top_labels = False
                gl.right_labels = False
                gl.xlabel_style = {"size": max(6.0, spec.fontsize - 2),
                                   "color": style.COLORS["fg_muted"]}
                gl.ylabel_style = {"size": max(6.0, spec.fontsize - 2),
                                   "color": style.COLORS["fg_muted"]}
        except Exception as exc:                        # noqa: BLE001
            _add_warning(warnings, "经纬网格线绘制失败，已跳过：%s: %s"
                         % (type(exc).__name__, exc))

    ax.set_title(spec.title or format_caption(fd), loc="left")
    if spec.subtitle:
        ax.text(0.0, 1.02, spec.subtitle, transform=ax.transAxes,
                ha="left", va="bottom", fontsize=max(6.5, spec.fontsize - 1.5),
                color=style.COLORS["fg_muted"])

    if spec.show_stats:
        ax.text(0.012, 0.985, stats_annotation(fd), transform=ax.transAxes,
                ha="left", va="top", fontsize=max(6.0, spec.fontsize - 2),
                color=style.COLORS["fg"], linespacing=1.35,
                bbox=dict(boxstyle="round,pad=0.35", fc="white", ec=style.COLORS["spine"],
                          lw=0.5, alpha=0.88), zorder=20)

    # ★ 必须显式持有数据网格的引用 ★
    # 之前这里写的是 `mappable = ax.collections[-1]`，靠「最后一个 collection 就是
    # 数据」这个假设 —— 一旦底图叠加也用 add_collection 画（比如海岸线集合），
    # 最后一个 collection 就变成海岸线了，色标会按海岸线的 0~1 归一化上色，
    # 表现为「色标范围变成 0.0–1.0」这种极隐蔽的错误。
    attach_colorbar(fig, ax, mesh, spec, fd.caption)
    return RenderResult(fig=fig, ax=ax, spec=spec, data=fd, mappable=mesh,
                        warnings=list(warnings or []))


# --------------------------------------------------------------------------
# 矢量场叠加（供 map / vector 共用）
# --------------------------------------------------------------------------
def overlay_vectors(ax, source, spec: PlotSpec, u_fd, v_fd,
                    transform=None) -> Any:
    """在已有轴上叠加风/流矢量。"""
    ny, nx = u_fd.values.shape
    step = max(1, int(spec.vector_step))
    u = u_fd.values[::step, ::step]
    v = v_fd.values[::step, ::step]
    scale = spec.vector_units_scale or 1.0
    u = u * scale
    v = v * scale

    # 曲线网格时坐标本身就是二维的，不能对 2D 数组再做 meshgrid（会内存爆炸）
    if np.ndim(u_fd.x) == 2 and np.ndim(u_fd.y) == 2:
        X = np.asarray(u_fd.x)[::step, ::step]
        Y = np.asarray(u_fd.y)[::step, ::step]
    else:
        X, Y = np.meshgrid(np.asarray(u_fd.x), np.asarray(u_fd.y))
        X, Y = X[::step, ::step], Y[::step, ::step]

    kw = dict(color=spec.vector_color, linewidth=spec.vector_width,
              zorder=8, pivot="tail")
    if transform is not None:
        kw["transform"] = transform
    if spec.vector_scale:
        kw["scale"] = spec.vector_scale
    else:
        kw["scale_units"] = "xy"
        kw["scale"] = None
    q = ax.quiver(X, Y, u, v, **kw)
    return q
