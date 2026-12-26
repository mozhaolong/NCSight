# -*- coding: utf-8 -*-
"""
批量出图
========
这是自研软件相对 Panoply 的核心优势所在 —— Panoply 的命令行能力很弱，
而这里「批量出图」只是把 render() 放进两层循环而已。

三种批量维度，可任意组合：
  1. 跨文件   —— 遍历一个目录下所有 nc 文件（如一整年的 L3 日产品）
  2. 跨变量   —— 一次把数据集里所有变量都出图
  3. 跨维度   —— 沿 time / depth 等维度逐个索引出图

文件名模板支持占位符：
  {stem}   源文件名（不含扩展名）
  {var}    变量名
  {index}  序号
  {dim}    维度名
  {dimval} 该维度当前的取值
"""

from __future__ import annotations

import glob
import os
import time
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence

import numpy as np

from .plot.base import PlotSpec, render
from .reader import NcSource
from .export import save_figure


SUPPORTED_GLOBS = ["*.nc", "*.nc4", "*.cdf", "*.grib", "*.grib2", "*.grb",
                   "*.grb2", "*.hdf", "*.h5", "*.hdf5"]


@dataclass
class BatchItem:
    source_path: str
    spec: PlotSpec
    out_path: str = ""
    ok: bool = False
    error: str = ""
    elapsed: float = 0.0


@dataclass
class BatchResult:
    items: List[BatchItem] = field(default_factory=list)
    cancelled: bool = False
    skipped_existing: int = 0

    @property
    def n_ok(self) -> int:
        return sum(1 for i in self.items if i.ok)

    @property
    def n_fail(self) -> int:
        return sum(1 for i in self.items if not i.ok)

    def summary(self) -> str:
        lines = ["批量完成：成功 %d / 失败 %d / 共 %d"
                 % (self.n_ok, self.n_fail, len(self.items))]
        if self.skipped_existing:
            lines.append("已存在跳过 %d 个输出" % self.skipped_existing)
        if self.cancelled:
            lines.append("任务已被取消（未开始的项目未执行）")
        for it in self.items:
            flag = "OK  " if it.ok else "FAIL"
            lines.append("  [%s] %s -> %s%s"
                         % (flag, os.path.basename(it.source_path),
                            os.path.basename(it.out_path),
                            "" if it.ok else ("  (%s)" % it.error)))
        return "\n".join(lines)


def find_datasets(folder: str, patterns: Optional[Sequence[str]] = None,
                  recursive: bool = True) -> List[str]:
    """在目录里找所有可读的数据集。"""
    pats = list(patterns or SUPPORTED_GLOBS)
    out: List[str] = []
    for p in pats:
        glob_pat = os.path.join(folder, "**", p) if recursive else os.path.join(folder, p)
        out.extend(glob.glob(glob_pat, recursive=recursive))
    return sorted(set(out))


def _render_name(template: str, **kw) -> str:
    safe = {k: _sanitize(str(v)) for k, v in kw.items()}
    try:
        return template.format(**safe)
    except (KeyError, IndexError, ValueError):
        # 未知占位符或非法花括号模板：保留原样，避免整批任务在 try 外崩溃
        return template


def _sanitize(text: str) -> str:
    for ch in '<>:"/\\|?*':
        text = text.replace(ch, "_")
    return text.strip()


def _format_dimval(values, index: int) -> str:
    """把维度坐标值格式化成文件名安全字符串；读不到坐标时回退为序号。"""
    if values is None:
        return str(index)
    try:
        arr = list(values) if not hasattr(values, "__len__") else values
        if len(arr) <= index:
            return str(index)
        v = arr[index]
        f = float(v)
        if not np.isfinite(f):
            return str(index)
        if f == int(f) and abs(f) < 1e12:
            return str(int(f))
        return ("%.6g" % f)
    except Exception:                                   # noqa: BLE001
        return str(index)


def _render_batch_task(task: Dict[str, object]) -> Dict[str, object]:
    """
    子进程批量出图 worker（模块顶层，Windows spawn 可 pickle）。
    强制使用 Agg 离屏后端，避免无显示环境下导入交互后端。
    """
    import matplotlib
    matplotlib.use("Agg", force=True)
    import matplotlib.pyplot as plt
    from .plot.base import render as _render
    from .export import save_figure as _save

    path = str(task["path"])
    out_path = str(task["out_path"])
    fmt = str(task.get("fmt") or "png")
    dpi = int(task.get("dpi") or 300)
    spec = task["spec"]
    t0 = time.time()
    res = None
    try:
        with NcSource(path) as src:
            res = _render(spec, src)
            _save(res.fig, out_path, fmt=fmt, dpi=dpi)
        return {"ok": True, "error": "", "elapsed": time.time() - t0}
    except Exception as exc:                            # noqa: BLE001
        return {"ok": False,
                "error": "%s: %s" % (type(exc).__name__, exc),
                "elapsed": time.time() - t0}
    finally:
        if res is not None:
            try:
                plt.close(res.fig)
            except Exception:                           # noqa: BLE001
                pass


def batch_run(paths: Sequence[str], spec_template: PlotSpec,
              out_dir: str, pattern: str = "{stem}_{var}_{index}",
              fmt: str = "png", dpi: int = 300,
              over_variables: Optional[Sequence[str]] = None,
              over_dim: Optional[str] = None,
              progress: Optional[Callable[[int, int, str], None]] = None,
              stop_flag: Optional[Callable[[], bool]] = None,
              workers: int = 1, skip_existing: bool = False) -> BatchResult:
    """
    执行批量出图。

    参数
    ----
    paths            数据集路径列表
    spec_template    图规格模板（每个任务从它克隆）
    out_dir          输出目录
    pattern          文件名模板
    fmt              输出格式
    over_variables   若给定，则对每个变量各出一张图
    over_dim         若给定，则沿该维度逐索引各出一张图
    workers          并行进程数（>1 使用 ProcessPoolExecutor 多进程）
    skip_existing    目标文件已存在且非空时直接跳过并计数
    """
    os.makedirs(out_dir, exist_ok=True)
    result = BatchResult()
    open_error_items: List[BatchItem] = []

    # 先展开成任务清单，好让进度条有确切总数
    tasks: List[tuple] = []
    for path in paths:
        try:
            with NcSource(path) as src:
                _primary = src.primary_field()
                variables = list(over_variables) if over_variables else \
                    [spec_template.variable or (_primary.name if _primary else "")]
                for var in variables:
                    n = 1
                    axis_vals = None
                    if over_dim and var in src.variables \
                            and over_dim in src.variables[var].dims:
                        n = src.variables[var].shape[list(src.variables[var].dims).index(over_dim)]
                        try:
                            axis_vals = src.read_axis(over_dim)
                        except Exception:               # noqa: BLE001
                            axis_vals = None
                    for i in range(n):
                        dimval = _format_dimval(axis_vals, i) if over_dim else str(i)
                        tasks.append((path, var, i, n, dimval))
        except Exception as exc:                        # noqa: BLE001
            # 预扫描阶段打开失败的文件必须保留到最终结果，不能被有序结果覆盖
            open_error_items.append(BatchItem(
                source_path=path, spec=spec_template,
                error="打开失败：%s" % exc))

    # 当沿维度批量且模板没有区分字段时，自动追加 _{dim}_{dimval} 防止静默覆盖
    effective_pattern = pattern
    if over_dim and "{index}" not in pattern and "{dimval}" not in pattern:
        effective_pattern = pattern + "_{dim}_{dimval}"

    planned: List[tuple] = []
    used_paths = set()
    for task in tasks:
        path, var, index, n, dimval = task
        stem = os.path.splitext(os.path.basename(path))[0]
        name = _render_name(effective_pattern, stem=stem, var=var, index=index,
                            dim=over_dim or "", dimval=dimval)
        out_path = os.path.join(out_dir, "%s.%s" % (name, fmt))
        # 检测重复输出路径，自动追加 _001/_002… 避免后写覆盖先写
        suffix = 0
        while os.path.normcase(os.path.abspath(out_path)) in used_paths:
            suffix += 1
            out_path = os.path.join(out_dir, "%s_%03d.%s" % (name, suffix, fmt))
        used_paths.add(os.path.normcase(os.path.abspath(out_path)))
        planned.append((task, out_path))

    total = len(planned)
    ordered: List[Optional[BatchItem]] = [None] * total
    processed = 0

    def _new_item(task, out_path: str) -> BatchItem:
        path, var, index, n, dimval = task
        item = BatchItem(source_path=path, out_path=out_path,
                         spec=spec_template.clone())
        item.spec.variable = var
        item.spec.outfile = out_path
        if over_dim:
            item.spec.select = dict(item.spec.select)
            item.spec.select[over_dim] = index
        return item

    pending_idx: List[int] = []
    for k, (task, out_path) in enumerate(planned):
        if stop_flag is not None and stop_flag():
            result.cancelled = True
            break
        if skip_existing and os.path.isfile(out_path) \
                and os.path.getsize(out_path) > 0:
            item = _new_item(task, out_path)
            item.ok = True
            ordered[k] = item
            result.skipped_existing += 1
            processed += 1
            if progress:
                progress(processed, total, os.path.basename(out_path))
            continue
        pending_idx.append(k)

    use_pool = (int(workers or 1) > 1 and len(pending_idx) >= 2)
    if not result.cancelled and pending_idx and not use_pool:
        import matplotlib.pyplot as plt
        for k in pending_idx:
            if stop_flag is not None and stop_flag():
                result.cancelled = True
                break
            task, out_path = planned[k]
            item = _new_item(task, out_path)
            t0 = time.time()
            res = None
            try:
                with NcSource(item.source_path) as src:
                    res = render(item.spec, src)
                    save_figure(res.fig, out_path, fmt=fmt, dpi=dpi)
                item.ok = True
            except Exception as exc:                    # noqa: BLE001
                item.error = "%s: %s" % (type(exc).__name__, exc)
            finally:
                if res is not None:
                    try:
                        plt.close(res.fig)
                    except Exception:                   # noqa: BLE001
                        pass
            item.elapsed = time.time() - t0
            ordered[k] = item
            processed += 1
            if progress:
                progress(processed, total, os.path.basename(out_path))

    elif not result.cancelled and pending_idx and use_pool:
        max_workers = min(int(workers), os.cpu_count() or 1)
        executor = ProcessPoolExecutor(max_workers=max_workers)
        futs: Dict[object, tuple] = {}
        try:
            for k in pending_idx:
                if stop_flag is not None and stop_flag():
                    result.cancelled = True
                    break
                task, out_path = planned[k]
                item = _new_item(task, out_path)
                fut = executor.submit(_render_batch_task, {
                    "path": item.source_path,
                    "spec": item.spec,
                    "out_path": out_path,
                    "fmt": fmt,
                    "dpi": dpi,
                })
                futs[fut] = (k, item, out_path, time.time())

            while futs and not result.cancelled:
                if stop_flag is not None and stop_flag():
                    result.cancelled = True
                    break
                done, _ = wait(set(futs.keys()), timeout=0.1,
                               return_when=FIRST_COMPLETED)
                for fut in done:
                    k, item, out_path, t0 = futs.pop(fut)
                    try:
                        out = fut.result()
                    except Exception as exc:            # noqa: BLE001
                        out = {"ok": False,
                               "error": "%s: %s" % (type(exc).__name__, exc)}
                    item.ok = bool(out.get("ok"))
                    item.error = str(out.get("error") or "")
                    item.elapsed = float(out.get("elapsed")
                                         if out.get("elapsed") is not None
                                         else time.time() - t0)
                    ordered[k] = item
                    processed += 1
                    if progress:
                        progress(processed, total, os.path.basename(out_path))
        finally:
            if result.cancelled:
                for fut in list(futs.keys()):
                    fut.cancel()
            try:
                executor.shutdown(wait=True, cancel_futures=True)
            except TypeError:
                executor.shutdown(wait=True)

    result.items = open_error_items + [it for it in ordered if it is not None]
    return result


def write_batch_report(result: BatchResult, path: str) -> str:
    """把批量结果写成报告（成功/失败/耗时）。"""
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(result.summary())
        fh.write("\n\n")
        fh.write("%-10s %-12s %s\n" % ("状态", "耗时(s)", "输出"))
        fh.write("-" * 70 + "\n")
        for it in result.items:
            err = ("  (%s)" % it.error) if (not it.ok and it.error) else ""
            fh.write("%-10s %-12.2f %s%s\n"
                     % ("OK" if it.ok else "FAIL", it.elapsed,
                        it.out_path or it.source_path, err))
    return path
