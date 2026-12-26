# NCSight · 海视

[![tests](https://github.com/mozhaolong/NCSight/actions/workflows/tests.yml/badge.svg)](https://github.com/mozhaolong/NCSight/actions/workflows/tests.yml)
[![release](https://img.shields.io/github/v/release/mozhaolong/NCSight)](https://github.com/mozhaolong/NCSight/releases/latest)
[![license: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![python](https://img.shields.io/badge/python-3.9%2B-blue.svg)](pyproject.toml)

> 面向海洋遥感的 netCDF 可视化工作台
> 以 NASA [Panoply](https://www.giss.nasa.gov/tools/panoply/) 5.7.1 为设计蓝本，
> 按海洋遥感科研的实际工作流重写。

**为什么不用 Panoply**：全英文界面、无法脚本化、批处理能力弱、
大网格投影卡顿、掩膜与距平要靠外部工具。
NCSight 保留了 Panoply 最核心的那套「数据 → 切片 → 投影 → 色标 → 出图」
链路，补上了中文界面、脚本化、批处理和科研分析。

![主界面](docs/images/gui-main.png)

---

## 最新版本：`v0.7.4`（2026-12-20）

本版重点完成了稳定性与科研准确性全面加固（详情见 [CHANGELOG.md](CHANGELOG.md)）：
- **修复全部 6 个 GUI 对话框基类初始化漏洞**、图像导出报错、动画离屏崩溃与色标叠堆
- **修复 3D 合成/距平误切时间维**、质量标记掩膜失效、自定义色表 `table_path` 未生效
- **消除渲染线程 `pyproj.CRS` 潜在闪退**（陆海填充与自定义 shapefile 全切纯 `pyshp`，线程安全关闭句柄）
- **科学指标与绘图修正**：亚日功率谱小时级精度、去季节后估算有效自由度 `neff`、归一化高斯平滑、多时间步单文件展开、UTM 参数、转置与跨 180° 裁切、投影图拾取/圈选反算、垂直剖面轴单位与反转、用户预设写入可写目录
- **工程与 CI**：`ruff check` 零报错清零，新增 `tests/test_regressions.py`（27 项回归测试），CI 增加最小核心依赖验证

> 开发分支上的 Phase 1（方案 A）与 Phase 2（目标 `v0.7.5`）新增、修复与性能优化已完整登记在 [CHANGELOG.md 的 Unreleased 段落](CHANGELOG.md#unreleased)。
>
> **Phase 2（目标 `v0.7.5`）重点能力：**
> - **多文件空间合成去云**：8 日 / 月平均 / 全量，GUI `分析 → 多日合成去云…` + CLI `ncsight composite`，后台执行可在任务条随时取消；
> - **时序工业化**：质量标记过滤、最低有效覆盖率阈值、多进程并行、断点续跑缓存；支持导出时序 CSV（时间 / 数值 / 有效覆盖率）与完整 14 项指标报告（CSV / JSON / Markdown），GUI `文件 → 导出数据…` 与 CLI `--out-csv` / `--out-report` 均可；
> - **双图卷帘对比**：`视图 → 双图卷帘对比`（或工具栏「双图卷帘对比」），提供 `swipe` 卷帘、`side_by_side` 防黏连并排、`diff` 差值图 `B−A` 三种模式，支持左右互换、同步色标与高分辨率 PNG 导出，也可把单日 SST 与刚算出的 8 日合成图一键放入对比；
> - **可取消任务中心**：主画布下方嵌入非模态任务条，渲染与空间合成实时进度、一键取消，错误经脱敏翻译为中文原因与可执行建议；
> - **渲染提速与多图防黏连**：规则经纬网格 `imshow` 快车道 + 线程安全 LRU 场缓存（调色标/标题/范围/等值线秒出），多面板时序诊断图横纵坐标零文字黏连。

---

## 下载与安装

**普通用户（推荐）** —— 到 **[Releases](https://github.com/mozhaolong/NCSight/releases)** 下载
`NCSight-<版本>-win64.zip`，解压后双击 `NCSight.exe`。**不需要装 Python，也不需要 conda。**

```text
NCSight/
├── NCSight.exe          ← 双击它，启动图形界面
├── ncsight-cli.exe      ← 命令行版，批量出图 / 批量分析
└── _internal/           ← 依赖、离线底图、出图预设（不能删、不能单独移动）
```

> `_internal` 必须和 exe 待在一起 —— 跟 Panoply 要求 `jars` 文件夹不能移动是一个道理。

**开发者 / 从源码运行**：

```bash
pip install -e ".[all]"
ncsight gui  data.nc                                # 图形界面
ncsight plot data.nc -v sst -o sst.png              # 命令行单图
ncsight timeseries "./data/*.nc" -o trend.png \
    --indicators trend,mk,sen,seasonal,spectrum     # 多文件时序诊断
```

完整使用说明与科研指南：
- [使用说明](docs/使用说明.md)
- [时序分析使用指南](docs/时序分析使用指南.md)
- [更新日志](CHANGELOG.md)
- [第三方组件与许可说明](THIRD_PARTY.md)
- 项目治理入口（engineering）：[docs/README.md](docs/README.md) · [CHANGELOG.md](CHANGELOG.md) · `docs/` · `docs/`

---

## 它解决什么问题

| 场景 | Panoply | NCSight |
|---|---|---|
| 界面语言 | 全英文 | 中文 |
| 一天几百个逐日文件 | 只能一个个开 | **一次全加进来，直接算趋势/季节/谱** |
| 出图可复现 | Export CL Script，较绕 | 一个 `PlotSpec` YAML，能进 git |
| 大网格（4320×8640） | 明显卡顿 | 屏幕按像素降采样，**13.4 秒 → 0.9 秒** |
| 掩膜 / 距平 / 矢量合成 | 需外部工具 | 内置 |

---

## 从源码打包成 exe

```bash
python scripts/build_exe.py           # 生成图标 + 打包 + 自动自检
python scripts/build_exe.py --clean   # 先清理再打包
```

产物在 `dist/NCSight/`。打包完成后会**自动跑一次 exe 自检**
（离屏把「Qt 插件 → 离线底图 → 打开数据 → 出图 → 存盘」整条链路验一遍），
比手工双击试错靠谱得多。也可以随时手动自检：

```bash
NCSight.exe --selftest  你的数据.nc
```

---

## 快速上手（命令行与 GUI）

```bash
# 建议使用 Python 3.10+ 虚拟环境或 conda 环境
pip install -e ".[all]"          # 或按需： pip install -e ".[geo,colormaps,gui]"

# 打开图形界面
ncsight gui  path/to/your_data.nc

# 或者完全不用界面，命令行出图
ncsight info  data.nc                                            # 看数据结构
ncsight plot  data.nc -v sst --projection Robinson -o sst.png    # 出图
ncsight batch ./ncdata -o ./figures --format pdf                 # 批量出图

# Phase 2：多文件 8 日/月空间合成去云地图（后台可取消的是 GUI；CLI 直接输出）
ncsight composite "./ncdata/*.nc" -v sst --period 8d --stat mean -o composite_8d.png

# 时序工业化：质量过滤 / 缺失率阈值 / 多进程 / 断点续跑缓存 / CSV 与完整指标报告
ncsight timeseries "./data/*.nc" -o trend.png --indicators all ^
    --quality-var qual_sst --quality-accept 0:2 --min-valid-fraction 0.3 ^
    --workers 2 --cache ./series_cache.jsonl ^
    --out-csv series.csv --out-report indicators.md
```

---

## 核心设计：一个 PlotSpec 描述一张图

这是整个软件最重要的设计，也是它比 Panoply 好用的根本原因。

```python
PlotSpec(
    variable="sst",              # 画哪个变量
    kind="map",                  # 图型
    projection="Robinson",       # 投影
    bbox=[100, 180, -20, 45],    # 区域
    cmap="thermal", nbins=13,    # 色表与色阶
    center_zero=True,            # 居中于零（距平图）
    mask_land=True,              # 抹掉陆地
    overlays=OverlaySpec(coastline=True, resolution="50m"),
    preset="single",             # 单栏 8.3 cm（投稿）
    dpi=300,
)
```

**PlotSpec 可以无损存成 YAML**。于是：

| 能力 | 怎么实现 |
|------|----------|
| 一条命令重画同一张图 | `ncsight plot data.nc --spec sst.plot.yaml` |
| 图形界面与命令行完全一致 | 两者都调用同一个 `core.render()` |
| 出图参数进 git | `.plot.yaml` 是纯文本 |
| 批量出图 | 遍历一批 PlotSpec |

```bash
# 先生成一份配置模板，改完再复用
ncsight spec data.nc -v sst -o sst.plot.yaml
ncsight plot data.nc --spec sst.plot.yaml

# 想临时改一个参数？
ncsight plot data.nc --spec sst.plot.yaml --set nbins=9 --set projection=Mollweide

# 任何 PlotSpec 字段都能覆盖
ncsight plot data.nc --set overlays.rivers=true --set mask_range=[15,30]
ncsight options          # 列出全部可配置项
```

### 场景预设一键出图

内置 6 套常用场景预设（`海温_全球_论文单栏`、`海温_Robinson_演示`、`距平图_居中于零`、`区域_西北太平洋`、`区域_抹掉陆地`、`论文_双栏_带等值线`）：

- **GUI**：主窗口画布顶部「场景预设」栏选择后点「应用」即可一键切换（保留当前数据集与变量）；也可把当前参数「存为预设」供下次复用。
- **CLI**：`--preset` 或 `--spec` 都支持直接按预设名加载（`--spec` 路径不存在时自动回退查找内置/用户预设）：

```bash
ncsight plot data.nc --preset 区域_西北太平洋 -o nw_pacific.png
ncsight plot data.nc --spec "区域_西北太平洋.yaml" -o nw_pacific.png
ncsight batch ./ncdata --preset 海温_Robinson_演示 -o ./figures
```

---

## 目录结构

```
ncsight/
├── ncsight/
│   ├── version.py            ★ 版本号唯一来源（绝不硬编码版本）
│   ├── style.py              matplotlib 白色简约主题 + 中文字体 + 期刊图幅
│   ├── config.py             PlotSpec / Session / 用户偏好 的读写
│   ├── cli.py                命令行入口
│   ├── core/                 ★ 内核：与 GUI 完全解耦
│   │   ├── detect.py           坐标轴与变量类型识别（NcVarTypeDetector）
│   │   ├── reader.py           数据读取 + packed 解包（NcDataset）
│   │   ├── colormap.py         色表：内嵌调色板/CPT/内置包（graphics.clut）
│   │   ├── grid.py             降采样、区域裁切、重采样（NcGridder）
│   │   ├── overlay.py          海岸线/国界/Shapefile 叠加
│   │   ├── mask.py             掩膜（M3）
│   │   ├── analyze.py          距平/合成/梯度（M3）
│   │   ├── export.py           图像与数据导出（M3）
│   │   ├── cache.py            线程安全 LRU 场缓存（避免重复读盘/降采样）
│   │   ├── composite.py        多文件空间合成去云（8日/月/全量，流式内存）
│   │   ├── series.py           多文件时序工业化（质量过滤/并行/续跑缓存）
│   │   ├── export.py           图像与数据导出（含时序 CSV 与 14 项指标报告）
│   │   ├── animate.py          沿维动画（M3，MP4/GIF 与安全取消）
│   │   ├── batch.py            批量出图（M3，多进程与断点续跑）
│   │   └── plot/               绘图内核
│   │       ├── base.py           ★ PlotSpec + 渲染调度 + 防重叠布局检查
│   │       ├── map_plot.py       经纬度地图（规则网格 imshow 快车道）
│   │       ├── series_plot.py    时序诊断图（独立 GridSpec 防文字黏连）
│   │       ├── line_plot.py      折线/时间序列/纬向平均
│   │       ├── hovmoller.py      时间-经度/纬度
│   │       ├── section.py        垂直剖面
│   │       └── vector.py         矢量场
│   └── gui/                  PySide6 界面（可完全不装）
│       ├── app.py / theme.py / icons.py
│       ├── main_window.py    三栏主窗 + 防抖渲染 + 合成/对比/任务中心总集成
│       ├── plot_view.py      画布 + 取值/缩放/平移/圈选/滚轮缩放/加载提示
│       ├── compare_view.py   双图卷帘/并排/差值对比工作台
│       ├── task_center.py    可取消任务条、脱敏错误与虚拟化列表模型
│       ├── dialogs.py        导出/动画/批量/合成/进度/关于
│       └── panels/           数据 · 色标 · 地图 · 筛选分析 · 版式 · 时序
├── docs/                     文档（使用说明 / 时序分析指南 / 截图）
├── scripts/release.py        版本发布辅助
├── tests/                    自包含测试（现场生成迷你 nc，不依赖真实数据）
├── CHANGELOG.md              更新日志（Keep a Changelog）
├── pyproject.toml
└── requirements.txt
```

### 唯一的架构铁律

> **`core/` 与 `style.py` 里绝对不允许 `import` 任何 GUI 库。**

这是 Panoply 没能做到（所以它难以自动化）而你**必须**做到的一点。
做到之后，界面出图和 `cli.py` 批处理出图调用的是同一个 `render()` 函数，
「所见即所得」和「批量出图」就同时成立了。

---

## 批量分析：一天几百个文件，直接出结论

逐日卫星产品动辄几百个文件。传统做法要写脚本循环读文件、算区域平均、
拼时间轴、再逐个算趋势 —— NCSight 把这一段做成了内置能力。

`文件 → 打开数据集…`（**可多选**）或 `文件 → 打开文件夹…` 把一批 nc 加进来，
左侧会列出数据集清单；再到「时序分析」面板勾选指标、点一下即可。

**时间轴自动识别**（三级兜底）：文件里的 `time` 变量 → 文件名的日期
（认 `20180105` / `2018-01-05` / `.2018005.` 年积日 / `201803` 年月）→ 样本序号。

**14 个内置科学指标**：线性趋势（含 95% 置信区间与 p 值）、Mann-Kendall 检验、
Sen's 斜率、季节循环、去季节、功率谱（FFT）、自相关、距平、累积距平、
滑动平均、变率与有效自由度、逐月距平、极值/超阈值、统计摘要。

![时序诊断图](docs/images/series-diagnostic.png)

> **所有趋势类指标默认先去季节**。这不是可选项：实测一条真值 +0.80 ℃/年、
> 季节振幅 3 ℃ 的 36 个月序列，直接拟合会得到 1.25 ℃/年（**偏高 57%**），
> 因为季节项的相位与时间项并不严格正交。去季节后回到 0.71。

命令行同样可以：

```bash
ncsight-cli.exe timeseries "E:\data\*.nc" -o trend.png \
    --indicators trend,mk,sen,seasonal,spectrum \
    --bbox 110 140 5 35 --stat mean \
    --out-csv series.csv --out-report indicators.md
```

### Phase 2 时序工业化与完整导出

- **质量与覆盖率过滤**：GUI「时序分析」面板与 CLI 均支持 `--quality-var`（如 `qual_sst`）、`--quality-accept`（如 `0:1` / `0:2`）、`--min-valid-fraction`（如 `0.3` 表示有效像元不足 30% 的时次按缺测处理）。
- **多进程与断点续跑缓存**：`--workers N` 使用 `ProcessPoolExecutor` 并行读取与统计（Windows `spawn` 安全）；GUI 勾选「启用断点续跑缓存」或 CLI `--cache <路径>` 后按 `文件 + mtime + size + 参数哈希` 持久化 JSONL 缓存，中断后可续跑。
- **2,580+ 文件列表虚拟化**：数据集列表与「时序分析」文件列表改用 `QListView + DatasetListModel`，只按需返回可见行文本，几千个文件毫秒级加载。
- **时序 CSV 与 14 项完整指标报告导出**：GUI `文件 → 导出数据…` 选择「当前时序原始数据 → CSV（时间 / 数值 / 有效覆盖率）」或「科学指标报告（完整 14 项）→ CSV / JSON / Markdown」；CLI 对应 `--out-csv` 与 `--out-report`（扩展名或参数决定格式）。报告包含元信息、有效覆盖率来源与全部指标行，不再截断。

### 多文件空间合成去云（8 日 / 月平均）

- **GUI 入口**：菜单 `分析 → 多日合成去云…` 或工具栏「多日合成去云…」。在 `CompositeDialog` 中选择时间窗口（8 日 / 月平均 / 全部）、统计方法（mean / median / min / max / std / count）、主变量、可选质量标记与接受等级、最少有效天数与区域范围。
- **后台执行与取消**：合成在 `BackgroundTaskRunner` 后台线程中流式读取每个文件并累加，不阻塞界面；主画布下方任务条实时显示进度，随时可点「取消」。
- **结果展示与追溯**：完成后自动把 `CompositeResult.field` 绘制到主画布，并在顶部提示条给出摘要（如 `8日合成完成：有效覆盖率 47.2%（8/8 文件）`）。`文件 → 保存图像…` 会按全分辨率重新渲染合成场；`文件 → 导出数据…` 中选择「当前空间合成场 → CSV / NPZ」导出的就是当前合成场（不会回退成单个原始文件）。
- **CLI**：`ncsight composite "./ncdata/*.nc" -v sst --period 8d --stat mean -o composite_8d.png`，并支持 `--out-npz` 与 `--out-count` 输出有效观测次数图。

### 双图卷帘对比与画布交互

- **入口**：菜单 `视图 → 双图卷帘对比`、工具栏「双图卷帘对比」，或在主画布右键菜单选择「设为对比图 A（基准）」「设为对比图 B（对比）」。当前场与合成场也可通过主窗口的 `compare_composite_with_current()` 一键放入卷帘对比。
- **三种模式**：`swipe` 左右卷帘（纯像素裁剪拖动分割线，带 A/B 徽章）、`side_by_side` 防文字黏连并排 + 公共色标、`diff` 差值图 `B − A`（自动居中零点的发散色表；网格形状不一致时给出可读中文提示）。支持左右互换、同步/独立色标范围、滑块与百分比联动以及高分辨率 PNG 导出。
- **画布增强**：滚轮以鼠标光标为中心缩放并钳制合法经纬度范围；右键菜单支持复制数值/复制图像/重置视图/设为对比图 A、B；渲染期间右上角显示轻量加载提示。
- **任务中心与错误脱敏**：渲染与空间合成共用主画布下方的非模态任务条，支持进度、取消与中文脱敏错误建议（完整原始 traceback 只写入 `~/.ncsight/crash.log`）。

---

## 功能一览

### 读数据
- 主力支持 **netCDF3 / netCDF4（含 HDF5 容器）与远程 OPeNDAP URL** 直接打开；GRIB / HDF4 当前暂未内置读取依赖（`pyproject.toml` 未包含 `cfgrib` / `h5py` 等），请勿视为开箱能力
- **显式处理 packed 数据**（`scale_factor` / `add_offset` / `_FillValue`）
- 坐标轴与变量类型自动识别，单位/标准名/变量名三级容错
- **变量树按可绘图类型分组**，过滤三档（可制图 / 地理 / 全部）
- 自动选中「主变量」——不会像 Panoply 那样一打开就是 `qual_sst`

### 画图
| 图型 | 说明 |
|------|------|
| 经纬度地图 | 13 种投影、等值线、矢量场、底图叠加、区域裁切 |
| Hovmöller | 经度-时间 / 纬度-时间（季节内振荡、赤道波） |
| 垂直剖面 | 经纬度-深度，深度自动向下 |
| 折线 / 时间序列 | 含纬向平均廓线 |
| 矢量场 | U/V 自动配对，风场 / 流场 |

- 色表 70+ 内置（cmocean 海洋学 / cmcrameri 感知均匀 / matplotlib / ColorBrewer）
- **自动读取文件内嵌的 OBPG 调色板**（含交错存储的正确解码）
- 支持 `.cpt` / `.act` / `.rgb` / `.gct` 色表文件
- 色标：范围、色阶、反转、对数、居中于零、越界三角、自定义刻度
- **色标 6 种样式 × 4 个位置**可选（简洁 / 细边框 / 经典带框 / 极简 / 投影 / 分阶描边），
  越界三角默认「按数据是否真的越界」自动决定

![色标样式](docs/images/colorbar-styles.png)

- 图幅预设按期刊要求：单栏 8.3 cm / 双栏 17.1 cm

### 分析（M3 + Phase 2）
- **GUI / CLI 开箱可用**：掩膜（抹掉陆地、质量标记过滤、数值区间过滤、Shapefile 圈定研究区）、距平（GUI 分析菜单 / 快捷图型）、U/V 矢量合成（GUI 分析菜单 / 矢量图型）、区域平均时间序列、**多文件空间合成去云（GUI 分析菜单 `多日合成去云…` / CLI `ncsight composite`，8 日 / 月平均 / 全量）**、**完整 14 项时序科学指标与工业化过滤/并行/续跑缓存**
- **双图对比**：`CompareView` 双图卷帘（swipe）/ 防黏连并排（side_by_side）/ 差值 B−A（diff）三模式工作台
- **Python Core API 可用（尚未在 GUI / CLI 开放独立菜单或子命令）**：沿任意维度合成（`Analyzer.composite`，mean/min/max/std/median）、高斯平滑（`smooth`）、梯度强度/锋面检测（`gradient_magnitude`）

### 导出
- 图像：PNG / JPEG / TIFF / **PDF / SVG / EPS**（矢量，投稿用）；对比工作台支持高分辨率 PNG 导出
- 数据：CSV / NPZ / 带表头文本 / 数据集结构说明；**时序原始数据 CSV（time / value / valid_fraction）、完整 14 项指标报告 CSV / JSON / Markdown、空间合成场 CSV / NPZ**
- 动画：MP4（需 ffmpeg）/ GIF（纯 Python）；取消时明确提示「任务已取消」，MP4 编码失败降级 GIF 时展示真实 `.gif` 路径
- 批量：`workers` 多进程并行与 `skip_existing` 断点续跑（GUI 批量对话框 / CLI `--workers` / `--skip-existing`）
- 一键复制到剪贴板
- 绘图配置 `.plot.yaml`（可进版本管理）

### 性能（Phase 2）
- **规则经纬网格 `imshow` 快车道**：PlateCarree 规则 1D 单调网格直接 `imshow(..., extent, aspect="equal")`，不再建数千万四边形；非均匀或 2D 曲线网格自动回退 `pcolormesh`。
- **线程安全 LRU 场缓存**：`ncsight/core/cache.py` 按键 `(绝对路径, mtime_ns, size, 变量, 切片, bbox, 格点上限, 掩膜)` 缓存场数据与降采样结果，调色标/标题/范围/等值线秒出。
- **流式低内存合成与列表虚拟化**：空间合成逐文件累加不堆叠全球场；`median` 超阈值自动统一步长降采样并告警；2,580+ 文件列表毫秒级加载；`export_grid_csv` 分块流式写出并保留 8 位有效数字。

---

## 版本管理

三处版本信息由脚本统一维护，从流程上杜绝「代码是 0.4.0、
CHANGELOG 是 0.3.1、git tag 还是旧的」这种灾难：

```bash
python scripts/release.py show              # 看当前版本与 tag
python scripts/release.py bump patch        # 0.3.0 -> 0.3.1
python scripts/release.py bump minor --commit   # 升版 + 滚动 CHANGELOG + 提交 + 打 tag
python scripts/release.py check             # 一致性自检
```

- **唯一来源**：`ncsight/version.py` 的 `__version__`（`pyproject.toml` 动态读取它）
- **CHANGELOG**：Keep a Changelog 格式，`[Unreleased]` 段落由脚本自动落到版本号下
- **git**：每个里程碑一个 tag（`v0.1.0` = M1，`v0.2.0` = M2，`v0.3.0` = M3）
- 提交信息建议用 [Conventional Commits](https://www.conventionalcommits.org/)：
  `feat:` / `fix:` / `refactor:` / `docs:` / `test:` / `release:`

---

## 测试

```bash
python -m pytest -q
```

测试**不依赖任何真实数据文件** —— `tests/conftest.py` 会现场生成一个
「迷你 VIIRS」风格的小 nc，里面刻意包含本项目踩过的所有坑：

- int16 packed 数据（`scale_factor` / `add_offset` / `_FillValue`）
- OBPG 风格的**交错存储** `palette` 变量
- 纬度递减（与真实 L3 产品一致）
- 完整的 CF 属性
- 以及 `tests/test_regressions.py`、`tests/test_phase2_integration.py` 等 P0/P1、GUI 对话框、Phase 1 与 Phase 2 端到端集成回归测试（当前全量 466 项测试：465 passed / 1 skipped）

所以这几个最容易出错的点都被回归测试钉住了。

---

## 已知限制

- 曲线网格（swath）目前只做直出，未走正式重采样（计划接 `pyresample`）
- `.cpt` 解析未支持带 alpha 通道的分段型
- 动画建议帧数控制在数百帧以内
- 掩膜运算随格点数增长，建议先设定「区域范围」再打掩膜

## 与 Panoply 的对应关系

简表：

| Panoply | NCSight |
|---------|---------|
| netCDF-Java | `netCDF4` + `xarray` |
| `NcVarTypeDetector` | `core/detect.py` |
| `NcDataset` / `NcDataWrapper` | `core/reader.py` |
| `NcGridder*` | `core/grid.py` |
| `graphics.clut` | `core/colormap.py` |
| `map.proj`（287 个类） | `cartopy` + `pyproj` |
| `map.overlay` / `shapefile` | `core/overlay.py` |
| `PanLonLatPlot` 等 56 个绘图类 | `core/plot/*.py` |
| `PlotMeta` / `SavedSettings` | `PlotSpec` + `config.py` |
| `PanoplyCL` | `cli.py` |
| Swing 界面（600+ 类） | `gui/`（PySide6，约 10 个文件） |

---

## 许可

本项目自身代码以 **MIT** 发布 —— 见 [LICENSE](LICENSE)。

但**发布打包好的 exe 时**，随包分发的第三方库有各自的许可，其中
**PySide6（Qt）与 cartopy 是 LGPL-3.0**，需要遵守「可重新链接」等要求。
本项目采用 onedir 打包（依赖是独立的 `.dll`/`.pyd` 文件，用户可直接替换），
已满足这一条；完整的组件清单与合规说明见 **[THIRD_PARTY.md](THIRD_PARTY.md)**。

> 如果你需要**不依赖 Qt** 的版本：NCSight 的核心与命令行版
> **完全不依赖 Qt**（`tests/test_purity.py` 会持续验证这条约束），
> 可以只使用 `ncsight-cli.exe`（注意：打包版 CLI 如含 `cartopy`，仍需遵守 `cartopy` 的 LGPL-3.0 要求，详见 `THIRD_PARTY.md`）。

---

## 引用

如果这个工具帮到了你的研究，可以在论文里这样写：

> 数据处理与可视化使用 NCSight（https://github.com/mozhaolong/NCSight）。

配色方案建议一并引用其原始作者：

- Thyng, K. M., Greene, C. A., Hetland, R. D., Zimmerle, H. M., & DiMarco, S. F. (2016).
  True colors of oceanography. *Oceanography*, 29(3), 10.
- Crameri, F. (2018). Scientific colour maps. *Zenodo*.
  https://doi.org/10.5281/zenodo.1243862

---

## 参与开发

```bash
git clone https://github.com/mozhaolong/NCSight.git
cd NCSight
pip install -e ".[all]"      # 全套依赖（含界面、投影、分析）
python -m pytest -q          # 测试不依赖任何真实数据文件
ruff check ncsight tests scripts
python scripts/release.py check
```

提交信息建议用 [Conventional Commits](https://www.conventionalcommits.org/)
（`feat:` / `fix:` / `refactor:` / `docs:` / `test:` / `release:`）。

**engineering 项目入口**：开工前请依次阅读 [docs/README.md](docs/README.md)（入口规则与红线）、
[CHANGELOG.md](CHANGELOG.md)（阶段范围冻结与验收）、`docs/activeContext.md`（当前上下文）
与 `docs/`（相关规格）；过程产物统一放在 `.agent-runs/`，历史文档见 `docs/archive/`。

CI 会在 Linux 与 Windows、Python 3.10 与 3.12 上跑测试，运行 `ruff check`，
并通过 `minimal-deps` 任务验证最小核心依赖（无 GUI / 无 cartopy）可用：
**`ncsight/core/` 不得依赖 GUI 库** —— 否则命令行版在服务器 / 超算上就跑不了。
