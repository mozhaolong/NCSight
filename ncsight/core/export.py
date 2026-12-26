# -*- coding: utf-8 -*-
"""
导出子系统
==========
对应 Panoply 的 `PanImageUtils` / `PanDataWriter` / `Export Plotted Data Grid`。

科研工作流的出口只有两类，这里都覆盖：
  1. **图**：PNG / JPEG / TIFF / PDF / SVG / EPS —— PDF 与 SVG 是矢量，
     投稿必须用它们（无损缩放，文字可编辑）。
  2. **数据**：把「正在画的那个网格」导出成 CSV / NPZ ——
     发表配图的原始数据要能追溯，Panoply 也有这个功能。
"""

from __future__ import annotations

import csv
import json
import os
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from .reader import NcSource, FieldData


# --------------------------------------------------------------------------
# 图像
# --------------------------------------------------------------------------
VECTOR_FORMATS = {"pdf", "svg", "eps", "ps"}
RASTER_FORMATS = {"png", "jpg", "jpeg", "tif", "tiff", "webp", "bmp"}

FORMAT_LABELS = {
    "png": "PNG 位图（预览/PPT）",
    "jpg": "JPEG 位图（小体积）",
    "tiff": "TIFF 位图（无损/印刷）",
    "pdf": "PDF 矢量（投稿首选）",
    "svg": "SVG 矢量（可编辑）",
    "eps": "EPS 矢量（部分期刊要求）",
}


def save_figure(fig, path: str, fmt: Optional[str] = None,
                dpi: int = 300, transparent: bool = False) -> str:
    """
    保存 Figure。矢量格式会忽略 dpi 的像素意义但保留线宽比例。
    """
    path = os.path.abspath(path)
    fmt = (fmt or os.path.splitext(path)[1].lstrip(".") or "png").lower()
    if fmt == "jpeg":
        fmt = "jpg"
    if fmt == "tif":
        fmt = "tiff"
    if not os.path.splitext(path)[1]:
        path += "." + fmt

    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    kw = dict(format=fmt, facecolor=fig.get_facecolor())
    if fmt in VECTOR_FORMATS:
        kw["transparent"] = transparent
    else:
        kw["dpi"] = int(dpi)
    fig.savefig(path, **kw)
    return path


def figure_to_bytes(fig, fmt: str = "png", dpi: int = 150) -> bytes:
    """渲染到内存（供 GUI 预览或剪贴板使用）。"""
    import io
    buf = io.BytesIO()
    fmt = fmt.lower()
    kw = dict(format=fmt, facecolor=fig.get_facecolor())
    if fmt not in VECTOR_FORMATS:
        kw["dpi"] = dpi
    fig.savefig(buf, **kw)
    return buf.getvalue()


def copy_to_clipboard(fig, dpi: int = 150) -> bool:
    """
    把当前图复制到系统剪贴板。成功返回 True，无 GUI 环境返回 False。

    ⚠️ 这里是本项目**唯一**在 core 里 import GUI 库的地方，且刻意写成
    函数内惰性导入 + 异常兜底：命令行版在服务器 / 超算上没有 Qt 也照样能跑，
    只是这个功能不可用（返回 False）。`tests/test_purity.py` 会验证
    「导入 ncsight.core 不会把 Qt 拉进 sys.modules」，这条约束不会失守。
    """
    try:
        from PySide6.QtGui import QGuiApplication, QImage
        data = figure_to_bytes(fig, "png", dpi)
        app = QGuiApplication.instance()
        if app is None:
            return False
        img = QImage.fromData(data, "PNG")
        QGuiApplication.clipboard().setImage(img)
        return True
    except Exception:                                   # noqa: BLE001
        return False


# --------------------------------------------------------------------------
# 数据
# --------------------------------------------------------------------------
def export_grid_csv(fd: FieldData, path: str,
                    include_nan: bool = False,
                    header: bool = True) -> str:
    """
    把「正在绘制的二维网格」导出成 CSV：列 = lon,lat,value。
    NaN 默认跳过（避免输出 3000 多万行无效数据）。

    体积提醒：一张 4320×8640 的全球场，有效点 700 多万个，
    CSV 会到 180 MB 上下。要保留完整网格请优先用 export_grid_npz
    （同样的数据只有约 25 MB，且保留形状与坐标，适合二次分析）。
    """
    path = _with_ext(path, ".csv")
    x, y = fd.x, fd.y
    V = np.asarray(fd.values)
    if V.ndim < 2:
        V = V.reshape(1, -1)

    # 坐标按行流式生成，避免一次性构造 3 个巨型 Python 列表
    x2d = np.asarray(x) if np.ndim(x) == 2 else None
    y2d = np.asarray(y) if np.ndim(y) == 2 else None
    x1d = None if x2d is not None else np.asarray(x, dtype="float64").ravel()
    y1d = None if y2d is not None else np.asarray(y, dtype="float64").ravel()
    ny, nx = V.shape[:2]

    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        if header:
            w.writerow([fd.x_name or "x", fd.y_name or "y",
                        "%s%s" % (fd.name, (" [%s]" % fd.units) if fd.units else "")])
        for r in range(ny):
            vrow = V[r]
            if x2d is not None:
                xrow = x2d[r] if x2d.shape == (ny, nx) or x2d.shape == V.shape else x2d.ravel()[:nx]
                xrow = np.asarray(xrow, dtype="float64")
            else:
                xrow = x1d
            if y2d is not None:
                yrow = y2d[r] if y2d.shape == (ny, nx) or y2d.shape == V.shape else y2d.ravel()[:nx]
                yrow = np.asarray(yrow, dtype="float64")
            else:
                yval = float(y1d[r]) if y1d is not None and r < y1d.size else float(r)
                yrow = np.full(nx, yval, dtype="float64")
            if include_nan:
                keep = np.ones(nx, dtype=bool)
            else:
                keep = np.isfinite(vrow)
            if not np.any(keep):
                continue
            for xv, yv, vv in zip(xrow[keep].tolist(), yrow[keep].tolist(),
                                  vrow[keep].tolist()):
                w.writerow(["%.8g" % xv, "%.8g" % yv, "%.8g" % vv])
    return path


def export_grid_npz(fd: FieldData, path: str) -> str:
    """导出为 .npz（保留完整网格形状与坐标，适合二次分析）。"""
    path = _with_ext(path, ".npz")
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    np.savez_compressed(
        path,
        values=np.asarray(fd.values),
        x=np.asarray(fd.x), y=np.asarray(fd.y),
        x_name=fd.x_name, y_name=fd.y_name,
        name=fd.name, long_name=fd.long_name, units=fd.units,
    )
    return path


def _is_timeseries(obj) -> bool:
    return all(hasattr(obj, a) for a in ("time", "values", "clean"))


def export_series_csv(x_or_ts, y_or_path, path: Optional[str] = None,
                      xlabel: str = "x", ylabel: str = "y",
                      include_meta: bool = False) -> str:
    """
    导出时间序列 CSV。两种调用方式完全兼容：

    * 旧调用：``export_series_csv(x, y, path, xlabel="x", ylabel="y")``
      输出两列 ``x,y``，保持历史行为；
    * 新调用：``export_series_csv(ts, path)``（``ts`` 为 TimeSeries）
      自动输出 ``time,value,valid_fraction`` 三列，UTF-8 BOM，
      可选在文件顶部写入 ``#`` 元信息注释。
    """
    if _is_timeseries(x_or_ts):
        ts = x_or_ts
        out = y_or_path if path is None else path
        out = _with_ext(str(out), ".csv")
        os.makedirs(os.path.dirname(os.path.abspath(out)) or ".", exist_ok=True)
        frac = getattr(ts, "valid_fraction", None)
        with open(out, "w", newline="", encoding="utf-8-sig") as fh:
            w = csv.writer(fh)
            if include_meta:
                meta = getattr(ts, "meta", None) or {}
                fh.write("# variable=%s\n" % (getattr(ts, "variable", "") or ""))
                fh.write("# units=%s\n" % (getattr(ts, "units", "") or ""))
                fh.write("# label=%s\n" % (getattr(ts, "label", "") or ""))
                fh.write("# stat=%s\n" % (getattr(ts, "stat", "") or ""))
                fh.write("# time_source=%s\n" % (getattr(ts, "time_source", "") or ""))
                if "n_files" in meta:
                    fh.write("# n_files=%s\n" % meta.get("n_files"))
                if "n_ok" in meta:
                    fh.write("# n_ok=%s\n" % meta.get("n_ok"))
            w.writerow(["time", "value", "valid_fraction"])
            times = list(np.asarray(ts.time).ravel())
            values = list(np.asarray(ts.values, dtype="float64").ravel())
            n = min(len(times), len(values))
            frac_arr = None
            if frac is not None:
                fa = np.asarray(frac, dtype="float64").ravel()
                if fa.size == n:
                    frac_arr = fa
            for i in range(n):
                t = times[i]
                try:
                    t_txt = str(np.datetime_as_string(np.datetime64(t, "s"), unit="s"))
                except Exception:                   # noqa: BLE001
                    t_txt = "" if t is None else str(t)
                v = values[i]
                v_txt = "%.8g" % v if np.isfinite(v) else ""
                f_txt = ""
                if frac_arr is not None and np.isfinite(frac_arr[i]):
                    f_txt = "%.6g" % float(frac_arr[i])
                w.writerow([t_txt, v_txt, f_txt])
        return out

    x, y, out = x_or_ts, y_or_path, path
    if out is None:
        raise TypeError("旧调用需要提供 path：export_series_csv(x, y, path)")
    out = _with_ext(str(out), ".csv")
    os.makedirs(os.path.dirname(os.path.abspath(out)) or ".", exist_ok=True)
    with open(out, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow([xlabel, ylabel])
        for a, b in zip(np.asarray(x).ravel().tolist(),
                        np.asarray(y).ravel().tolist()):
            w.writerow([a, b])
    return out


def _report_meta(ts) -> List[Tuple[str, str]]:
    """汇总指标报告所需的元信息行（样本数/时间跨度/覆盖率/来源/警告）。"""
    rows: List[Tuple[str, str]] = []
    try:
        clean = ts.clean()
        n_valid = int(len(clean))
        n_total = int(len(ts))
        if len(getattr(ts, "time", [])) and n_valid:
            t0 = str(np.datetime_as_string(
                np.asarray(clean.time).min().astype("datetime64[D]"), unit="D"))
            t1 = str(np.datetime_as_string(
                np.asarray(clean.time).max().astype("datetime64[D]"), unit="D"))
            span = "%s ~ %s" % (t0, t1)
        else:
            span = "—"
        rows.append(("样本数", "%d（总 %d，有效 %d）" % (n_valid, n_total, n_valid)))
        rows.append(("时间跨度", span))
        frac = getattr(ts, "valid_fraction", None)
        if frac is not None:
            fa = np.asarray(frac, dtype="float64")
            fa = fa[np.isfinite(fa)]
            cov = ("%.2f%%" % (100.0 * float(np.mean(fa)))) if fa.size else "—"
        else:
            cov = "—（旧数据源未记录逐时次覆盖率）"
        rows.append(("有效覆盖率均值", cov))
        meta = getattr(ts, "meta", None) or {}
        src_parts = ["时间轴来源=%s" % (getattr(ts, "time_source", "") or "未知")]
        if "n_files" in meta:
            src_parts.append("文件 %s 个（成功 %s）"
                             % (meta.get("n_files"), meta.get("n_ok")))
        if getattr(ts, "variable", ""):
            src_parts.append("变量=%s" % ts.variable)
        if getattr(ts, "stat", ""):
            src_parts.append("空间统计=%s" % ts.stat)
        rows.append(("数据来源", "；".join(src_parts)))
        warns: List[str] = []
        for key in ("warnings", "builder_warnings"):
            for w in (meta.get(key) or []):
                if str(w) not in warns:
                    warns.append(str(w))
        rows.append(("warnings", "；".join(warns) if warns else "无"))
        return rows
    except Exception as exc:                            # noqa: BLE001
        rows.append(("元信息", "读取失败：%s" % exc))
        return rows


def export_indicators_report(ts, indicators: Sequence[Any], path: str,
                             fmt: str = "auto") -> str:
    """
    导出全部科学指标完整报告（绝不截断指标表行）。

    支持 fmt="csv" / "json" / "md"（"auto" 按目标扩展名推断）。
    """
    fmt_l = str(fmt or "auto").strip().lower()
    if fmt_l == "auto":
        ext = os.path.splitext(str(path))[1].lower().lstrip(".")
        fmt_l = {"csv": "csv", "json": "json", "md": "md",
                 "markdown": "md"}.get(ext, "csv")
    if fmt_l == "markdown":
        fmt_l = "md"
    if fmt_l not in ("csv", "json", "md"):
        raise ValueError("不支持的指标报告格式：%s（可选：csv / json / md）" % fmt)
    out = str(path)
    if not os.path.splitext(out)[1]:
        out += "." + fmt_l
    os.makedirs(os.path.dirname(os.path.abspath(out)) or ".", exist_ok=True)

    meta_rows = _report_meta(ts)
    inds = list(indicators or [])

    if fmt_l == "json":
        payload = {
            "variable": getattr(ts, "variable", ""),
            "label": getattr(ts, "label", ""),
            "units": getattr(ts, "units", ""),
            "stat": getattr(ts, "stat", ""),
            "time_source": getattr(ts, "time_source", ""),
            "meta": meta_rows,
            "indicators": [],
        }
        for r in inds:
            table = list(getattr(r, "table", None) or [])
            payload["indicators"].append({
                "key": getattr(r, "key", ""),
                "title": getattr(r, "title", ""),
                "kind": getattr(r, "kind", "table"),
                "annotation": getattr(r, "annotation", ""),
                "note": getattr(r, "note", ""),
                "table": [{"item": str(k), "value": str(v)} for k, v in table],
            })
        with open(out, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        return out

    if fmt_l == "csv":
        with open(out, "w", newline="", encoding="utf-8-sig") as fh:
            w = csv.writer(fh)
            w.writerow(["section", "key", "title", "item", "value"])
            for k, v in meta_rows:
                w.writerow(["meta", "", "", k, v])
            for r in inds:
                key = getattr(r, "key", "")
                title = getattr(r, "title", "")
                for k, v in (getattr(r, "table", None) or []):
                    w.writerow(["indicator", key, title, k, v])
                if getattr(r, "annotation", ""):
                    w.writerow(["indicator", key, title, "标注", r.annotation])
                if getattr(r, "note", ""):
                    w.writerow(["indicator", key, title, "说明", r.note])
        return out

    # markdown
    lines: List[str] = ["# 时序科学指标完整报告", ""]
    lines.append("- 变量：%s" % (getattr(ts, "variable", "") or "—"))
    lines.append("- 标签：%s" % (getattr(ts, "label", "") or "—"))
    lines.append("- 单位：%s" % (getattr(ts, "units", "") or "—"))
    lines.append("")
    lines.append("## 元信息")
    lines.append("")
    lines.append("| 项目 | 值 |")
    lines.append("| --- | --- |")
    for k, v in meta_rows:
        lines.append("| %s | %s |" % (k, str(v).replace("|", "\\|")))
    lines.append("")
    lines.append("## 指标明细（共 %d 项）" % len(inds))
    for idx, r in enumerate(inds, 1):
        lines.append("")
        lines.append("### %d. %s（%s）" % (idx, getattr(r, "title", ""),
                                          getattr(r, "key", "")))
        if getattr(r, "annotation", ""):
            lines.append("")
            lines.append("**标注**：%s" % r.annotation)
        if getattr(r, "note", ""):
            lines.append("")
            lines.append("**说明**：%s" % str(r.note).replace("\n", "  \n"))
        table = list(getattr(r, "table", None) or [])
        if table:
            lines.append("")
            lines.append("| 项目 | 值 |")
            lines.append("| --- | --- |")
            for k, v in table:
                lines.append("| %s | %s |" % (k, str(v).replace("|", "\\|")))
    with open(out, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    return out


def export_labeled_text(source: NcSource, name: str, path: str,
                        max_rows: int = 2000,
                        select: Optional[Dict[str, int]] = None) -> str:
    """
    导出为带表头的纯文本（对应 Panoply 的 Export As Labeled Text）。
    大数据集会被截断，避免生成几百 MB 的文本。
    """
    path = _with_ext(path, ".txt")
    fd = source.read_field(name, select)
    vi = source.variables[name]
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("# 数据集 : %s\n" % source.path)
        fh.write("# 变量   : %s\n" % name)
        fh.write("# 名称   : %s\n" % (vi.long_name or name))
        if vi.units:
            fh.write("# 单位   : %s\n" % vi.units)
        fh.write("# 维度   : %s 形状 %s\n" % (vi.dims, vi.shape))
        s = fd.stats()
        if s.get("n"):
            fh.write("# 统计   : n=%d min=%.6g max=%.6g mean=%.6g\n"
                     % (s["n"], s["min"], s["max"], s["mean"]))
        fh.write("#%s\n" % ("-" * 60))
        fh.write("%-14s %-14s %s\n" % (fd.x_name, fd.y_name, name))
        x, y = fd.x, fd.y
        if np.ndim(x) == 2:
            X, Y = np.asarray(x), np.asarray(y)
        else:
            X, Y = np.meshgrid(np.asarray(x), np.asarray(y))
        n = 0
        for i in range(X.shape[0]):
            for j in range(X.shape[1]):
                if n >= max_rows:
                    fh.write("... 已截断（超过 %d 行），请改用 CSV 或 NPZ 导出\n" % max_rows)
                    return path
                fh.write("%-14.6g %-14.6g %.6g\n" % (X[i, j], Y[i, j], fd.values[i, j]))
                n += 1
    return path


def export_overview(source: NcSource, path: str) -> str:
    """导出数据集结构说明（对应 Panoply 的 NcDump / Save Log As）。"""
    path = _with_ext(path, ".txt")
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(source.describe())
        fh.write("\n\n")
        for name in source.ds.variables:
            fh.write("\n" + "=" * 60 + "\n")
            fh.write(source.describe_text(name))
            fh.write("\n")
    return path


def export_spec_yaml(spec, path: str) -> str:
    """导出绘图配置（可复现出图的关键）。"""
    return spec.save(path)


# --------------------------------------------------------------------------
def _with_ext(path: str, ext: str) -> str:
    return path if path.lower().endswith(ext) else os.path.splitext(path)[0] + ext


def supported_image_formats() -> Dict[str, str]:
    return dict(FORMAT_LABELS)
