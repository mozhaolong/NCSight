# -*- coding: utf-8 -*-
"""
变量与坐标轴类型识别
====================
对应 Panoply 的 `NcVarTypeDetector` / `NcArrayFactory`。

Panoply 靠读取 units / standard_name / coordinates 等 CF 属性来猜「这个变量
到底是什么类型的网格」。本模块把这套判断逻辑显式化，并刻意做厚了**容错**：
属性写法不规范的 nc 文件（很常见）也能被正确识别，而不是报「无法绘图」。

识别结果分两级：
  1. AxisRole     —— 某根轴的语义：lon / lat / time / vert / other
  2. VarKind      —— 某个变量的可绘图类型：lonlat_field / lon_time /
                     lat_time / lon_vert / lat_vert / line_1d / vector / other
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional, Sequence, Tuple


# --------------------------------------------------------------------------
# 单位别名表：把各种不规范写法都归一到统一语义
# --------------------------------------------------------------------------
_LON_UNITS = {
    "degrees_east", "degree_east", "degrees_e", "degree_e", "dege",
    "degrees_eastward", "degrees_eastwards", "degreese", "degrees east",
    "lon", "longitude", "deg_e", "degeast",
}
_LAT_UNITS = {
    "degrees_north", "degree_north", "degrees_n", "degree_n", "degn",
    "degrees_northward", "degrees_northwards", "degreesn", "degrees north",
    "lat", "latitude", "deg_n", "degnorth",
}
_TIME_HINTS = ("since", "hours", "days", "seconds", "minutes", "months", "years")
_VERT_HINTS = ("m", "meters", "metres", "mbar", "hpa", "pa", "bar", "dbar",
               "cm", "mm", "km", "level", "sigma", "depth", "pressure", "altitude")
_VERT_STD_NAMES = {
    "depth", "height", "altitude", "air_pressure", "sea_floor_depth_below_sea_surface",
    "ocean_sigma_coordinate", "ocean_s_coordinate", "atmosphere_hybrid_sigma_pressure_coordinate",
}
# 投影平面坐标（米/千米等）：绝不能按变量名 x/y 兜底误判成经度/纬度
_PROJ_UNITS = {
    "m", "meter", "meters", "metre", "metres", "km", "kilometer", "kilometers",
    "kilometre", "kilometres", "projection_x_coordinate", "projection_y_coordinate",
    "eastings", "northings",
}
_PROJ_STD_NAMES = {
    "projection_x_coordinate", "projection_y_coordinate",
    "projection_x_angular_coordinate", "projection_y_angular_coordinate",
    "eastings", "northings",
}
# 垂向轴关键词按完整词/下划线分隔后匹配，避免 "alt" 误伤 "salt"
_VERT_TOKENS = {
    "depth", "level", "lev", "plev", "pres", "pressure", "alt", "altitude",
    "height", "sigma", "z",
}

# 经纬度的变量名兜底（属性缺失时用）
_LON_NAMES = {"lon", "longitude", "x", "nav_lon", "lon_rho", "lon_u", "lon_v", "TLON", "XLONG"}
_LAT_NAMES = {"lat", "latitude", "y", "nav_lat", "lat_rho", "lat_u", "lat_v", "TLAT", "XLAT"}
_TIME_NAMES = {"time", "t", "times", "juld", "date", "Time", "MT"}
_LON_LAT_PAIRS = {("lon", "lat"), ("longitude", "latitude"), ("nav_lon", "nav_lat"),
                  ("x", "y"), ("TLON", "TLAT"), ("XLONG", "XLAT")}


class AxisRole(str, Enum):
    LON = "lon"
    LAT = "lat"
    TIME = "time"
    VERT = "vert"
    OTHER = "other"


class VarKind(str, Enum):
    """可绘图类型。字符串值同时用作 PlotSpec.kind 之外的内部路由键。"""
    LONLAT_FIELD = "lonlat"        # (lat, lon) → 地图
    LONTIME = "lontime"            # (time, lon) → Hovmöller
    LATTIME = "lattime"            # (time, lat) → Hovmöller
    LONVERT = "lonvert"            # (vert, lon) → 剖面
    LATVERT = "latvert"            # (vert, lat) → 剖面
    TIMESERIES = "timeseries"      # (time,)   → 折线
    LINE_1D = "line1d"             # (x,)      → 折线
    PROFILE_1D = "profile1d"       # (vert,)   → 垂向廓线
    VECTOR_2D = "vector2d"         # (lat, lon) 的成对分量 → 矢量场
    UNKNOWN = "unknown"


# 每种 VarKind 允许的绘图方式（kind → 可选的 plot.kind 列表）
PLOT_OPTIONS: Dict[VarKind, List[str]] = {
    VarKind.LONLAT_FIELD: ["map", "vector"],
    VarKind.LONTIME: ["hovmoller"],
    VarKind.LATTIME: ["hovmoller"],
    VarKind.LONVERT: ["section"],
    VarKind.LATVERT: ["section"],
    VarKind.TIMESERIES: ["line"],
    VarKind.LINE_1D: ["line"],
    VarKind.PROFILE_1D: ["line"],
    VarKind.VECTOR_2D: ["vector", "map"],
    VarKind.UNKNOWN: ["line"],
}


@dataclass
class AxisInfo:
    name: str
    role: AxisRole
    size: int
    units: str = ""
    long_name: str = ""
    values: Optional[object] = None          # 一维坐标数组，按需填充
    reason: str = ""                          # 判定依据，便于排错

    @property
    def is_geo(self) -> bool:
        return self.role in (AxisRole.LON, AxisRole.LAT)

    @property
    def ascending(self) -> Optional[bool]:
        if self.values is None or len(self.values) < 2:
            return None
        return bool(self.values[-1] > self.values[0])


@dataclass
class VarInfo:
    name: str
    dims: Tuple[str, ...]
    shape: Tuple[int, ...]
    dtype: str
    long_name: str = ""
    units: str = ""
    standard_name: str = ""
    kind: VarKind = VarKind.UNKNOWN
    plot_options: List[str] = field(default_factory=list)
    is_coordinate: bool = False               # 是否是坐标变量本身（lat/lon/…）
    suggested_range: Optional[Tuple[float, float]] = None
    fill_value: Optional[float] = None
    scale_factor: float = 1.0
    add_offset: float = 0.0
    has_scale_attrs: bool = False
    vector_partner: Optional[str] = None      # 若是矢量分量，另一分量的名字
    note: str = ""

    @property
    def label(self) -> str:
        return self.long_name or self.name

    @property
    def ndim(self) -> int:
        """维数。注意：这是**变量本身的维数**，不是绘图平面的维数。"""
        return len(self.dims)

    @property
    def shape2d(self) -> Tuple[int, int]:
        """绘图平面的形状（最后两维）。"""
        if len(self.shape) >= 2:
            return int(self.shape[-2]), int(self.shape[-1])
        if len(self.shape) == 1:
            return 1, int(self.shape[0])
        return 0, 0

    @property
    def extra_dims(self) -> Tuple[str, ...]:
        """除绘图平面之外的维度（就是可以「切片」的那些维）。"""
        return tuple(self.dims[:max(0, len(self.dims) - 2)])

    @property
    def caption(self) -> str:
        if self.units:
            return "%s [%s]" % (self.label, self.units)
        return self.label

    @property
    def is_plottable(self) -> bool:
        return self.kind != VarKind.UNKNOWN and not self.is_coordinate


# --------------------------------------------------------------------------
# 判定逻辑
# --------------------------------------------------------------------------
def _norm_unit(u: str) -> str:
    return (u or "").strip().lower().replace("-", "_").replace(" ", "")


def classify_axis(name: str, units: str = "", long_name: str = "",
                  standard_name: str = "", dims: Sequence[str] = (),
                  size: int = 0, values=None, axis: str = "") -> AxisInfo:
    """判断一根轴的语义。优先级：units / standard_name / axis → 变量名兜底。"""
    nu = _norm_unit(units)
    sn = (standard_name or "").strip().lower()
    ax_code = (axis or "").strip().lower()
    nm = name.strip()
    low = nm.lower()

    role, reason = AxisRole.OTHER, ""

    if nu in _LON_UNITS:
        role, reason = AxisRole.LON, "units=%s" % units
    elif nu in _LAT_UNITS:
        role, reason = AxisRole.LAT, "units=%s" % units
    elif sn == "longitude":
        role, reason = AxisRole.LON, "standard_name=longitude"
    elif sn == "latitude":
        role, reason = AxisRole.LAT, "standard_name=latitude"
    elif sn in _PROJ_STD_NAMES:
        # CF 投影坐标：即使变量名是 x/y 或 axis=X/Y，也不能当作经纬度
        role, reason = AxisRole.OTHER, "standard_name=%s（投影坐标）" % sn
    elif low in ("x", "y") and nu in _PROJ_UNITS:
        role, reason = AxisRole.OTHER, "投影平面坐标 units=%s（非经纬度）" % units
    elif nm in _LON_NAMES or low in _LON_NAMES:
        role, reason = AxisRole.LON, "变量名兜底"
    elif nm in _LAT_NAMES or low in _LAT_NAMES:
        role, reason = AxisRole.LAT, "变量名兜底"
    elif sn in ("time", "forecast_reference_time") or low in _TIME_NAMES:
        role, reason = AxisRole.TIME, "standard_name/变量名=time"
    elif any(h in nu for h in _TIME_HINTS) and "since" in nu:
        role, reason = AxisRole.TIME, "units 含 since 时间单位"
    elif sn in _VERT_STD_NAMES:
        role, reason = AxisRole.VERT, "standard_name=%s" % sn
    elif ax_code == "z":
        role, reason = AxisRole.VERT, "axis=Z"
    elif nu in _VERT_HINTS:
        role, reason = AxisRole.VERT, "units=%s" % units
    else:
        # 名字里带 depth/level/pressure/altitude 等完整词才算垂向
        tokens = [t for t in re.split(r"[^a-z0-9]+", low) if t]
        if any(t in _VERT_TOKENS for t in tokens):
            role, reason = AxisRole.VERT, "变量名含垂向关键词"

    # 兜底：名字叫 lon/lat 但单位是 degrees（未区分东南西北）
    if role is AxisRole.OTHER and nu in ("degrees", "degree", "deg"):
        if any(k in low for k in ("lon", "lon_", "_lon")):
            role, reason = AxisRole.LON, "units=degrees + 变量名含 lon"
        elif any(k in low for k in ("lat", "lat_", "_lat")):
            role, reason = AxisRole.LAT, "units=degrees + 变量名含 lat"

    return AxisInfo(name=name, role=role, size=size, units=units or "",
                    long_name=long_name or "", values=values, reason=reason)


def classify_variable(name: str, dim_roles: Sequence[AxisRole],
                      ndim: int, role_of: Dict[str, AxisRole]) -> VarKind:
    """根据各维的语义判定变量的可绘图类型。"""
    if ndim == 0:
        return VarKind.UNKNOWN
    if ndim == 1:
        r = dim_roles[0] if dim_roles else AxisRole.OTHER
        if r is AxisRole.TIME:
            return VarKind.TIMESERIES
        if r is AxisRole.VERT:
            return VarKind.PROFILE_1D
        return VarKind.LINE_1D
    if ndim == 2:
        last = dim_roles[-1] if ndim >= 1 else AxisRole.OTHER
        prev = dim_roles[-2] if ndim >= 2 else AxisRole.OTHER
        pair = {prev, last}
        if pair == {AxisRole.LAT, AxisRole.LON}:
            return VarKind.LONLAT_FIELD
        if pair == {AxisRole.LON, AxisRole.TIME}:
            return VarKind.LONTIME
        if pair == {AxisRole.LAT, AxisRole.TIME}:
            return VarKind.LATTIME
        if pair == {AxisRole.LON, AxisRole.VERT}:
            return VarKind.LONVERT
        if pair == {AxisRole.LAT, AxisRole.VERT}:
            return VarKind.LATVERT
        if AxisRole.TIME in pair:
            return VarKind.TIMESERIES
        # 两个坐标都是 OTHER 且没有任何经纬度特征：普通 2D 矩阵，不再盲目当经纬场
        return VarKind.UNKNOWN
    # ndim >= 3：取最后两维作为绘图平面，其余作为可切片维度
    last = dim_roles[-1]
    prev = dim_roles[-2]
    pair = {prev, last}
    if pair == {AxisRole.LAT, AxisRole.LON}:
        return VarKind.LONLAT_FIELD
    if AxisRole.LON in pair and AxisRole.TIME in pair:
        return VarKind.LONTIME
    if AxisRole.LAT in pair and AxisRole.TIME in pair:
        return VarKind.LATTIME
    if AxisRole.LON in pair and AxisRole.VERT in pair:
        return VarKind.LONVERT
    if AxisRole.LAT in pair and AxisRole.VERT in pair:
        return VarKind.LATVERT
    return VarKind.UNKNOWN


_VECTOR_BASE = re.compile(r"^(.*?)(?:_)?(u|v|east|north|ew|ns|merid|zonal|meridional)$", re.I)
_VECTOR_PAIR_HINT = [
    ("u", "v"), ("u10", "v10"), ("uwnd", "vwnd"), ("east", "north"),
    ("uo", "vo"), ("us", "vs"), ("u_velocity", "v_velocity"),
    ("water_u", "water_v"), ("u_component", "v_component"),
]


def find_vector_partner(name: str, names: Sequence[str]) -> Optional[str]:
    """找出矢量分量的配对变量（u↔v / U10↔V10 / east↔north / uo↔vo …，大小写不敏感）。"""
    low = name.lower()
    by_low = {n.lower(): n for n in names}

    for a, b in _VECTOR_PAIR_HINT:
        if low == a and b in by_low:
            return by_low[b]
        if low == b and a in by_low:
            return by_low[a]
        # 仅在有下划线分隔或长度>=2 时按后缀匹配，避免 tau↔tav 这类误配
        if len(a) >= 2 or low.endswith("_" + a):
            if low.endswith(a):
                stem = low[:-len(a)]
                cand = (stem + b) if (not stem or stem.endswith("_")) else ""
                if cand and cand in by_low:
                    return by_low[cand]
        if len(b) >= 2 or low.endswith("_" + b):
            if low.endswith(b):
                stem = low[:-len(b)]
                cand = (stem + a) if (not stem or stem.endswith("_")) else ""
                if cand and cand in by_low:
                    return by_low[cand]

    m = _VECTOR_BASE.match(low)
    if m and (m.group(1) or m.group(2).lower() in ("u", "v")):
        stem = m.group(1).rstrip("_")
        # 需要显式下划线或完整词，避免普通单词结尾误判
        if stem and not low.endswith("_" + m.group(2).lower()) \
                and m.group(2).lower() in ("u", "v"):
            return None
        other = "v" if m.group(2).lower() in ("u", "east", "ew", "zonal") else "u"
        for cand in (((stem + "_" + other) if stem else other),
                     ((stem + other) if stem else other)):
            if cand in by_low and by_low[cand] != name:
                return by_low[cand]
    return None


def _is_int_dtype(dtype) -> bool:
    """判断 dtype 是否为整型（用于识别 CF packed 整型变量）。"""
    if dtype is None:
        return False
    dt = str(dtype).strip().lower().lstrip("<>=|")
    if any(k in dt for k in ("int", "uint")):
        return True
    return dt in ("i1", "i2", "i4", "i8", "u1", "u2", "u4", "u8", "b", "b1")


def _unpack_pair(lo: float, hi: float, attrs: Dict[str, object]) -> Tuple[float, float]:
    """按 CF 的 packed 规则把原始 valid_min/valid_max 解成物理值。"""
    sf = attrs.get("scale_factor")
    of = attrs.get("add_offset")
    scale = 1.0 if sf is None else float(sf)
    offset = 0.0 if of is None else float(of)
    a = lo * scale + offset
    b = hi * scale + offset
    return (min(a, b), max(a, b))


def detect_suggested_range(attrs: Dict[str, object],
                           dtype=None) -> Optional[Tuple[float, float]]:
    """
    从变量属性里挖出「建议色标范围」。OBPG 产品自带这类线索，直接用能省事。

    注意 CF 规范差异：`display_min/display_max`、`actual_range` 通常是物理值；
    而 `valid_min/valid_max` 是 packed 原始存储值，若变量带 scale_factor/add_offset
    且为 packed 整型，必须先用 raw * scale_factor + add_offset 解包成物理范围。
    """
    has_scale = ("scale_factor" in attrs or "add_offset" in attrs)
    # 未显式给 dtype 时，只要带 packing 属性就按 packed 处理（兼容纯属性调用）
    packed = has_scale and (dtype is None or _is_int_dtype(dtype))
    pairs = [
        ("display_min", "display_max"),
        ("valid_min", "valid_max"),
        ("suggested_image_scaling_minimum", "suggested_image_scaling_maximum"),
        ("data_minimum", "data_maximum"),
        ("actual_range", None),
    ]
    for lo, hi in pairs:
        if hi is None:
            v = attrs.get(lo)
            if isinstance(v, (list, tuple)) and len(v) == 2:
                try:
                    a, b = float(v[0]), float(v[1])
                    if b > a:
                        return a, b
                except Exception:
                    pass
            continue
        if lo in attrs and hi in attrs:
            try:
                a, b = float(attrs[lo]), float(attrs[hi])
                if b > a:
                    if lo == "valid_min" and packed:
                        a, b = _unpack_pair(a, b, attrs)
                    if b > a:
                        return a, b
            except Exception:
                pass
    return None


def detect_fill_value(attrs: Dict[str, object]) -> Optional[float]:
    for key in ("_FillValue", "missing_value", "fill_value"):
        if key in attrs:
            val = attrs[key]
            try:
                if hasattr(val, "__len__") and not isinstance(val, (str, bytes)):
                    if len(val) == 0:
                        continue
                    val = val[0]
                return float(val)
            except Exception:
                return None
    return None
