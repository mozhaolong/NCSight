# -*- coding: utf-8 -*-
"""
时序 / 指标出图
===============
把一条 `TimeSeries` 和若干 `IndicatorResult` 画成一张「诊断图」：

    ┌──────────────────────────────────────────┐
    │ 原始序列 + 趋势线 + 滑动平均 + 指标角标      │  ← 主面板
    ├──────────────────────────────────────────┤
    │ 距平（柱）                                 │  ← 每个叠加型指标一块
    ├──────────────────────────────────────────┤
    │ 功率谱（横轴为周期）                        │
    └──────────────────────────────────────────┘
    │ 独立 GridSpec 底部「无坐标轴摘要面板区」：     │
    │ 2~3 列水平卡片（统计表 + 数据来源）           │
    └──────────────────────────────────────────┘

这样「选几个指标、点一下」就能得到一张可以直接放进论文或组会的诊断图，
不用再自己写循环读文件、拼时间轴、算统计量。
排版上彻底告别单列长文本硬塞底部：摘要卡片拥有独立 GridSpec 行，
横纵坐标使用简洁两行标签 + 优雅日期刻度 + 自动对齐，从几何上避免黏连。
"""

from __future__ import annotations

import inspect
import math
import re
import unicodedata
from typing import Any, List, Optional, Tuple

import matplotlib.dates as mdates
import numpy as np
from matplotlib.patches import FancyBboxPatch
from matplotlib.ticker import LogLocator, MaxNLocator, NullFormatter, NullLocator

from ... import style
from .. import indicators as ind_mod
from ..series import SeriesBuilder, TimeSeries
from .base import (PlotSpec, RenderCancelledError, RenderResult, _format_units,
                   check_cancel, ensure_multi_axes_layout)


def _c(key: str, default: str = "#334155") -> str:
    """安全取主题色：主题里没有这个键也不会崩。"""
    try:
        return style.COLORS.get(key) or default
    except Exception:                                   # noqa: BLE001
        return default


# ----------------------------------------------------------------------
# 智能短 Y 标签：单位美化 + 最多两行折行
# ----------------------------------------------------------------------
_BRACKET_UNIT_RE = re.compile(r"\s*\[([^\]]+)\]")
_PAREN_UNIT_RE = re.compile(r"\(([^()]+)\)")


def _beautify_unit(unit: str) -> str:
    """把 CF 单位美化为紧凑符号（如 degree_C → °C），并处理复合单位。"""
    raw = str(unit or "").strip()
    if not raw:
        return ""
    fmt = _format_units(raw)
    if fmt != raw:
        return fmt
    # 复合单位（如 degree_C·次）里逐个替换常见 CF 单位 token
    out = raw
    for token, sym in (("degree_C", "°C"), ("degrees_C", "°C"),
                       ("degC", "°C"), ("degrees_north", "°N"),
                       ("degrees_east", "°E")):
        if token in out:
            out = out.replace(token, sym)
    return out


def _normalize_units_text(text: str) -> str:
    """把 ``[degree_C]`` / ``(degree_C)`` 统一美化为 ``(°C)``。"""
    s = str(text or "").strip()
    if not s:
        return ""
    s = _BRACKET_UNIT_RE.sub(
        lambda m: " (%s)" % _beautify_unit(m.group(1))
        if _beautify_unit(m.group(1)) else "", s)
    s = _PAREN_UNIT_RE.sub(
        lambda m: "(%s)" % _beautify_unit(m.group(1))
        if _beautify_unit(m.group(1)) else m.group(0), s)
    return re.sub(r"\s+", " ", s).strip()


def _split_two_lines(name: str, max_chars: int) -> List[str]:
    """把过长名称按语义空格（或中点）尽量均衡地拆成两行。"""
    name = name.strip()
    if not name:
        return [""]
    if len(name) <= max_chars:
        return [name]
    tokens = name.split()
    if len(tokens) >= 2:
        best = None
        for i in range(1, len(tokens)):
            a = " ".join(tokens[:i])
            b = " ".join(tokens[i:])
            score = (max(len(a), len(b)), abs(len(a) - len(b)))
            if best is None or score < best[0]:
                best = (score, a, b)
        if best is not None:
            return [best[1], best[2]]
    # 无空格长串（中文/长单词）：在靠近中点的语义分隔附近断行
    mid = (len(name) + 1) // 2
    return [name[:mid].strip(), name[mid:].strip()]


def _short_ylabel(text: str, max_chars: int = 14) -> str:
    """
    Y 轴智能短标签：
      1. 先用 `_format_units` 把 `[degree_C]` 美化为 `(°C)`；
      2. 有单位时把精简名称与单位分两行排布（如 ``距平\\n(°C)``）；
      3. 名称过长按语义/空格折成最多两行，避免多子图 Y 轴叠成一坨。
    """
    s = _normalize_units_text(text)
    if not s:
        return ""
    m = re.match(r"^(.*?)\s*(\([^()]*\))\s*$", s)
    name, unit = s, ""
    if m and m.group(1).strip():
        name, unit = m.group(1).strip(), m.group(2).strip()
    if unit:
        lines = _split_two_lines(name, max_chars)
        if len(lines) == 1:
            return lines[0] + "\n" + unit
        # 两行名称时把单位并入第二行，保持严格两行
        return lines[0] + "\n" + (lines[1] + " " + unit).strip()
    lines = _split_two_lines(name, max_chars)
    return "\n".join(lines[:2])


def _is_datetime_like(x) -> bool:
    """判断一维横轴是否为 datetime64 时间轴。"""
    if x is None:
        return False
    try:
        arr = np.asarray(x)
        return arr.dtype.kind == "M" or np.issubdtype(arr.dtype, np.datetime64)
    except Exception:                                   # noqa: BLE001
        return False


# ----------------------------------------------------------------------
# 载入序列：inspect 兼容透传时序过滤与导出相关新增参数
# ----------------------------------------------------------------------
def _load_series(spec: PlotSpec, source, progress=None, n_ind: int = 0,
                 total_progress: Optional[int] = None,
                 on_cancel=None) -> TimeSeries:
    """把各种形态的输入统一成一条 TimeSeries。"""
    check_cancel(on_cancel)
    if isinstance(source, TimeSeries):
        return source
    if isinstance(source, str):
        paths = SeriesBuilder.expand([source])
    else:
        paths = SeriesBuilder.expand(list(source))

    try:
        init_params = inspect.signature(SeriesBuilder.__init__).parameters
        init_accepts_kw = any(p.kind is inspect.Parameter.VAR_KEYWORD
                              for p in init_params.values())
    except (TypeError, ValueError):                     # noqa: BLE001
        init_params, init_accepts_kw = {}, False

    def _supports(name: str) -> bool:
        return init_accepts_kw or name in init_params

    kwargs = dict(
        variable=spec.variable or spec.series_variable,
        region=spec.bbox,
        point=spec.series_point,
        stat=spec.series_stat or "mean",
        max_cells=int(spec.max_cells or 400_000),
        select=spec.select,
    )
    optional = {
        "quality_var": spec.series_quality_var,
        "quality_accept": spec.series_quality_accept,
        "min_valid_fraction": spec.series_min_valid_fraction,
        "workers": spec.series_workers,
        "cache_path": spec.series_cache_path,
        "on_cancel": on_cancel,
    }
    for key, val in optional.items():
        if _supports(key):
            kwargs[key] = val

    sb = SeriesBuilder(paths, **kwargs)
    total = int(total_progress) if total_progress else max(
        1, len(sb.paths) + int(n_ind))
    if progress is not None:
        progress(0, total, "准备读取 %d 个文件…" % len(sb.paths))

        def _cb(i, n, name):
            # 取消由 build 的 should_stop / 外层检查点处理，回调保持只读
            progress(min(i, n), total, "读取 %d/%d：%s" % (i, n, name))
    else:
        _cb = None

    build_kwargs = {}
    try:
        build_params = inspect.signature(sb.build).parameters
        build_accepts_kw = any(p.kind is inspect.Parameter.VAR_KEYWORD
                               for p in build_params.values())
    except (TypeError, ValueError):                     # noqa: BLE001
        build_params, build_accepts_kw = {}, False
    if "progress" in build_params or build_accepts_kw:
        build_kwargs["progress"] = _cb
    if on_cancel is not None:
        if "should_stop" in build_params or build_accepts_kw:
            build_kwargs["should_stop"] = on_cancel
        if "on_cancel" in build_params or build_accepts_kw:
            build_kwargs["on_cancel"] = on_cancel

    check_cancel(on_cancel)
    try:
        ts = sb.build(**build_kwargs)
    except Exception:                                   # noqa: BLE001
        if on_cancel is not None and bool(on_cancel()):
            raise RenderCancelledError("渲染已取消")
        raise
    check_cancel(on_cancel)
    ts.meta["builder_warnings"] = list(sb.warnings)
    return ts


# ----------------------------------------------------------------------
# 主渲染入口
# ----------------------------------------------------------------------
def render(spec: PlotSpec, source, fig=None, ax=None,
           progress=None, on_cancel=None) -> RenderResult:
    check_cancel(on_cancel)
    keys = list(spec.indicators or [])

    # 稳定分母：文件数 + 指标数（读取与指标进度共用同一分母）
    if isinstance(source, TimeSeries):
        n_source_paths = 0
    else:
        try:
            pats = [source] if isinstance(source, str) else list(source)
            n_source_paths = len(SeriesBuilder.expand(pats))
        except Exception:                               # noqa: BLE001
            n_source_paths = 0
    total_progress = max(1, n_source_paths + len(keys))

    ts = _load_series(spec, source, progress=progress, n_ind=len(keys),
                      total_progress=total_progress, on_cancel=on_cancel)
    check_cancel(on_cancel)
    if progress is not None:
        progress(min(n_source_paths, total_progress), total_progress,
                 "序列读取完成")

    # 逐指标真实计算并在每个指标完成后回报一次进度
    inds = []
    for k, key in enumerate(keys):
        check_cancel(on_cancel)
        try:
            r = ind_mod.compute(key, ts)
        except Exception as exc:                        # noqa: BLE001
            r = ind_mod.IndicatorResult(
                key, key, kind="table", table=[("计算出错", str(exc))])
        inds.append(r)
        if progress is not None:
            done = min(total_progress, n_source_paths + k + 1)
            progress(done, total_progress,
                     "完成指标 %d/%d：%s" % (
                         k + 1, len(keys), ind_mod.indicator_title(key)))
    check_cancel(on_cancel)
    if progress is not None:
        progress(total_progress, total_progress, "绘制…")

    # 叠加型指标进主面板，其余各自一块；表格全部进底部摘要卡片区
    overlays = [r for r in inds if r.overlay and r.kind in ("line", "bars")]
    own = [r for r in inds if not (r.overlay and r.kind in ("line", "bars"))]
    tables = [r for r in own if r.kind == "table"]
    spectra = [r for r in own if r.kind == "spectrum"]
    candidate_panels = [r for r in own
                        if r.kind in ("line", "bars", "spectrum")]

    main_is_spectrum = False
    main_result = None
    if (spec.kind or "").strip().lower() == "spectrum" and spectra:
        main_is_spectrum = True
        main_result = spectra[0]
        panels = [r for r in candidate_panels if r is not main_result][:4]
    else:
        panels = candidate_panels[:4]

    nrows = 1 + len(panels)
    fontsize = float(spec.fontsize or 9.0)

    # ---- 底部摘要块：全部统计表 + 数据来源，按 2/3 列卡片排布 ----
    blocks: List[Tuple[str, List[str]]] = []
    for r in tables:
        rows = list(r.table or [])
        if not rows:
            continue
        title = r.title or ind_mod.indicator_title(r.key)
        blocks.append((title, ["%s：%s" % (k, v) for k, v in rows]))
    meta_rows = _meta_rows(ts, spec)
    if meta_rows:
        blocks.append(("数据来源", meta_rows))
    if not blocks:
        blocks.append(("说明", ["无附加统计信息"]))

    n_blocks = len(blocks)
    if n_blocks >= 5:
        ncols = 3
    elif n_blocks >= 2:
        ncols = 2
    else:
        ncols = 1
    n_card_rows = int(math.ceil(n_blocks / float(ncols)))

    base_figsize = (tuple(spec.figsize) if spec.figsize
                    else style.figure_preset(spec.preset))
    w = float(fig.get_size_inches()[0]) if fig is not None else float(base_figsize[0])
    base_h = float(fig.get_size_inches()[1]) if fig is not None else float(base_figsize[1])
    plot_h = base_h * (min(2.6, 0.55 + 0.45 * nrows) if nrows > 1 else 1.0)

    title_text = spec.title or ts.caption()
    # 动态预留左侧边距，容纳两行 Y 标签与刻度数字
    left_in = (4.8 * fontsize + 14.0) / 72.0
    left = min(0.34, max(0.085, left_in / max(1.0, w)))
    right = 0.982
    top = 0.942 if title_text else 0.985
    bottom = 0.022
    avail_w = max(1.0, w * (right - left))

    fs_sum = max(5.8, fontsize * 0.74)
    line_h_in = fs_sum * 1.42 / 72.0
    wspace_card = 0.10
    card_w_in = avail_w / float(ncols + wspace_card * (ncols - 1))
    max_units = max(12, int((card_w_in * 72.0 * 0.86) / (fs_sum * 0.60)))

    wrapped_blocks: List[List[str]] = []
    for title, rows in blocks:
        raw_lines = ["【%s】" % title] + ["  %s" % row for row in rows]
        wrapped: List[str] = []
        for raw in raw_lines:
            wrapped.extend(_wrap_display(raw, max_units))
        wrapped_blocks.append(wrapped)

    row_max_lines = [1] * n_card_rows
    for bi, lines in enumerate(wrapped_blocks):
        rr = bi // ncols
        row_max_lines[rr] = max(row_max_lines[rr], len(lines))
    row_weights = [float(m + 0.9) for m in row_max_lines]
    summary_h = (line_h_in * (sum(row_max_lines) + 1.1 * n_card_rows) * 1.28
                 + 0.07 * n_card_rows)
    gap_plot_summary = 0.58

    total_h = (plot_h + gap_plot_summary + summary_h) / max(0.1, top - bottom)
    if fig is None:
        fig = style.new_figure(figsize=(w, total_h), dpi=spec.dpi)
    else:
        try:
            fig.set_size_inches(w, total_h)
        except Exception:                               # noqa: BLE001
            pass
    fig.set_facecolor(_c("bg", "#ffffff"))
    style.apply_theme(base_fontsize=fontsize)

    # 外层 GridSpec：上部绘图区 / 预留间隔 / 底部无坐标轴摘要面板区
    outer = fig.add_gridspec(
        3, 1, height_ratios=[plot_h, gap_plot_summary, summary_h],
        left=left, right=right, top=top, bottom=bottom, hspace=0.0)
    plot_heights = [2.2] + [1.0] * len(panels)
    hspace = 0.50 if nrows > 1 else 0.0
    if nrows > 1:
        gs_plot = outer[0, 0].subgridspec(
            nrows, 1, height_ratios=plot_heights, hspace=hspace)
        axes = np.array([fig.add_subplot(gs_plot[i, 0])
                         for i in range(nrows)])
    else:
        axes = np.array([fig.add_subplot(outer[0, 0])])
    axes = np.atleast_1d(axes).ravel()

    # 底部摘要卡片：每块一个无坐标轴 Axes，独立 GridSpec 单元格
    gs_sum = outer[2, 0].subgridspec(
        n_card_rows, ncols, height_ratios=row_weights,
        hspace=0.18, wspace=wspace_card)
    summary_axes = []
    for bi, lines in enumerate(wrapped_blocks):
        rr, cc = divmod(bi, ncols)
        ax_s = fig.add_subplot(gs_sum[rr, cc])
        ax_s.set_label("summary")
        ax_s.axis("off")
        ax_s.set_xlim(0.0, 1.0)
        ax_s.set_ylim(0.0, 1.0)
        card = FancyBboxPatch(
            (0.008, 0.02), 0.984, 0.96,
            transform=ax_s.transAxes,
            boxstyle="round,pad=0.0,rounding_size=0.035",
            facecolor="#f8fafc", edgecolor="#e2e8f0",
            linewidth=0.7, zorder=0, clip_on=False)
        ax_s.add_patch(card)
        ax_s.text(0.035, 0.955, "\n".join(lines),
                  transform=ax_s.transAxes, ha="left", va="top",
                  fontsize=fs_sum, color=_c("text_muted", "#475569"),
                  linespacing=1.36, zorder=1)
        summary_axes.append(ax_s)

    main = axes[0]
    time_flags: List[bool] = []
    x_values_list: List[Any] = []

    if main_is_spectrum:
        _draw_spectrum(main, main_result, spec)
        time_flags.append(False)
        x_values_list.append(getattr(main_result, "x", None))
    else:
        _draw_series(main, ts, overlays, spec)
        time_flags.append(_is_datetime_like(ts.time))
        x_values_list.append(ts.time)

    for a, r in zip(axes[1:], panels):
        if r.kind == "spectrum":
            _draw_spectrum(a, r, spec)
            time_flags.append(False)
        elif r.kind == "bars":
            _draw_bars(a, r, ts, spec)
            time_flags.append(_is_datetime_like(r.x))
        else:
            _draw_line(a, r, ts, spec)
            time_flags.append(_is_datetime_like(r.x))
        x_values_list.append(r.x)

    # 统一时间/数值刻度格式
    for a, xv, is_time in zip(axes, x_values_list, time_flags):
        _apply_axis_ticks(a, fontsize, xv, is_time)

    # 连续共享时间轴：仅最底部时间面板显示 X 标签；
    # 若下面紧接着不同横轴面板，则当前时间面板保留自身 X 标签（并靠 hspace≥0.45 留白）
    for i, a in enumerate(axes):
        next_is_time = (i + 1 < len(axes)) and time_flags[i + 1]
        if time_flags[i]:
            a.tick_params(axis="x", labelbottom=not next_is_time,
                          labelsize=fontsize * 0.88)
        else:
            a.tick_params(axis="x", labelbottom=True,
                          labelsize=fontsize * 0.88)

    # 公共防重叠：对齐 Y 标签（无画布测量开销，供工作线程安全调用）
    ensure_multi_axes_layout(fig, list(axes), measure=False)
    try:
        fig.align_ylabels(list(axes))
    except Exception:                                   # noqa: BLE001
        pass

    if title_text:
        fig.suptitle(title_text, fontsize=fontsize + 2.5,
                     color=_c("text", "#111827"), y=0.992)

    check_cancel(on_cancel)
    return RenderResult(fig=fig, ax=main, spec=spec, data=None,
                        mappable=None, series=ts, indicators=inds)


# ----------------------------------------------------------------------
# 坐标轴刻度格式化
# ----------------------------------------------------------------------
def _apply_time_axis(ax, x_values) -> None:
    """时间轴统一使用 AutoDateLocator(4~7) + ConciseDateFormatter。"""
    if not _is_datetime_like(x_values):
        return
    locator = mdates.AutoDateLocator(minticks=4, maxticks=7)
    # Matplotlib 3.10 在长跨度月末边界会因 MONTHLY 档缺少较大步长而告警，
    # 补一个 7 月步长即可在保持 ≤7 个刻度的同时消除无意义 UserWarning。
    try:
        monthly = list(locator.intervald.get(mdates.MONTHLY, []))
        if 7 not in monthly:
            locator.intervald[mdates.MONTHLY] = sorted(set(monthly + [7]))
    except Exception:                                   # noqa: BLE001
        pass
    ax.xaxis.set_major_locator(locator)
    ax.xaxis.set_major_formatter(mdates.ConciseDateFormatter(locator))
    try:
        ax.xaxis.set_minor_locator(NullLocator())
    except Exception:                                   # noqa: BLE001
        pass


def _apply_axis_ticks(ax, fontsize: float, x_values, is_time: bool) -> None:
    """按横轴类型应用日期或数值刻度，并限制 Y 轴刻度数减少拥挤。"""
    if is_time:
        _apply_time_axis(ax, x_values)
    else:
        try:
            if ax.get_xscale() == "log":
                ax.xaxis.set_major_locator(LogLocator(base=10.0, numticks=5))
                ax.xaxis.set_minor_formatter(NullFormatter())
            else:
                integer_like = False
                try:
                    xv = np.asarray(x_values, dtype="float64").ravel()
                    xv = xv[np.isfinite(xv)]
                    integer_like = bool(xv.size) and bool(
                        np.allclose(xv, np.round(xv), atol=1e-9))
                except Exception:                       # noqa: BLE001
                    integer_like = False
                ax.xaxis.set_major_locator(
                    MaxNLocator(nbins=6, integer=integer_like))
        except Exception:                               # noqa: BLE001
            pass
    try:
        if ax.get_yscale() != "log":
            ax.yaxis.set_major_locator(MaxNLocator(nbins=5))
    except Exception:                                   # noqa: BLE001
        pass
    ax.tick_params(labelsize=fontsize * 0.88,
                   colors=_c("fg_muted", "#6b7280"))


# ----------------------------------------------------------------------
# 各面板绘制
# ----------------------------------------------------------------------
def _draw_series(ax, ts: TimeSeries, overlays, spec: PlotSpec) -> None:
    x = ts.time
    y = ts.values
    show_markers = y.size <= 60
    ax.plot(x, y, color=_c("accent", "#2563eb"), linewidth=1.15,
            marker="o" if show_markers else None,
            markersize=2.6 if show_markers else 0,
            markerfacecolor="white", markeredgewidth=0.7,
            label=ts.label or ts.variable, zorder=3)
    if y.size:
        ax.axhline(float(np.mean(y)), color=_c("fg_muted", "#6b7280"), linewidth=0.7,
                   linestyle=(0, (5, 4)), zorder=1,
                   label="总平均 %.4g" % float(np.mean(y)))

    palette = [_c("bad", "#b45309"), "#0f766e", "#7c3aed", "#be123c"]
    for i, r in enumerate(overlays):
        if r.kind == "bars":
            ax.bar(r.x, r.y, color=palette[i % len(palette)],
                   alpha=0.55, width=_bar_width(ts), zorder=1, label=r.label)
        else:
            ax.plot(r.x, r.y, color=palette[i % len(palette)],
                    linewidth=1.5, zorder=4, label=r.label)

    # 角标：把关键结论直接写在图里
    ann = [r.annotation for r in overlays if r.annotation]
    if ann:
        ax.text(0.015, 0.965, "\n".join(ann), transform=ax.transAxes,
                va="top", ha="left",
                fontsize=(spec.fontsize or 9.0) * 0.9,
                color=_c("fg", "#111827"),
                bbox=dict(boxstyle="round,pad=0.42", facecolor="#ffffff",
                          edgecolor="#e2e8f0", linewidth=0.7, alpha=0.94),
                zorder=8)

    ax.set_ylabel(_short_ylabel(ts.caption(), max_chars=16),
                  color=_c("fg", "#111827"),
                  fontsize=(spec.fontsize or 9.0))

    # ★ 明确按数据定轴范围 ★
    # 不这么做的话，「色标」面板残留的 vmin/vmax 会经 _collect_spec 传进来，
    # 把时序图纵轴拉到 -10~25 这种范围，曲线被压成一条带（踩过）。
    v = y[np.isfinite(y)]
    if v.size:
        lo, hi = float(np.min(v)), float(np.max(v))
        pad = 0.08 * (hi - lo) if hi > lo else max(1.0, abs(lo) * 0.1)
        ax.set_ylim(lo - pad, hi + pad)
    if len(x):
        ax.set_xlim(x.min(), x.max())
    ax.grid(True, color=_c("grid", "#e5e7eb"), linewidth=0.55, alpha=0.9)
    ax.set_axisbelow(True)
    ax.tick_params(labelsize=(spec.fontsize or 9.0) * 0.88,
                   colors=_c("fg_muted", "#6b7280"), length=3, width=0.6)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    for s in ("left", "bottom"):
        ax.spines[s].set_color("#d1d5db")
        ax.spines[s].set_linewidth(0.7)
    ax.margins(x=0.01)
    h, lab = ax.get_legend_handles_labels()
    if h:
        ax.legend(handles=h, labels=lab, loc="best", frameon=False,
                  fontsize=(spec.fontsize or 9.0) * 0.85, ncols=2)


def _bar_width(ts: TimeSeries) -> float:
    if ts.values.size < 2:
        return 0.6
    d = np.median(np.diff(ts.t_days()))
    return float(max(d * 0.72, 0.4)) if np.isfinite(d) else 0.6


def _panel_ylabel(r, default: str = "") -> str:
    raw = (getattr(r, "ylabel", "") or default
           or getattr(r, "title", "") or getattr(r, "key", ""))
    return _short_ylabel(raw, max_chars=14)


def _draw_line(ax, r, ts: TimeSeries, spec: PlotSpec) -> None:
    ax.plot(r.x, r.y, color=_c("bad", "#b45309"), linewidth=1.2)
    ax.set_ylabel(_panel_ylabel(r), color=_c("fg", "#111827"),
                  fontsize=(spec.fontsize or 9.0))
    _decorate(ax, r, spec)


def _draw_bars(ax, r, ts: TimeSeries, spec: PlotSpec) -> None:
    y = np.asarray(r.y, dtype="float64")
    colors = np.where(y >= 0, "#c2410c", "#0e7490")
    if _is_datetime_like(r.x):
        ax.bar(r.x, y, color=colors, width=_bar_width(ts), align="center")
    else:
        xv = np.asarray(r.x, dtype="float64")
        ax.bar(xv, y, color=colors, width=0.72)
        if xv.size and np.all(np.isfinite(xv)):
            ax.set_xlim(float(xv.min()) - 0.5, float(xv.max()) + 0.5)
    ax.axhline(0.0, color=_c("fg_muted", "#6b7280"), linewidth=0.7)
    ax.set_ylabel(_panel_ylabel(r), color=_c("fg", "#111827"),
                  fontsize=(spec.fontsize or 9.0))
    if getattr(r, "xlabel", ""):
        ax.set_xlabel(r.xlabel, color=_c("fg", "#111827"),
                      fontsize=(spec.fontsize or 9.0) * 0.92)
    _decorate(ax, r, spec)


def _draw_spectrum(ax, r, spec: PlotSpec) -> None:
    x = np.asarray(r.x, dtype="float64")
    y = np.asarray(r.y, dtype="float64")
    m = np.isfinite(x) & np.isfinite(y) & (x > 0)
    ax.semilogx(x[m], y[m], color=_c("bad", "#b45309"), linewidth=1.1)
    ax.set_xlabel(r.xlabel or "周期（天）", color=_c("fg", "#111827"),
                  fontsize=(spec.fontsize or 9.0))
    ax.set_ylabel(_panel_ylabel(r, "功率"), color=_c("fg", "#111827"),
                  fontsize=(spec.fontsize or 9.0))
    if m.any():
        pk = int(np.argmax(y[m]))
        ax.plot(x[m][pk], y[m][pk], marker="v", markersize=4,
                color="#b45309", zorder=5)
    _decorate(ax, r, spec)


def _decorate(ax, r, spec: Optional[PlotSpec] = None) -> None:
    fs = float(getattr(spec, "fontsize", 9.0) or 9.0)
    ax.grid(True, color=_c("grid", "#e5e7eb"), linewidth=0.55, alpha=0.9)
    ax.set_axisbelow(True)
    ax.tick_params(labelsize=fs * 0.88, colors=_c("fg_muted", "#6b7280"),
                   length=3, width=0.6)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    for s in ("left", "bottom"):
        ax.spines[s].set_color("#d1d5db")
        ax.spines[s].set_linewidth(0.7)
    if getattr(r, "annotation", ""):
        ax.text(0.985, 0.93, r.annotation, transform=ax.transAxes,
                va="top", ha="right", fontsize=fs * 0.86,
                color=_c("fg", "#111827"),
                bbox=dict(boxstyle="round,pad=0.35", facecolor="#ffffff",
                          edgecolor="#e2e8f0", linewidth=0.6, alpha=0.94))


# ----------------------------------------------------------------------
# 底部摘要卡片辅助
# ----------------------------------------------------------------------
def _char_width(ch: str) -> int:
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def _display_width(text: str) -> int:
    return sum(_char_width(ch) for ch in str(text))


def _wrap_display(text: str, max_units: int) -> List[str]:
    """按显示宽度（中文按 2 个单位）折行，避免摘要卡片横向溢出压到邻列。"""
    s = str(text or "")
    if max_units <= 4 or _display_width(s) <= max_units:
        return [s]
    out: List[str] = []
    cur = ""
    cur_w = 0
    for ch in s:
        w = _char_width(ch)
        if cur and cur_w + w > max_units:
            out.append(cur.rstrip())
            cur = "  "
            cur_w = 2
            if ch == " ":
                continue
        cur += ch
        cur_w += w
    if cur.strip():
        out.append(cur.rstrip())
    return out or [s]


def _meta_rows(ts: TimeSeries, spec: PlotSpec) -> List[str]:
    """数据来源块的正文行（不含标题）。"""
    out = []
    meta = ts.meta or {}
    out.append("文件：成功 %d / 共 %d"
               % (meta.get("n_ok", 0), meta.get("n_files", 0)))
    tsrc = {"variable": "文件内 time 变量", "filename": "文件名中的日期",
            "index": "样本序号（未能识别时间）"}.get(ts.time_source,
                                                   ts.time_source)
    out.append("时间轴：%s" % tsrc)
    out.append("统计：%s" % ts.stat)
    if ts.region:
        out.append("区域：%.1f–%.1f°E, %.1f–%.1f°N"
                   % (ts.region[0], ts.region[1], ts.region[2], ts.region[3]))
    elif meta.get("point"):
        out.append("单点：%.2f°E, %.2f°N" % tuple(meta["point"]))
    else:
        out.append("区域：全球")
    for w in (meta.get("builder_warnings") or [])[:3]:
        out.append("⚠ %s" % w)
    return out


def _meta_lines(ts: TimeSeries, spec: PlotSpec) -> List[str]:
    """兼容旧调用：带标题的元信息行。"""
    return ["【数据来源】"] + ["  " + row for row in _meta_rows(ts, spec)]
