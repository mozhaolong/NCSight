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
- （待补充）

---

## [0.7.5] - 2026-12-26

### 新增
- Phase 1（方案 A）新增能力：
  - **engineering 项目治理骨架**：新增 `docs/README.md`、`CHANGELOG.md`、`docs/` 与 `docs/phase1-sst-and-p0-fixes.md`，明确范围冻结、真相源、验证门与归档约定
  - **场景预设全入口接入**：GUI 主窗口顶部新增「场景预设」一键切换栏（下拉 + 应用 + 存为预设，保留当前变量与切片）；CLI `plot` / `batch` / `animate` 支持 `--preset <名称>`，且 `--spec` 传入不存在的路径时自动回退到内置/用户预设名解析；内置 6 套预设清理硬编码 `SST [degree_C]` 标签，套用到任意变量不再污染色标标题
  - **渲染诊断可见化**：`RenderResult` 新增 `warnings` 字段并在 GUI 顶部展示；`map_plot.py` 中原先静默吞掉的掩膜/底图/降级异常改为可读中文诊断提示
  - **高质量默认成图能力**：`coarsen_nanmean()` `nanmean` 分块聚合降采样（稀疏云洞场有效像元覆盖率显著提升）、`OverlaySpec.resolution="auto"` 自适应海岸线精度并在离线高精度缺失时平滑降级告警、`fit_data=True` 强制按真实数据 1%~99% 拟合色标范围
- Phase 2（目标 `v0.7.5`）新增能力：
  - **多文件空间合成去云**：新增 `core/composite.py`（`spatial_composite()` 支持 mean / median / min / max / std / count 六种统计、8 日 / 月 / 全量分组、质量标记与区域裁切、流式低内存累加与 `median` 超阈值降采样告警）；CLI 新增 `ncsight composite`（`--period` / `--stat` / `--bbox` / `--quality-var` / `--quality-accept` / `--out-npz` / `--out-count`）
  - **时序分析工业化**：`PlotSpec` 新增 `series_quality_var` / `series_quality_accept` / `series_min_valid_fraction` / `series_workers` / `series_cache_path`；`TimeSeries` 记录 `valid_fraction` 与跳过原因；`SeriesBuilder` 支持质量过滤、最低有效覆盖率阈值、`ProcessPoolExecutor` 多进程（Windows `spawn` 安全）与 JSONL 断点续跑缓存
  - **时序完整导出**：`export_series_csv(ts, path)` 输出 `time, value, valid_fraction` 三列；新增 `export_indicators_report(ts, indicators, path, fmt="csv"|"json"|"md")` 导出全部 14 项科学指标完整报告（含元信息、覆盖率、数据来源与警告，不截断指标行）；CLI `timeseries` 新增 `--quality-var` / `--quality-accept` / `--min-valid-fraction` / `--workers` / `--cache` / `--out-csv` / `--out-report`
  - **可取消任务中心与脱敏错误**：新增 `gui/task_center.py`（`BackgroundTaskRunner`、`TaskCenterBar`、`friendly_error_message()`）；`RenderService` 支持协作取消令牌、按 `req_id` 隔离过期进度与非阻塞 `shutdown()`；`DatasetListModel` / `DatasetListView` 将文件列表重构为 `QListView` 虚拟化模型（2,580+ 文件毫秒级加载）
  - **GUI 对话框闭环**：新增 `CompositeDialog`；`ExportDataDialog` 支持时序 CSV 与完整指标报告（CSV / JSON / Markdown）及合成场 CSV / NPZ；`BatchDialog` 新增并行进程数与跳过已存在；`ProgressDialog` 拦截关闭/Esc 真取消
  - **双图卷帘对比工作台**：新增 `gui/compare_view.py`（`CompareView` 支持 `swipe` 像素级卷帘拖动、`side_by_side` 防黏连并排 + 公共色标、`diff` 自动居零差值图 `B − A`、左右互换、同步色标与高分辨率 PNG 导出、形状不一致中文提示）
  - **画布交互增强**：`PlotView` 新增滚轮以光标为中心缩放与经纬度边界钳位、右键菜单（复制图像/当前点数值、重置视图、设为对比图 A/B）、加载中轻量提示层与 `clear()` / `prepare()` 状态清理
  - **渲染提速与多图防文字黏连**：新增 `core/cache.py` 线程安全 LRU 场缓存；`PlotSpec` 新增 `on_cancel` 契约与 `RenderCancelledError`；规则经纬网格 `PlateCarree` 改用 `imshow` 快车道（非均匀/2D 曲线网格自动回退 `pcolormesh`）；`series_plot.py` 重构为独立 `GridSpec` 多面板 + 底部多列摘要卡片，新增 `layout_multi_axes()` / `check_text_overlaps()` / `assert_no_label_overlap()`
  - **主窗口总集成**：`MainWindow` 嵌入可取消任务条并统一接入渲染进度/取消/脱敏错误、`PlotView.set_loading()` 与 `TimeSeriesPanel.clearRequested`；`分析 → 多日合成去云…` 后台合成并绘制合成场、顶部摘要提示与合成场导出；中央区升级为 `QStackedWidget` 接入 `CompareView` 与 `pin_compare_slot()`；记录 `_last_series` / `_last_indicators` / `_last_composite` 并打通时序与合成场导出；动画/批量取消不再伪报成功，批量透传 `workers` / `skip_existing`，MP4 降级 GIF 展示真实 `.gif` 路径

### 修复
- `v0.7.4` 之后、Phase 1 之前的既有修复：
  - 修复 `obpg_palette()` 对 C-order 交错存储调色板的解码（按相邻色差自动择优并处理末项 `[0,0,0]` 哨兵），同时阻止导出请求被预览渲染抢占
  - 修复 Windows 非 ASCII 路径下 netCDF4 打开兼容，并补充对应 CLI/批量测试
  - CI 加固：固定 `ruff` lint 规则、为 Linux Qt 安装 `libEGL`、`release check` 前抓取 tags 并支持 UTF-8
- Phase 1（方案 A）核心修复：
  - **SST 7 大视觉根因修复**：竖直色标标题沿纵轴旋转贴外侧排版（不再压住主图经度刻度或被右边界截断）与单位美化（`degree_C` → `°C`）；异常偏宽 `display_min/max` hint 守卫自动收敛到圆整稳健范围并写入 warning；海温 `cmap="auto"` 默认感知均匀 `thermal`（缺失时回退 `inferno`/`plasma`，保留 `embedded` 显式选择 OBPG 调色板）；人类可读圆整刻度与 `clean` 样式浅灰细边框；陆地 `#dfe3e8` 与缺测 `#f4f6f9` 清晰分层；PlateCarree 锁定等比例并输出带 `°E/°W/°N/°S` 的经纬度刻度
  - **数据读取与坐标识别**：packed 变量 `valid_min/valid_max` 按 `scale_factor`/`add_offset` 正确解包；坐标识别优先 `standard_name`/`units`/`axis`，不再将投影米制 `x/y` 误判为经纬度、不将 `salt` 误判为垂向轴、不将无地理特征的普通 2D 数组误判为经纬场；`_index_range()` 越界改为显式 `ValueError` 不再静默回退全轴；`read_axis()` 用 `try/finally` 恢复 `auto_maskandscale`
  - **时序分析**：`TimeSeries.clean()` 同步剔除 `NaT`，`SeriesBuilder.build()` 对混合无时间文件记录告警并跳过，避免 `NaT` 污染趋势/MK/Sen；`--point` 单点模式按点周边小窗口原始分辨率读取
  - **批量与 CLI**：`--over-dim` 模板未含 `{index}`/`{dimval}` 时自动追加 `_{dim}_{dimval}` 并填入真实坐标值，重复输出路径自动追加序号防静默覆盖，`write_batch_report()` 自动创建父目录；CLI 统一捕获异常并返回清晰中文错误与非 0 退出码
  - **GUI 高频交互**：修复 `DataPanel` 切换变量不重建维度切片控件并清理不兼容 `spec.select`、非法 bbox 给出内联提示；修复 `ScalePanel`「贴合数据 1%~99%」按钮失效并回显实际解析色表名与有效范围；修复工具栏末两个按钮文字溢出（短文案 + `checkable` 同步）；无数据/无图时禁用导出/分析/保存等动作；修复 `_bump_font` 连续调号失效、`SourcePanel` 未选中误清空全部与变量树行高裁切；新增全局拖拽打开 `.nc`/文件夹与最近文件子菜单；修复 `theme.py` 复选框选中无勾号与浅灰面板白底补丁
  - **工程与发布门禁加固**：`scripts/build_exe.py` 每次自检使用独立临时报告并校验修改时间/退出码/FAIL 项，失败返回非 0，去除本机路径硬编码并支持 `--sample` 与现场生成迷你测试 nc；`scripts/release.py` 的 `bump --commit` 仅暂存受控发布文件（禁止 `git add -A`），`check` 增加未发布提交登记漂移与 `pyproject.toml` 阶段分类器一致性校验
- Phase 2（目标 `v0.7.5`）修复：
  - **取消与降级**：动画/批量取消（`AnimationCancelledError` 或 `BatchResult.cancelled`）明确提示「任务已取消」，不再伪报成功；`animate()` 在 `try/finally` 中释放 Figure、拒绝沿最后两维空间维做动画、MP4 编码失败降级 GIF 返回真实 `.gif` 路径
  - **渲染服务**：协作取消清空排队请求且不再按错误回调；过期请求进度按 `req_id` 隔离不污染新任务；`shutdown()` 非阻塞收尾避免主线程死锁；`export_image()` 全分辨率导出请求不再被预览请求抢占
  - **时序面板状态机**：修复模式开关勾选/取消不触发通知、只画功率谱/全部指标被 `apply` 覆盖、进入时序前地图色标参数备份与退出恢复；`clearRequested` 同步清理主窗口数据集清单与时序结果状态；`qual_*` 质量变量自动探测与绑定回填
  - **空间合成**：质量标记必须在降采样前与主变量逐像元对齐，形状不一致文件跳过并告警；缺质量变量文件记录诊断警告；坏文件/无有效数据文件跳过并记录原因，不产出静默错误合成场；跨日界线全读超限时统一步长降采样并告警
  - **多图与布局**：`series_plot.py` 长 Y 轴标签两行折行与单位美化、时间轴 `AutoDateLocator(4~7)` + `ConciseDateFormatter`、连续共享时间轴隐藏冗余 X 刻度、底部统计框独立 GridSpec 卡片区彻底避免压 X 轴；并排对比标题短标题化、右侧隐藏重复 Y 标签防止文字黏连
  - **批量与导出**：`export_grid_csv` 改为分块流式写出并保持 `"%.8g"` 精度；批量 `--over-dim` 重复文件名不再覆盖；`ProgressDialog` 点 X/Esc 真正触发取消；动画帧范围 `start/stop` 与批量 `workers` / `skip_existing` 生效
  - **列表虚拟化**：`SourcePanel` 与 `TimeSeriesPanel` 切换为虚拟化模型，移除逐文件控件创建，修复无选中误删全部与激活项状态刷新

### 性能
- Phase 2（目标 `v0.7.5`）性能优化：
  - 规则经纬网格 `PlateCarree` 走 `imshow` 快车道，避免构建数千万 `pcolormesh` 四边形；非均匀或 2D 曲线网格自动回退
  - 线程安全 LRU 场缓存（默认 8 项，键含路径/mtime/大小/变量/切片/区域/格点上限/掩膜）避免重复读盘与重复降采样，调色标/标题/范围/等值线秒出
  - 空间合成逐文件流式累加，常驻内存仅固定几个累加器；`median` 总元素超 4,000 万时自动统一降采样并写入警告
  - 时序读取与指标计算支持 `ProcessPoolExecutor` 多进程并行与断点续跑缓存；2,580+ 文件列表虚拟化毫秒级加载
  - 批量出图支持多进程并行与断点续跑跳过已存在输出

### 文档与工程
- Phase 1 文档与工程：
  - 刷新 `docs/images/map-sst.png` 与 `docs/images/gui-main.png` 为基于真实 VIIRS SST 数据的最新默认成图与三栏中文界面截图
  - 修正 `README.md`、`docs/使用说明.md`、`docs/时序分析使用指南.md` 中数据格式支持、GUI/CLI 与 Python Core API 能力边界、预设用法、批量报告与 `--over-dim` 说明、时序导出与 `neff`/名义 p 值口径等图文不符与过度承诺
  - 将旧版 Gemini 生成文档归档至 `docs/archive/` 并标注历史快照说明；补齐 `pyproject.toml` 的 `Production/Stable` 分类器
  - 新增 `tests/test_release_and_build.py`、`tests/test_sst_rendering.py`、`tests/test_p0_data_cli.py`、`tests/test_gui_p0.py`
- Phase 2 文档与工程：
  - 刷新 `docs/images/series-diagnostic.png` 为最新多面板时序诊断图（36 个月典型合成海温序列，含线性趋势/滑动平均/距平/季节循环/功率谱与统计摘要卡片，`check_text_overlaps()` 验证 0 处文字重叠）
  - 更新 `README.md`、`docs/使用说明.md`、`docs/时序分析使用指南.md`：补充多文件空间合成去云（GUI 入口 + CLI `ncsight composite`）、时序质量过滤/缺失率阈值/多进程/断点续跑缓存/CSV 与 14 项指标报告导出、双图卷帘对比（swipe/并排/差值）、可取消任务中心、`imshow`+LRU 缓存提速说明；修正“待 Phase 2 开放时序 CSV 导出”等旧表述
  - 新增 `tests/test_phase2_integration.py` 端到端集成测试（任务条取消与脱敏错误、对比槽自动切换与退出、空间合成加载与导出、时序记录与 CSV/指标 JSON 导出、多面板诊断图零文字重叠、动画/批量取消与降级 GIF）；全量测试规模达 466 项（465 passed / 1 skipped）

---

## [0.7.4] - 2026-12-20

### 修复
- **P0 崩溃与核心失效**：
  - GUI `export_image()` 的 `_export_pending` 元组/字典不匹配导致导出图像必报 `TypeError`；同时支持导出多文件时序图、`export_data()` 同步应用掩膜
  - `core/animate.py` 在离屏/CLI 下未挂载 `FigureCanvasAgg` 导致必崩，且复用 `Figure` 时仅 `ax.clear()` 导致色标 axes 不断叠堆（改为 `fig.clear()`）；MP4 编码自动裁剪为偶数宽高并在失败时降级 GIF
  - `Analyzer.reduce_dim()` / `composite()` / `anomaly_vs_mean()` 在 3D+ 变量上误把前置维（如 `time`）切到 0；新增 `NcSource.read_raw(..., keep_dims=...)` 修复
  - `resolve_colormap()` 现在正确生效 `table_path`；`read_cpt()` 自动按 z 值升序排序
  - 线程安全加固：替换 `overlay.py` 自定义 `shapefile` 残留的 `shapereader.Reader`；`map_plot.py` / `vector.py` 陆海填充改用纯 `pyshp` + `PolyCollection`；`RenderService.shutdown()` 通过 `BlockingQueuedConnection` 在工作线程关闭句柄
- **P1 数值与逻辑错误**：
  - `TimeSeries.t_days()` / `t_years()` 保留秒级亚日精度，修复亚日数据功率谱周期算错 24 倍的问题；功率谱与周期标注支持小时单位
  - `indicators._variability()` 改为在去季节后残差上估算 1 阶自相关与有效自由度 `neff` 并钳位至 `[1, N]`；`_summary()` 统计时间跨度过滤缺失点
  - `reader.py` 仅将与维度同名的 1D 变量注册为坐标轴，避免单位为 `m` 的一维物理量（如波高 `swh(time)`）从可制图清单消失
  - `detect.find_vector_partner()` 改为大小写不敏感匹配并收紧后缀规则，避免 `tau`/`tav` 误配；`detect_fill_value()` 兼容单元素数组/列表
  - `core/plot/vector.py` 修复投影模式重复绘制两次 `quiver` 且底图未传 `transform` 的问题
  - `core/plot/map_plot.py` 修复 UTM 西经/南半球参数、投影图补齐等值线/统计标注/区域 `set_extent`、并规避 ±180° 边界触发 cartopy `GeometryCollection` 异常
  - `core/grid.py` 修复转置 `(lon, lat)` 网格与跨 180° 经线的 `subset_bbox()`
  - `core/overlay.py` 修复只开湖泊/河流时提前返回的问题；`_cache_dir()` 优先读取 `cartopy.config`（兼容打包版离线底图）
  - `core/series.py` 文件名日期识别扩展支持 `19xx` 年份，修复单点提取对转置网格的索引
  - `core/plot/section.py` 修复 `invert_y` 失效及纵轴误取数据变量单位的问题
  - `core/plot/line_plot.py` 仅在数据跨越 0 时才在纬向平均图画 `y=0` 参考线
  - `gui/plot_view.py` 投影图拾取与框选支持坐标反算为经纬度；平移改为基于像素坐标减少抖动
  - `core/batch.py` 默认选变量改用 `primary_field()`，批量报告补齐失败原因
  - `gui/dialogs.py` 全部 6 个对话框（关于/导出图/导出数据/动画/批量/进度）补齐 `super().__init__(parent)` 并直接在 `self` 上构建控件，修复 PySide6 `RuntimeError` 与 `ProgressDialog` 未显示的问题
  - `core/plot/base.py` 的 `attach_colorbar()` 将不存在的 `style.COLORS["text"]` 改为 `style.COLORS["fg"]`（顶部色标标题居中），修复自定义色标标题位置/旋转/样式被静默吞掉的问题
  - `core/mask.py` 的 `quality_mask()` 支持显式传入 `source` 与 `bbox`，并在 `map_plot.py` 正确传递，修复质量标记掩膜静默失效的问题
  - `core/indicators.py` 无 `scipy` 降级路径改用 `math.erfc`（修复不存在的 `np.erfc` 导致的 `AttributeError`）；`_anomaly` / `_cum_anomaly` / `_monthly_anomaly` / `_extreme` 补齐空序列保护
  - `presets/__init__.py` 的 `save_preset()` 改为写入可写的 `user_data_dir()/presets` 并合并扫描内置+用户预设；`config.py` 的 `prefs_path()` 改为复用 `user_data_dir()`
  - `core/plot/map_plot.py` 的 `overlay_vectors()` 先判断二维曲线网格再决定是否 `meshgrid`，避免内存爆炸
  - `core/reader.py` 的 `plan_read_window()` 遇到跨日界线 `bbox`（`lon1 < lon0`）时交由 `grid.subset_bbox()` 正确拼接
  - `core/series.py` 的 `SeriesBuilder.build()` 支持展开多时间步 netCDF 文件的全部时次（不再只读第 0 步）
  - `core/analyze.py` 的 `region_mean_series()` 移除冗余整场读取并在非空间维遍历时启用窗口读取；`smooth()` 改为归一化高斯卷积以消除海岸线/云边缘 NaN 偏差
  - `gui/main_window.py` 移除占位的「切换黑白背景」菜单；`gui/panels/analysis_panel.py` 修正不存在的 `ncsight analyze` 命令行提示
  - `core/export.py` 的 `export_labeled_text()` 支持 `select` 参数
- **文档与工程**：
  - 修正 `README.md` 与 `pyproject.toml` 中的仓库 URL、本机路径与 LGPL 说明
  - 补全 `CHANGELOG.md` 的 `0.7.1`–`0.7.3` 记录与对比链接
  - 清理 `ruff` 静态检查问题并收紧 CI（不再吞掉 lint 退出码）
  - 新增 `tests/test_regressions.py`（27 项回归测试覆盖上述全部 P0/P1 与复核问题）
  - 整理工程目录：`使用说明.md` 与 `时序分析使用指南.md` 归入 `docs/`，补齐 `README.md` 导航链接

---

## [0.7.3] - 2026-09-29

### 修复
- 闪退根因：渲染线程内 `cartopy.io.shapereader.Reader` 创建 `pyproj.CRS` 触发段错误；改用纯 Python `pyshp` 读取 Natural Earth 与掩膜 shapefile，并补充 `ncsight.spec` 的 `hiddenimports`

---

## [0.7.2] - 2026-09-29

### 修复
- 加固底图切换的潜在硬崩溃：`_swap_canvas` 销毁旧 Qt 画布前解绑并挂载纯 Agg 画布、超大折线跳过 shapely 递归抽稀、底图叠加异常兜底
- 新增 `~/.ncsight/crash.log`（`faulthandler`）与 `--crashprobe` 复现开关

---

## [0.7.1] - 2026-09-29

### 修复
- 修复 `QProgressBar` 漏导入导致主窗口构造失败的问题，并新增 `tests/test_gui_smoke.py` 回归测试

---

## [0.7.0] - 2026-09-29

### 修复
- **中/高精度底图卡死**：切换 50m / 10m 底图或勾选国界时界面长时间无响应。
  两处根因：
  - 底图叠加会把**全球**的海岸线全部加进去，哪怕只看 30°x30° 的区域。
    10m 海岸线有 4133 条线段、41 万个顶点，视野外的 99% 仍要逐个做投影变换。
    现在按视野包围盒先粗筛，再按「一个屏幕像素」的容差抽稀
    （优先用 shapely 的 Douglas-Peucker，无 shapely 则按弧长等距取样）
  - 投影图里每个格点的四个角都要经 cartopy 变换，单位格点代价比等距圆柱
    高好几倍 —— 投影图的屏幕格点预算相应收紧
  - 效果（区域 60°x50°，屏幕预算 60 万格点）：
    等距圆柱 **10m 14.6s → 0.5s（28 倍）**；Robinson **10m 19.5s → 4.1s**

### 新增
- **进度条**：状态栏右下角显示进度与百分比，时序面板同步回显，形如
  「读取 12/36：TEST_SST_20191215.nc（33%）」。算几百个文件的指标时
  不再是一片安静的黑箱
- `render(spec, source, progress=...)` 全链路支持进度回调；时序的读文件与
  算指标合成一条单调进度（读文件在前、指标在后）

### 优化
- **只从磁盘读需要的那一块**（`NcSource.plan_read_window`）。
  以前看一个小区域也要先把整幅全球场读进内存（4320x8640 解包后约 300 MB）
  再裁掉 98%；现在按区域 + 屏幕预算算出窗口与步长，只读那一片
  - 单张地图：**峰值内存 641 MB → 30 MB**，等距圆柱 4.5s → 0.5s
  - 时序构建：**1.58 秒/文件 → 0.10 秒/文件（16 倍）**，
    365 个文件从约 575 秒降到约 35 秒；数值与旧路径完全一致
- 时序面板的「用时序模式出图」开关参与 `PlotSpec` 收集，
  避免防抖重绘把时序结果覆盖回地图

### 文档
- 新增 **`时序分析使用指南.md`**：逐指标说明（是什么 / 怎么读 / 什么时候用）、
  36 个月合成数据的完整实战案例（真值 0.80 ℃/年 → 算得 0.711）、
  以及「季节信号会偷走趋势」这个最大的坑

---

## [0.6.1] - 2026-09-28

### 修复
- **多文件入口做对了**：用户反馈「还是只能打开一个 nc 文件」。
  能力其实做出来了，但入口没做对 —— 主菜单的「打开数据集」仍是单选对话框，
  多选藏在「时序分析」面板里，等于没做
  - 主菜单改为多选对话框，新增「打开文件夹（批量加入 nc）…」
  - 左侧面板顶部新增数据集列表：能看到加载了几个、单击切换、可移除/清空
  - 时序面板改为共用主窗口的数据集清单，不再各记一套
- 时序面板的 `runSeries` 信号没接上（`_wire_run_series` 在面板创建之前调用，
  `findChildren` 返回空），「计算并绘制」按钮点了没反应
- 时序图两处排版：统计表压住下方面板；纵轴范围被「色标」面板残留的
  vmin/vmax/对数轴带偏

---

## [0.6.0] - 2026-09-24

### 新增
- **色标外观系统**：6 种开箱可用样式（`clean` / `outline` / `framed` /
  `minimal` / `shadow` / `banded`）× 4 个位置（上下左右），
  另有宽度、间距、刻度数量与格式、越界三角、标注位置等细项
  - `ColorbarSpec` 可序列化，能进 YAML 配置
  - 默认样式换成 `clean`：无粗黑边框、细灰刻度、单位并入标注
  - 越界三角改为 `auto` —— 只在数据真的超出色标范围时才画，不再无脑加尖角
- **多文件时序分析**（`core/series.py`）：一次添加多个 nc 文件，自动拼成时间序列。
  时间轴三级兜底：文件内 `time` 变量 → **文件名中的日期**
  （`20180105` / `2018-01-05` / `.2018005.` 年积日 / `201803`）→ 样本序号
  - 区域平均默认按 cos(纬度) 面积加权（等距圆柱网格上不加权会系统性偏暖）
  - 空间统计：平均 / 中位数 / 最大 / 最小 / 标准差 / P90 / P10
  - 支持单点取值
- **14 个科学指标**（`core/indicators.py`），一键计算：
  - 基本统计：统计摘要、距平、累积距平、滑动平均
  - 趋势与检验：线性趋势（含 95% 置信区间与 p 值）、Mann-Kendall 检验、
    Sen's 斜率
  - 周期与相关：季节循环、去季节、功率谱（FFT）、自相关
  - 变率与极值：变率与有效自由度、逐月距平、极值/超阈值统计
- **时序诊断图**（`core/plot/series_plot.py`）：一张图里叠出原始序列 +
  趋势线 + 滑动平均 + 距平 + 季节循环 + 功率谱，并附统计量表与数据来源说明
- 新图型 `series` / `spectrum`；界面新增「时序分析」面板；
  命令行新增 `ncsight timeseries` 子命令

### 修复
- **趋势会被季节信号带偏**：造一条真值 +0.80 ℃/年、季节振幅 3 ℃ 的
  36 个月序列，直接拟合得到 1.25 ℃/年（**偏高 57%**）——
  因为样本里季节项的相位与时间项并不严格正交。现在线性趋势 / MK / Sen
  **默认先去季节**，回到 0.71。有回归测试守着
  （`test_不去季节会让趋势偏大`）

---

## [0.5.0] - 2026-09-24

### 新增
- 界面渲染全面提速：打开数据集到出图 **13.4 秒 → 0.9 秒**，
  期间界面不再冻结（实测主线程最长卡顿 0 ms）
  - `PlotSpec.screen_cells`：屏幕渲染按画布像素数降采样。
    全球 4320x8640（3732 万格点）光建网格就要 13.4 秒，
    降到 58 万格点只要 0.25 秒；而屏幕上根本画不出更细的细节
  - 渲染移入独立工作线程（`gui/render_worker.py`），主线程始终可交互；
    支持请求合并，连续拖参数不会堆积任务
  - 状态栏显示「正在渲染…」并切换忙碌光标
  - 导出图像时**自动按全分辨率重新渲染**，做到「屏幕快、导出真」
- `core/grid.py` 的降采样改为按步长精确逼近上限（原来按 2 的幂折半，
  目标 50 万格点时只用到 29% 的额度，白白丢细节；现在 >90%）

### 修复
- **色标范围可能显示成 0.0–1.0**：投影渲染路径用 `ax.collections[-1]`
  猜色标对象，底图叠加一旦也走 `add_collection`，最后一个 collection
  就变成海岸线，色标于是按 0~1 归一化。改为显式持有数据网格引用，
  并补了回归测试。（这个错误很隐蔽：图看着正常，只有色标数值是错的）
- 投影图的底图叠加不再用 cartopy 的 `coastlines()` / `add_feature` ——
  它的 FeatureArtist 在**每次绘制时**才投影几何体，占掉近一秒主线程卡顿；
  改为预读折线 + `LineCollection`（等距圆柱路径也一并优化）
- `prepare_field` 不再对折线/剖面这类 (1,N) 数据做降采样（会丢点）
- `style.apply_theme` 改为幂等：参数不变时不再改写全局 rcParams，
  避免工作线程与主线程争用

---

## [0.4.0] - 2026-09-23

### 新增
- **可双击运行的 Windows 可执行程序**（`NCSight.exe`）
  - 目录模式分发：`NCSight.exe` + `ncsight-cli.exe` + `_internal/`，
    结构与 Panoply 的「exe + jars」一致；终端用户不需要装 Python / conda
  - 离线底图随包分发（`_internal/cartopy_data/`），无网络也能画海岸线
  - 出图预设库随包分发
  - `scripts/build_exe.py`：一条命令完成「生成图标 → 打包 → 自动自检」
  - `NCSight.exe --selftest`：离屏验证 Qt 插件 / 离线底图 / 打开数据 / 出图 / 存盘
    整条链路，比人工双击试错可靠
  - `scripts/make_build_env.py`：创建打包专用最小 venv
    （避开日常环境里的 ML 依赖图，并用 OpenBLAS 版 numpy/scipy 替代 MKL，
    产物从约 970 MB 降到约 390 MB）
- `ncsight/_runtime.py`：冻结环境下的资源路径配置
  （cartopy 底图目录、matplotlib 可写缓存目录、用户数据目录降级）
- 应用图标 `NCSight.ico`，由 `scripts/make_icon.py` 用代码绘制（多尺寸 16–256）

### 修复
- 冻结环境下自检不退出：自检结束改用 `os._exit()` 强制终止，
  避免 Qt / 字体管理器残留线程把进程挂住导致打包脚本卡死
- 自检原本渲染全球全分辨率图，耗时数分钟易被误判为卡死；
  改为小区域快检，同时新增 `--selftest-timeout` 兜底

### 计划中
- 曲线网格（swath）的原生支持，接 `pyresample`
- 自定义色表编辑器
- EOF / 功率谱 / 趋势检验等时序分析
- 多图对比模式（上下分屏 / 差值图）
- 导出 KMZ 供 Google Earth 查看

---

## [0.3.0] - 2026-09-23

### 里程碑
M3 · 科研增强：补上 Panoply 最缺的掩膜、分析与批处理能力。

### 新增
- `core/mask.py` —— 掩膜子系统
  - `land_mask` / `ocean_mask`：基于 Natural Earth 陆地多边形抹掉陆地
  - `polygon_mask` / `shapefile_mask`：用任意多边形或 `.shp` 圈定研究区
  - `threshold_mask`：按数值区间过滤
  - `quality_mask`：用质量标记变量（如 `qual_sst`）过滤低质量像元
- `core/analyze.py` —— 分析算子
  - `Analyzer.composite`：沿任意维度做 mean/min/max/std/median 合成
  - `Analyzer.anomaly` / `anomaly_vs_mean`：距平（相对气候态或自身时间平均）
  - `Analyzer.cross_compare`：跨文件/跨变量对比
  - `Analyzer.vector_magnitude`：U/V 合成风速/流速
  - `Analyzer.region_mean_series` / `point_series`：区域平均时间序列
  - `smooth` / `gradient_magnitude`：高斯平滑与梯度强度（锋面检测）
- `core/export.py` —— 导出子系统
  - 图像：PNG / JPEG / TIFF / **PDF / SVG / EPS**（矢量，投稿用）
  - 数据：`export_grid_csv` / `export_grid_npz` / `export_labeled_text`
  - `export_overview`：整份数据集的结构说明
  - `copy_to_clipboard`：一键复制到剪贴板
- `core/animate.py` —— 沿任意维度导出动画（MP4 优先，无 ffmpeg 自动降级 GIF）
- `core/batch.py` —— 批量出图
  - 支持跨文件 / 跨变量 / 跨维度三种批量
  - 文件名模板占位符：`{stem} {var} {index} {dim} {dimval}`
  - 产出 `_batch_report.txt` 记录成功/失败/耗时
- GUI 新增「筛选与分析」面板、动画/批量/导出对话框
- GUI 新增四种画布交互模式：取值、框选缩放、平移、圈选区域

### 变更
- `PlotSpec` 新增掩膜相关字段（`mask_land` / `mask_polygon` /
  `mask_shapefile` / `mask_range` / `quality_var` / `quality_accept`）
- `OverlaySpec` 新增 `ocean` 图层开关

---

## [0.2.0] - 2026-09-23

### 里程碑
M2 · 白色简约图形界面：不写代码也能出图。

### 新增
- `gui/theme.py` —— 全局白色简约 QSS（与 matplotlib 主题共用同一套色值）
- `gui/icons.py` —— 全部用 QPainter 现画的矢量图标，仓库内**无二进制资源**
- `gui/main_window.py` —— 主窗口
  - 三栏布局：变量树 / 画布 / 可折叠控制面板
  - 完整中文菜单（文件 / 视图 / 绘图 / 分析 / 帮助）
  - 面板改动 → 防抖 120ms → 重渲染（拖滑块不打满 CPU）
  - 状态栏实时显示鼠标处的经纬度与数值
- `gui/plot_view.py` —— matplotlib 画布 + 四种交互模式
- `gui/panels/` —— 五个控制面板：数据 / 色标 / 地图 / 筛选分析 / 版式
- `gui/dialogs.py` —— 关于、导出图像、导出数据、动画、批量、进度对话框
- `config.py` —— 会话（Session）与用户偏好的保存/载入
- 命令行新增 `ncsight gui [数据集]`

### 变更
- 变量树按「可绘图类型」分组，并标出中文类型与形状
- 变量过滤三档：只显示可制图 / 只显示地理变量 / 显示全部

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

[Unreleased]: https://github.com/mozhaolong/NCSight/compare/v0.7.5...HEAD
[0.7.4]: https://github.com/mozhaolong/NCSight/compare/v0.7.3...v0.7.4
[0.7.3]: https://github.com/mozhaolong/NCSight/compare/v0.7.2...v0.7.3
[0.7.2]: https://github.com/mozhaolong/NCSight/compare/v0.7.1...v0.7.2
[0.7.1]: https://github.com/mozhaolong/NCSight/compare/v0.7.0...v0.7.1
[0.7.0]: https://github.com/mozhaolong/NCSight/compare/v0.6.1...v0.7.0
[0.6.1]: https://github.com/mozhaolong/NCSight/compare/v0.6.0...v0.6.1
[0.6.0]: https://github.com/mozhaolong/NCSight/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/mozhaolong/NCSight/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/mozhaolong/NCSight/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/mozhaolong/NCSight/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/mozhaolong/NCSight/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/mozhaolong/NCSight/releases/tag/v0.1.0
