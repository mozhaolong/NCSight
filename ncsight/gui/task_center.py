# -*- coding: utf-8 -*-
"""
任务中心与虚拟化列表模型
========================
提供面向大规模卫星数据工作流的非模态后台任务支持：

  * `friendly_error_message()`：把英文原始异常翻译成中文原因 + 可执行建议，
    完整 traceback 只写入崩溃日志，绝不直接怼给用户。
  * `BackgroundTaskRunner`：基于 `QThread` 的通用后台任务执行器，彻底告别
    主线程 `QApplication.processEvents()` 重入风险。
  * `TaskCenterBar`：可嵌入主窗口底部的非模态任务状态条。
  * `DatasetListModel` / `DatasetListView`：面向 2,580+ 文件的虚拟化列表模型，
    只在内存保存路径字符串，按需返回当前视口可见行的显示文本与 tooltip。
"""

from __future__ import annotations

import os
import threading
import time
import traceback
from typing import List, Optional, Sequence, Tuple

from PySide6.QtCore import (QAbstractListModel, QItemSelectionModel, QModelIndex,
                            QObject, Qt, QThread, Signal, Slot)
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (QAbstractItemView, QFrame, QHBoxLayout, QLabel,
                               QListView, QProgressBar, QPushButton, QVBoxLayout,
                               QWidget)

from .._runtime import user_data_dir
from .theme import UI


# --------------------------------------------------------------------------
# 错误脱敏与中文翻译
# --------------------------------------------------------------------------
def _crash_log_path(log_path: Optional[str] = None) -> str:
    """崩溃日志路径：显式参数 → 环境变量 → 用户数据目录下 crash.log。"""
    if log_path:
        return os.path.abspath(str(log_path))
    env = os.environ.get("NCSIGHT_CRASH_LOG", "").strip()
    if env:
        return os.path.abspath(env)
    return os.path.join(user_data_dir(), "crash.log")


def _write_crash_log(raw: str, log_path: Optional[str] = None) -> None:
    """把完整原始错误与 traceback 追加写入崩溃日志（失败时静默）。"""
    try:
        path = _crash_log_path(log_path)
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("\n[%s]\n%s\n" % (stamp, raw))
    except Exception:                                       # noqa: BLE001
        pass


def _extract_exception_text(text: str) -> Tuple[str, str]:
    """从原始文本/traceback 中抽取异常类名与最后一行消息。"""
    raw = str(text or "").strip()
    if not raw:
        return "", ""
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    if not lines:
        return "", ""
    # traceback 最后一行通常形如 "FileNotFoundError: xxx" / "KeyError: 'sst'"
    last = lines[-1]
    if ":" in last:
        head, tail = last.split(":", 1)
        head_s = head.strip()
        if head_s and head_s.replace("_", "").isalnum() and (
                "Error" in head_s or "Exception" in head_s
                or head_s.endswith("Interrupt") or head_s.endswith("Exit")):
            return head_s, tail.strip()
    # 非标准格式：整段作为消息返回，类名留空
    return "", raw


def friendly_error_message(exc_or_text, log_path: Optional[str] = None
                           ) -> Tuple[str, str]:
    """
    把技术异常/报错文本映射成 `(中文清晰原因, 可执行下一步建议)`。

    完整原始文本（含 traceback）只写入 `~/.ncsight/crash.log`
    （可通过 `NCSIGHT_CRASH_LOG` 或参数 `log_path` 自定义），绝不返回给界面。
    """
    if isinstance(exc_or_text, BaseException):
        exc = exc_or_text
        if exc.__traceback__ is not None:
            raw = "".join(traceback.format_exception(
                type(exc), exc, exc.__traceback__))
        else:
            raw = "%s: %s" % (type(exc).__name__, exc)
        exc_name = type(exc).__name__
        exc_msg = str(exc)
    else:
        raw = str(exc_or_text or "")
        exc_name, exc_msg = _extract_exception_text(raw)

    # 任何情况下都先把完整原始信息（含 traceback）落到日志文件
    _write_crash_log(raw, log_path)

    hay = ("%s %s" % (exc_name, exc_msg)).lower()
    full = raw.lower()
    name_l = exc_name.lower()

    # 1) 用户主动取消
    if ("rendercancelled" in name_l or "cancelled" in name_l
            or "cancelled" in hay or "已取消" in raw):
        return ("任务已取消", "可调整参数后重新运行。")

    # 2) ffmpeg 缺失 / 地图底图或投影依赖缺失（优先于泛化 I/O 错误）
    if "ffmpeg" in hay or "ffmpeg" in full:
        return ("未找到 ffmpeg，无法导出 MP4 动画",
                "请安装 ffmpeg 并加入系统 PATH，或改为导出 GIF 动画。")
    if ("cartopy" in hay or "cartopy" in full
            or "natural earth" in hay or "naturalearth" in hay):
        return ("缺少地图投影或离线底图依赖（cartopy）",
                "请安装 cartopy 或切换为 PlateCarree 投影；离线环境请把底图放入 cartopy_data 目录。")

    # 3) 文件不存在
    if ("filenotfound" in name_l or "filenotfound" in hay
            or "no such file" in hay
            or "file not found" in hay or "找不到" in raw
            or "errno 2" in hay):
        return ("找不到所需的数据文件（可能已被移动或删除）",
                "请确认文件路径存在、磁盘可访问，然后重新选择文件。")

    # 4) 权限 / 文件占用
    if ("permission" in name_l or "permissionerror" in hay
            or "permission denied" in hay
            or "access is denied" in hay or "拒绝访问" in raw
            or "winerror 5" in hay or "errno 13" in hay):
        return ("没有读写权限，文件可能正被其他程序占用",
                "请关闭占用该文件的程序，或更换有写入权限的输出目录后重试。")

    # 5) 内存不足
    if ("memoryerror" in name_l or "memoryerror" in hay
            or "unable to allocate" in hay
            or "out of memory" in hay or "cannot allocate" in hay
            or "memory allocation" in hay or "内存不足" in raw):
        return ("内存不足，数据网格过大导致分配失败",
                "请缩小区域范围、降低屏幕格点上限，或关闭其他占用内存的程序后重试。")

    # 6) 变量 / 键不存在
    if ("keyerror" in name_l or "keyerror" in hay
            or "变量不存在" in raw or "not a variable" in hay
            or "no such variable" in hay or "no variable" in hay
            or "unknown variable" in hay or "变量" in raw and "不存在" in raw):
        return ("指定的变量或维度不存在于当前数据集中",
                "请在变量树与切片控件中重新选择有效的变量和维度索引后重试。")

    # 8) 索引越界
    if ("indexerror" in name_l or "indexerror" in hay
            or "index out of range" in hay
            or "out of bounds" in hay or "索引" in raw and "越界" in raw):
        return ("维度索引超出数据范围",
                "请重新选择切片索引或时间步（不要超过该维度的长度）后重试。")

    # 9) 坐标 / 参数不合法
    if ("valueerror" in name_l or "valueerror" in hay
            or "bbox" in hay or "coordinate" in hay
            or "坐标" in raw or "范围" in raw or "invalid" in hay
            or "select" in hay or "dimension" in hay or "维度" in raw):
        return ("坐标范围、切片或参数不合法",
                "请检查经纬度范围、切片索引与指标参数是否在数据有效范围内。")

    # 10) NetCDF / HDF 文件损坏或格式不支持
    if ("oserror" in name_l or "oserror" in hay or "i/o error" in hay
            or "netcdf" in hay
            or "hdf error" in hay or "hdf5" in hay
            or "unknown file format" in hay or "corrupt" in hay
            or "not a valid" in hay or "无法打开" in raw
            or "invalid file" in hay):
        return ("数据文件损坏或格式不受支持（NetCDF/HDF 读取失败）",
                "请确认文件完整（重新下载或拷贝），可用 ncdump 检查后重试。")

    # 11) 超时
    if "timeout" in name_l or "timed out" in hay:
        return ("操作超时", "请检查磁盘/网络状态，或减小任务规模后重试。")

    # 12) 其他底层 OSError
    if "oserror" in name_l or "ioerror" in name_l:
        return ("读取或写入文件时发生系统错误",
                "请检查磁盘空间、文件路径长度与文件占用情况后重试。")

    # 13) 兜底
    return ("任务执行失败（内部错误）",
            "详细日志已写入崩溃日志，请检查数据文件与参数后重试；若持续失败请反馈。")


#: 通用取消异常判定（兼容尚未合入的 P2-T1 RenderCancelledError）
def is_cancel_error(exc: BaseException) -> bool:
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


# --------------------------------------------------------------------------
# 通用后台任务执行器（QThread）
# --------------------------------------------------------------------------
#: 保留仍在收尾的后台线程引用，避免 QThread 对象被提前销毁导致崩溃
_ACTIVE_THREADS: List[QThread] = []


class _TaskThread(QThread):
    """真正执行 `fn(progress_cb, is_cancelled)` 的后台线程。"""

    progressed = Signal(int, int, str)
    succeeded = Signal(object)
    wasCancelled = Signal()
    failed = Signal(str, str)

    def __init__(self, fn, cancel_event: threading.Event,
                 log_path: Optional[str] = None, parent=None):
        super().__init__(parent)
        self._fn = fn
        self._cancel_event = cancel_event
        self._log_path = log_path

    def run(self) -> None:                                  # noqa: D401
        def progress_cb(done=0, total=0, msg=""):
            try:
                self.progressed.emit(int(done), int(total), str(msg))
            except Exception:                               # noqa: BLE001
                pass

        try:
            result = self._fn(progress_cb, self._cancel_event.is_set)
        except Exception as exc:                            # noqa: BLE001
            if self._cancel_event.is_set() or is_cancel_error(exc):
                self.wasCancelled.emit()
            else:
                reason, suggestion = friendly_error_message(
                    exc, log_path=self._log_path)
                self.failed.emit(reason, suggestion)
            return
        if self._cancel_event.is_set():
            self.wasCancelled.emit()
        else:
            self.succeeded.emit(result)


class BackgroundTaskRunner(QObject):
    """基于 QThread 的通用后台任务执行器。

    用法::

        runner = BackgroundTaskRunner()
        runner.progress.connect(on_progress)   # (done, total, msg)
        runner.finished.connect(on_finished)   # (result,)
        runner.cancelled.connect(on_cancelled)
        runner.failed.connect(on_failed)       # (中文原因, 建议)
        runner.run(fn, title="空间合成")         # fn(progress_cb, is_cancelled)
        runner.cancel()                        # 协作取消
    """

    started = Signal(str)
    progress = Signal(int, int, str)
    finished = Signal(object)
    cancelled = Signal()
    failed = Signal(str, str)
    #: `failed` 的别名，便于不同调用方按语义连接
    error = Signal(str, str)
    busyChanged = Signal(bool)

    def __init__(self, parent=None, log_path: Optional[str] = None):
        super().__init__(parent)
        self._log_path = log_path
        self._thread: Optional[_TaskThread] = None
        self._cancel_event: Optional[threading.Event] = None
        self._title = ""

    # ------------------------------------------------------------------
    @property
    def busy(self) -> bool:
        th = self._thread
        try:
            return bool(th is not None and th.isRunning())
        except RuntimeError:                                # noqa: BLE001
            return False

    def is_running(self) -> bool:
        return self.busy

    def current_title(self) -> str:
        return self._title

    def run(self, fn, title: str = "") -> bool:
        """启动后台任务；若已有任务在跑返回 False。"""
        if self.busy:
            return False
        ev = threading.Event()
        th = _TaskThread(fn, ev, log_path=self._log_path)
        self._thread = th
        self._cancel_event = ev
        self._title = str(title or "")
        th.progressed.connect(self._on_progress)
        th.succeeded.connect(self._on_succeeded)
        th.wasCancelled.connect(self._on_cancelled)
        th.failed.connect(self._on_failed)
        th.finished.connect(self._on_thread_finished)
        _ACTIVE_THREADS.append(th)
        self.busyChanged.emit(True)
        self.started.emit(self._title)
        th.start()
        return True

    #: `start` 为 `run` 的语义别名
    def start(self, fn, title: str = "") -> bool:
        return self.run(fn, title=title)

    start_task = run

    def cancel(self) -> bool:
        """置位取消令牌；返回是否确有正在运行的任务被请求取消。"""
        th = self._thread
        ev = self._cancel_event
        if th is None or ev is None:
            return False
        try:
            if not th.isRunning():
                return False
        except RuntimeError:                                # noqa: BLE001
            return False
        ev.set()
        return True

    def wait(self, msecs: int = 1000) -> bool:
        """等待后台线程结束（测试/关窗辅助用）。"""
        th = self._thread
        if th is None:
            return True
        try:
            return bool(th.wait(int(msecs)))
        except RuntimeError:                                # noqa: BLE001
            return True

    # ------------------------------------------------------------------
    @Slot(int, int, str)
    def _on_progress(self, done: int, total: int, msg: str) -> None:
        self.progress.emit(int(done), int(total), str(msg))

    @Slot(object)
    def _on_succeeded(self, result: object) -> None:
        self.finished.emit(result)

    @Slot()
    def _on_cancelled(self) -> None:
        self.cancelled.emit()

    @Slot(str, str)
    def _on_failed(self, reason: str, suggestion: str) -> None:
        self.failed.emit(reason, suggestion)
        self.error.emit(reason, suggestion)

    @Slot()
    def _on_thread_finished(self) -> None:
        th = self._thread
        if th is not None:
            try:
                if th in _ACTIVE_THREADS:
                    _ACTIVE_THREADS.remove(th)
            except Exception:                               # noqa: BLE001
                pass
            try:
                th.deleteLater()
            except Exception:                               # noqa: BLE001
                pass
        self._thread = None
        self._cancel_event = None
        self._title = ""
        self.busyChanged.emit(False)


# --------------------------------------------------------------------------
# 非模态任务状态条
# --------------------------------------------------------------------------
class TaskCenterBar(QFrame):
    """可嵌在主窗口底部的非模态任务状态条。

    * 平时隐藏；
    * 任务运行时显示任务标题、进度条、百分比与红色「取消」按钮；
    * 点击取消立即禁用按钮并显示「正在取消…」；
    * 结束/取消/失败后显示简短提示条，可点「关闭」或「详情」。
    """

    cancelRequested = Signal()
    detailsRequested = Signal()

    def __init__(self, parent=None, runner: Optional[BackgroundTaskRunner] = None,
                 log_path: Optional[str] = None):
        super().__init__(parent)
        self.setObjectName("TaskCenterBar")
        self._log_path = log_path
        self._runner: Optional[BackgroundTaskRunner] = None
        self._active = False
        self._cancelling = False
        self._finished = False
        self._task_title = ""
        self._last_detail = ""
        self._last_reason = ""
        self._last_suggestion = ""

        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 6, 10, 6)
        outer.setSpacing(4)

        row_w = QWidget(self)
        row = QHBoxLayout(row_w)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)

        self.title_label = QLabel("")
        self.title_label.setStyleSheet(
            "font-size:12px;font-weight:600;color:%s;" % UI["text"])
        row.addWidget(self.title_label)

        self.message_label = QLabel("")
        self.message_label.setStyleSheet(
            "font-size:11.5px;color:%s;" % UI["text_muted"])
        self.message_label.setSizePolicy(
            self.message_label.sizePolicy().horizontalPolicy(),
            self.message_label.sizePolicy().verticalPolicy())
        row.addWidget(self.message_label, 1)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(12)
        self.progress_bar.setMinimumWidth(150)
        self.progress_bar.setStyleSheet(
            "QProgressBar{border:1px solid %s;border-radius:3px;background:%s;}"
            "QProgressBar::chunk{background:%s;border-radius:2px;}"
            % (UI["border"], UI["panel"], UI["accent"]))
        row.addWidget(self.progress_bar, 1)

        self.percent_label = QLabel("0%")
        self.percent_label.setMinimumWidth(42)
        self.percent_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.percent_label.setStyleSheet(
            "font-size:11.5px;color:%s;" % UI["text_muted"])
        row.addWidget(self.percent_label)

        self.cancel_button = QPushButton("取消")
        self.cancel_button.setCursor(Qt.PointingHandCursor)
        self.cancel_button.setToolTip("协作取消当前后台任务")
        self.cancel_button.setStyleSheet(
            "QPushButton{background:%s;color:#ffffff;border:none;"
            "border-radius:4px;padding:4px 12px;font-size:11.5px;}"
            "QPushButton:hover{background:#b91c1c;}"
            "QPushButton:disabled{background:#fca5a5;color:#ffffff;}"
            % UI["bad"])
        self.cancel_button.clicked.connect(self._on_cancel_clicked)
        row.addWidget(self.cancel_button)

        self.details_button = QPushButton("详情")
        self.details_button.setProperty("flat", "true")
        self.details_button.clicked.connect(self._on_details_clicked)
        row.addWidget(self.details_button)

        self.close_button = QPushButton("关闭")
        self.close_button.setProperty("flat", "true")
        self.close_button.clicked.connect(self.dismiss)
        row.addWidget(self.close_button)

        outer.addWidget(row_w)

        self.detail_label = QLabel("")
        self.detail_label.setWordWrap(True)
        self.detail_label.setStyleSheet(
            "font-size:11.5px;color:%s;" % UI["text_muted"])
        self.detail_label.setVisible(False)
        outer.addWidget(self.detail_label)

        self.setStyleSheet(
            "QFrame#TaskCenterBar{background:%s;border-top:1px solid %s;}"
            % (UI["panel"], UI["border"]))

        # 常见别名，便于不同调用方/测试按语义访问
        self.bar = self.progress_bar
        self.btn_cancel = self.cancel_button
        self.cancel_btn = self.cancel_button
        self.btn_close = self.close_button
        self.close_btn = self.close_button
        self.status_label = self.message_label

        self.set_runner(runner or BackgroundTaskRunner(self, log_path=log_path))
        self._show_idle_controls()
        self.setVisible(False)

    # ------------------------------------------------------------------
    def set_runner(self, runner: Optional[BackgroundTaskRunner]) -> None:
        """切换绑定的后台执行器并自动接线。"""
        if self._runner is runner:
            return
        old = self._runner
        if old is not None:
            for sig, slot in (
                (old.started, self._on_runner_started),
                (old.progress, self.set_progress),
                (old.finished, self._on_runner_finished),
                (old.cancelled, self._on_runner_cancelled),
                (old.failed, self._on_runner_failed),
            ):
                try:
                    sig.disconnect(slot)
                except Exception:                           # noqa: BLE001
                    pass
        self._runner = runner
        if runner is not None:
            runner.started.connect(self._on_runner_started)
            runner.progress.connect(self.set_progress)
            runner.finished.connect(self._on_runner_finished)
            runner.cancelled.connect(self._on_runner_cancelled)
            runner.failed.connect(self._on_runner_failed)
            self.runner = runner

    # ------------------------------------------------------------------
    def _show_idle_controls(self) -> None:
        """任务未运行时的控件可见性（仅保留关闭/详情）。"""
        self.progress_bar.setVisible(False)
        self.percent_label.setVisible(False)
        self.cancel_button.setVisible(False)
        self.details_button.setVisible(True)
        self.close_button.setVisible(True)

    def _enter_running(self, title: str = "", total: int = 0) -> None:
        """进入运行态并显示状态条。"""
        self._active = True
        self._cancelling = False
        self._finished = False
        self._task_title = str(title or "后台任务")
        self.title_label.setText(self._task_title)
        self.message_label.setText("")
        self.cancel_button.setVisible(True)
        self.cancel_button.setEnabled(True)
        self.cancel_button.setText("取消")
        self.progress_bar.setVisible(True)
        self.percent_label.setVisible(True)
        self.details_button.setVisible(False)
        self.close_button.setVisible(False)
        self.detail_label.setVisible(False)
        self.detail_label.setText("")
        self._last_detail = ""
        self._last_reason = ""
        self._last_suggestion = ""
        if int(total) > 0:
            self.progress_bar.setRange(0, int(total))
            self.progress_bar.setValue(0)
            self.percent_label.setText("0%")
        else:
            self.progress_bar.setRange(0, 0)
            self.percent_label.setText("…")
        self.setVisible(True)

    def start_task(self, title: str = "", fn=None, total: int = 0) -> bool:
        """
        开始显示任务；若给出 `fn(progress_cb, is_cancelled)` 则同时在后台运行。
        返回 True 表示成功进入运行态。
        """
        if fn is None:
            self._enter_running(title, total)
            return True
        if self._runner is None:
            self.set_runner(BackgroundTaskRunner(self, log_path=self._log_path))
        ok = self._runner.run(fn, title=str(title or "后台任务"))
        if not ok:
            return False
        if not self._active:
            self._enter_running(title, total)
        return True

    #: 语义别名
    def begin_task(self, title: str = "", total: int = 0) -> None:
        self._enter_running(title, total)

    def set_progress(self, done: int, total: int, msg: str = "") -> None:
        """刷新进度条、百分比与状态文字。"""
        if not self._active:
            self._enter_running(self._task_title or "后台任务", total)
        try:
            done_i, total_i = int(done), int(total)
        except Exception:                                   # noqa: BLE001
            return
        if total_i > 0:
            self.progress_bar.setRange(0, total_i)
            v = max(0, min(done_i, total_i))
            self.progress_bar.setValue(v)
            pct = int(round(100.0 * v / total_i))
            self.percent_label.setText("%d%%" % pct)
        else:
            self.progress_bar.setRange(0, 0)
            self.percent_label.setText("…")
        if msg:
            self.message_label.setText(str(msg))

    def _on_cancel_clicked(self) -> None:
        if not self._active or self._cancelling:
            return
        self._cancelling = True
        self.cancel_button.setEnabled(False)
        self.cancel_button.setText("正在取消…")
        self.message_label.setText("正在取消，请稍候…")
        if self._runner is not None:
            try:
                self._runner.cancel()
            except Exception:                               # noqa: BLE001
                pass
        self.cancelRequested.emit()

    #: 语义别名
    def cancel(self) -> None:
        self._on_cancel_clicked()

    def _show_finished_bar(self, title: str, message: str,
                           detail: str = "") -> None:
        """结束/取消/失败后的统一提示条 UI。"""
        self._active = False
        self._cancelling = False
        self._finished = True
        self.title_label.setText(title)
        self.message_label.setText(message)
        self._last_detail = detail
        self.progress_bar.setVisible(False)
        self.percent_label.setVisible(False)
        self.cancel_button.setVisible(False)
        self.details_button.setVisible(True)
        self.close_button.setVisible(True)
        self.detail_label.setText(detail)
        self.detail_label.setVisible(False)
        self.setVisible(True)

    def finish(self, result: object = None, message: str = "任务完成") -> None:
        """手动结束任务并给出完成提示。"""
        detail = ""
        if result is not None:
            detail = str(result)
        title = "✓ %s" % (self._task_title or "后台任务")
        self._show_finished_bar(title, message or "任务完成", detail)

    def _on_runner_finished(self, result: object) -> None:
        self.finish(result)

    def show_cancelled(self, message: str = "任务已取消") -> None:
        """展示已取消提示。"""
        title = "已取消：%s" % (self._task_title or "后台任务")
        self._show_finished_bar(title, message, "")

    def _on_runner_cancelled(self) -> None:
        self.show_cancelled()

    def show_error(self, exc_or_text, suggestion: Optional[str] = None) -> Tuple[str, str]:
        """
        展示脱敏后的中文错误提示；返回 `(原因, 建议)`。
        `exc_or_text` 可为异常对象或原始报错字符串。
        """
        if suggestion is None:
            reason, sug = friendly_error_message(
                exc_or_text, log_path=self._log_path)
        else:
            reason = str(exc_or_text or "任务执行失败")
            sug = str(suggestion)
        self._last_reason = reason
        self._last_suggestion = sug
        detail = "建议：%s" % sug if sug else reason
        self._show_finished_bar("任务失败", reason, detail)
        self.message_label.setToolTip(detail)
        return reason, sug

    def _on_runner_failed(self, reason: str, suggestion: str) -> None:
        self.show_error(reason, suggestion)

    def _on_runner_started(self, title: str) -> None:
        if not self._active:
            self._enter_running(title, 0)

    def _on_details_clicked(self) -> None:
        if not self.detail_label.text():
            if self._last_suggestion:
                self.detail_label.setText("建议：%s" % self._last_suggestion)
            elif self._last_detail:
                self.detail_label.setText(self._last_detail)
        self.detail_label.setVisible(not self.detail_label.isVisible())
        self.detailsRequested.emit()

    def dismiss(self) -> None:
        """关闭提示条并回到隐藏态。"""
        self._active = False
        self._cancelling = False
        self._finished = False
        self._task_title = ""
        self.detail_label.setVisible(False)
        self.detail_label.setText("")
        self.setVisible(False)

    #: 语义别名
    reset = dismiss
    close_bar = dismiss

    def is_active(self) -> bool:
        return bool(self._active)


# --------------------------------------------------------------------------
# 虚拟化文件列表模型
# --------------------------------------------------------------------------
class DatasetListModel(QAbstractListModel):
    """仅保存路径列表与激活路径，按需返回显示文本/tooltip 的虚拟化模型。"""

    PathRole = Qt.UserRole + 1
    ActiveRole = Qt.UserRole + 2

    def __init__(self, paths: Optional[Sequence[str]] = None,
                 active: str = "", parent=None):
        super().__init__(parent)
        self._paths: List[str] = list(paths or [])
        self._active: str = active or ""

    # ------------------------------------------------------------------
    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        if parent.isValid():
            return 0
        return len(self._paths)

    def data(self, index: QModelIndex, role: int = Qt.DisplayRole):
        if not index.isValid():
            return None
        row = index.row()
        if row < 0 or row >= len(self._paths):
            return None
        path = self._paths[row]
        if role in (Qt.DisplayRole, Qt.EditRole):
            name = os.path.basename(path) or path
            return ("● " + name) if path == self._active else name
        if role == Qt.ToolTipRole:
            return path
        if role == Qt.FontRole:
            if path == self._active:
                f = QFont()
                f.setBold(True)
                return f
            return None
        if role == self.PathRole or role == Qt.UserRole:
            return path
        if role == self.ActiveRole:
            return path == self._active
        return None

    def flags(self, index: QModelIndex):
        if not index.isValid():
            return Qt.NoItemFlags
        return Qt.ItemIsEnabled | Qt.ItemIsSelectable

    # ------------------------------------------------------------------
    def paths(self) -> List[str]:
        return list(self._paths)

    def path_at(self, row: int) -> Optional[str]:
        if 0 <= int(row) < len(self._paths):
            return self._paths[int(row)]
        return None

    def active_path(self) -> str:
        return self._active

    def set_paths(self, paths: Optional[Sequence[str]], active: str = "") -> None:
        """整体替换路径列表（beginResetModel 一次性通知，毫秒级加载）。"""
        self.beginResetModel()
        self._paths = list(paths or [])
        self._active = active or ""
        self.endResetModel()

    def set_active(self, active: str) -> None:
        """仅切换激活项，不重置整个列表。"""
        active = active or ""
        if active == self._active:
            return
        old_idx = self._paths.index(self._active) if self._active in self._paths else -1
        self._active = active
        new_idx = self._paths.index(active) if active in self._paths else -1
        roles = [Qt.DisplayRole, Qt.ToolTipRole, Qt.FontRole, self.ActiveRole]
        for r in {old_idx, new_idx}:
            if 0 <= r < len(self._paths):
                idx = self.index(r, 0)
                self.dataChanged.emit(idx, idx, roles)

    def remove_paths(self, drop_paths: Sequence[str]) -> None:
        drop = set(drop_paths or [])
        if not drop:
            return
        remain = [p for p in self._paths if p not in drop]
        if remain == self._paths:
            return
        self.set_paths(remain, self._active if self._active not in drop else "")


class _CompatItem:
    """兼容旧 `QListWidget.item(row)` 调用方式的轻量代理。"""

    def __init__(self, view: "DatasetListView", row: int):
        self._view = view
        self._row = int(row)

    def row(self) -> int:
        return self._row

    def text(self) -> str:
        idx = self._view.dataset_model().index(self._row, 0)
        return str(self._view.dataset_model().data(idx, Qt.DisplayRole) or "")

    def data(self, role: int = Qt.DisplayRole):
        idx = self._view.dataset_model().index(self._row, 0)
        return self._view.dataset_model().data(idx, role)

    def isSelected(self) -> bool:                           # noqa: N802
        sel = self._view.selectionModel()
        if sel is None:
            return False
        idx = self._view.dataset_model().index(self._row, 0)
        return bool(sel.isSelected(idx))

    def setSelected(self, selected: bool) -> None:          # noqa: N802
        self._view._select_row(self._row, bool(selected))


class DatasetListView(QListView):
    """基于 `DatasetListModel` 的虚拟化 QListView，并保留旧 QListWidget 常用接口。"""

    def __init__(self, parent=None, paths: Optional[Sequence[str]] = None,
                 active: str = ""):
        super().__init__(parent)
        self._model = DatasetListModel(paths, active, self)
        self.setModel(self._model)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setUniformItemSizes(True)
        self.setAlternatingRowColors(False)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)

    def dataset_model(self) -> DatasetListModel:
        return self._model

    def set_datasets(self, paths, active: str = "") -> None:
        self._model.set_paths(paths, active)
        try:
            self.clearSelection()
        except Exception:                                   # noqa: BLE001
            pass

    # ---- 旧 QListWidget 兼容接口 ----
    def count(self) -> int:
        return self._model.rowCount()

    def item(self, row: int) -> Optional[_CompatItem]:
        r = int(row)
        if 0 <= r < self._model.rowCount():
            return _CompatItem(self, r)
        return None

    def selectedItems(self) -> List[_CompatItem]:           # noqa: N802
        return [_CompatItem(self, r) for r in self.selected_rows()]

    def selected_rows(self) -> List[int]:
        sel = self.selectionModel()
        if sel is None:
            return []
        return sorted({idx.row() for idx in sel.selectedIndexes()})

    def row(self, item) -> int:
        if isinstance(item, _CompatItem):
            return item.row()
        try:
            return int(item)
        except Exception:                                   # noqa: BLE001
            return -1

    def clear(self) -> None:
        self._model.set_paths([], "")

    def _select_row(self, row: int, selected: bool) -> None:
        sel = self.selectionModel()
        if sel is None:
            return
        idx = self._model.index(int(row), 0)
        if not idx.isValid():
            return
        flag = QItemSelectionModel.Select if selected else QItemSelectionModel.Deselect
        sel.select(idx, flag)
