# 更新日志

本文件记录 NCSight 的所有重要变更。
格式遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，
版本号遵循 [语义化版本](https://semver.org/lang/zh-CN/)。

版本号与里程碑的对应关系：

| 版本  | 里程碑 | 主题 |
|-------|--------|------|
| 0.1.0 | M1     | 最小可用内核与命令行 |
| 0.2.0 | M2     | 白色简约图形界面 |
| 0.3.0 | M3     | 科研增强（掩膜 / 分析 / 动画 / 批量） |

---

## [Unreleased]

### 计划中
- 曲线网格（swath）的原生支持，接 `pyresample`
- 自定义色表编辑器
- EOF / 功率谱 / 趋势检验等时序分析
- 多图对比模式（上下分屏 / 差值图）
- 导出 KMZ 供 Google Earth 查看

---

---

## [0.1.0] - 2026-09-23

### 里程碑
M1 · 最小可用内核与命令行：打通「读 nc → 出图 → 存文件」。

### 新增
- 工程骨架与版本管理：`version.py` 作为版本号唯一来源，
  语义化版本 + Keep a Changelog + git tag 三件套
- `core/detect.py` —— 变量与坐标轴识别（对应 Panoply 的 `NcVarTypeDetector`）
  - 单位/标准名/变量名三级容错，属性写得不规范也能识别
  - 判定 latitude/longitude/time/vertical 四种轴语义
  - 判定 10 种可绘图类型，并自动配对 U/V 矢量分量
- `core/reader.py` —— 数据读取（对应 `NcDataset` / `NcDataWrapper`）
  - **显式关闭 netCDF4 的自动解包**，手动走 packed 解包流程
  - 内嵌色表变量（如 OBPG 的 `palette`）自动排除出可制图清单
- `core/colormap.py` —— 色表子系统（对应 `graphics.clut`）
  - **OBPG 内嵌调色板自动去交错**（实测相邻色差降低约 23 倍）
  - 支持 `.cpt` / `.act` / `.rgb` / `.gct` 文件解析
  - 内置色表目录：cmocean / cmcrameri / matplotlib / ColorBrewer 共 70+
- `core/grid.py` —— 降采样、区域裁切、曲面网格重采样
  - **投影前自动降采样**（Cartopy 逐点投影的必需前置步骤）
- `core/overlay.py` —— 海岸线 / 国界 / 湖泊 / 河流 / Shapefile 叠加
- `core/plot/` —— 绘图内核
  - `base.py`：`PlotSpec` 完整可序列化规格 + 渲染调度
  - `map_plot.py` / `line_plot.py` / `hovmoller.py` / `section.py` / `vector.py`
- `style.py` —— matplotlib 白色简约主题 + 中文字体自动探测 + 期刊图幅预设
- `cli.py` —— 命令行：`info` / `plot` / `spec` / `animate` / `batch` /
  `export` / `gui` / `version` / `options`
  - 任意 `PlotSpec` 字段都可用 `--set key=value` 覆盖

### 修复
（首个版本，无）

### 已知限制
- 曲线网格（swath）暂只做直出，未走正式重采样
- `.cpt` 解析未支持带 alpha 通道的分段型
- 动画导出建议帧数控制在数百帧以内

---

---

[Unreleased]: https://example.invalid/ncsight/compare/v0.3.0...HEAD
[0.3.0]: https://example.invalid/ncsight/compare/v0.2.0...v0.3.0
[0.2.0]: https://example.invalid/ncsight/compare/v0.1.0...v0.2.0
[0.1.0]: https://example.invalid/ncsight/releases/tag/v0.1.0
