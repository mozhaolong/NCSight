# -*- coding: utf-8 -*-
"""
底图叠加（海岸线 / 国界 / 自定义 Shapefile）
==========================================
对应 Panoply 的 `gov.nasa.giss.map.overlay`（MWDB-II 海岸线）与 `.map.shapefile`。

Panoply 内置 MWDB-II 数据；我们用 Natural Earth（更新、更准），
由 cartopy 提供。底图数据首次使用需要联网下载，之后会缓存在
`~/.local/share/cartopy/`，可整体打包进软件实现离线运行。

本模块对「没装 cartopy」「底图缺失且无网络」都做了降级，不会让绘图崩掉。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import List, Optional, Tuple

import numpy as np

#: Natural Earth 图层名 → 中文说明
FEATURE_CATALOG: List[Tuple[str, str]] = [
    ("coastline", "海岸线"),
    ("land", "陆地"),
    ("ocean", "海洋"),
    ("borders", "国界"),
    ("lakes", "湖泊"),
    ("rivers", "河流"),
    ("states", "美国州界"),
]

RESOLUTIONS = [("110m", "低精度 · 快"), ("50m", "中精度"), ("10m", "高精度 · 慢")]


@dataclass
class OverlaySpec:
    coastline: bool = True
    borders: bool = False
    lakes: bool = False
    rivers: bool = False
    land: bool = True
    ocean: bool = False
    resolution: str = "auto"
    line_color: str = "#3f3f46"
    line_width: float = 0.45
    shapefile: Optional[str] = None          # 自定义边界文件
    shapefile_color: str = "#b45309"
    shapefile_width: float = 0.8

    def flags(self) -> List[str]:
        """返回所有被打开的图层名（GUI 与批量处理用）。"""
        out = []
        for k in ("coastline", "borders", "lakes", "rivers", "land", "ocean"):
            if getattr(self, k, False):
                out.append(k)
        if self.shapefile:
            out.append("shapefile")
        return out


def cartopy_available() -> bool:
    try:
        import cartopy  # noqa: F401
        return True
    except Exception:                                   # noqa: BLE001
        return False


def _cache_dir() -> str:
    """优先使用运行时配置的 cartopy 底图目录（兼容打包版离线底图）。"""
    try:
        import cartopy
        for key in ("pre_existing_data_dir", "data_dir"):
            val = cartopy.config.get(key)
            if val and val != "." and os.path.isdir(os.path.join(val, "shapefiles")):
                return str(val)
    except Exception:                                   # noqa: BLE001
        pass
    return os.path.join(os.path.expanduser("~"), ".local", "share", "cartopy")


def cached_shapefiles() -> List[str]:
    """列出本机已缓存的 Natural Earth 图层（用于判断能否离线运行）。"""
    root = os.path.join(_cache_dir(), "shapefiles", "natural_earth")
    out: List[str] = []
    for dirpath, _dirnames, filenames in os.walk(root):
        for fn in filenames:
            if fn.endswith(".shp"):
                out.append(os.path.join(dirpath, fn))
    return sorted(out)


def has_offline_basemap(resolution: str = "110m") -> bool:
    for p in cached_shapefiles():
        if "ne_%s_" % resolution in os.path.basename(p):
            return True
    return False


def _warn(warnings: Optional[List[str]], msg: str) -> None:
    """把诊断提示写入 warnings（去重），不静默吞掉降级信息。"""
    if warnings is not None and msg and msg not in warnings:
        warnings.append(msg)


def resolve_resolution(resolution: str, bbox_or_extent=None,
                       warnings: Optional[List[str]] = None) -> str:
    """
    自适应选择 Natural Earth 底图精度：

    * 显式传入 "110m" / "50m" / "10m" 时保持兼容；
    * "auto"（默认）按视野最大经纬度跨度选择：
      跨度 > 90° → 110m，25° < 跨度 ≤ 90° → 50m，≤ 25° → 10m；
    * 若本地离线缓存缺少目标精度，平滑降级到可用的较低精度并写入 warning。
    """
    req = str(resolution or "auto").strip().lower()
    valid = ("110m", "50m", "10m")
    if req in valid:
        chosen = req
    else:
        # 解析 bbox / extent 的跨度
        span = 360.0
        try:
            if bbox_or_extent is not None and len(bbox_or_extent) == 4:
                b0, b1 = float(bbox_or_extent[0]), float(bbox_or_extent[1])
                b2, b3 = float(bbox_or_extent[2]), float(bbox_or_extent[3])
                lon_span = (b1 + 360.0 - b0) if b1 < b0 else abs(b1 - b0)
                lat_span = abs(b3 - b2)
                span = max(lon_span, lat_span)
        except Exception:                               # noqa: BLE001
            span = 360.0
        if span > 90.0:
            chosen = "110m"
        elif span > 25.0:
            chosen = "50m"
        else:
            chosen = "10m"

    # 本地离线缓存缺少高精度文件时，按 10m → 50m → 110m 降级
    if chosen in ("50m", "10m") and not has_offline_basemap(chosen):
        order = ["110m", "50m", "10m"]
        lower = [r for r in order if order.index(r) < order.index(chosen)]
        fallback = None
        for r in reversed(lower):
            if has_offline_basemap(r):
                fallback = r
                break
        if fallback and fallback != chosen:
            _warn(warnings,
                  "本地离线底图缺少 %s 精度，已自动降级为 %s" % (chosen, fallback))
            chosen = fallback
    return chosen


# --------------------------------------------------------------------------
# 给 cartopy 的 GeoAxes 叠加
# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
# 图层读取与缓存
# --------------------------------------------------------------------------
_plain_cache = {}

#: 视野裁剪 + 抽稀的结果缓存（键里带 bbox 与容差）
_clip_cache = {}

#: 超过这个顶点数就不交给 shapely 抽稀 —— Douglas-Peucker 是递归实现，
#: 几何体太大时 GEOS 可能把 C 栈用穿，那是段错误级别的硬崩溃
#: （进程直接消失、连 traceback 都没有，在打包环境里尤其难查）。
_SHAPELY_MAX_POINTS = 200_000


def read_shapefile_parts(path: str) -> list:
    """
    读一个 shapefile 的折线/多边形顶点，返回 [(N,2) 坐标数组]。

    ★ 为什么不用 cartopy 的 `shapereader.Reader` ★
    它在 `__init__` 里会为每个 shp 创建一个 `pyproj.CRS`（从 WKT 解析）。
    而 **PROJ 的全局状态不是线程安全的** —— 渲染跑在工作线程里，
    如果这个「首次创建 CRS」撞上主线程也在用 PROJ，就会直接
    `access violation` 闪退。实测抓到的栈：

        pyproj/crs/crs.py:350 in __init__
        ← cartopy/io/shapereader.py:145 in __init__
        ← ncsight/core/overlay.py in add_overlays_plain   （渲染工作线程）
        主线程当时正在跑 Qt 事件循环

    我们画海岸线只需要**坐标本身**，根本用不到 CRS。
    pyshp（`shapefile`）是纯 Python、不碰 PROJ，从根上避免这个问题。
    （pyshp 是 cartopy 的依赖，装机必有；万一没有再退回 cartopy。）
    """
    try:
        import shapefile as pyshp
    except Exception:                                   # noqa: BLE001
        return _read_parts_via_cartopy(path)

    out = []
    try:
        reader = pyshp.Reader(path)
        try:
            for shp in reader.iterShapes():
                pts = getattr(shp, "points", None)
                if not pts:
                    continue
                parts = list(shp.parts) + [len(pts)]
                for k in range(len(parts) - 1):
                    seg = pts[parts[k]:parts[k + 1]]
                    if len(seg) > 1:
                        out.append(np.asarray(seg, dtype="float64"))
        finally:
            try:
                reader.close()
            except Exception:                           # noqa: BLE001
                pass
    except Exception:                                   # noqa: BLE001
        return _read_parts_via_cartopy(path)
    return out


def _read_parts_via_cartopy(path: str) -> list:
    """兜底路径：pyshp 不可用时才走，注意它有上面说的线程安全问题。"""
    out = []
    try:
        from cartopy.io import shapereader
        for geom in shapereader.Reader(path).geometries():
            for part in (geom.geoms if hasattr(geom, "geoms") else [geom]):
                try:
                    xs, ys = part.xy
                except Exception:                       # noqa: BLE001
                    continue
                if len(xs) > 1:
                    out.append(np.column_stack([np.asarray(xs),
                                                np.asarray(ys)]))
    except Exception:                                   # noqa: BLE001
        pass
    return out


def natural_earth_segments(resolution: str, category: str, name: str):
    """
    读一个 Natural Earth 图层，缓存成 [(N,2) 坐标数组]。

    两种渲染路径共用同一份缓存：等距圆柱走 `add_overlays_plain`，
    投影图走 `add_overlays_projected`。避免重复读 shapefile。

    `natural_earth()` 只负责「把数据文件找出来」（必要时下载），
    **不创建 CRS**，是安全的；真正的读取交给 pyshp。
    """
    key = (resolution, category, name)
    segs = _plain_cache.get(key)
    if segs is not None:
        return segs

    segs = []
    try:
        from cartopy.io import shapereader
        shp = shapereader.natural_earth(resolution=resolution,
                                        category=category, name=name)
        segs = read_shapefile_parts(shp)
    except Exception:                                   # noqa: BLE001
        segs = []
    _plain_cache[key] = segs
    return segs


# --------------------------------------------------------------------------
# 视野裁剪与抽稀
# --------------------------------------------------------------------------
def simplify_polyline(pts: np.ndarray, tol: float) -> np.ndarray:
    """
    按容差抽稀一条折线。优先用 shapely 的 Douglas-Peucker（保形最好），
    否则退化成「按累计弧长等距取样」。

    为什么要抽稀：投影图里每个顶点都要经 cartopy 做一次投影变换。
    10m 海岸线有 41 万个顶点，屏幕上一条线最多占两三个像素，
    绝大多数的点根本画不出来 —— 抽稀掉它们纯粹是省时间。

    ⚠️ 超长折线不走 shapely：Douglas-Peucker 是递归实现，几何体太大时
    GEOS 可能把 C 栈用穿 —— 那是段错误级别的硬崩溃。
    """
    if tol <= 0 or pts is None or len(pts) < 3:
        return pts
    if len(pts) <= _SHAPELY_MAX_POINTS:
        try:
            from shapely.geometry import LineString
            g = LineString(pts).simplify(tol, preserve_topology=False)
            out = np.asarray(g.coords, dtype="float64")
            if out.ndim == 2 and len(out) >= 2:
                return out
        except Exception:                               # noqa: BLE001
            pass
    return _stride_decimate(pts, tol)


def _stride_decimate(pts: np.ndarray, tol: float) -> np.ndarray:
    """按累计弧长等距取样（纯向量化，不依赖 GEOS，超长折线也能安全处理）。"""
    try:
        d = np.hypot(np.diff(pts[:, 0]), np.diff(pts[:, 1]))
        cum = np.concatenate(([0.0], np.cumsum(d)))
        if cum[-1] <= tol:
            return pts[[0, -1]]
        idx = np.searchsorted(cum, np.arange(0.0, cum[-1], tol), side="left")
        idx = np.unique(np.clip(np.append(idx, len(pts) - 1), 0, len(pts) - 1))
        return pts[idx] if idx.size >= 2 else pts
    except Exception:                                   # noqa: BLE001
        return pts


def view_tolerance(bbox, target_px: int = 1400) -> float:
    """
    由视野跨度推出「一个屏幕像素对应多少度」，作为抽稀容差。
    抽稀到亚像素级就够了 —— 再细的顶点画不出来，只会拖慢投影变换。
    """
    if not bbox or len(bbox) != 4 or target_px <= 0:
        return 0.0
    span = max(abs(float(bbox[1]) - float(bbox[0])),
               abs(float(bbox[3]) - float(bbox[2])), 1e-6)
    return span / float(target_px)


def _normalize_lon_intervals(lon_a: float, lon_b: float):
    """
    把任意经度区间规范化到 [-180, 180]。

    返回 [(lo, hi), ...] 列表；覆盖全球（宽度 >= 360°）时返回 None
    表示不再按经度过滤。跨 180° 的区间拆成两段。
    """
    try:
        a, b = float(lon_a), float(lon_b)
    except (TypeError, ValueError):
        return None
    if a > b:
        a, b = b, a
    width = b - a
    if width >= 359.999:
        return None
    if width <= 0:
        width = 0.0
    start = ((a + 180.0) % 360.0) - 180.0
    end = start + width
    if end <= 180.0 + 1e-9:
        return [(start, min(end, 180.0))]
    wrapped_end = end - 360.0
    intervals = [(start, 180.0)]
    if wrapped_end > -180.0 + 1e-9:
        intervals.append((-180.0, wrapped_end))
    return intervals


def clip_segments(segs, bbox, pad: float = 3.0, tol: float = 0.0):
    """
    按视野范围过滤线段 + 按容差抽稀。

    **为什么必须做**：10m 海岸线有 4133 条线段、41 万个顶点。只看 30°x30°
    的区域时，99% 的线段在视野外；剩下的顶点也绝大多数细于一个屏幕像素。
    但 matplotlib（尤其经 cartopy 投影时）仍要逐个处理 ——
    实测切一次高精度底图要 6~20 秒，几乎全耗在这上面。

    bbox 的经度会先规范化到 [-180, 180]；覆盖全球（如 [0, 360]）时
    不做经度过滤，避免裁掉 Natural Earth 的西半球底图。
    """
    if not bbox or len(bbox) != 4:
        return segs
    key = ((id(segs),) + tuple(round(float(b), 3) for b in bbox)
           + (round(pad, 2), round(tol, 5)))
    hit = _clip_cache.get(key)
    if hit is not None:
        return hit

    lon0, lon1 = sorted((float(bbox[0]), float(bbox[1])))
    lat0, lat1 = sorted((float(bbox[2]), float(bbox[3])))
    lon_intervals = _normalize_lon_intervals(lon0, lon1)
    out = []
    for s in segs:
        try:
            x0 = float(np.min(s[:, 0]))
            x1 = float(np.max(s[:, 0]))
            y0 = float(np.min(s[:, 1]))
            y1 = float(np.max(s[:, 1]))
        except Exception:                               # noqa: BLE001
            continue
        if lon_intervals is not None:
            if not any(not (x1 < a - pad or x0 > b + pad)
                       for a, b in lon_intervals):
                continue
        if y1 < lat0 - pad or y0 > lat1 + pad:
            continue
        out.append(simplify_polyline(s, tol) if tol > 0 else s)

    if len(_clip_cache) > 64:
        _clip_cache.clear()
    _clip_cache[key] = out
    return out


def add_land_ocean_polys(ax, spec: OverlaySpec, src_crs=None,
                         bbox=None, zorder: int = 1,
                         warnings: Optional[List[str]] = None) -> None:
    """
    用 pyshp + PolyCollection 填充陆地/海洋（不创建 pyproj CRS，工作线程安全）。
    """
    if not (spec.land or spec.ocean):
        return
    try:
        from matplotlib.collections import PolyCollection
        from ncsight import style
    except Exception as exc:                            # noqa: BLE001
        _warn(warnings, "陆地/海洋底图初始化失败，已跳过：%s: %s"
              % (type(exc).__name__, exc))
        return

    res = resolve_resolution(spec.resolution, bbox, warnings=warnings)
    tol = view_tolerance(bbox)
    layers = []
    if spec.ocean:
        layers.append(("ocean", style.COLORS["ocean"], "海洋"))
    if spec.land:
        layers.append(("land", style.COLORS["land"], "陆地"))

    for name, color, label in layers:
        try:
            polys = natural_earth_segments(res, "physical", name)
            polys = clip_segments(polys, bbox, tol=tol)
            if not polys:
                _warn(warnings,
                      "未能加载%s底图（Natural Earth %s），已跳过填充"
                      % (label, res))
                continue
            kw = dict(facecolors=color, edgecolors="none", zorder=zorder)
            if src_crs is not None:
                kw["transform"] = src_crs
            ax.add_collection(PolyCollection(polys, **kw))
        except Exception as exc:                        # noqa: BLE001
            _warn(warnings, "%s底图绘制失败，已跳过：%s: %s"
                  % (label, type(exc).__name__, exc))
            continue


def add_overlays(ax, spec: OverlaySpec, bbox=None) -> None:
    """
    叠加底图（通用入口）。

    现在两种渲染路径都走同一条实现 —— 预读折线 + LineCollection，
    且 shapefile 一律用 pyshp 读（**不在工作线程里创建 pyproj CRS**，
    原因见 read_shapefile_parts 的说明）。
    """
    add_overlays_plain(ax, spec, bbox=bbox)


def add_overlays_projected(ax, spec: OverlaySpec, src_crs, bbox=None,
                           warnings: Optional[List[str]] = None) -> None:
    """
    给投影图（cartopy GeoAxes）叠加底图。

    **为什么不用 `ax.coastlines()` / `add_feature`**：cartopy 的 FeatureArtist
    是在**每次绘制时**才去读几何体、做投影和裁剪的 —— 这一步跑在 GUI 主线程上，
    实测会让界面卡顿近一秒。这里改成预先读好折线、装进一个 LineCollection，
    交给 matplotlib 的常规变换链路。

    另外 `add_overlays` 已经统一到 plain 实现上，所以这里与它逻辑一致。
    """
    from matplotlib.collections import LineCollection

    layers = []
    if spec.coastline:
        layers.append(("physical", "coastline", spec.line_width, spec.line_color))
    if spec.borders:
        layers.append(("cultural", "admin_0_boundary_lines_land",
                       spec.line_width * 0.8, spec.line_color))
    if spec.lakes:
        layers.append(("physical", "lakes", spec.line_width * 0.7, spec.line_color))
    if spec.rivers:
        layers.append(("physical", "rivers_lake_centerlines",
                       spec.line_width * 0.6, "#6b7280"))

    res = resolve_resolution(spec.resolution, bbox, warnings=warnings)
    tol = view_tolerance(bbox)
    for category, name, width, color in layers:
        segs = clip_segments(
            natural_earth_segments(res, category, name), bbox,
            tol=tol)
        if not segs:
            _warn(warnings,
                  "未能加载%s底图（Natural Earth %s），已跳过"
                  % (name, res))
            continue
        try:
            ax.add_collection(LineCollection(
                segs, colors=color, linewidths=width, capstyle="round",
                transform=src_crs, zorder=6))
        except Exception as exc:                        # noqa: BLE001
            _warn(warnings, "%s底图绘制失败，已跳过：%s: %s"
                  % (name, type(exc).__name__, exc))

    if spec.shapefile:
        try:
            polys = clip_segments(read_shapefile_parts(spec.shapefile), bbox,
                                  tol=tol)
            if polys:
                ax.add_collection(LineCollection(
                    polys, colors=spec.shapefile_color,
                    linewidths=spec.shapefile_width,
                    transform=src_crs, zorder=7))
        except Exception as exc:                        # noqa: BLE001
            _warn(warnings, "自定义边界文件叠加失败，已跳过：%s: %s"
                  % (type(exc).__name__, exc))


def add_overlays_plain(ax, spec: OverlaySpec, bbox=None,
                       warnings: Optional[List[str]] = None) -> None:
    """
    在普通 matplotlib Axes 上画海岸线。用于等距圆柱投影的快速路径。
    直接通过 pyshp 读取 Natural Earth / 自定义 shapefile，不触发 pyproj CRS。
    """
    if not (spec.coastline or spec.borders or spec.lakes
            or spec.rivers or spec.shapefile):
        return

    layers = []
    if spec.coastline:
        layers.append(("physical", "coastline", spec.line_width, spec.line_color))
    if spec.borders:
        layers.append(("cultural", "admin_0_boundary_lines_land",
                       spec.line_width * 0.8, spec.line_color))
    if spec.lakes:
        layers.append(("physical", "lakes", spec.line_width * 0.7, spec.line_color))
    if spec.rivers:
        layers.append(("physical", "rivers_lake_centerlines",
                       spec.line_width * 0.6, "#6b7280"))

    res = resolve_resolution(spec.resolution, bbox, warnings=warnings)
    tol = view_tolerance(bbox)
    for category, name, width, color in layers:
        # 统一走 pyshp 读取（缓存 + 不在工作线程里创建 pyproj CRS）
        segs = natural_earth_segments(res, category, name)
        segs = clip_segments(segs, bbox, tol=tol)
        if not segs:
            _warn(warnings,
                  "未能加载%s底图（Natural Earth %s），已跳过"
                  % (name, res))
            continue
        # ★ 用 LineCollection 一次画完，而不是每条折线一个 ax.plot ★
        # 110m 海岸线有一千多条线段；逐条 plot 会产生上千个 Line2D 对象，
        # 每次重绘都要逐个走一遍绘制流程 —— 实测能占掉近一秒的界面卡顿。
        # 合并成一个集合之后，重绘几乎免费。
        try:
            from matplotlib.collections import LineCollection
            ax.add_collection(LineCollection(
                segs, colors=color, linewidths=width,
                capstyle="round", zorder=6))
        except Exception:                               # noqa: BLE001
            for pts in segs:
                ax.plot(pts[:, 0], pts[:, 1], color=color, linewidth=width,
                        solid_capstyle="round", zorder=6)

    if spec.shapefile:
        try:
            # 同样走 pyshp（避免在工作线程里创建 pyproj CRS 导致段错误闪退）
            polys = clip_segments(read_shapefile_parts(spec.shapefile), bbox,
                                  tol=tol)
            if polys:
                from matplotlib.collections import LineCollection
                ax.add_collection(LineCollection(
                    polys, colors=spec.shapefile_color,
                    linewidths=spec.shapefile_width, zorder=7))
        except Exception as exc:                        # noqa: BLE001
            _warn(warnings, "自定义边界文件叠加失败，已跳过：%s: %s"
                  % (type(exc).__name__, exc))


def shapefile_geometry(path: str):
    """读取 shapefile 的坐标数组，供掩膜使用（pyshp，不碰 pyproj）。"""
    return read_shapefile_parts(path)


def shapefile_paths(path: str):
    """把 shapefile 读成 matplotlib Path 列表（掩膜用）。"""
    return parts_to_paths(read_shapefile_parts(path))


def parts_to_paths(parts):
    from matplotlib.path import Path
    out = []
    for arr in parts or []:
        try:
            a = np.asarray(arr, dtype="float64")
            if a.ndim == 2 and a.shape[0] >= 3:
                out.append(Path(a))
        except Exception:                               # noqa: BLE001
            continue
    return out


def cartopy_feature(name: str, resolution: str = "110m"):
    """按名字取一个 cartopy feature 对象（给 GUI 的复选框用）。"""
    if not cartopy_available():
        return None
    import cartopy.feature as cfeature
    try:
        return getattr(cfeature, name.upper()).with_scale(resolution)
    except Exception:                                   # noqa: BLE001
        return None
