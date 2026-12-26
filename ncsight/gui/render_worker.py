# -*- coding: utf-8 -*-
"""
后台渲染服务
============
**为什么需要它**：渲染必须离开 GUI 线程。

实测一张 4320x8640 的全球场，光 `pcolormesh` 建网格就要 13.4 秒。
如果这段代码跑在 Qt 主线程上，整个界面在这十几秒里完全无响应 ——
点不动、拖不动、连窗口都刷不出来，就是「卡死」的观感。

设计要点：
  * 工作线程里**自己开一个 NcSource**。netCDF4 的 Dataset 不是线程安全的，
    绝不能跨线程共用主线程那个句柄。工作线程持有自己的句柄并按路径缓存，
    路径不变就不用重新打开（打开+扫描只要 0.01 秒，成本可忽略）。
  * 渲染在**非 pyplot** 的 Figure 上完成（`style.new_figure` 直接用
    `matplotlib.figure.Figure`），因为 pyplot 维护全局注册表，非线程安全。
  * 结果（Figure + FieldData）通过信号发回主线程，由主线程挂到 Qt 画布上。
  * 主线程做**请求合并**：渲染期间用户又改了参数，只保留最后一次请求，
    等当前渲染完再跑，不会堆积一长串任务。
  * **协作取消**：为每个请求分配独立 `threading.Event` 取消令牌，若当前
    `render` 签名支持 `on_cancel` 则传入 `cancel_event.is_set`；过期请求的
    进度按 `req_id` 严格隔离，绝不污染新任务；关窗时用非阻塞方式收尾，
    绝不在主线程上因 `BlockingQueuedConnection` 死锁。
"""

from __future__ import annotations

import inspect
import threading
import traceback
from typing import Optional

from PySide6.QtCore import QObject, QThread, Signal, Slot

from ..core.plot.base import PlotSpec, render
from ..core.reader import NcSource


def _accepts_on_cancel() -> bool:
    """探测 `render()` 是否接受 `on_cancel` 关键字参数（兼容未合入版本）。"""
    try:
        sig = inspect.signature(render)
    except (TypeError, ValueError):
        return False
    for p in sig.parameters.values():
        if p.name == "on_cancel":
            return True
        if p.kind == inspect.Parameter.VAR_KEYWORD:
            return True
    return False


def _is_cancel_error(exc: BaseException) -> bool:
    """按异常类名/MRO 安全判定是否为协作取消异常 `RenderCancelledError`。"""
    try:
        for cls in type(exc).__mro__:
            if cls.__name__ == "RenderCancelledError":
                return True
    except Exception:                                       # noqa: BLE001
        pass
    try:
        return "RenderCancelledError" in type(exc).__name__
    except Exception:                                       # noqa: BLE001
        return False


class RenderWorker(QObject):
    """真正干活的对象，活在子线程里。"""

    #: (req_id, result_or_None, error_text)
    done = Signal(int, object, str)
    #: (req_id, 已完成的步数, 总步数, 说明文字) —— 从子线程发回，主线程按 req_id 过滤
    progress = Signal(int, int, int, str)
    #: 协作取消完成（req_id）
    cancelled = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._path: Optional[str] = None
        self._source: Optional[NcSource] = None   # 只允许本线程访问

    # ------------------------------------------------------------------
    @Slot(int, object, object, object)
    def do_render(self, req_id: int, target, spec: PlotSpec,
                  cancel_event: Optional[threading.Event] = None) -> None:
        """
        target 可以是单个文件路径，也可以是路径列表。
        列表意味着「时序分析」—— 数据源是一批 nc 文件而不是一个数据集。
        """
        result = None
        error = ""
        tb = ""

        def _report(done, total, msg=""):
            try:
                self.progress.emit(req_id, int(done), int(total), str(msg))
            except Exception:                               # noqa: BLE001
                pass

        def _is_cancelled() -> bool:
            try:
                return bool(cancel_event is not None and cancel_event.is_set())
            except Exception:                               # noqa: BLE001
                return False

        try:
            kwargs = {"progress": _report}
            if _accepts_on_cancel():
                kwargs["on_cancel"] = _is_cancelled
            if isinstance(target, (list, tuple)):
                result = render(spec, list(target), **kwargs)
            else:
                src = self._ensure_source(target)
                result = render(spec, src, **kwargs)
        except Exception as exc:                            # noqa: BLE001
            if _is_cancel_error(exc):
                # 协作取消不是错误，不弹错误框；发 cancelled 交由服务层收尾
                try:
                    self.cancelled.emit(req_id)
                except Exception:                           # noqa: BLE001
                    pass
                return
            error = "%s: %s" % (type(exc).__name__, exc)
            tb = traceback.format_exc()
        if error:
            # 把堆栈也带回主线程打印/写入日志，方便定位
            error = error + "\n" + tb
        # 从子线程发信号给主线程会自动走队列连接，安全
        self.done.emit(req_id, result, error)

    def _ensure_source(self, path: str) -> NcSource:
        if self._source is not None and self._path == path:
            return self._source
        if self._source is not None:
            try:
                self._source.close()
            except Exception:                               # noqa: BLE001
                pass
            self._source = None
        self._source = NcSource(path)
        self._path = path
        return self._source

    @Slot()
    def shutdown(self) -> None:
        """在工作线程内释放文件句柄并请求事件循环退出。"""
        if self._source is not None:
            try:
                self._source.close()
            except Exception:                               # noqa: BLE001
                pass
            self._source = None
        try:
            th = self.thread()
            if th is not None:
                th.quit()
        except Exception:                                   # noqa: BLE001
            pass


class RenderService(QObject):
    """
    对外的门面：管线程、管请求合并、管协作取消，主窗口只用它。

    用法：
        svc = RenderService()
        svc.done.connect(on_done)         # on_done(req_id, payload, error) 在主线程执行
        svc.progress.connect(on_progress) # 保持向后兼容 (done, total, msg)
        svc.submit(req_id, path, spec)    # 主线程调用
        svc.cancel_current()              # 请求取消当前渲染并清空排队
        svc.shutdown()                    # 关闭窗口时调用（非阻塞）
    """

    done = Signal(int, object, str)
    cancelled = Signal(int)
    busyChanged = Signal(bool)
    #: 对外保持旧的 3 参数签名 `(done, total, msg)`，完全向后兼容
    progress = Signal(int, int, str)
    #: 取消请求已置位（状态通知）
    cancelRequested = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._thread = QThread()
        self._thread.setObjectName("ncsight-render")
        self._worker = RenderWorker()
        self._worker.moveToThread(self._thread)

        # 主线程 emit -> 子线程 slot（队列连接）
        self._submit = _SubmitBridge(self._worker)
        self._worker.done.connect(self._on_done)
        self._worker.cancelled.connect(self._on_cancelled)
        self._worker.progress.connect(self._on_progress)

        self._thread.start()
        self._busy = False
        self._current_id = -1
        self._pending: Optional[tuple] = None
        self._cancel_event: Optional[threading.Event] = None

    # ------------------------------------------------------------------
    def submit(self, req_id: int, path, spec: PlotSpec) -> None:
        """请求渲染。若正在渲染则只保留最后一次，避免任务堆积。"""
        if self._busy:
            self._pending = (req_id, path, spec)
            return
        self._start(req_id, path, spec)

    def _start(self, req_id: int, path, spec: PlotSpec) -> None:
        ev = threading.Event()
        self._busy = True
        self._current_id = req_id
        self._cancel_event = ev
        self.busyChanged.emit(True)
        self._submit.requested.emit(req_id, path, spec, ev)

    def cancel_current(self) -> bool:
        """置位当前请求的取消令牌、清空排队请求并通知状态。"""
        had = False
        if self._pending is not None:
            self._pending = None
            had = True
        ev = self._cancel_event
        if self._busy and ev is not None:
            had = True
            if not ev.is_set():
                ev.set()
                self.cancelRequested.emit(self._current_id)
        if not self._busy and not self._pending:
            # 空闲时也广播一次当前状态，便于监听方同步空闲态
            self.busyChanged.emit(False)
        return had

    def _on_progress(self, req_id: int, done: int, total: int, msg: str) -> None:
        # 严格按 req_id 隔离：过期请求的进度绝不污染新任务
        if self._busy and req_id == self._current_id:
            self.progress.emit(int(done), int(total), str(msg))

    def _on_cancelled(self, req_id: int) -> None:
        """工作线程确认协作取消：清当前态并触发对外 cancelled。"""
        if not self._busy or req_id != self._current_id:
            return
        self._busy = False
        self._current_id = -1
        self._cancel_event = None
        self.cancelled.emit(req_id)
        self._continue_pending()

    def _on_done(self, req_id: int, result: object, error: str) -> None:
        if not self._busy or req_id != self._current_id:
            # 过期任务结果直接丢弃
            return
        ev = self._cancel_event
        was_cancelled = bool(ev is not None and ev.is_set())
        self._busy = False
        self._current_id = -1
        self._cancel_event = None
        if was_cancelled:
            # 渲染返回时才发现取消令牌已置位：按取消处理，不弹报错
            self.cancelled.emit(req_id)
        else:
            self.done.emit(req_id, result, error)
        self._continue_pending()

    def _continue_pending(self) -> None:
        # 渲染期间攒下的最后一次请求，现在补跑（取消请求时已被清空）
        if self._pending is not None:
            nid, npath, nspec = self._pending
            self._pending = None
            self._start(nid, npath, nspec)
        else:
            self.busyChanged.emit(False)

    @property
    def busy(self) -> bool:
        return self._busy

    def has_pending(self) -> bool:
        return self._pending is not None

    # ------------------------------------------------------------------
    def shutdown(self) -> None:
        """
        关闭窗口时调用：先请求取消，再用非阻塞排队方式让工作线程释放句柄
        并退出事件循环；有限超时等待，绝不在主线程无限死锁。
        """
        try:
            self.cancel_current()
        except Exception:                                   # noqa: BLE001
            pass
        if not self._thread.isRunning():
            # 线程未运行：直接在本线程安全释放（此时无并发访问）
            try:
                self._worker.shutdown()
            except Exception:                               # noqa: BLE001
                pass
            return
        try:
            # 仅排队投递，不等待槽函数返回；worker.shutdown 内会 quit 线程事件循环
            self._submit.shutdownRequested.emit()
        except Exception:                                   # noqa: BLE001
            pass
        try:
            if not self._thread.wait(250):
                # 仍在执行不响应取消的慢渲染：不阻塞主线程、不销毁线程对象
                try:
                    self._thread.requestInterruption()
                except Exception:                           # noqa: BLE001
                    pass
                # 保留引用，防止运行中的 QThread 被 Python 回收导致崩溃
                if self._thread not in _LINGERING_THREADS:
                    _LINGERING_THREADS.append(self._thread)
        except Exception:                                   # noqa: BLE001
            pass


#: 关窗时仍未结束的后台线程引用（有限等待超时后寄存，避免线程对象被销毁）
_LINGERING_THREADS = []


class _SubmitBridge(QObject):
    """把「主线程调用」转成「子线程执行」的信号桥。"""

    requested = Signal(int, object, object, object)
    #: 排队请工作线程收尾（非阻塞，避免 BlockingQueuedConnection 死锁）
    shutdownRequested = Signal()

    def __init__(self, worker: RenderWorker, parent=None):
        super().__init__(parent)
        self.requested.connect(worker.do_render)
        self.shutdownRequested.connect(worker.shutdown)
