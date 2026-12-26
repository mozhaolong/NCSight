# -*- coding: utf-8 -*-
"""
线程安全场数据 LRU 缓存
=======================
渲染同一 netCDF 文件时，只改色表 / 范围 / 标题 / 等值线 / 底图样式，
真正昂贵的是「读盘 + 解包 + 掩膜 + 降采样」。这里把处理完成的二维场
按 `(路径, mtime_ns, 文件大小, 变量, 切片, 区域, 目标格点数, 掩膜配置)`
缓存起来，命中时直接复用，不再重复读盘与降采样。

设计要点：
  * `OrderedDict` + `threading.RLock`，渲染工作线程与主线程可并发访问；
  * 同时按条目数（默认 8）与总字节数（默认 512 MiB）驱逐最久未使用项；
  * 取出时返回**独立副本或只读视图**，调用方原地修改返回数组绝不会污染缓存；
  * 键包含文件 mtime_ns 与大小，文件被改写后自动失效。
"""

from __future__ import annotations

import copy
import os
import threading
from collections import OrderedDict
from typing import Any, Dict, Optional, Tuple

import numpy as np

from .reader import FieldData


#: 默认最多缓存 8 个场
DEFAULT_MAX_ENTRIES = 8
#: 默认总字节上限：真实 VIIRS 4km 全分辨率 float64 场约 285 MiB，
#: 取 512 MiB 以保证全分辨率导出也能命中缓存，同时兜底防止内存失控。
DEFAULT_MAX_BYTES = 512 * 1024 * 1024
#: 大数组命中时返回只读视图（零拷贝、防原地修改污染），小数组仍返回可写副本；
#: 全分辨率 VIIRS 场（~285 MiB）走只读视图以保证缓存命中百毫秒级。
COPY_ISOLATION_LIMIT = 16 * 1024 * 1024


def _freeze(value: Any) -> Any:
    """把任意配置结构规范化为可哈希、可比较的稳定表示。"""
    if isinstance(value, dict):
        return tuple(sorted((str(k), _freeze(v)) for k, v in value.items()))
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(v) for v in value)
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, np.ndarray):
        return _freeze(value.tolist())
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _file_stat(path: Any) -> Tuple[str, int, int]:
    """返回 (绝对路径, mtime_ns, 文件字节数)；文件不存在时后两项为 0。"""
    try:
        ap = os.path.abspath(os.fspath(path))
    except Exception:                                   # noqa: BLE001
        ap = str(path)
    try:
        st = os.stat(ap)
        mtime_ns = getattr(st, "st_mtime_ns", None)
        if mtime_ns is None:
            mtime_ns = int(st.st_mtime * 1_000_000_000)
        return ap, int(mtime_ns), int(st.st_size)
    except OSError:
        return ap, 0, 0


def make_field_cache_key(path: Any, variable: str = "",
                         select: Optional[Dict[str, Any]] = None,
                         bbox: Optional[Any] = None,
                         target_cells: int = 0,
                         mask_key: Any = None) -> Tuple[Any, ...]:
    """
    生成场数据缓存键。

    组成：`(abs_path, mtime_ns, file_size, variable, select_key,
    bbox_key, target_cells, mask_key)`。
    """
    ap, mtime_ns, file_size = _file_stat(path)
    if bbox is None:
        bbox_key = None
    else:
        try:
            bbox_key = tuple(float(v) for v in bbox)
        except Exception:                               # noqa: BLE001
            bbox_key = _freeze(bbox)
    return (
        ap,
        int(mtime_ns),
        int(file_size),
        str(variable or ""),
        _freeze(select or {}),
        bbox_key,
        int(target_cells or 0),
        _freeze(mask_key),
    )


def _copy_array(arr: Any) -> Any:
    """复制 numpy 数组 / 掩膜数组，保证返回给调用方的数据可安全修改。"""
    if arr is None:
        return None
    try:
        return arr.copy()
    except AttributeError:
        return np.array(arr, copy=True)


def _clone_value(value: Any) -> Any:
    """复制缓存项，隔离调用方对数组的原地修改。"""
    if isinstance(value, FieldData):
        return FieldData(
            name=value.name,
            values=_copy_array(value.values),
            x=_copy_array(value.x),
            y=_copy_array(value.y),
            x_name=value.x_name,
            y_name=value.y_name,
            x_role=value.x_role,
            y_role=value.y_role,
            long_name=value.long_name,
            units=value.units,
            dims=tuple(value.dims),
            select=dict(value.select),
            attrs=dict(value.attrs),
        )
    if isinstance(value, np.ndarray):
        return _copy_array(value)
    return value


def _readonly_array(arr: Any) -> Any:
    """基于缓存数组创建只读视图（零拷贝，调用方原地写会立即报错）。"""
    if arr is None:
        return None
    try:
        view = arr.view()
        view.flags.writeable = False
        return view
    except Exception:                                   # noqa: BLE001
        return _copy_array(arr)


def _readonly_view(value: Any) -> Any:
    """返回缓存项的只读视图壳对象（浅拷贝元数据、零拷贝数组）。"""
    if isinstance(value, FieldData):
        return FieldData(
            name=value.name,
            values=_readonly_array(value.values),
            x=_readonly_array(value.x),
            y=_readonly_array(value.y),
            x_name=value.x_name,
            y_name=value.y_name,
            x_role=value.x_role,
            y_role=value.y_role,
            long_name=value.long_name,
            units=value.units,
            dims=tuple(value.dims),
            select=dict(value.select),
            attrs=dict(value.attrs),
        )
    if isinstance(value, np.ndarray):
        return _readonly_array(value)
    return value


def _nbytes(value: Any) -> int:
    """估算缓存项占用的字节数（以数值数组为主）。"""
    if isinstance(value, FieldData):
        total = 0
        for arr in (value.values, value.x, value.y):
            if arr is None:
                continue
            try:
                total += int(np.asarray(arr).nbytes)
            except Exception:                           # noqa: BLE001
                continue
        return total
    if isinstance(value, np.ndarray):
        return int(value.nbytes)
    return 0


class FieldCache:
    """线程安全的 LRU 场数据缓存。"""

    def __init__(self, max_entries: int = DEFAULT_MAX_ENTRIES,
                 max_bytes: int = DEFAULT_MAX_BYTES):
        self._lock = threading.RLock()
        self._entries: "OrderedDict[Any, Tuple[Any, int, Dict[str, Any]]]" = OrderedDict()
        self._bytes = 0
        self._hits = 0
        self._misses = 0
        self._evictions = 0
        self._max_entries = max(1, int(max_entries))
        self._max_bytes = max(0, int(max_bytes))

    @property
    def max_entries(self) -> int:
        return self._max_entries

    @property
    def max_bytes(self) -> int:
        return self._max_bytes

    def get_entry(self, key: Any) -> Tuple[Optional[Any], Dict[str, Any]]:
        """命中返回 `(数据副本/只读视图, 附加元信息)`；未命中返回 `(None, {})`。"""
        with self._lock:
            item = self._entries.get(key)
            if item is None:
                self._misses += 1
                return None, {}
            self._entries.move_to_end(key)
            self._hits += 1
            stored, nbytes, meta = item
        # 在锁外构造返回对象：大数组返回只读视图（零拷贝），小数组返回可写副本
        value = (_readonly_view(stored) if nbytes > COPY_ISOLATION_LIMIT
                 else _clone_value(stored))
        return value, copy.deepcopy(meta or {})

    def get(self, key: Any) -> Optional[Any]:
        """命中返回数据副本/只读视图并刷新 LRU 次序；未命中返回 None。"""
        value, _meta = self.get_entry(key)
        return value

    def put(self, key: Any, value: Any,
            meta: Optional[Dict[str, Any]] = None) -> None:
        """写入缓存项（存储独立副本与附加元信息），超出上限时驱逐最旧项。"""
        if value is None:
            return
        stored = _clone_value(value)
        nbytes = _nbytes(stored)
        if self._max_bytes > 0 and nbytes > self._max_bytes:
            # 单个场本身超过总上限：不存入，避免刚写入就驱逐或挤掉其他缓存
            return
        stored_meta = copy.deepcopy(dict(meta or {}))
        with self._lock:
            old = self._entries.pop(key, None)
            if old is not None:
                self._bytes -= int(old[1])
            self._entries[key] = (stored, nbytes, stored_meta)
            self._bytes += nbytes
            while self._entries and (
                    len(self._entries) > self._max_entries
                    or (self._max_bytes > 0 and self._bytes > self._max_bytes)):
                _k, (_v, evicted_bytes, _m) = self._entries.popitem(last=False)
                self._bytes -= int(evicted_bytes)
                self._evictions += 1

    def clear(self) -> None:
        """清空缓存并重置命中统计。"""
        with self._lock:
            self._entries.clear()
            self._bytes = 0
            self._hits = 0
            self._misses = 0
            self._evictions = 0

    def stats(self) -> Dict[str, Any]:
        """返回当前缓存统计快照。"""
        with self._lock:
            entries = len(self._entries)
            bytes_used = int(self._bytes)
            hits = int(self._hits)
            misses = int(self._misses)
            evictions = int(self._evictions)
        total = hits + misses
        return {
            "entries": entries,
            "size": entries,
            "bytes": bytes_used,
            "nbytes": bytes_used,
            "max_entries": self._max_entries,
            "max_bytes": self._max_bytes,
            "hits": hits,
            "misses": misses,
            "evictions": evictions,
            "hit_rate": (float(hits) / total) if total > 0 else 0.0,
        }

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


#: 模块级单例：地图渲染默认使用
FIELD_CACHE = FieldCache()


def clear_field_cache() -> None:
    """清空全局场缓存（测试或释放内存时调用）。"""
    FIELD_CACHE.clear()


def cache_stats() -> Dict[str, Any]:
    """读取全局场缓存统计。"""
    return FIELD_CACHE.stats()
