# -*- coding: utf-8 -*-
"""
NCSight · 面向海洋遥感的 netCDF 可视化工作台

设计铁律（继承自 Panoply 拆解报告的教训）：
    core/ 与 style/ 里绝对不允许 import 任何 GUI 库。
    这样 GUI 出图与命令行批处理出图走的是同一套函数。

目录导航：
    ncsight.core      内核：读取 / 识别 / 栅格化 / 色表 / 底图 / 绘图 / 分析
    ncsight.style     matplotlib 白色简约主题与中文字体
    ncsight.config    PlotSpec 与 YAML/JSON 的互转（可复现出图的关键）
    ncsight.cli       命令行入口
    ncsight.gui       PySide6 界面层（可选的，不装 Qt 也能用 CLI）
"""

from .version import (
    __version__,
    APP_NAME,
    APP_NAME_CN,
    APP_SLOGAN,
    version_info,
    version_string,
)

__all__ = [
    "__version__",
    "APP_NAME",
    "APP_NAME_CN",
    "APP_SLOGAN",
    "version_info",
    "version_string",
]
