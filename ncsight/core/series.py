# -*- coding: utf-8 -*-
"""
多文件时序构建
==============
**这是"把一堆逐日卫星数据变成一条时间序列"的核心。**

实际科研里最常见的形态是：一个变量、很多天的 L3 逐日产品（文件名里带日期），
想直接看它的区域平均随时间怎么变、有没有趋势、周期是多少。
传统做法要先写脚本循环读文件、算区域平均、拼时间轴 —— 门槛就在这儿。

本模块处理三件事：

1. **时间识别**（三级兜底，这是最容易出错的地方）
   ① 文件里的 time 变量 + units（最可靠）
   ② 文件名里的日期（逐日产品靠这个，形如 ...20180105... 或 ....2018005.）
   ③ 都没有 → 用样本序号，并在结果里明确标注"时间轴为序号"
2. **统一网格**：不同文件的网格可能不同（甚至分辨率不同），
   统一先裁到共同区域、再用固定的抽样步长，保证每个时次的空间权重一致
3. **区域/点统计**：区域平均默认按 cos(纬度) 加权 —— 等距圆柱网格上
   高纬度的格点代表更小的面积，不加权会系统性偏冷/偏暖

产出 `TimeSeries`（时间 + 值 + 单位 + 元信息），后续所有指标都作用在它上面。

工业化扩展（Phase 2）：
  * 逐文件质量标记过滤（如 qual_sst ∈ 0:1）；
  * 逐时次有效像元覆盖率 `valid_fraction` 与低覆盖跳过阈值；
  * 多进程并行抽取（Windows spawn 安全：worker 为模块顶层可 pickle 函数）；
  * JSONL 断点续跑缓存（键包含路径、mtime、size 与全部计算参数）。
"""

from __future__ import annotations

import glob
import hashlib
import json
import os
import re
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

from .detect import AxisRole
from .reader import FieldData, NcSource, NcSourceError

#: 空间统计方式
STATS = [
    ("mean", "区域平均"),
    ("median", "区域中位数"),
    ("max", "区域最大"),
    ("min", "区域最小"),
    ("std", "区域标准差"),
    ("p90", "区域 90 分位"),
    ("p10", "区域 10 分位"),
]


class SeriesCancelledError(RuntimeError):
    """时序构建被取消回调叫停。"""


# ----------------------------------------------------------------------
# 文件名日期识别
# ----------------------------------------------------------------------
_PATTERNS: List[Tuple[re.Pattern, str]] = [
    # 19xx/20xx: 20180105 / 2018-01-05 / 1998_07_15
    (re.compile(r"((?:19|20)\d{2})[-_.]?(\d{2})[-_.]?(\d{2})"), "ymd"),
    # 年积日：.2018005. 或 _1998005_
    (re.compile(r"[-_.]((?:19|20)\d{2})(\d{3})[-_.]"), "ydoy"),
    # 只有年月：2018-01 / 199801
    (re.compile(r"((?:19|20)\d{2})[-_.]?(\d{2})(?!\d)"), "ym"),
]


def parse_date_from_name(path: str) -> Optional[np.datetime64]:
    """
    从文件名里抠日期。逐日卫星产品的文件名几乎都带 YYYYMMDD 或 YYYYDDD。

    支持：
        20180105                  形如 JPSS1_VIIRS.20180105.L3m.DAY...
        2018-01-05 / 2018_01_05
        .2018005.                 年积日
        2018-01                   只有年月 → 取当月 1 日
    """
    name = os.path.basename(path)
    stem = os.path.splitext(name)[0]

    for pat, kind in _PATTERNS:
        m = pat.search(stem)
        if not m:
            continue
        try:
            if kind == "ymd":
                y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
                if 1 <= mo <= 12 and 1 <= d <= 31:
                    return np.datetime64("%04d-%02d-%02d" % (y, mo, d), "s")
            elif kind == "ydoy":
                y, doy = int(m.group(1)), int(m.group(2))
                if 1 <= doy <= 366:
                    return (np.datetime64("%04d-01-01" % y, "s")
                            + np.timedelta64(doy - 1, "D"))
            elif kind == "ym":
                y, mo = int(m.group(1)), int(m.group(2))
                if 1 <= mo <= 12:
                    return np.datetime64("%04d-%02d-01" % (y, mo), "s")
        except Exception:                               # noqa: BLE001
            continue
    return None


# ----------------------------------------------------------------------
def decode_time_axis(source: NcSource) -> Optional[np.ndarray]:
    """
    读文件里的时间轴，返回 datetime64 数组；读不到返回 None。

    优先用 CF 的 units（'days since 1981-01-01' 之类），
    netCDF4 能直接转；非标准日历（360_day 等）走 cftime。
    """
    for name in ("time", "Time", "TIME", "t", "date", "Date", "times"):
        if name not in source.ds.variables:
            continue
        var = source.ds.variables[name]
        units = getattr(var, "units", None)
        if not units:
            continue
        try:
            raw = np.asarray(var[:]).ravel()
        except Exception:                               # noqa: BLE001
            continue
        calendar = getattr(var, "calendar", "standard")
        try:
            import netCDF4
            dts = netCDF4.num2date(raw, units, calendar,
                                   only_use_cftime_datetimes=False)
            out = []
            for d in np.atleast_1d(dts):
                try:
                    out.append(np.datetime64(
                        "%04d-%02d-%02dT%02d:%02d:%02d" % (
                            d.year, d.month, d.day,
                            getattr(d, "hour", 0), getattr(d, "minute", 0),
                            getattr(d, "second", 0)), "s"))
                except Exception:                       # noqa: BLE001
                    out.append(np.datetime64("NaT"))
            arr = np.array(out, dtype="datetime64[s]")
            if np.any(~np.isnat(arr)):
                return arr
        except Exception:                               # noqa: BLE001
            continue
    return None


# ----------------------------------------------------------------------
@dataclass
class TimeSeries:
    """一条时间序列：时间 + 值 + 元信息。所有指标都作用在它上面。"""

    time: np.ndarray                       # datetime64[s]
    values: np.ndarray                     # float64
    label: str = ""                        # 图例名
    units: str = ""
    long_name: str = ""
    variable: str = ""
    stat: str = "mean"
    region: Optional[List[float]] = None
    time_source: str = "index"             # metavar: 时间轴的来源
    meta: Dict[str, object] = field(default_factory=dict)
    #: 每个时次的有效像元占比（0.0~1.0）；旧数据源可为 None
    valid_fraction: Optional[np.ndarray] = None

    # ---------------------------------------------------------------
    def __len__(self) -> int:
        return int(self.values.size)

    @property
    def valid(self) -> np.ndarray:
        return np.isfinite(self.values)

    def _fraction_sliced(self, mask) -> Optional[np.ndarray]:
        if self.valid_fraction is None:
            return None
        frac = np.asarray(self.valid_fraction, dtype="float64")
        if frac.size != np.asarray(self.values).size:
            return None
        return frac[mask]

    def clean(self) -> "TimeSeries":
        m = self.valid
        # 同步剔除时间为 NaT 的样本，避免污染后续趋势/MK/Sen 指标
        t = np.asarray(self.time)
        if np.issubdtype(t.dtype, np.datetime64):
            m = m & ~np.isnat(t)
        return TimeSeries(
            time=self.time[m], values=self.values[m].astype("float64"),
            label=self.label, units=self.units, long_name=self.long_name,
            variable=self.variable, stat=self.stat, region=self.region,
            time_source=self.time_source, meta=dict(self.meta),
            valid_fraction=self._fraction_sliced(m))

    def sort(self) -> "TimeSeries":
        idx = np.argsort(self.time)
        frac = None
        if self.valid_fraction is not None:
            arr = np.asarray(self.valid_fraction, dtype="float64")
            if arr.size == np.asarray(self.values).size:
                frac = arr[idx]
        return TimeSeries(
            time=self.time[idx], values=self.values[idx],
            label=self.label, units=self.units, long_name=self.long_name,
            variable=self.variable, stat=self.stat, region=self.region,
            time_source=self.time_source, meta=dict(self.meta),
            valid_fraction=frac)

    def t_years(self) -> np.ndarray:
        """时间换算成"年"（浮点，保留亚日精度），用于线性回归。"""
        return self.t_days() / 365.2425

    def t_days(self) -> np.ndarray:
        """时间换算成"天"（浮点，保留亚日秒级精度）。"""
        t = self.time.astype("datetime64[s]")
        sec = t.astype("int64").astype("float64")
        # NaT 在 int64 中是极小负数：必须转成 NaN，绝不能让 -1.7e9 漏进回归/趋势
        if np.issubdtype(np.asarray(t).dtype, np.datetime64):
            sec = np.where(np.isnat(t), np.nan, sec)
        return sec / 86400.0

    def stats(self) -> Dict[str, float]:
        v = self.values[self.valid]
        if v.size == 0:
            return {"n": 0}
        return {
            "n": int(v.size),
            "mean": float(np.mean(v)),
            "std": float(np.std(v, ddof=1)) if v.size > 1 else 0.0,
            "min": float(np.min(v)),
            "max": float(np.max(v)),
            "median": float(np.median(v)),
        }

    def caption(self) -> str:
        s = self.label or self.long_name or self.variable or "值"
        return "%s [%s]" % (s, self.units) if self.units else s


# ----------------------------------------------------------------------
# 空间统计 / 质量过滤辅助（模块级，供单进程与多进程 worker 共用）
# ----------------------------------------------------------------------
def _parse_quality_levels(accept: str) -> Optional[set]:
    """把 "0:2" / "0,1,2" 解析为整数等级集合；格式非法返回 None。"""
    text = str(accept if accept is not None else "").strip()
    if not text:
        return None
    try:
        if ":" in text:
            a, b = text.split(":", 1)
            lo, hi = int(float(a)), int(float(b))
            return set(range(min(lo, hi), max(lo, hi) + 1))
        return {int(float(t)) for t in text.replace(";", ",").split(",")
                if t.strip()}
    except (TypeError, ValueError):
        return None


def _apply_quality(fd: FieldData, source: NcSource, quality_var: str,
                   levels: Optional[set], select: Dict[str, int],
                   window: Optional[Dict[str, tuple]],
                   warnings: List[str]) -> Optional[FieldData]:
    """
    用质量标记变量过滤二维场；返回过滤后的场。
    质量变量缺失 → 写入警告并原样返回；形状不一致 → 写入警告并返回 None 表示应跳过。
    """
    if not quality_var or levels is None:
        return fd
    if quality_var not in source.ds.variables:
        warnings.append("文件 %s 缺少质量变量 %s，未应用质量过滤"
                        % (os.path.basename(source.path), quality_var))
        return fd
    try:
        qfd = source.read_field(quality_var, select, window=window)
    except Exception as exc:                            # noqa: BLE001
        warnings.append("文件 %s 读取质量变量 %s 失败，未应用质量过滤：%s"
                        % (os.path.basename(source.path), quality_var, exc))
        return fd
    qvals = np.asarray(qfd.values, dtype="float64")
    vals = np.asarray(fd.values, dtype="float64")
    if qvals.shape != vals.shape:
        warnings.append("文件 %s 质量变量 %s 形状 %s 与主变量 %s 不一致，已跳过"
                        % (os.path.basename(source.path), quality_var,
                           qvals.shape, vals.shape))
        return None
    keep = np.isfinite(qvals) & np.isin(qvals, sorted(levels))
    return FieldData(
        name=fd.name, values=np.where(keep, vals, np.nan),
        x=fd.x, y=fd.y, x_name=fd.x_name, y_name=fd.y_name,
        x_role=fd.x_role, y_role=fd.y_role,
        long_name=fd.long_name, units=fd.units, dims=fd.dims,
        select=dict(fd.select), attrs=dict(fd.attrs),
    )


def _spatial_subset_fd(fd: FieldData, region: Optional[Sequence[float]],
                       point: Optional[Sequence[float]], max_cells: int,
                       already_windowed: bool = False) -> FieldData:
    """裁到指定区域/点，并按固定上限降采样（跨文件步长一致）。"""
    from .grid import coarsen_field, subset_bbox

    # ★ 先降采样再裁切：这样所有文件用的是同一个步长，
    #   各时次的空间权重完全一致，序列才可比。
    if max_cells > 0 and not already_windowed and point is None:
        fd = coarsen_field(fd, max_cells)

    if point is not None and fd.x is not None and fd.y is not None:
        lon, lat = float(point[0]), float(point[1])
        if fd.x_role is AxisRole.LAT and fd.y_role is AxisRole.LON:
            xi = int(np.argmin(np.abs(np.asarray(fd.x, dtype="float64") - lat)))
            yi = int(np.argmin(np.abs(np.asarray(fd.y, dtype="float64") - lon)))
        else:
            xi = int(np.argmin(np.abs(np.asarray(fd.x, dtype="float64") - lon)))
            yi = int(np.argmin(np.abs(np.asarray(fd.y, dtype="float64") - lat)))
        vals = fd.values[yi:yi + 1, xi:xi + 1]
        return FieldData(
            name=fd.name, values=vals, x=fd.x[xi:xi + 1], y=fd.y[yi:yi + 1],
            x_name=fd.x_name, y_name=fd.y_name,
            x_role=fd.x_role, y_role=fd.y_role,
            long_name=fd.long_name, units=fd.units, dims=fd.dims,
            select=dict(fd.select), attrs=dict(fd.attrs))

    if region:
        fd = subset_bbox(fd, region)
    return fd


def _weights_for(fd: FieldData, shape) -> np.ndarray:
    """cos(纬度) 面积权重；拿不到纬度就退化成等权。"""
    try:
        y = np.asarray(fd.y, dtype="float64").ravel()
        if y.size == shape[0] and fd.y_role is AxisRole.LAT:
            w = np.cos(np.deg2rad(y))
            w = np.clip(w, 1e-6, None)
            return np.repeat(w[:, None], shape[1], axis=1)
    except Exception:                                   # noqa: BLE001
        pass
    return np.ones(shape, dtype="float64")


def _reduce_fd(fd: FieldData, stat: str) -> float:
    """按 stat 在空间上归约成一个数（区域平均默认做 cos(纬度) 加权）。"""
    vals = np.asarray(fd.values, dtype="float64")
    if vals.ndim == 1:
        vals = vals[None, :]
    good = np.isfinite(vals)
    if not good.any():
        return float("nan")

    if stat == "mean":
        w = _weights_for(fd, vals.shape)
        w = np.where(good, w, 0.0)
        tot = w.sum()
        if tot <= 0:
            return float("nan")
        return float((np.where(good, vals, 0.0) * w).sum() / tot)

    v = vals[good]
    if stat == "median":
        return float(np.median(v))
    if stat == "max":
        return float(np.max(v))
    if stat == "min":
        return float(np.min(v))
    if stat == "std":
        return float(np.std(v, ddof=1)) if v.size > 1 else 0.0
    if stat == "p90":
        return float(np.percentile(v, 90))
    if stat == "p10":
        return float(np.percentile(v, 10))
    return float(np.mean(v))


def _process_one_file(task: Dict[str, object]) -> Dict[str, object]:
    """
    模块顶层 worker：从单个文件提取全部时次记录（Windows spawn 必须可 pickle）。

    返回 dict：
      path / entries / label / units / long_name / src_kind / time_dim
      bad (tuple 或 None) / skipped_low_coverage / warnings
    """
    path = str(task["path"])
    variable = str(task["variable"])
    region = task.get("region")
    point = task.get("point")
    stat = str(task.get("stat") or "mean")
    max_cells = int(task.get("max_cells") or 0)
    select = dict(task.get("select") or {})
    quality_var = task.get("quality_var")
    quality_accept = str(task.get("quality_accept") or "0:2")
    min_valid_fraction = float(task.get("min_valid_fraction") or 0.0)
    probe = parse_date_from_name(path)

    out: Dict[str, object] = {
        "path": path, "entries": [], "label": "", "units": "",
        "long_name": "", "src_kind": None, "bad": None,
        "skipped_low_coverage": 0, "warnings": [],
    }
    entries: List[tuple] = list(out["entries"])          # type: ignore[arg-type]
    warnings: List[str] = list(out["warnings"])          # type: ignore[arg-type]
    skipped_low = 0
    label = units = long_name = ""
    src_kind = None
    file_ok = False
    q_levels = _parse_quality_levels(quality_accept) if quality_var else None
    if quality_var and q_levels is None:
        warnings.append("质量接受等级格式无效（%s），未应用质量过滤"
                        % quality_accept)

    src = None
    try:
        src = NcSource(path)
        try:
            # ★ 按窗口读 ★
            # 单点模式必须以原始分辨率读取目标点周边的小窗口，
            # 不能在全局降采样后的粗网格上取最近点。
            window = None
            if point is not None:
                lon_p, lat_p = float(point[0]), float(point[1])
                pad = 0.5
                point_bbox = [lon_p - pad, lon_p + pad,
                              lat_p - pad, lat_p + pad]
                try:
                    window = src.plan_read_window(variable, point_bbox, 0)
                except ValueError:
                    vi_p = src.variables.get(variable)
                    if vi_p is None or len(vi_p.dims) < 2:
                        raise
                    ydim_p, xdim_p = vi_p.dims[-2], vi_p.dims[-1]
                    xp = src.read_axis(xdim_p)
                    yp = src.read_axis(ydim_p)
                    xa_p = src.axes.get(xdim_p)
                    ya_p = src.axes.get(ydim_p)
                    if xa_p is not None and ya_p is not None and \
                            xa_p.role is AxisRole.LAT and ya_p.role is AxisRole.LON:
                        xi_p = int(np.argmin(np.abs(xp - lat_p)))
                        yi_p = int(np.argmin(np.abs(yp - lon_p)))
                    else:
                        xi_p = int(np.argmin(np.abs(xp - lon_p)))
                        yi_p = int(np.argmin(np.abs(yp - lat_p)))
                    window = {ydim_p: (yi_p, yi_p + 1, 1),
                              xdim_p: (xi_p, xi_p + 1, 1)}
            else:
                window = src.plan_read_window(variable, region, max_cells)

            # 时间：① 文件内 time 变量  ② 文件名  ③ 序号（仅全无时间时兜底）
            t_arr = decode_time_axis(src)
            t_flat = np.asarray(t_arr).ravel() if (
                t_arr is not None and t_arr.size) else None

            # 多时间步文件支持：非绘图维里的 time 未固定时逐时间步展开
            vi = src.variables.get(variable)
            time_dim = None
            n_steps = 1
            if vi is not None and len(vi.dims) >= 3:
                extra_dims = vi.dims[:-2]
                for d in extra_dims:
                    ai = src.axes.get(d)
                    if (ai and ai.role is AxisRole.TIME) or \
                            d.lower() in ("time", "t", "times", "date"):
                        if d not in select:
                            time_dim = d
                            n_steps = int(
                                vi.shape[list(vi.dims).index(d)])
                        break

            for step in range(max(1, n_steps)):
                sel = dict(select)
                if time_dim is not None:
                    sel[time_dim] = step
                fd = src.read_field(variable, sel, window=window)
                fd_q = _apply_quality(fd, src, quality_var or "", q_levels,
                                      sel, window, warnings)
                if fd_q is None:
                    break
                fd = _spatial_subset_fd(fd_q, region, point, max_cells,
                                        already_windowed=bool(window))

                total_cells = int(np.asarray(fd.values).size)
                valid_cells = int(np.count_nonzero(
                    np.isfinite(np.asarray(fd.values, dtype="float64"))))
                frac = (valid_cells / float(total_cells)) if total_cells else 0.0
                if frac < min_valid_fraction:
                    skipped_low += 1
                    continue

                t = None
                if t_flat is not None and step < t_flat.size:
                    cand = t_flat[step]
                    if not np.isnat(np.datetime64(cand)):
                        t = cand
                        src_kind = src_kind or "variable"
                elif t_flat is not None and n_steps == 1:
                    cand = t_flat[0]
                    if not np.isnat(np.datetime64(cand)):
                        t = cand
                        src_kind = src_kind or "variable"
                if t is None and probe is not None and n_steps == 1:
                    t = probe
                    src_kind = src_kind or "filename"

                val = _reduce_fd(fd, stat)
                if not np.isfinite(val):
                    continue
                entries.append((t, float(val), fd.long_name or variable,
                                fd.units, fd.long_name, os.path.basename(path),
                                float(frac)))
                label = label or fd.long_name or variable
                units = units or fd.units
                long_name = long_name or fd.long_name
                file_ok = True
        finally:
            try:
                src.close()
            except Exception:                           # noqa: BLE001
                pass
            src = None

        if not file_ok:
            if skipped_low > 0:
                out["bad"] = None
            else:
                out["bad"] = (os.path.basename(path), "该时次无有效数据")
        out["label"] = label
        out["units"] = units
        out["long_name"] = long_name
        out["src_kind"] = src_kind
    except Exception as exc:                            # noqa: BLE001
        out["bad"] = (os.path.basename(path), str(exc))
    finally:
        if src is not None:
            try:
                src.close()
            except Exception:                           # noqa: BLE001
                pass
    out["entries"] = entries
    out["skipped_low_coverage"] = skipped_low
    out["warnings"] = warnings
    return out


# ----------------------------------------------------------------------
# 断点续跑 JSONL 缓存辅助
# ----------------------------------------------------------------------
def _cache_key(path: str, stat: str, variable: str,
               region: Optional[Sequence[float]],
               point: Optional[Sequence[float]],
               select: Dict[str, int], max_cells: int,
               quality_var: Optional[str], quality_accept: str,
               min_valid_fraction: float) -> str:
    try:
        st = os.stat(path)
        mtime = int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)))
        size = int(st.st_size)
    except OSError:
        mtime, size = 0, -1
    qual = ("%s:%s" % (quality_var or "", quality_accept or ""))
    desc = "|".join([
        os.path.abspath(path), str(mtime), str(size), str(variable or ""),
        json.dumps(list(region) if region else None, ensure_ascii=False),
        json.dumps(list(point) if point else None, ensure_ascii=False),
        str(stat or ""), qual,
        json.dumps(dict(sorted((select or {}).items())),
                   ensure_ascii=False, default=str),
        str(int(max_cells or 0)), "%.8g" % float(min_valid_fraction or 0.0),
    ])
    return hashlib.sha256(desc.encode("utf-8")).hexdigest()


def _entry_to_record(entry: tuple) -> Dict[str, object]:
    t = entry[0]
    try:
        t_str = None if t is None else str(np.datetime64(t, "s"))
    except Exception:                                   # noqa: BLE001
        t_str = None if t is None else str(t)
    return {
        "time": t_str,
        "value": float(entry[1]),
        "label": entry[2],
        "units": entry[3],
        "long_name": entry[4],
        "file": entry[5],
        "valid_fraction": float(entry[6]),
    }


def _record_to_entry(rec: Dict[str, object]) -> tuple:
    t = rec.get("time")
    if t is not None:
        try:
            t = np.datetime64(str(t), "s")
        except Exception:                               # noqa: BLE001
            t = None
    return (t, float(rec.get("value", float("nan"))),
            str(rec.get("label") or ""), str(rec.get("units") or ""),
            str(rec.get("long_name") or ""), str(rec.get("file") or ""),
            float(rec.get("valid_fraction", 0.0) or 0.0))


def _load_jsonl_cache(cache_path: Optional[str]
                      ) -> Tuple[Dict[str, Dict[str, object]], List[str]]:
    cached: Dict[str, Dict[str, object]] = {}
    warns: List[str] = []
    if not cache_path or not os.path.isfile(cache_path):
        return cached, warns
    try:
        with open(cache_path, "r", encoding="utf-8") as fh:
            for lineno, line in enumerate(fh, 1):
                text = line.strip()
                if not text:
                    continue
                try:
                    obj = json.loads(text)
                except Exception:                       # noqa: BLE001
                    warns.append("缓存文件第 %d 行损坏，已忽略" % lineno)
                    continue
                key = obj.get("key")
                records = obj.get("records")
                if key and isinstance(records, list):
                    cached[str(key)] = {
                        "records": records,
                        "skipped_low_coverage": int(
                            obj.get("skipped_low_coverage") or 0),
                        "time_source": (obj.get("time_source")
                                        or obj.get("src_kind")),
                    }
    except Exception as exc:                            # noqa: BLE001
        warns.append("读取缓存文件失败，已忽略缓存：%s" % exc)
    return cached, warns


def _append_cache_line(cache_path: str, key: str, path: str,
                       records: List[dict], skipped_low_coverage: int = 0,
                       time_source: Optional[str] = None) -> None:
    parent = os.path.dirname(os.path.abspath(cache_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    payload = {
        "key": key,
        "path": os.path.abspath(path),
        "records": records,
        "skipped_low_coverage": int(skipped_low_coverage or 0),
        "time_source": time_source,
        "src_kind": time_source,
    }
    line = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    with open(cache_path, "a", encoding="utf-8") as fh:
        fh.write(line + "\n")


# ----------------------------------------------------------------------
class SeriesBuilder:
    """
    从一批 nc 文件里构建一条时间序列。

    参数
    ----
    paths        : 文件路径列表（顺序无所谓，内部会按时间排序）
    variable     : 变量名。留空则自动挑「主轴变量」（避开 qual_* 之类质量标记）
    region       : [lon_min, lon_max, lat_min, lat_max]，None = 全球
    point        : (lon, lat)，给了就取最近格点（优先于 region）
    stat         : 空间统计方式，见 STATS
    max_cells    : 空间降采样上限。跨文件必须用**同一步长**，
                   否则不同时次的空间权重会不一致
    quality_var  : 可选质量标记变量名（如 qual_sst），配合 quality_accept 过滤
    quality_accept: 质量接受等级，形如 "0:2" 或 "0,1,2"
    min_valid_fraction: 有效像元占比低于该阈值的时次跳过并计数
    workers      : 并行进程数（>1 且文件数 ≥4 时启用 ProcessPoolExecutor）
    cache_path   : JSONL 断点续跑缓存文件路径（None = 不缓存）
    on_cancel    : 返回 True 时优雅停止未开始任务并抛 SeriesCancelledError
    """

    def __init__(self, paths: Sequence[str], variable: str = "",
                 region: Optional[Sequence[float]] = None,
                 point: Optional[Sequence[float]] = None,
                 stat: str = "mean", max_cells: int = 400_000,
                 select: Optional[Dict[str, int]] = None,
                 quality_var: Optional[str] = None,
                 quality_accept: str = "0:2",
                 min_valid_fraction: float = 0.0,
                 workers: int = 1,
                 cache_path: Optional[str] = None,
                 on_cancel: Optional[Callable[[], bool]] = None):
        self.paths = [p for p in paths if p and os.path.exists(p)]
        self.variable = variable
        self.region = list(region) if region else None
        self.point = tuple(point) if point else None
        self.stat = stat if stat in dict(STATS) else "mean"
        self.max_cells = int(max_cells)
        self.select = dict(select or {})
        self.quality_var = quality_var
        self.quality_accept = quality_accept or "0:2"
        self.min_valid_fraction = float(min_valid_fraction or 0.0)
        self.workers = max(1, int(workers or 1))
        self.cache_path = cache_path
        self.on_cancel = on_cancel
        self.warnings: List[str] = []

    # ------------------------------------------------------------------
    @staticmethod
    def expand(patterns: Sequence[str]) -> List[str]:
        """把通配符 / 目录展开成文件列表（方便命令行直接粘一串路径）。"""
        out: List[str] = []
        for p in patterns:
            if os.path.isdir(p):
                out += sorted(glob.glob(os.path.join(p, "*.nc")))
                out += sorted(glob.glob(os.path.join(p, "*.nc4")))
            elif any(ch in p for ch in "*?["):
                out += sorted(glob.glob(p))
            else:
                out.append(p)
        seen, uniq = set(), []
        for p in out:
            ap = os.path.abspath(p)
            if ap not in seen:
                seen.add(ap)
                uniq.append(ap)
        return uniq

    # ------------------------------------------------------------------
    def pick_variable(self, sources: Sequence[NcSource]) -> str:
        """在所有文件的公共可制图变量里挑一个主变量。"""
        if self.variable:
            return self.variable
        first = None
        for s in sources:
            try:
                pf = s.primary_field()
            except Exception:                           # noqa: BLE001
                pf = None
            if pf is not None:
                first = first or pf.name
        if first is None:
            raise NcSourceError("这些文件里没有找到可制图的变量")
        return first

    # ------------------------------------------------------------------
    def _make_task(self, path: str, variable: str) -> Dict[str, object]:
        return {
            "path": path,
            "variable": variable,
            "region": list(self.region) if self.region else None,
            "point": tuple(self.point) if self.point else None,
            "stat": self.stat,
            "max_cells": self.max_cells,
            "select": dict(self.select),
            "quality_var": self.quality_var,
            "quality_accept": self.quality_accept,
            "min_valid_fraction": self.min_valid_fraction,
        }

    def _cache_key_for(self, path: str, variable: str) -> str:
        return _cache_key(
            path, self.stat, variable, self.region, self.point,
            self.select, self.max_cells, self.quality_var,
            self.quality_accept, self.min_valid_fraction)

    def _result_from_cache(self, path: str,
                           cached_obj: object) -> Dict[str, object]:
        if isinstance(cached_obj, dict):
            records = list(cached_obj.get("records") or [])
            skipped_low = int(cached_obj.get("skipped_low_coverage") or 0)
            src_kind = (cached_obj.get("time_source")
                        or cached_obj.get("src_kind"))
        else:
            records = list(cached_obj or [])
            skipped_low = 0
            src_kind = None
        entries = [_record_to_entry(r) for r in records]
        first = entries[0] if entries else None
        return {
            "path": path, "entries": entries,
            "label": (first[2] if first else ""),
            "units": (first[3] if first else ""),
            "long_name": (first[4] if first else ""),
            "src_kind": src_kind, "bad": None,
            "skipped_low_coverage": skipped_low, "warnings": [],
            "from_cache": True,
        }

    # ------------------------------------------------------------------
    def build(self, progress=None, should_stop=None) -> TimeSeries:
        if not self.paths:
            raise NcSourceError("没有可用的文件")

        cancel = self.on_cancel or should_stop
        if cancel is not None and cancel():
            raise SeriesCancelledError("时序构建已取消")

        # ---- 先确定变量名（留空时从首个可打开文件挑主变量）----
        variable = self.variable
        if not variable:
            for path in self.paths:
                try:
                    with NcSource(path) as src:
                        variable = self.pick_variable([src])
                        break
                except Exception:                       # noqa: BLE001
                    continue
            if not variable:
                raise NcSourceError("所有文件都没能取出变量（%d 个失败）"
                                    % len(self.paths))

        # ---- 缓存加载 + 任务划分 ----
        cached_map: Dict[str, Dict[str, object]] = {}
        if self.cache_path:
            cached_map, cache_warns = _load_jsonl_cache(self.cache_path)
            for w in cache_warns:
                if w not in self.warnings:
                    self.warnings.append(w)

        total = len(self.paths)
        results_by_idx: Dict[int, Dict[str, object]] = {}
        pending: List[Tuple[int, str, str, Dict[str, object]]] = []
        cache_hits = 0
        done_count = 0
        cancelled = False

        for idx, path in enumerate(self.paths):
            if cancel is not None and cancel():
                raise SeriesCancelledError("时序构建已取消")
            key = self._cache_key_for(path, variable) if self.cache_path else ""
            if self.cache_path and key in cached_map:
                results_by_idx[idx] = self._result_from_cache(
                    path, cached_map[key])
                cache_hits += 1
                done_count += 1
                if progress is not None:
                    progress(idx, total, os.path.basename(path))
                continue
            pending.append((idx, path, key, self._make_task(path, variable)))

        # ---- 提取单文件结果：串行或 Windows 安全多进程 ----
        if pending:
            use_pool = (self.workers > 1 and total >= 4
                        and len(pending) >= 2)
            if use_pool:
                max_workers = min(self.workers, os.cpu_count() or 1)
                executor = ProcessPoolExecutor(max_workers=max_workers)
                future_meta: Dict[object, Tuple[int, str, str]] = {}
                try:
                    for idx, path, key, task in pending:
                        if cancel is not None and cancel():
                            cancelled = True
                            break
                        fut = executor.submit(_process_one_file, task)
                        future_meta[fut] = (idx, path, key)
                    pending_futs = set(future_meta.keys())
                    while pending_futs and not cancelled:
                        if cancel is not None and cancel():
                            cancelled = True
                            break
                        done, _ = wait(pending_futs, timeout=0.1,
                                       return_when=FIRST_COMPLETED)
                        for fut in done:
                            pending_futs.discard(fut)
                            idx, path, key = future_meta[fut]
                            try:
                                res = fut.result()
                            except Exception as exc:    # noqa: BLE001
                                res = {
                                    "path": path, "entries": [],
                                    "label": "", "units": "", "long_name": "",
                                    "src_kind": None,
                                    "bad": (os.path.basename(path), str(exc)),
                                    "skipped_low_coverage": 0,
                                    "warnings": [],
                                }
                            results_by_idx[idx] = res
                            if self.cache_path and res.get("entries"):
                                records = [_entry_to_record(e)
                                           for e in res["entries"]]
                                low = int(res.get("skipped_low_coverage") or 0)
                                src_k = res.get("src_kind")
                                cached_map[key] = {
                                    "records": records,
                                    "skipped_low_coverage": low,
                                    "time_source": src_k,
                                }
                                try:
                                    _append_cache_line(self.cache_path, key,
                                                       path, records, low,
                                                       src_k)
                                except Exception as exc:  # noqa: BLE001
                                    self.warnings.append(
                                        "写入缓存失败：%s" % exc)
                            done_count += 1
                            if progress is not None:
                                progress(idx, total, os.path.basename(path))
                    if cancelled:
                        for fut in pending_futs:
                            fut.cancel()
                finally:
                    try:
                        executor.shutdown(wait=True, cancel_futures=True)
                    except TypeError:
                        executor.shutdown(wait=True)
                if cancelled:
                    raise SeriesCancelledError(
                        "时序构建已取消（已完成 %d / %d）"
                        % (done_count, total))
            else:
                for idx, path, key, task in pending:
                    if cancel is not None and cancel():
                        cancelled = True
                        break
                    if progress is not None:
                        progress(idx, total, os.path.basename(path))
                    try:
                        res = _process_one_file(task)
                    except Exception as exc:            # noqa: BLE001
                        res = {
                            "path": path, "entries": [], "label": "",
                            "units": "", "long_name": "", "src_kind": None,
                            "bad": (os.path.basename(path), str(exc)),
                            "skipped_low_coverage": 0, "warnings": [],
                        }
                    results_by_idx[idx] = res
                    if self.cache_path and res.get("entries"):
                        records = [_entry_to_record(e)
                                   for e in res["entries"]]
                        low = int(res.get("skipped_low_coverage") or 0)
                        src_k = res.get("src_kind")
                        cached_map[key] = {
                            "records": records,
                            "skipped_low_coverage": low,
                            "time_source": src_k,
                        }
                        try:
                            _append_cache_line(self.cache_path, key, path,
                                               records, low, src_k)
                        except Exception as exc:        # noqa: BLE001
                            self.warnings.append("写入缓存失败：%s" % exc)
                    done_count += 1
                if cancelled:
                    raise SeriesCancelledError(
                        "时序构建已取消（已完成 %d / %d）"
                        % (done_count, total))

        # ---- 聚合 ----
        entries: List[tuple] = []
        src_kind = None
        label = units = long_name = ""
        bad_files: List[tuple] = []
        skipped_low_coverage = 0

        for idx, path in enumerate(self.paths):
            res = results_by_idx.get(idx)
            if res is None:
                bad_files.append((os.path.basename(path), "未处理"))
                continue
            for w in (res.get("warnings") or []):
                if w not in self.warnings:
                    self.warnings.append(w)
            skipped_low_coverage += int(res.get("skipped_low_coverage") or 0)
            bad = res.get("bad")
            if bad:
                bad_files.append(tuple(bad))
            for entry in (res.get("entries") or []):
                entries.append(entry)
                if entry[0] is not None and not np.isnat(np.datetime64(entry[0])):
                    if res.get("src_kind"):
                        src_kind = src_kind or str(res.get("src_kind"))
                    else:
                        src_kind = src_kind or "filename"
                label = label or str(res.get("label") or "")
                units = units or str(res.get("units") or "")
                long_name = long_name or str(res.get("long_name") or "")

        if not entries:
            if skipped_low_coverage > 0:
                raise NcSourceError(
                    "所有文件的有效像元覆盖率均低于阈值 %.2f（跳过 %d 个时次）"
                    % (self.min_valid_fraction, skipped_low_coverage))
            raise NcSourceError("所有文件都没能取出数据（%d 个失败）"
                                % len(bad_files))

        # —— 时间轴整理：逐条校验时间，绝不让 NaT 混进有效序列 ——
        skipped_no_time: List[str] = []
        valid_entries = [e for e in entries
                         if e[0] is not None
                         and not np.isnat(np.datetime64(e[0]))]
        if not valid_entries:
            # 全部文件都没有可识别时间 → 才兜底为样本序号
            self.warnings.append("未能从文件或文件名识别时间，横轴改用样本序号")
            base = np.datetime64("1970-01-01", "s")
            times = [base + np.timedelta64(k, "D")
                     for k in range(len(entries))]
            values = [e[1] for e in entries]
            fractions = [e[6] for e in entries]
            accepted_entries = entries
            src_kind = "index"
        else:
            times = [e[0] for e in valid_entries]
            values = [e[1] for e in valid_entries]
            fractions = [e[6] for e in valid_entries]
            accepted_entries = valid_entries
            missing = [e for e in entries
                       if e[0] is None or np.isnat(np.datetime64(e[0]))]
            seen_skip = set()
            for e in missing:
                fn = e[5]
                if fn not in seen_skip:
                    seen_skip.add(fn)
                    skipped_no_time.append(fn)
            if skipped_no_time:
                self.warnings.append(
                    "%d 个文件缺少可识别时间，已跳过：%s"
                    % (len(skipped_no_time), ", ".join(skipped_no_time)))

        if src_kind is None:
            src_kind = "index"
        ok_files = len({e[5] for e in accepted_entries})
        if bad_files:
            self.warnings.append("%d 个文件被跳过" % len(bad_files))

        ts = TimeSeries(
            time=np.array(times, dtype="datetime64[s]"),
            values=np.array(values, dtype="float64"),
            label="%s %s" % (label or variable,
                             {"mean": "区域平均", "median": "区域中位数",
                              "max": "区域最大", "min": "区域最小",
                              "std": "区域标准差", "p90": "区域90分位",
                              "p10": "区域10分位"}.get(self.stat, "")),
            units=units, long_name=long_name, variable=variable,
            stat=self.stat, region=self.region, time_source=src_kind,
            meta={"n_files": len(self.paths), "n_ok": ok_files,
                  "n_bad": len(bad_files), "bad_files": bad_files[:20],
                  "skipped_no_time": skipped_no_time,
                  "skipped_low_coverage": int(skipped_low_coverage),
                  "warnings": list(self.warnings),
                  "point": self.point,
                  "quality_var": self.quality_var,
                  "quality_accept": self.quality_accept,
                  "min_valid_fraction": self.min_valid_fraction,
                  "workers": self.workers,
                  "cache_hits": cache_hits},
            valid_fraction=np.array(fractions, dtype="float64"),
        ).sort()
        return ts

    # ------------------------------------------------------------------
    def _spatial_subset(self, fd, already_windowed: bool = False):
        """裁到指定区域/点，并按固定上限降采样（跨文件步长一致）。"""
        return _spatial_subset_fd(fd, self.region, self.point,
                                  self.max_cells, already_windowed)

    # ------------------------------------------------------------------
    def _reduce(self, fd) -> float:
        """按 stat 在空间上归约成一个数（区域平均默认做 cos(纬度) 加权）。"""
        return _reduce_fd(fd, self.stat)

    @staticmethod
    def _weights(fd, shape) -> np.ndarray:
        """cos(纬度) 面积权重；拿不到纬度就退化成等权。"""
        return _weights_for(fd, shape)
