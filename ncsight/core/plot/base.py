# -*- coding: utf-8 -*-
"""
绘图规格（PlotSpec）与渲染调度
==============================
对应 Panoply 的 `PanPlotMeta` / `PanSavedSettings`。

**这是整个软件最重要的设计。**
一个 PlotSpec 完整描述「一张图长什么样」，并且可以无损序列化成 YAML/JSON。
好处：
  * 命令行一条命令就能重画同一张图（Panoply 的 Export CL Script 想要的效果）
  * GUI 里的一切操作都归结为「改 PlotSpec → 重渲染」
  * 出图脚本可以进版本管理，图随代码可复现
  * 批量出图 = 遍历一批 PlotSpec

渲染入口只有一个：`render(spec, source)`。
"""

from __future__ import annotations

import dataclasses
import inspect
import json
import math
import os
from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from ncsight import style
from .. import colorbar as colorbar_mod
from ..colorbar import ColorbarSpec
from ..colormap import resolve_colormap, binned, make_norm
from ..overlay import OverlaySpec
from ..reader import NcSource, FieldData


# --------------------------------------------------------------------------
# 规格
# --------------------------------------------------------------------------
PLOT_KINDS: Dict[str, str] = {
    "map": "经纬度地图",
    "vector": "矢量场（风/流）",
    "line": "折线 / 时间序列",
    "hovmoller": "Hovmöller 时间-经度/纬度",
    "section": "垂直剖面",
    "zonal": "纬向平均廓线",
    # —— 多文件时序（数据源是一批 nc 文件，不是单个数据集）——
    "series": "时序曲线（多文件）",
    "spectrum": "功率谱（多文件）",
}

PROJECTIONS: List[Tuple[str, str]] = [
    ("PlateCarree", "等距圆柱（经纬度）"),
    ("Robinson", "Robinson"),
    ("Mollweide", "Mollweide"),
    ("EqualEarth", "Equal Earth"),
    ("Orthographic", "正射（从太空看）"),
    ("NorthPolarStereo", "北极立体"),
    ("SouthPolarStereo", "南极立体"),
    ("Mercator", "墨卡托"),
    ("LambertConformal", "兰勃特等角圆锥"),
    ("AlbersEqualArea", "阿尔伯斯等积圆锥"),
    ("RotatedPole", "旋转极点"),
    ("TransverseMercator", "横轴墨卡托"),
    ("UTM", "UTM 通用横轴墨卡托"),
]

COLORBAR_LOCATIONS = [
    ("right", "右侧"), ("left", "左侧"),
    ("bottom", "下方"), ("top", "上方"),
]


class RenderCancelledError(RuntimeError):
    """渲染/计算过程被协作取消时抛出的公开异常。"""
    pass


@dataclass
class PlotSpec:
    """一张图的完整描述。可序列化、可比较、可版本管理。"""

    # ---------- 数据选择 ----------
    kind: str = "map"
    variable: str = ""
    select: Dict[str, Any] = field(default_factory=dict)   # 维度名 -> 索引或 "min"/"max"/"mean"
    bbox: Optional[List[float]] = None                     # [lon_min, lon_max, lat_min, lat_max]
    time_index: int = 0

    # ---------- 色标 ----------
    cmap: str = "auto"
    table_path: Optional[str] = None
    vmin: Optional[float] = None
    vmax: Optional[float] = None
    #: True 时忽略文件属性建议范围，强制按真实数据 1%~99% 分位数贴合
    fit_data: bool = False
    nbins: int = 21
    discrete: bool = False
    reverse: bool = False
    log: bool = False
    center_zero: bool = False
    show_colorbar: bool = True
    colorbar_location: str = "right"
    colorbar_label: Optional[str] = None
    colorbar_ticks: Optional[List[float]] = None
    #: 色标外观（样式 / 尺寸 / 刻度 / 越界三角 / 标注位置）
    colorbar: ColorbarSpec = field(default_factory=ColorbarSpec)

    # ---------- 时序 / 多文件 ----------
    #: 要统计的变量（留空 = 用 variable）
    series_variable: str = ""
    #: 空间统计方式：mean / median / max / min / std / p90 / p10
    series_stat: str = "mean"
    #: 单点取值 (lon, lat)，给了就优先于 bbox
    series_point: Optional[Tuple[float, float]] = None
    #: 要计算的科学指标（见 core/indicators.py 的 INDICATOR_CATALOG）
    indicators: List[str] = field(default_factory=list)
    # ---------- Phase 2 时序工业化 / 空间合成统一契约 ----------
    series_quality_var: Optional[str] = None
    series_quality_accept: str = "0:2"
    series_min_valid_fraction: float = 0.0
    series_workers: int = 1
    series_cache_path: Optional[str] = None
    composite_stat: str = ""

    # ---------- 地图 ----------
    projection: str = "PlateCarree"
    lon0: float = 0.0
    lat0: float = 0.0
    overlays: OverlaySpec = field(default_factory=OverlaySpec)
    show_grid: bool = True
    grid_dx: Optional[float] = None
    grid_dy: Optional[float] = None
    grid_labels: bool = True
    show_contours: bool = False
    contour_levels: int = 8
    contour_labels: bool = True
    max_cells: int = 1_500_000              # 投影前的降采样上限

    # ---------- 性能 ----------
    #: 屏幕显示的格点上限（0 = 不限制，用全分辨率）。
    #:
    #: ★ 这是交互流畅与否的关键 ★
    #: 实测：一张 4320x8640 的全球场有 3732 万个格点，光 pcolormesh 建网格就要
    #: **13.4 秒**；降到 58 万格点只要 **0.25 秒**（53 倍）。而屏幕上根本画不出
    #: 那么细的细节 —— 一个 850x500 的画布只有 42 万个像素。
    #: 所以界面渲染时把它设成「画布像素数」，而导出/命令行保持 0（全分辨率），
    #: 做到「屏幕快、导出真」。
    screen_cells: int = 0

    # ---------- 矢量场 ----------
    vector_variable: str = ""
    vector_step: int = 18
    vector_scale: Optional[float] = None
    vector_color: str = "#374151"
    vector_width: float = 0.7
    vector_units_scale: float = 1.0

    # ---------- 掩膜 / 数据筛选（M3 科研增强）----------
    mask_land: bool = False                 # 抹掉陆地，只留海洋
    mask_polygon: Optional[List[List[float]]] = None    # [[lon,lat], ...]
    mask_shapefile: Optional[str] = None
    mask_range: Optional[List[float]] = None            # [vmin, vmax] 只保留区间内
    quality_var: Optional[str] = None       # 质量标记变量名，如 qual_sst
    quality_accept: str = "0:2"             # 接受的质量等级

    # ---------- 一维图 ----------
    xlog: bool = False
    ylog: bool = False
    marker: bool = False
    line_color: Optional[str] = None
    line_width: float = 1.2
    invert_y: bool = False                  # 垂向剖面常用（深度向下）

    # ---------- 版式 ----------
    title: Optional[str] = None
    subtitle: Optional[str] = None
    preset: str = "double"
    figsize: Optional[List[float]] = None
    dpi: int = 150
    fontsize: float = 9.0
    xlabel: Optional[str] = None
    ylabel: Optional[str] = None
    show_stats: bool = False                # 图上标注 min/max/mean

    # ---------- 导出 ----------
    outfile: Optional[str] = None

    # ------------------------------------------------------------------
    # 序列化
    # ------------------------------------------------------------------
    def to_dict(self) -> Dict[str, Any]:
        return _clean(asdict(self))

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "PlotSpec":
        d = dict(d or {})
        ov = d.pop("overlays", None)
        cb = d.pop("colorbar", None)
        params = {f.name for f in dataclasses.fields(cls)}
        unknown = set(d) - params
        kw = {k: v for k, v in d.items() if k in params}
        spec = cls(**kw)
        if isinstance(ov, dict):
            ov_params = {f.name for f in dataclasses.fields(OverlaySpec)}
            spec.overlays = OverlaySpec(**{k: v for k, v in ov.items() if k in ov_params})
        if isinstance(cb, dict):
            cb_params = {f.name for f in dataclasses.fields(ColorbarSpec)}
            spec.colorbar = ColorbarSpec(**{k: v for k, v in cb.items()
                                            if k in cb_params})
        if unknown:
            spec._unknown = sorted(unknown)          # type: ignore[attr-defined]
        return spec


    def clone(self, **changes) -> "PlotSpec":
        d = self.to_dict()
        d.update(changes)
        return PlotSpec.from_dict(d)

    def update(self, **changes) -> "PlotSpec":
        for k, v in changes.items():
            if hasattr(self, k):
                setattr(self, k, v)
        return self

    def save(self, path: str) -> str:
        path = _ensure_ext(path, ".yaml")
        _dump_yaml(self.to_dict(), path)
        return path

    @classmethod
    def load(cls, path: str) -> "PlotSpec":
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            import yaml
            data = yaml.safe_load(text)
        return cls.from_dict(data or {})


# --------------------------------------------------------------------------
# 渲染结果
# --------------------------------------------------------------------------
@dataclass
class RenderResult:
    fig: Any
    ax: Any
    spec: PlotSpec
    data: Optional[FieldData] = None
    mappable: Any = None
    #: 时序渲染时才有：序列本身与算出的指标
    series: Any = None
    indicators: List[Any] = field(default_factory=list)
    #: 渲染过程中的降级/异常/范围收敛等诊断提示（中文可读）
    warnings: List[str] = field(default_factory=list)

    def save(self, path: Optional[str] = None, **kw) -> str:
        path = path or self.spec.outfile or "ncsight.png"
        path = os.path.abspath(path)
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self.fig.savefig(path, **kw)
        return path


# --------------------------------------------------------------------------
# 渲染调度
# --------------------------------------------------------------------------
def resolve_kind(spec: PlotSpec, source) -> str:
    """若 spec.kind 为空或与数据不匹配，自动挑一个合适的图型。"""
    kind = (spec.kind or "").strip().lower()

    # 时序/谱：数据源是一批文件或一条序列，不依赖单个 NcSource 的变量表
    if kind in ("series", "spectrum"):
        return kind
    if source is None or not hasattr(source, "variables"):
        return kind or "map"

    vi = source.variables.get(spec.variable)
    if vi is None:
        return kind or "map"
    from ..detect import PLOT_OPTIONS
    options = PLOT_OPTIONS.get(vi.kind, ["line"])
    if kind and kind in options:
        return kind
    return options[0] if options else "line"



_UNIT_MAP = {
    "degree_c": "°C", "degrees_c": "°C", "degc": "°C", "deg_c": "°C",
    "degree_celsius": "°C", "degrees_celsius": "°C", "degrees_celcius": "°C",
    "celsius": "°C", "°c": "°C",
    "degrees_north": "°N", "degree_north": "°N", "degrees_n": "°N",
    "degree_n": "°N", "deg_n": "°N", "degnorth": "°N",
    "degrees_northward": "°N", "degrees_northwards": "°N",
    "degrees_east": "°E", "degree_east": "°E", "degrees_e": "°E",
    "degree_e": "°E", "deg_e": "°E", "degeast": "°E",
    "degrees_eastward": "°E", "degrees_eastwards": "°E",
}


def _format_units(units: str) -> str:
    """把 CF 单位美化为可读符号（degree_C → °C，degrees_north → °N 等）。"""
    s = str(units or "").strip()
    if not s:
        return ""
    key = s.lower().replace(" ", "_").replace("-", "_")
    return _UNIT_MAP.get(key, s)


def format_caption(data: Optional[FieldData]) -> str:
    """生成可读标题（变量名 + 美化后的单位），不改变 FieldData.caption 契约。"""
    if data is None:
        return ""
    label = data.label
    unit = _format_units(getattr(data, "units", ""))
    if unit:
        return "%s (%s)" % (label, unit)
    return label


def _add_warning(warnings: Optional[List[str]], msg: str) -> None:
    if warnings is not None and msg and msg not in warnings:
        warnings.append(msg)


def _nice_range(lo: float, hi: float) -> Tuple[float, float]:
    """把稳健分位数范围向外取整到人类友好的边界（如 -0.39~30.68 → -2~32）。"""
    lo, hi = float(lo), float(hi)
    span = hi - lo
    if not np.isfinite(span) or span <= 0:
        return lo, hi
    raw = span / 15.0
    exp = int(math.floor(math.log10(raw)))
    cands = []
    for e in range(exp - 2, exp + 3):
        for c in (1.0, 2.0, 2.5, 5.0, 10.0):
            cands.append(c * (10.0 ** e))
    step = min(cands, key=lambda c: abs(math.log(c / raw)))
    nlo = math.floor(lo / step) * step
    nhi = math.ceil(hi / step) * step
    if nhi <= nlo:
        nhi = nlo + step
    # 消除浮点尾数误差
    return round(nlo, 10), round(nhi, 10)


def _is_sst_variable(var_info) -> bool:
    name = str(getattr(var_info, "name", "") or "").strip().lower()
    attrs = getattr(var_info, "attrs", None) or {}
    sn = str(attrs.get("standard_name", "")
             or getattr(var_info, "standard_name", "") or "").lower()
    return ("sea_surface_temperature" in sn) or name == "sst"


_DIVERGING_CMAP_TOKENS = (
    "balance", "diff", "coolwarm", "rdbu", "spectral", "rdylbu", "rdylgn",
    "brbg", "piyg", "puor", "bwr", "seismic", "vik", "roma", "broc",
    "cork", "berlin", "lisbon", "managua", "curl", "delta",
)


def _is_diverging_cmap(cmap_name) -> bool:
    """粗略判断色表是否为发散型（距平/正负差异类固定色阶不得被 hint 收敛）。"""
    low = str(cmap_name or "").strip().lower()
    if not low or low in ("auto", "__auto__"):
        return False
    return any(tok in low for tok in _DIVERGING_CMAP_TOKENS)


def _is_anomaly_variable(var_info) -> bool:
    """判断变量是否为距平/异常类（名称、long_name、standard_name 任一命中）。"""
    attrs = getattr(var_info, "attrs", None) or {}
    texts = [
        str(getattr(var_info, "name", "") or "").lower(),
        str(getattr(var_info, "long_name", "") or "").lower(),
        str(attrs.get("long_name", "") or "").lower(),
        str(attrs.get("standard_name", "") or "").lower(),
    ]
    return any(tok in t for t in texts
               for tok in ("anom", "anomaly", "距平", "异常", "departure"))


def _cmocean_has(name: str) -> bool:
    try:
        import cmocean
        return hasattr(cmocean.cm, name)
    except Exception:                                   # noqa: BLE001
        return False


def recommend_colormap(var_info, spec: PlotSpec) -> str:
    """
    语义感知的默认色表推荐：

    * 显式色表名（含 ``embedded`` 强制内嵌 OBPG 调色板）原样保留；
    * 海温变量（standard_name 含 sea_surface_temperature 或变量名 sst）
      且 ``cmap="auto"`` 时优先使用感知均匀的海洋学色表 thermal，
      cmocean 不可用时回退 inferno/plasma，绝不落回刺眼彩虹；
    * 其他变量保持 ``auto`` 既有解析行为（内嵌调色板优先）。
    """
    requested = str(getattr(spec, "cmap", "") or "auto").strip()
    if requested and requested.lower() != "auto":
        return requested
    if _is_sst_variable(var_info):
        if _cmocean_has("thermal"):
            return "thermal"
        try:
            import matplotlib
            for fallback in ("inferno", "plasma"):
                if fallback in matplotlib.colormaps:
                    return fallback
        except Exception:                               # noqa: BLE001
            pass
        return "inferno"
    return "auto"


def compute_field_stats(values) -> Dict[str, Any]:
    """
    在屏幕降采样前计算场值的稳健统计量。

    返回 `{vmin_raw, vmax_raw, p1, p99, n_valid}`；兼容普通 ndarray 与
    `MaskedArray`（被掩膜元素按缺测处理）。
    """
    try:
        arr = np.ma.filled(np.ma.asarray(values, dtype="float64"), np.nan)
    except Exception:                                   # noqa: BLE001
        arr = np.asarray(values, dtype="float64")
    vals = np.asarray(arr, dtype="float64").ravel()
    vals = vals[np.isfinite(vals)]
    n = int(vals.size)
    if n <= 0:
        return {"vmin_raw": None, "vmax_raw": None, "p1": None,
                "p99": None, "n_valid": 0}
    return {
        "vmin_raw": float(np.min(vals)),
        "vmax_raw": float(np.max(vals)),
        "p1": float(np.percentile(vals, 1)),
        "p99": float(np.percentile(vals, 99)),
        "n_valid": n,
    }


def compute_range(data: FieldData, spec: PlotSpec,
                  warnings: Optional[List[str]] = None,
                  precomputed_stats: Optional[Dict[str, Any]] = None
                  ) -> Tuple[float, float]:
    """决定色标范围：用户指定 > 数据自带建议（异常偏宽时自动收敛）> 稳健分位数。"""
    vmin, vmax = spec.vmin, spec.vmax
    if vmin is not None and vmax is not None:
        return float(vmin), float(vmax)

    from ..detect import detect_suggested_range
    n = 0
    p1 = p99 = None
    if precomputed_stats is not None:
        try:
            n = int(precomputed_stats.get(
                "n_valid", precomputed_stats.get("n", 0)) or 0)
        except (TypeError, ValueError):
            n = 0
        p1 = precomputed_stats.get("p1")
        p99 = precomputed_stats.get("p99")
        if p1 is not None and p99 is not None:
            p1, p99 = float(p1), float(p99)
        elif n > 0:
            # 元信息不完整时回退到从当前场重新统计，绝不静默用错范围
            st = compute_field_stats(data.values)
            p1, p99 = st.get("p1"), st.get("p99")
            n = int(st.get("n_valid", 0) or 0)
    if precomputed_stats is None or (n > 0 and (p1 is None or p99 is None)):
        st = compute_field_stats(data.values)
        p1, p99 = st.get("p1"), st.get("p99")
        n = int(st.get("n_valid", 0) or 0)

    def _robust() -> Tuple[float, float]:
        if p1 is None or p99 is None:
            return 0.0, 1.0
        lo, hi = p1, p99
        if hi <= lo:
            hi = lo + 1.0
        return lo, hi

    hint = detect_suggested_range(data.attrs)
    unit = _format_units(getattr(data, "units", ""))

    if spec.fit_data:
        lo, hi = _robust()
        if hint is not None and (vmin is None or vmax is None):
            _add_warning(
                warnings,
                "已忽略文件建议范围 %g~%g%s，按真实数据 1%%~99%% 拟合色标范围"
                % (hint[0], hint[1], unit))
        if vmin is None:
            vmin = lo
        if vmax is None:
            vmax = hi
    elif hint is None:
        lo, hi = _robust()
        if vmin is None:
            vmin = lo
        if vmax is None:
            vmax = hi
    else:
        hmin, hmax = float(hint[0]), float(hint[1])
        used_hint = True
        if n >= 20 and p1 is not None and p99 is not None:
            p_span = p99 - p1
            hint_span = hmax - hmin
            upper_gap = hmax - p99
            # 异常偏宽 hint 保护的收紧守卫：
            # 1) center_zero / 发散色表 / 距平变量 / 关于 0 对称的 hint 不触发，
            #    避免误伤距平与气候态固定色阶；
            # 2) 必须同时满足绝对物理差值 > 5.0 与相对跨度条件，
            #    这样 VIIRS SST(-2..45 vs p99≈30.7) 精准命中，小量程不误伤。
            symmetric_hint = (hmin < 0.0 < hmax
                              and abs(hmin + hmax) < 1e-6)
            allow_converge = not (
                spec.center_zero
                or _is_diverging_cmap(spec.cmap)
                or _is_anomaly_variable(data)
                or symmetric_hint
            )
            if (allow_converge and p_span > 0 and upper_gap > 5.0
                    and hint_span > 1.35 * p_span
                    and upper_gap > 0.25 * p_span):
                lo, hi = _nice_range(p1, p99)
                _add_warning(
                    warnings,
                    "文件建议上限 %g%s 远高于 99%% 实测值 %.1f%s，"
                    "已自动收敛色标范围以增强对比度"
                    % (hmax, unit, p99, unit))
                if vmin is None:
                    vmin = lo
                if vmax is None:
                    vmax = hi
                used_hint = False
        if used_hint:
            if vmin is None:
                vmin = hmin
            if vmax is None:
                vmax = hmax

    if vmin is None:
        vmin = 0.0
    if vmax is None:
        vmax = float(vmin) + 1.0
    if vmax <= vmin:
        vmax = float(vmin) + 1.0
    # center_zero=True 时确保最终范围严格跨越 0，避免 TwoSlopeNorm 静默失效
    if spec.center_zero and not (float(vmin) < 0.0 < float(vmax)):
        limit = max(abs(float(vmin)), abs(float(vmax)))
        if not np.isfinite(limit) or limit <= 0.0:
            limit = 1.0
        vmin, vmax = -limit, limit
    return float(vmin), float(vmax)


def make_cmap_norm(data: FieldData, spec: PlotSpec,
                   palette_array=None, warnings: Optional[List[str]] = None,
                   precomputed_stats: Optional[Dict[str, Any]] = None
                   ) -> Tuple[Any, Any, Tuple[float, float]]:
    vmin, vmax = compute_range(data, spec, warnings=warnings,
                               precomputed_stats=precomputed_stats)
    cmap_name = recommend_colormap(data, spec)
    base = resolve_colormap(cmap_name,
                            palette_array=palette_array,
                            table_path=spec.table_path,
                            reverse=spec.reverse)
    if spec.discrete and not spec.log:
        cmap = binned(base, spec.nbins)
    else:
        try:
            cmap = base.copy()
        except Exception:                               # noqa: BLE001
            cmap = base
    # 显式设置缺测色；地图路径在开启陆地叠加时会再切为透明，以透出陆地填色
    try:
        cmap.set_bad(style.COLORS.get("bad_fill", "#f4f6f9"))
    except Exception:                                   # noqa: BLE001
        pass
    norm = make_norm(vmin, vmax, spec.nbins, log=spec.log,
                     center_zero=spec.center_zero,
                     discrete=spec.discrete and not spec.log)
    return cmap, norm, (vmin, vmax)


def check_cancel(on_cancel) -> None:
    """协作取消检查点：``on_cancel()`` 为真时立即抛出公开取消异常。"""
    if on_cancel is None:
        return
    if bool(on_cancel()):
        raise RenderCancelledError("渲染已取消")


def _dispatch_render(fn, *args, **kwargs):
    """按目标渲染函数签名过滤关键字，兼容尚未接受 progress/on_cancel 的图型模块。"""
    try:
        sig = inspect.signature(fn)
        params = sig.parameters
        accepts_kw = any(p.kind is inspect.Parameter.VAR_KEYWORD
                         for p in params.values())
        if accepts_kw:
            kw = dict(kwargs)
        else:
            kw = {k: v for k, v in kwargs.items() if k in params}
    except (TypeError, ValueError):                     # noqa: BLE001
        kw = {}
        for k in ("fig", "ax"):
            if k in kwargs:
                kw[k] = kwargs[k]
    return fn(*args, **kw)


def render(spec: PlotSpec, source,
           fig=None, ax=None, progress=None,
           on_cancel=None) -> RenderResult:
    """
    唯一渲染入口。根据 spec.kind 分发到具体图型模块。

    `source` 的形态随图型而定：
      * 地图 / 剖面 / Hovmöller / 折线 → 一个 `NcSource` 或现成的 `FieldData`
      * 时序 / 功率谱 → 文件路径列表，或一条已构建好的 `TimeSeries`

    `on_cancel` 为可选协作取消回调；在关键检查点（读取前、渲染前等）
    返回 True 时立即抛出 `RenderCancelledError`。
    """
    check_cancel(on_cancel)
    kind = resolve_kind(spec, source)

    # 时序 / 功率谱走独立路径：它的「数据源」是一批文件或一条已构建的序列，
    # 而不是单个 NcSource（也没有 variables 表可以查），所以最先分流。
    if kind in ("series", "spectrum"):
        from . import series_plot
        return _dispatch_render(series_plot.render, spec, source,
                                fig=fig, ax=ax, progress=progress,
                                on_cancel=on_cancel)

    style.apply_theme(base_fontsize=spec.fontsize)

    if isinstance(source, FieldData):
        if not spec.variable:
            spec.variable = source.name or "value"
    elif not spec.variable:
        # 用「主变量」启发式，而不是简单取第一个 ——
        # 否则 L3 产品一打开就是 qual_sst（质量标记）而不是 sst。
        try:
            primary = source.primary_field()
        except Exception:                               # noqa: BLE001
            primary = None
        if primary is None:
            raise ValueError("数据集中没有可制图的变量")
        spec.variable = primary.name

    # 渲染前检查点：变量解析 / 读取之前最后一次协作取消检查
    check_cancel(on_cancel)

    if kind == "map":
        from . import map_plot
        return _dispatch_render(map_plot.render, spec, source,
                                fig=fig, ax=ax, progress=progress,
                                on_cancel=on_cancel)

    if kind == "vector":
        from . import vector
        return _dispatch_render(vector.render, spec, source, fig=fig, ax=ax)
    if kind == "hovmoller":
        from . import hovmoller
        return _dispatch_render(hovmoller.render, spec, source, fig=fig, ax=ax)
    if kind == "section":
        from . import section
        return _dispatch_render(section.render, spec, source, fig=fig, ax=ax)
    if kind == "zonal":
        from . import line_plot
        return _dispatch_render(line_plot.render_zonal, spec, source,
                                fig=fig, ax=ax)
    from . import line_plot
    return _dispatch_render(line_plot.render, spec, source, fig=fig, ax=ax)


# --------------------------------------------------------------------------
# 公共工具（各图型模块共用）
# --------------------------------------------------------------------------
def get_palette_array(source: NcSource):
    """取 nc 文件内嵌的 palette 变量（若有）。"""
    for name in ("palette", "Palette", "pal"):
        if name in source.ds.variables:
            try:
                arr = np.asarray(source.ds.variables[name][:])
                if arr.ndim == 2 and arr.shape[0] == 3:
                    return arr
            except Exception:                           # noqa: BLE001
                continue
    return None


def prepare_field(fd: FieldData, spec: PlotSpec) -> FieldData:
    """
    出图前的数据准备：按 `screen_cells` 做屏幕降采样。

    只在 screen_cells > 0 时生效（GUI 会把它设成画布像素数）；
    命令行与导出保持 0，因此拿到的是全分辨率结果。
    """
    limit = int(spec.screen_cells or 0)
    if limit <= 0:
        return fd
    try:
        ny, nx = fd.values.shape
    except (AttributeError, ValueError):
        return fd
    # 只处理真正的二维平面。折线/剖面这类数据在内部是 (1, N) 或 (N, 1)，
    # 对它们抽样会把点丢掉（曲线会变形），必须跳过。
    if ny <= 1 or nx <= 1:
        return fd
    if ny * nx <= limit:
        return fd
    from ..grid import coarsen_field
    # 地图/屏幕预览优先使用分块 nanmean，稀疏云场有效像元保留率更高
    return coarsen_field(fd, limit, method="nanmean")


def attach_colorbar(fig, ax, mappable, spec: PlotSpec, label: str = "",
                    ticks=None) -> Optional[Any]:
    """
    画色标。外观由 `spec.colorbar`（ColorbarSpec）控制，见 core/colorbar.py。

    这里做了三件事让色标「好看」：
      1. 越界三角默认按数据是否真的越界决定（auto），不再无脑两端加尖角
      2. 把 "名称 [单位]" 拆开，样式 clean 下单位并入标注，少一行字
      3. 按样式设置边框/刻度线/刻度字色，而不是 matplotlib 的粗黑默认值
    """
    if not spec.show_colorbar or mappable is None:
        return None

    cb = getattr(spec, "colorbar", None) or ColorbarSpec()
    sp = colorbar_mod.style_params(cb.style)

    loc = colorbar_mod.location_of(spec, cb)
    orientation = "horizontal" if loc in ("top", "bottom") else "vertical"

    # ---- 越界三角 ----
    try:
        norm = getattr(mappable, "norm", None)
        vmin = float(getattr(norm, "vmin", 0.0))
        vmax = float(getattr(norm, "vmax", 1.0))
        data = getattr(mappable, "get_array", lambda: None)()
        extend = colorbar_mod.resolve_extend(spec, cb, vmin, vmax, data)
    except Exception:                                   # noqa: BLE001
        extend = "neither"

    extendfrac = cb.extendfrac or sp.get("extendfrac") or 0.04
    kw = dict(orientation=orientation,
              pad=max(0.005, cb.pad),
              shrink=max(0.05, min(1.0, cb.shrink)),
              aspect=cb.aspect,
              extend=extend,
              extendfrac=extendfrac)
    if orientation == "vertical":
        kw["fraction"] = max(0.008, cb.width)
    else:
        kw["fraction"] = max(0.02, cb.width * 1.6)
    if loc in ("left", "top"):
        kw["location"] = loc

    try:
        cbar = fig.colorbar(mappable, ax=ax, **kw)
    except Exception:                                   # noqa: BLE001
        return None

    # ---- 刻度 ----
    base_fs = spec.fontsize or 9.0
    tick_fs = base_fs * sp.get("tick_size", 1.0) * (cb.tick_size_scale or 1.0)
    cbar.ax.tick_params(
        labelsize=max(5.0, tick_fs),
        length=sp.get("tick_len", 2.6) * (1.6 if cb.tick_side == "in" else 1.0),
        width=sp.get("tick_w", 0.6),
        colors=sp.get("tick_color", "#6b7280"),
        direction="in" if cb.tick_side == "in" else "out",
    )
    if sp.get("tick_len", 1) <= 0:
        cbar.ax.tick_params(length=0.0)
    fmt = colorbar_mod.build_tick_formatter(cb)
    if fmt is not None:
        cbar.ax.yaxis.set_major_formatter(fmt)
        cbar.ax.xaxis.set_major_formatter(fmt)
    vals = cb.tick_values if cb.tick_values else (ticks or spec.colorbar_ticks)
    if vals:
        try:
            cbar.set_ticks(list(vals))
        except Exception:                               # noqa: BLE001
            pass
    else:
        # 未手动指定刻度时，优先使用人类可读的圆整刻度（0, 5, 10, …）
        try:
            from matplotlib.colors import LogNorm
            norm_obj = getattr(mappable, "norm", None)
            if not isinstance(norm_obj, LogNorm):
                bounds = getattr(norm_obj, "boundaries", None)
                lo = getattr(norm_obj, "vmin", None)
                hi = getattr(norm_obj, "vmax", None)
                if (lo is None or hi is None) and bounds is not None:
                    lo, hi = float(bounds[0]), float(bounds[-1])
                if lo is not None and hi is not None:
                    nb = int(cb.nticks) if cb.nticks and cb.nticks > 1 else 7
                    nice = colorbar_mod.nice_ticks(float(lo), float(hi),
                                                   nbins=nb)
                    if nice:
                        cbar.set_ticks(nice)
            elif cb.nticks and cb.nticks > 1:
                bounds = np.asarray(cbar.get_ticks())
                lo = float(getattr(mappable.norm, "vmin", bounds.min()))
                hi = float(getattr(mappable.norm, "vmax", bounds.max()))
                cbar.set_ticks(np.linspace(lo, hi, int(cb.nticks)))
        except Exception:                               # noqa: BLE001
            pass

    # ---- 标注 ----
    raw = cb.label or label or ""
    name, unit = colorbar_mod.split_label(raw)
    unit = _format_units(unit)
    if name and unit:
        txt = "%s / %s" % (name, unit)
    else:
        txt = name or unit
    pos = (cb.label_position or "auto").lower()
    if pos == "auto":
        # 竖直色标默认沿纵轴旋转排在色标外侧，绝不横排压住主图经度刻度
        pos = "side"
    if txt and pos != "none":
        lfs = cb.fontsize or max(6.8, base_fs - 0.4)
        try:
            if pos == "bottom":
                if orientation == "vertical":
                    cbar.set_label("")
                    cbar.ax.xaxis.set_label_position("bottom")
                    cbar.ax.set_xlabel(txt, fontsize=lfs,
                                       color=style.COLORS["fg"], labelpad=4,
                                       ha="center", rotation=0)
                else:
                    cbar.ax.set_title("")
                    cbar.set_label(txt, fontsize=lfs,
                                   color=style.COLORS["fg"], labelpad=4,
                                   rotation=0)
            elif pos == "top":
                cbar.set_label("")
                cbar.ax.set_xlabel("")
                cbar.ax.set_title(txt, fontsize=lfs, loc="center",
                                  color=style.COLORS["fg"], pad=4)
            else:
                # side：竖直色标旋转 90°/270° 居中排在色标外侧
                if orientation == "vertical":
                    rot = 270 if loc == "left" else 90
                    cbar.set_label(txt, fontsize=lfs, rotation=rot,
                                   color=style.COLORS["fg"], labelpad=8)
                else:
                    rot = 90 if cb.label_rotate else 0
                    cbar.set_label(txt, fontsize=lfs, rotation=rot,
                                   color=style.COLORS["fg"], labelpad=4)
        except Exception:                               # noqa: BLE001
            try:
                cbar.set_label(txt, fontsize=lfs)
            except Exception:                           # noqa: BLE001
                pass

    # ---- 自动为色标标题预留画布边距，避免窄图（单栏 8.3cm）右边界截断 ----
    if orientation == "vertical" and txt and pos == "side":
        try:
            tick_fs_eff = max(5.0, tick_fs)
            lfs_eff = cb.fontsize or max(6.8, base_fs - 0.4)
            dpi = float(fig.dpi or 100.0)
            tick_px = 0.62 * tick_fs_eff * dpi / 72.0 * 3.0
            label_px = lfs_eff * dpi / 72.0 + 2.0
            pad_px = 8.0 * dpi / 72.0 + 4.0
            fig_w_px = max(1.0, float(fig.get_size_inches()[0]) * dpi)
            margin = min(0.22, max(0.0, (tick_px + label_px + pad_px) / fig_w_px))
            pos_main = ax.get_position()
            pos_cb = cbar.ax.get_position()
            if loc == "left":
                if pos_cb.x0 < margin:
                    delta = margin - pos_cb.x0
                    new_w = max(0.1, pos_main.width - delta)
                    ax.set_position([pos_main.x0 + delta, pos_main.y0,
                                     new_w, pos_main.height])
                    cbar.ax.set_position([pos_cb.x0 + delta, pos_cb.y0,
                                          pos_cb.width, pos_cb.height])
            else:
                if pos_cb.x1 > 1.0 - margin:
                    delta = pos_cb.x1 - (1.0 - margin)
                    new_w = max(0.1, pos_main.width - delta)
                    ax.set_position([pos_main.x0, pos_main.y0,
                                     new_w, pos_main.height])
                    cbar.ax.set_position([pos_cb.x0 - delta, pos_cb.y0,
                                          pos_cb.width, pos_cb.height])
        except Exception:                               # noqa: BLE001
            pass

    # ---- 边框 / 装饰 ----
    ow = cb.outline_width if cb.outline_width >= 0 else sp.get("outline", 0.0)
    try:
        if ow and ow > 0:
            cbar.outline.set_linewidth(ow)
            cbar.outline.set_edgecolor(sp.get("outline_color", "#d1d5db"))
        else:
            cbar.outline.set_visible(False)
    except Exception:                                   # noqa: BLE001
        pass

    # 分阶描边：每个色阶之间画一道白线
    if cb.style == "banded":
        try:
            bc = sp.get("band_color", "#ffffff")
            bw = sp.get("band_width", 0.7)
            n = int(getattr(cbar.mappable.cmap, "N", 0) or 0)
            bounds = getattr(cbar.mappable.norm, "boundaries", None)
            if bounds is not None:
                for b in np.asarray(bounds)[1:-1]:
                    if orientation == "vertical":
                        cbar.ax.axhline(b, color=bc, linewidth=bw, zorder=5)
                    else:
                        cbar.ax.axvline(b, color=bc, linewidth=bw, zorder=5)
            elif n:
                lo = float(getattr(cbar.mappable.norm, "vmin", 0.0))
                hi = float(getattr(cbar.mappable.norm, "vmax", 1.0))
                for b in np.linspace(lo, hi, n + 1)[1:-1]:
                    if orientation == "vertical":
                        cbar.ax.axhline(b, color=bc, linewidth=bw, zorder=5)
                    else:
                        cbar.ax.axvline(b, color=bc, linewidth=bw, zorder=5)
        except Exception:                               # noqa: BLE001
            pass

    # 投影
    sh = sp.get("shadow")
    if sh:
        try:
            from matplotlib.patches import FancyBboxPatch
            from matplotlib.transforms import ScaledTranslation
            cbar.ax.patch.set_visible(False)
            pad = 0.012
            shp = FancyBboxPatch(
                (-pad, -pad), 1 + 2 * pad, 1 + 2 * pad,
                boxstyle="round,pad=0.0,rounding_size=0.02",
                transform=cbar.ax.transAxes, facecolor="#0f172a",
                edgecolor="none", alpha=sh.get("alpha", 0.18),
                zorder=0, clip_on=False)
            cbar.ax.add_patch(shp)
            shp.set_transform(cbar.ax.transAxes + ScaledTranslation(
                sh.get("dx", 1.6) / 72.0, sh.get("dy", -1.6) / 72.0,
                fig.dpi_scale_trans))
        except Exception:                               # noqa: BLE001
            pass

    if cb.opaque:
        try:
            cbar.ax.set_facecolor("#ffffff")
        except Exception:                               # noqa: BLE001
            pass
    return cbar


def stats_annotation(data: FieldData) -> str:
    s = data.stats()
    if not s.get("n"):
        return "无有效数据"
    return ("n=%d\nmin=%.4g\nmax=%.4g\nmean=%.4g\nstd=%.4g"
            % (s["n"], s["min"], s["max"], s["mean"], s["std"]))


def apply_labels(ax, spec: PlotSpec, data: Optional[FieldData] = None,
                 default_xlabel: str = "", default_ylabel: str = "") -> None:
    ax.set_xlabel(spec.xlabel or default_xlabel)
    ax.set_ylabel(spec.ylabel or default_ylabel)
    title = spec.title
    if title is None and data is not None:
        title = format_caption(data)
    if title:
        ax.set_title(title, loc="left")
    if spec.subtitle:
        ax.text(0.0, 1.02, spec.subtitle, transform=ax.transAxes,
                ha="left", va="bottom", fontsize=max(6.5, spec.fontsize - 1.5),
                color=style.COLORS["fg_muted"])


def make_figure(spec: PlotSpec):
    figsize = tuple(spec.figsize) if spec.figsize else style.figure_preset(spec.preset)
    return style.new_figure(figsize=figsize, dpi=spec.dpi)


# --------------------------------------------------------------------------
# 多子图防文字重叠公共工具
# --------------------------------------------------------------------------
def _ensure_bbox_renderer(fig):
    """确保 Figure 已挂 Agg 画布并完成一次布局，返回 renderer。"""
    try:
        canvas = getattr(fig, "canvas", None)
        if canvas is None or not hasattr(canvas, "get_renderer"):
            from matplotlib.backends.backend_agg import FigureCanvasAgg
            FigureCanvasAgg(fig)
        fig.canvas.draw()
        return fig.canvas.get_renderer()
    except Exception:                                   # noqa: BLE001
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        FigureCanvasAgg(fig)
        fig.canvas.draw()
        return fig.canvas.get_renderer()


def _text_bbox(text_obj, renderer):
    """取一个 Text 的显示坐标包围盒；不可见或空文本返回 None。"""
    try:
        if text_obj is None or not text_obj.get_visible():
            return None
        if not str(text_obj.get_text() or "").strip():
            return None
        bbox = text_obj.get_window_extent(renderer)
        if bbox is None or bbox.width <= 0 or bbox.height <= 0:
            return None
        return bbox
    except Exception:                                   # noqa: BLE001
        return None


def _collect_layout_items(fig, renderer):
    """收集用于重叠检测的文字/卡片包围盒条目。"""
    items = []  # [(owner_key, label, bbox, kind, is_summary)]

    def _add(owner, label, text_obj, kind, is_summary=False):
        bb = _text_bbox(text_obj, renderer)
        if bb is not None:
            items.append((owner, label, bb, kind, is_summary))

    for idx, ax in enumerate(fig.axes):
        is_summary = (ax.get_label() == "summary")
        owner = "summary[%d]" % idx if is_summary else "axes[%d]" % idx
        if is_summary:
            for ti, txt in enumerate(getattr(ax, "texts", [])):
                _add(owner, "%s.text[%d] %r" % (owner, ti,
                                                str(txt.get_text() or "")[:24]),
                     txt, "summary_text", True)
            for pi, patch in enumerate(getattr(ax, "patches", [])):
                try:
                    if not patch.get_visible():
                        continue
                    bb = patch.get_window_extent(renderer)
                    if bb is not None and bb.width > 0 and bb.height > 0:
                        items.append((owner, "%s.card[%d]" % (owner, pi), bb,
                                      "summary_card", True))
                except Exception:                       # noqa: BLE001
                    continue
            continue

        _add(owner, "%s.ylabel" % owner, ax.yaxis.label, "ylabel")
        _add(owner, "%s.xlabel" % owner, ax.xaxis.label, "xlabel")
        for tname in ("title", "_left_title", "_right_title"):
            t = getattr(ax, tname, None)
            if t is not None:
                _add(owner, "%s.%s" % (owner, tname.lstrip("_")), t, "title")
        try:
            for ti, tick in enumerate(ax.get_xticklabels()):
                _add(owner, "%s.xtick[%d] %r" % (owner, ti,
                                                 str(tick.get_text() or "")[:16]),
                     tick, "xticklabel")
        except Exception:                               # noqa: BLE001
            pass
        try:
            for ti, tick in enumerate(ax.get_yticklabels()):
                _add(owner, "%s.ytick[%d] %r" % (owner, ti,
                                                 str(tick.get_text() or "")[:16]),
                     tick, "yticklabel")
        except Exception:                               # noqa: BLE001
            pass

    fig_texts = list(getattr(fig, "texts", []))
    for ti, txt in enumerate(fig_texts):
        _add("fig_text[%d]" % ti, "fig_text[%d] %r" % (
            ti, str(txt.get_text() or "")[:24]), txt, "fig_text")
    suptitle = getattr(fig, "_suptitle", None)
    # suptitle 通常已由 fig.suptitle() 追加进 fig.texts，避免重复计入自交叠
    if suptitle is not None and suptitle not in fig_texts:
        _add("suptitle", "suptitle %r" % str(suptitle.get_text() or "")[:24],
             suptitle, "suptitle")
    return items


def check_text_overlaps(fig) -> List[Tuple[str, str]]:
    """
    检查图中不同/相邻文本包围盒是否存在显著交叠。

    覆盖每个坐标轴的 ylabel / xlabel / title / xticklabels / yticklabels，
    以及底部摘要卡片（背景框与文字）和 fig.text / suptitle。返回
    ``(名称A, 名称B)`` 列表；空列表表示布局无文字黏连。
    """
    renderer = _ensure_bbox_renderer(fig)
    items = _collect_layout_items(fig, renderer)
    overlaps: List[Tuple[str, str]] = []
    tol = 1.0  # 像素：仅把显著交叠（>1px）判为问题，避免抗锯齿边缘误报
    for i in range(len(items)):
        owner_a, label_a, bb_a, kind_a, sum_a = items[i]
        for j in range(i + 1, len(items)):
            owner_b, label_b, bb_b, kind_b, sum_b = items[j]
            # 同一摘要卡片内的背景框与文字是包含关系，不算文字压叠
            if owner_a == owner_b and sum_a and sum_b:
                continue
            try:
                x0 = max(bb_a.x0, bb_b.x0)
                x1 = min(bb_a.x1, bb_b.x1)
                y0 = max(bb_a.y0, bb_b.y0)
                y1 = min(bb_a.y1, bb_b.y1)
            except Exception:                           # noqa: BLE001
                continue
            if (x1 - x0) > tol and (y1 - y0) > tol:
                overlaps.append((label_a, label_b))
    return overlaps


def ensure_multi_axes_layout(fig, axes, *, measure: bool = True):
    """
    公共多子图防文字重叠助手：

    1. 统一对齐所有绘图坐标轴的 Y 轴标签；
    2. `measure=True` 时测量左边距与相邻坐标轴文字包围盒，必要时向右平移
       或压缩高度，确保多子图横纵坐标文字不黏连。
    """
    plot_axes = [a for a in (axes or []) if a is not None]
    if not plot_axes:
        return fig
    try:
        fig.align_ylabels(plot_axes)
    except Exception:                                   # noqa: BLE001
        pass
    if not measure:
        return fig

    renderer = _ensure_bbox_renderer(fig)
    # 1) 修复 Y 轴标签超出画布左边界
    try:
        leftmost = None
        for ax in plot_axes:
            for txt in (ax.yaxis.label,):
                bb = _text_bbox(txt, renderer)
                if bb is not None and (leftmost is None or bb.x0 < leftmost):
                    leftmost = bb.x0
            for tick in ax.get_yticklabels():
                bb = _text_bbox(tick, renderer)
                if bb is not None and (leftmost is None or bb.x0 < leftmost):
                    leftmost = bb.x0
        fig_x0 = float(fig.bbox.x0)
        if leftmost is not None and leftmost < fig_x0 + 1.0:
            delta = (fig_x0 + 3.0 - leftmost) / max(1.0, float(fig.bbox.width))
            for ax in plot_axes:
                pos = ax.get_position()
                if pos.width > delta + 0.05:
                    ax.set_position([pos.x0 + delta, pos.y0,
                                     pos.width - delta, pos.height])
    except Exception:                                   # noqa: BLE001
        pass

    # 2) 若相邻子图仍有显著重叠，迭代压缩上方轴高度留出间隙
    for _ in range(8):
        if not check_text_overlaps(fig):
            break
        changed = False
        try:
            renderer = fig.canvas.get_renderer()
        except Exception:                               # noqa: BLE001
            renderer = _ensure_bbox_renderer(fig)
        ordered = sorted(plot_axes, key=lambda a: a.get_position().y1,
                         reverse=True)
        for upper, lower in zip(ordered, ordered[1:]):
            pu, pl = upper.get_position(), lower.get_position()
            # 只处理上下排列且水平重叠的坐标轴
            if min(pu.x1, pl.x1) - max(pu.x0, pl.x0) <= 0.05:
                continue
            tu = upper.get_tightbbox(renderer)
            tl = lower.get_tightbbox(renderer)
            if tu is None or tl is None:
                continue
            if tu.y0 < tl.y1 + 2.0 and pu.height > 0.06:
                shrink = min(0.06, pu.height * 0.12)
                new_h = max(0.05, pu.height - shrink)
                upper.set_position([pu.x0, pu.y1 - new_h, pu.width, new_h])
                changed = True
        try:
            fig.align_ylabels(plot_axes)
        except Exception:                               # noqa: BLE001
            pass
        if not changed:
            break
        try:
            fig.canvas.draw()
        except Exception:                               # noqa: BLE001
            break
    return fig


def layout_multi_axes(fig, axes, **kwargs):
    """`ensure_multi_axes_layout` 的兼容别名（供调用方按规格命名使用）。"""
    return ensure_multi_axes_layout(fig, axes, **kwargs)


def assert_no_label_overlap(fig) -> bool:
    """测试与验收辅助：检测到文字包围盒重叠时抛出 AssertionError。"""
    overlaps = check_text_overlaps(fig)
    if overlaps:
        detail = "\n".join("  %s <-> %s" % pair for pair in overlaps[:30])
        raise AssertionError("检测到 %d 处文字包围盒重叠：\n%s"
                             % (len(overlaps), detail))
    return True


# --------------------------------------------------------------------------
# 内部：序列化辅助
# --------------------------------------------------------------------------
def _clean(obj):
    if isinstance(obj, dict):
        return {k: _clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_clean(v) for v in obj]
    if isinstance(obj, (np.floating,)):
        return float(obj)
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, np.ndarray):
        return obj.tolist()
    if isinstance(obj, (str, int, float, bool)) or obj is None:
        return obj
    return str(obj)


def _ensure_ext(path: str, ext: str) -> str:
    return path if path.lower().endswith(ext) else path + ext


def _dump_yaml(data: dict, path: str) -> None:
    try:
        import yaml
        text = yaml.safe_dump(data, allow_unicode=True, sort_keys=False,
                              default_flow_style=False)
    except Exception:                                   # noqa: BLE001
        text = json.dumps(data, ensure_ascii=False, indent=2)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
