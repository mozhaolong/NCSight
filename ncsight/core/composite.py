# -*- coding: utf-8 -*-
"""
多文件空间合成去云
==================

把同一变量的一批逐日/多时次 netCDF 二维场，按像元做时间维合成：
  * mean / median / min / max / std / count 六种统计；
  * 逐文件流式累加，常驻内存只保留固定几个单场数组，绝不把所有文件堆叠进内存；
  * 支持按时间窗口（8 日 / 自然月 / 全部）分组；
  * 可选质量标记变量过滤（如 qual_sst ∈ 0:2）；
  * 每个文件单独按 bbox / max_cells 规划读取窗口，坏文件自动跳过并记录诊断；
  * 支持取消回调与进度回调。

本模块属于 ncsight.core，禁止引入任何 GUI 依赖。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

from .grid import subset_bbox
from .reader import FieldData, NcSource, NcSourceError
from .series import _parse_quality_levels, parse_date_from_name


#: median 模式允许暂存的总元素数上限（float64 约 320MB / float32 约 160MB）
MEDIAN_SAFE_ELEMENTS = 40_000_000

#: 支持的空间合成统计方式
COMPOSITE_STATS = ("mean", "median", "min", "max", "std", "count")


class CompositeCancelledError(RuntimeError):
    """用户在空间合成过程中触发取消。"""


@dataclass
class CompositeResult:
    """一次多文件空间合成的结果与诊断信息。"""

    field: FieldData
    valid_count: FieldData
    n_files: int
    n_ok: int
    skipped: List[Tuple[str, str]] = field(default_factory=list)
    stat: str = "mean"
    period_label: str = ""
    warnings: List[str] = field(default_factory=list)


# --------------------------------------------------------------------------
# 分组与标签
# --------------------------------------------------------------------------
def _fmt_day(d: np.datetime64) -> str:
    return str(np.datetime_as_string(d.astype("datetime64[D]"), unit="D"))


def _period_label(paths: Sequence[str]) -> str:
    """根据文件日期生成人类可读的合成时段标签。"""
    dated = [(parse_date_from_name(p), p) for p in paths]
    vals = [d for d, _ in dated if d is not None]
    if not vals:
        return "全部 %d 个文件" % len(paths)
    days = sorted({np.datetime64(d, "D") for d in vals})
    lo, hi = days[0], days[-1]
    months = {str(d.astype("datetime64[M]")) for d in days}
    span = int((hi - lo).astype("timedelta64[D]").astype(int)) + 1
    if span <= 8:
        return "%s ~ %s（%d日合成）" % (_fmt_day(lo), _fmt_day(hi), span)
    if len(months) == 1:
        return "%s（月合成）" % next(iter(months))
    return "%s ~ %s（%d 个文件合成）" % (_fmt_day(lo), _fmt_day(hi), len(paths))


def group_paths_by_period(paths: Sequence[str],
                          period: str = "8d") -> List[Tuple[str, List[str]]]:
    """
    将文件按时间排序并切分为 8 日窗口 / 自然月 / 全量合并。

    返回 [(时段标签, [路径...]), ...]，标签与 CompositeResult.period_label 一致。
    """
    key = str(period or "all").strip().lower()
    if key not in ("all", "8d", "monthly"):
        raise ValueError("未知的分组周期：%s（可选：all / 8d / monthly）" % period)

    path_list = [str(p) for p in paths if p]
    if not path_list:
        return []
    if key == "all":
        ordered = _sort_by_date(path_list)
        return [(_period_label(ordered), ordered)]

    dated: List[Tuple[np.datetime64, str]] = []
    undated: List[str] = []
    for p in path_list:
        d = parse_date_from_name(p)
        if d is None:
            undated.append(p)
        else:
            dated.append((np.datetime64(d, "D"), p))
    dated.sort(key=lambda it: (it[0], os.path.basename(it[1])))

    groups: List[Tuple[str, List[str]]] = []
    if dated:
        if key == "monthly":
            buckets: Dict[str, List[str]] = {}
            order: List[str] = []
            for d, p in dated:
                mkey = str(d.astype("datetime64[M]"))
                if mkey not in buckets:
                    buckets[mkey] = []
                    order.append(mkey)
                buckets[mkey].append(p)
            for mkey in order:
                groups.append(("%s（月合成）" % mkey, buckets[mkey]))
        else:
            first_day = dated[0][0]
            buckets8: Dict[int, List[Tuple[np.datetime64, str]]] = {}
            for d, p in dated:
                offset = int((d - first_day).astype("timedelta64[D]").astype(int))
                buckets8.setdefault(offset // 8, []).append((d, p))
            for idx in sorted(buckets8):
                items = buckets8[idx]
                gpaths = [p for _d, p in items]
                groups.append((_period_label(gpaths), gpaths))
    if undated:
        ordered = sorted(undated, key=os.path.basename)
        groups.append(("未知日期（%d 个文件）" % len(ordered), ordered))
    return groups


def _sort_by_date(paths: Sequence[str]) -> List[str]:
    """按文件名日期排序；无日期的排在最后并保持名称顺序。"""
    def sort_key(p: str):
        d = parse_date_from_name(p)
        if d is None:
            return (1, np.datetime64("9999-12-31", "D"), os.path.basename(p))
        return (0, np.datetime64(d, "D"), os.path.basename(p))
    return sorted([str(p) for p in paths], key=sort_key)


def _parse_bound(value) -> Optional[np.datetime64]:
    if value is None or value == "":
        return None
    try:
        return np.datetime64(str(value), "D")
    except Exception as exc:                        # noqa: BLE001
        raise ValueError("无法解析日期：%s（%s）" % (value, exc)) from exc


def _warn(warnings: List[str], msg: str) -> None:
    if msg and msg not in warnings:
        warnings.append(msg)


def _copy_field(fd: FieldData, values: np.ndarray, name: Optional[str] = None,
                long_name: Optional[str] = None,
                units: Optional[str] = None) -> FieldData:
    return FieldData(
        name=name if name is not None else fd.name,
        values=np.asarray(values, dtype="float64"),
        x=fd.x, y=fd.y,
        x_name=fd.x_name, y_name=fd.y_name,
        x_role=fd.x_role, y_role=fd.y_role,
        long_name=long_name if long_name is not None else fd.long_name,
        units=units if units is not None else fd.units,
        dims=fd.dims, select=dict(fd.select), attrs=dict(fd.attrs),
    )


# --------------------------------------------------------------------------
# 主引擎
# --------------------------------------------------------------------------
def spatial_composite(
    paths: Sequence[str],
    variable: str = "",
    stat: str = "mean",
    bbox: Optional[Sequence[float]] = None,
    select: Optional[Dict[str, int]] = None,
    quality_var: Optional[str] = None,
    quality_accept: str = "0:2",
    max_cells: int = 0,
    date_start=None,
    date_end=None,
    min_count: int = 1,
    progress: Optional[Callable[[int, int, str], None]] = None,
    on_cancel: Optional[Callable[[], bool]] = None,
) -> CompositeResult:
    """
    对一批同名变量的二维场做流式空间合成。

    所有统计方式都逐文件读取后立即累加到固定大小的累加器；
    median 需要暂存观测，若总元素超过安全阈值会自动按统一步长降采样并写入警告。
    """
    stat_name = str(stat or "mean").strip().lower()
    if stat_name not in COMPOSITE_STATS:
        raise ValueError("未知的合成统计方式：%s（可选：%s）"
                         % (stat, " / ".join(COMPOSITE_STATS)))

    paths = [str(p) for p in paths if p]
    warnings: List[str] = []
    skipped: List[Tuple[str, str]] = []
    if not paths:
        raise NcSourceError("没有可用于空间合成的文件")

    d0, d1 = _parse_bound(date_start), _parse_bound(date_end)
    if d0 is not None and d1 is not None and d1 < d0:
        d0, d1 = d1, d0
    considered: List[str] = []
    for p in _sort_by_date(paths):
        pd = parse_date_from_name(p)
        if pd is not None:
            day = np.datetime64(pd, "D")
            if d0 is not None and day < d0:
                continue
            if d1 is not None and day > d1:
                continue
        considered.append(p)
    if not considered:
        raise NcSourceError("指定日期范围内没有可用的文件")

    # 解析变量名：留空时从第一个可打开文件中挑主变量
    resolved_var = variable or ""
    if not resolved_var:
        for p in considered:
            try:
                with NcSource(p) as src:
                    pf = src.primary_field()
                    if pf is not None:
                        resolved_var = pf.name
                        break
            except Exception as exc:                # noqa: BLE001
                skipped.append((p, "打开失败：%s" % exc))
                _warn(warnings, "文件 %s 打开失败，已跳过：%s"
                      % (os.path.basename(p), exc))
    if not resolved_var:
        raise NcSourceError("这些文件里没有找到可制图的变量")

    selected = dict(select or {})
    q_levels = None
    if quality_var:
        q_levels = _parse_quality_levels(quality_accept)
        if q_levels is None:
            _warn(warnings, "质量接受等级格式无效（%s），未应用质量过滤"
                  % quality_accept)

    # median 安全阈值：先探测首个可读文件的网格形状，超限统一降采样
    effective_max_cells = max(0, int(max_cells or 0))
    median_store_dtype = np.float64
    if stat_name == "median":
        ny0 = nx0 = 0
        for p in considered:
            try:
                with NcSource(p) as src:
                    vi = src.variables.get(resolved_var)
                    if vi is not None and len(vi.dims) >= 2:
                        ny0, nx0 = int(vi.shape[-2]), int(vi.shape[-1])
                        break
            except Exception:                       # noqa: BLE001
                continue
        if ny0 > 0 and nx0 > 0:
            est = ny0 * nx0 * max(1, len(considered))
            if est > MEDIAN_SAFE_ELEMENTS:
                cap = max(1, MEDIAN_SAFE_ELEMENTS // max(1, len(considered)))
                if effective_max_cells <= 0 or effective_max_cells > cap:
                    effective_max_cells = cap
                    median_store_dtype = np.float32
                    _warn(
                        warnings,
                        "median 合成总元素约 %d 超过内存安全阈值 %d，"
                        "已自动按统一步长降采样保护（每文件上限 %d 格点）"
                        % (est, MEDIAN_SAFE_ELEMENTS, cap),
                    )

    min_count_eff = max(1, int(min_count or 1))
    ref_field: Optional[FieldData] = None
    cnt_arr: Optional[np.ndarray] = None
    sum_arr: Optional[np.ndarray] = None
    min_arr: Optional[np.ndarray] = None
    max_arr: Optional[np.ndarray] = None
    w_mean: Optional[np.ndarray] = None
    w_m2: Optional[np.ndarray] = None
    median_stack: List[np.ndarray] = []
    n_ok = 0
    total = len(considered)
    missing_q_reported = False
    bad_q_shape_reported = False

    def _check_cancel(stage: str) -> None:
        if on_cancel is not None and on_cancel():
            raise CompositeCancelledError("空间合成已取消（%s）" % stage)

    for i, path in enumerate(considered):
        _check_cancel("开始读取第 %d 个文件前" % (i + 1))
        if progress is not None:
            try:
                progress(i, total, os.path.basename(path))
            except TypeError:
                progress(i, total)
        src = None
        try:
            src = NcSource(path)
            if resolved_var not in src.variables:
                skipped.append((path, "缺少变量 %s" % resolved_var))
                _warn(warnings, "文件 %s 缺少变量 %s，已跳过"
                      % (os.path.basename(path), resolved_var))
                continue

            window = None
            try:
                window = src.plan_read_window(resolved_var, bbox,
                                              effective_max_cells)
            except ValueError as exc:
                skipped.append((path, "范围裁切失败：%s" % exc))
                _warn(warnings, "文件 %s 范围裁切失败，已跳过：%s"
                      % (os.path.basename(path), exc))
                continue

            fd = src.read_field(resolved_var, selected, window=window)
            if window is None and bbox:
                fd = subset_bbox(fd, bbox)

            vals = np.asarray(fd.values, dtype="float64")

            # 可选质量标记过滤
            if quality_var and q_levels is not None:
                if quality_var not in src.ds.variables:
                    if not missing_q_reported:
                        _warn(warnings, "文件缺少质量变量 %s，这些文件未应用质量过滤"
                              % quality_var)
                        missing_q_reported = True
                else:
                    try:
                        qfd = src.read_field(quality_var, selected, window=window)
                        if window is None and bbox:
                            qfd = subset_bbox(qfd, bbox)
                        # 必须在降采样前与主变量保持逐像元对齐
                        if qfd.values.shape != vals.shape:
                            if not bad_q_shape_reported:
                                _warn(warnings, "质量变量 %s 与主变量形状不一致，"
                                      "已跳过无法对齐的文件" % quality_var)
                                bad_q_shape_reported = True
                            skipped.append((path, "质量变量形状与主变量不一致"))
                            continue
                        qarr = np.asarray(qfd.values, dtype="float64")
                        keep = np.isfinite(qarr) & np.isin(qarr, sorted(q_levels))
                        vals = np.where(keep, vals, np.nan)
                    except Exception as exc:        # noqa: BLE001
                        skipped.append((path, "读取质量变量失败：%s" % exc))
                        _warn(warnings, "文件 %s 读取质量变量失败，已跳过：%s"
                              % (os.path.basename(path), exc))
                        continue

            # 跨日界线等 plan 退回全读的情形：超过安全上限时按统一步长降采样
            if window is None and effective_max_cells > 0:
                ny, nx = vals.shape[:2]
                if ny * nx > effective_max_cells:
                    from .grid import coarsen_strides
                    sy, sx = coarsen_strides(ny, nx, effective_max_cells)
                    vals = vals[::sy, ::sx]
                    fd = FieldData(
                        name=fd.name, values=vals,
                        x=fd.x[::sx] if np.ndim(fd.x) == 1 else fd.x,
                        y=fd.y[::sy] if np.ndim(fd.y) == 1 else fd.y,
                        x_name=fd.x_name, y_name=fd.y_name,
                        x_role=fd.x_role, y_role=fd.y_role,
                        long_name=fd.long_name, units=fd.units,
                        dims=fd.dims, select=dict(fd.select),
                        attrs=dict(fd.attrs),
                    )

            if ref_field is None:
                ref_field = fd
                shape = vals.shape
                cnt_arr = np.zeros(shape, dtype=np.int64)
                if stat_name == "mean":
                    sum_arr = np.zeros(shape, dtype="float64")
                elif stat_name == "min":
                    min_arr = np.full(shape, np.inf, dtype="float64")
                elif stat_name == "max":
                    max_arr = np.full(shape, -np.inf, dtype="float64")
                elif stat_name == "std":
                    w_mean = np.zeros(shape, dtype="float64")
                    w_m2 = np.zeros(shape, dtype="float64")
            elif vals.shape != ref_field.values.shape:
                skipped.append((path, "网格形状不一致：%s vs %s"
                                % (vals.shape, ref_field.values.shape)))
                _warn(warnings, "文件 %s 网格形状 %s 与基准 %s 不一致，已跳过"
                      % (os.path.basename(path), vals.shape,
                         ref_field.values.shape))
                continue

            valid = np.isfinite(vals)
            n_valid = int(np.count_nonzero(valid))
            if n_valid == 0:
                skipped.append((path, "该时次无有效数据"))
                continue

            if stat_name == "mean":
                sum_arr += np.where(valid, vals, 0.0)
                cnt_arr += valid
            elif stat_name in ("min", "max"):
                if stat_name == "min":
                    min_arr = np.fmin(min_arr, np.where(valid, vals, np.inf))
                else:
                    max_arr = np.fmax(max_arr, np.where(valid, vals, -np.inf))
                cnt_arr += valid
            elif stat_name == "std":
                cnt_new = cnt_arr + valid
                delta = np.where(valid, vals - w_mean, 0.0)
                w_mean = np.where(
                    valid, w_mean + delta / np.maximum(cnt_new, 1), w_mean)
                delta2 = np.where(valid, vals - w_mean, 0.0)
                w_m2 = np.where(valid, w_m2 + delta * delta2, w_m2)
                cnt_arr = cnt_new
            elif stat_name == "count":
                cnt_arr += valid
            elif stat_name == "median":
                arr = np.where(valid, vals, np.nan).astype(median_store_dtype)
                median_stack.append(arr)
                cnt_arr += valid
            n_ok += 1
            _check_cancel("处理完第 %d 个文件后" % (i + 1))
        except CompositeCancelledError:
            raise
        except Exception as exc:                    # noqa: BLE001
            skipped.append((path, "%s: %s" % (type(exc).__name__, exc)))
            _warn(warnings, "文件 %s 处理失败，已跳过：%s: %s"
                  % (os.path.basename(path), type(exc).__name__, exc))
        finally:
            if src is not None:
                try:
                    src.close()
                except Exception:                   # noqa: BLE001
                    pass

    _check_cancel("汇总前")
    if ref_field is None or cnt_arr is None:
        detail = "；".join("%s: %s" % (os.path.basename(p), r)
                          for p, r in skipped[:5])
        raise NcSourceError("没有可用的有效文件完成空间合成%s"
                            % (("（%s）" % detail) if detail else ""))
    if n_ok == 0:
        detail = "；".join("%s: %s" % (os.path.basename(p), r)
                          for p, r in skipped[:5])
        raise NcSourceError("所有文件均无有效数据，无法合成%s"
                            % (("（%s）" % detail) if detail else ""))

    enough = cnt_arr >= min_count_eff
    if stat_name == "mean":
        with np.errstate(invalid="ignore", divide="ignore"):
            out = np.where(enough & (cnt_arr > 0),
                           sum_arr / np.maximum(cnt_arr, 1), np.nan)
    elif stat_name == "min":
        out = np.where(enough, min_arr, np.nan)
    elif stat_name == "max":
        out = np.where(enough, max_arr, np.nan)
    elif stat_name == "std":
        with np.errstate(invalid="ignore", divide="ignore"):
            out = np.where(enough & (cnt_arr > 0),
                           np.sqrt(w_m2 / np.maximum(cnt_arr, 1)), np.nan)
    elif stat_name == "count":
        out = np.where(enough, cnt_arr.astype("float64"), np.nan)
    else:  # median
        stack = np.stack(median_stack, axis=0).astype("float64")
        with np.errstate(invalid="ignore"):
            med = np.nanmedian(stack, axis=0)
        out = np.where(enough, med, np.nan)
        median_stack.clear()

    _check_cancel("写出结果前")
    if progress is not None:
        try:
            progress(total, total, "合成完成")
        except TypeError:
            progress(total, total)

    base_name = ref_field.name or resolved_var
    base_long = ref_field.long_name or resolved_var or base_name
    if stat_name == "count":
        field = _copy_field(
            ref_field, out, name="%s_count" % base_name,
            long_name="%s 有效观测次数" % base_long, units="次")
    else:
        field = _copy_field(ref_field, out, name=base_name)
    count_field = _copy_field(
        ref_field, cnt_arr.astype("float64"),
        name="%s_count" % base_name,
        long_name="%s 有效观测次数" % base_long,
        units="次",
    )
    # 只读诊断属性，方便结果追溯
    field.attrs = dict(field.attrs)
    field.attrs["composite_stat"] = stat_name
    count_field.attrs = dict(count_field.attrs)
    count_field.attrs["composite_stat"] = "count"

    return CompositeResult(
        field=field,
        valid_count=count_field,
        n_files=total,
        n_ok=n_ok,
        skipped=skipped,
        stat=stat_name,
        period_label=_period_label(considered),
        warnings=warnings,
    )
