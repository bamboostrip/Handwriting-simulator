# Changelog

本文件记录各版本的更新内容。发布新版本时：

1. 在 `## [Unreleased]` 下累积改动，发布时移入新的 `## [x.y.z] - 日期` 小节
2. 打标签 `vx.y.z` 触发 GitHub Actions 构建，发布说明自动从本文件提取
   当前版本小节（缺失时回退到 git 提交列表）并拼入 Release 页面
3. 软件内「检查更新」弹窗只展示 `## 更新内容` 一节（自动截掉下载说明等样板）

格式参照 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，版本号遵循 [SemVer](https://semver.org/lang/zh-CN/)。

## [Unreleased]

### Changed

- **折叠分组状态更明确**：右栏六组折叠标题右侧新增状态标签——折叠时高亮显示「展开」（薄荷绿描边），展开时弱化显示「收起」；折叠箭头由 13px 放大到 15px，悬停 / 键盘焦点时边框高亮为强调色；状态标签与 tooltip、无障碍描述同步（「点击展开 / 收起」）。`CollapsibleSection` 新增 `state_text()` 与 `state_label`，原 `header_text()` 仍只返回标题 + 计数。
- **分组卡片标题内嵌对齐**：`QGroupBox` 标题从卡片上边框外悬浮改为卡片内顶部标题（与组内控件左内边距对齐），取消 `margin-top` 造出的空档，分组卡片与「文字颜色」等外层控件左边缘对齐；同步覆盖右栏「排版参数 / 格子对齐 / SDT / 墨迹后处理 / 笔画扰动 / 写错字 / 边距」及区域设置、角色管理等弹窗内的分组。
- **预览工具条增加缩放提示**：在预览卡片顶部工具条显示「滚轮缩放」弱提示（tooltip 说明以光标为中心缩放、拖拽平移、双击适应窗口），让滚轮缩放能力可见。
- **仅保留单文件版**：Windows 启动画面已提供解压阶段的加载反馈，因此移除快速启动文件夹版（onedir / `HandWriteSim-fast`）的构建、打包与自动更新路径：`build.ps1`、`HandWriteSim.spec`、GitHub Actions 工作流、`core/updater.py`、`gui/update_dialog.py`、Release 说明与 README 统一收敛为 onefile 单文件版；`dist/` 只产出 `HandWriteSim.exe`、单文件便携 zip 与 CLI/MCP。应用内自动更新只接受单文件 `.exe`（校验大小 / SHA-256 / PE 头后覆盖自身）；此前使用过 `HandWriteSim-fast` 目录版的用户可按 README 将 `fonts/`、`backgrounds/`、`presets/`、`output/` 迁移到单文件便携包。

### Fixed

- **打包版 SVG 图标全部丢失**：`HandWriteSim.spec` 误将 `Qt6Svg.dll` 从二进制中剔除，且 Qt 插件过滤只作用于 `a.datas`（PyInstaller 6 中 Qt 插件位于 `a.binaries`），导致 `qsvg.dll` / `qsvgicon.dll` 留在包内却缺少依赖而无法加载，打包版折叠箭头、下拉箭头、翻页箭头与关闭图标全部消失（也是折叠分组看不出可以展开的直接原因）。现在保留 `Qt6Svg.dll`，`imageformats` 仅保留 jpeg/webp/ico/svg、`iconengines` 仅保留 qsvgicon，并同时过滤 binaries 与 datas；新增 `tests/test_build_spec.py` 回归用例，`tests/test_gui_consistency.py` / `tests/test_theme_tokens.py` 覆盖状态标签。
- **预览滚轮缩放方向反转**：`PreviewLabel.wheelEvent` 沿用浏览器 `wheel.deltaY` 的符号习惯计算缩放，而 Qt `angleDelta().y()` 向上滚为正、方向相反，导致把鼠标滚轮向上推时只会缩小并撞上「适应窗口」下限（在默认适应窗口下看起来完全没反应），向下滚反而放大。现改为向上滚放大、向下滚缩小（与 Rust 版习惯一致），并新增事件派发级回归测试覆盖真实滚轮事件与工具条百分比刷新。

## [0.7.0] - 2027-01-02

### Added

- **Windows 双形态发布与按架构自动更新**：继续保留并发布**单文件版**（`HandWriteSim.exe`、单文件便携 zip、`HandWriteSim-windows-x86_64.exe` 升级包，方便携带、直接打开；旧版与单文件更新器继续下载 `.exe` 覆盖自身），同时产出**快速启动文件夹版**（`HandWriteSim-fast-windows-x86_64.zip`，`HandWriteSim.exe` + `_internal/` + CLI/MCP + 资源，启动无需解包）。`build.ps1` 与 GitHub Actions 均产出两套资产；`core/updater.py` 新增安装形态检测、按形态选择更新资产（单文件版只匹配 `.exe`，快速启动版只匹配 fast zip）与目录级更新脚本（替换 `_internal/` 和主程序、合并资源并保留用户新增文件与 `output/`，失败时回滚旧代码）。两种形态互不覆盖；单文件用户想改用快速版可按 README 手动迁移。
- **预览缩放 / 平移 / 聚焦区域**：新增纯函数 `gui/viewport.py`（与 Rust 版 `src/viewport.ts` 语义一致：fit/manual 模式、锚点缩放、基于按下状态的累计平移、focus 区域上限 200%、边界钳制、百分比；`tests/test_viewport.py` 覆盖 116 项并与 Rust 58 个场景逐值对照）。`PreviewLabel` 接入视口：滚轮 / Ctrl+滚轮以光标为中心缩放（适应窗口 ~ 400%）、中键或空白处左键拖拽平移、双击 / Ctrl+0 适应窗口、Ctrl+1 100%、Ctrl++/- 缩放；缩放条实时显示百分比与可用状态。换页 / 换背景回到适应窗口，同页重渲染保留视口；单击区域列表项自动聚焦该区域并进入调整框。绘制直接使用源位图，400% 下保持清晰。新增 `tests/test_preview_zoom.py`。
- **首次引导与错误横幅**：新增 `gui/welcome_panel.py`，空白工作区显示三步引导与「用示例素材开始 / 选择字体 / 选择背景 / 查看使用指南」；示例素材优先载入内置示例预设并填入示例文案。参数校验失败、预览失败、导出失败与预设资源问题改为预览区顶部可操作错误横幅（缺字体 / 背景时一键跳转对应选择入口）；顶部品牌栏与状态栏均可打开使用指南。
- **预设资源校验与回退**：新增无 Qt 依赖的 `core/preset_assets.py`：校验字体 / 背景 / 分页背景 / SDT 包 / 角色字体 / 区域字体，缺失时回退当前资产并生成可操作中文报告；GUI 载入预设走 `_load_preset_with_fallback`，能回退时保留当前资产并在横幅说明，无法解决时保持当前设置不变。新增 `tests/test_preset_assets.py` 与回退集成用例。
- **Agent / MCP / CLI 能力对齐**：新增 `agent_ops.py` 无状态操作层与 `mcp_server.py` MCP stdio 服务（newline-delimited JSON-RPC 2.0；initialize / ping / tools/list / tools/call；工具：capabilities、validate_params、render_preview、export_png、export_pdf、measure_regions、list_fonts、detect_grid）；CLI 新增 `capabilities` / `validate` / `measure` / `list-fonts` 子命令。文件读写受 `--allow-read` / `--allow-write` 根目录限制，默认不覆盖已有文件；打包新增 CLI/MCP 入口脚本，本地 build.ps1 与 GitHub Actions 便携包均携带两个可执行文件；CLI 自动白纸生成在 PDF/仅预览模式下写到输出目标目录并在成功后清理。新增 `tests/test_cli_agent.py` / `tests/test_mcp_server.py`。
- **笔画抗锯齿（吸收 PR #4 抗锯齿，按现有 ink.py uint8 alpha 契约重做）**：字形改按 PIL `"L"` 模式栅格化为 0..255 覆盖率（纯文本 / 段落 / 混排 / 格子 / 区域 / Above 小字加粗 / 打印体描边全部路径），笔画扰动时覆盖率随像素搬运，合成统一走新增的 `core/ink.py::blend_alpha_at`（稀疏版 `blend_alpha`，与 Rust 同一整数公式 `(fill·a + dst·(255−a)+127)//255`；重采样碰撞取最大覆盖率，完全覆盖像素直接写墨色），放大 / 打印时字缘不再有硬阶梯。新增 `HandwritingParams.antialias`（默认 `True`，不进预设）与 CLI `--no-antialias`，关闭时回到 1-bit 二值画布，输出与旧版**逐像素一致**（24 页 × 10 种配置比对验证）。段落路径逐行画布拼回整页时用新增的 `ink.over_coverage` 处理跨行重叠——该公式与 PIL `"L"` 画布 `draw.bitmap` 的混合取整逐值一致，段落 / 混排与纯文本路径逐像素相同（三层以上半透明墨迹重叠处整数取整不满足结合律，允许 ±1 级）。`_paste_thickened_char` 在 `"L"` 目标上改用灰度膨胀保留边缘覆盖率。SDT 轨迹的胶囊同样按 1 像素盒式滤波写覆盖率（见 Changed），`antialias=False` 时仍为硬边。实测单页耗时相对旧引擎 −3%~+5%，无灰雾（极淡像素全部紧邻墨迹）。新增 `tests/test_antialias.py` 与 `tests/test_ink.py` 新用例覆盖开关两态、各渲染路径、打印体零扰动保边、预览/导出一致、GUI 降采样保留开关、墨迹层不变量、浅墨深底与 PDF 叠加半透明边缘。
- **空白纸张自定义色、快捷模板与素材库复用（吸收 PR #4）**：`gui/paper_dialog.py` 的底纸 / 线条颜色下拉改为可编辑 `#RRGGBB` 并各配「取色…」按钮（`QColorDialog`），新增「信纸横线 / 作文方格 / 竖排信笺 / 素纸」四个快捷模板；生成的空白纸张改存到 `backgrounds/自定义纸张/`（资产目录不可写时回退 `output/.preview_cache/papers/`），可直接在「内置素材」缩略图墙复用。新增 `core/paper.py::paper_dpi_from_path`：从素材墙、本地图片或多页图片重新选中生成的纸张时按生成文件名内嵌的 DPI 恢复导出 DPI（避免 PNG `pHYs` 以整数像素/米存储导致的 30/72/96/150 等舍入偏差），并只识别生成目录下符合 `paper_<宽>x<高>_<dpi>dpi_<纹路>_<指纹>.png` 规则的文件，避免误用用户图片的 pHYs；多页来源按首页 DPI 导出，纸张样式在落地前归一化。`.gitignore` 忽略生成纸张目录。
- **文档页面模板多选批处理（吸收 PR #4）**：页面模板列表改为 `ExtendedSelection`，支持多选后批量上移 / 下移 / 复制 / 删除与多行拖拽；`_DocPageList` 新增 `selected_rows / select_rows / move_rows`，保留旧 `move_row` 兼容契约，连续选区整体位置不变时不触发重排。
- **PDF 文档模板矢量叠加导出（吸收 PR #4 导出保真）**：新增 `core/pdf_overlay.py`，`HandwritingEngine.save_pdf(..., template=(源 PDF, [0 基源页序号...]))` 走叠加导出——只输出模板选中的页（按模板页序，可重复），每页新增带 SMask 的 RGBA 图像 XObject（仅手写墨迹，其余透明），按 `CropBox` 与 `/Rotate`（0/90/180/270）正确铺到可见区域，模板的矢量 logo、文字、表格线与页面尺寸原样保留。墨迹层由「渲染页 − 底图」逐像素差集得到并保留渲染原色（不做 PR #4 的全局对比度归一化，深底浅墨/多角色分色不丢失）；XObject 资源名自动避让已有键，先写同目录临时文件再原子替换（支持另存覆盖源 PDF）。主窗口记录 `_pdf_template`（仅源文件为 `.pdf` 且底图未被改写时启用：`keep` 模式，或 `extract` 模式但没有擦除任何内容；模板页可重复/乱序按源页映射），经 `RenderWorker` 传入导出；文字溢出模板页数、源文件损坏或叠加失败时自动退回位图导出，且复用已渲染页面，不二次消耗随机源。新增直接依赖 `pikepdf>=10.0`（此前仅为 img2pdf 传递依赖）。新增 `tests/test_pdf_fidelity.py` 覆盖墨迹层、矢量内容/页面尺寸保留、只输出选中页与重复页、透明层跳过、旋转/CropBox 像素对齐、资源名冲突、覆盖源文件、模板叠加与位图回退、取消、主窗口模板判定与导出传参；README / 使用指南 / 测试说明同步更新。
- **更新检查证书信任（PR #4 安全子集）**：新增 `core/net.py`（无 Qt 依赖）：`SSL_CERT_FILE` / `REQUESTS_CA_BUNDLE` / `CURL_CA_BUNDLE` 显式指定 CA 时优先；否则在系统默认信任链外叠加 `certifi` 公共根证书（新增依赖 `certifi>=2026.11.20`）；`describe_ssl_error()` 把 `CERTIFICATE_VERIFY_FAILED`（含被 `URLError` 包裹的情况）转成可操作的中文建议。`core/updater.py` 的 API / Atom / 网页重定向 / 下载统一走 `_urlopen` 使用该上下文，并记录 `last_error`；「关于」对话框检查更新失败时在弹窗中附上「原因：…」。**刻意不采用 PR #4 的 macOS 钥匙串全量证书方案**（会把未受信任证书当信任根，绕过系统信任策略）。
- **背景与底图窗口页面模板拖拽排序**：文档页列表支持内部拖拽调整页序（`InternalMove`，落点换算为插入下标后走与上移 / 下移相同的刷新路径），拖完同步刷新「模板 N · 源第 X 页」文案、勾选状态、模板缓存、预览与最终请求；外部文件拖入仍按扩展名分流。`gui/guide_dialog.py` 与 README 同步补充说明。
- **背景与底图统一窗口 + 页面模板**：新增 `gui/background_dialog.py`（`BackgroundDialog` / `BackgroundRequest` / `DocTemplate`），并把 `gui/paper_dialog.py` 拆出可复用 `PaperEditor`。「导入素材」组原来的「背景图片 / 文档底图 / 生成空白纸张」三个入口合并为单一「选择背景…」按钮 + 只读「当前模板」摘要；窗口按来源分五页：**本地图片**、**多页图片**（有序列表，超出页数复用最后一张）、**文档底图**（逐页缩略图 + 勾选 / 上移 / 下移 / 复制 / 删除 / 重置，列表顺序即页序；提取填空框 / 保留完整底图在窗口内选择；自动区域按「源页 → 模板页」重映射、复制页各得一份）、**内置素材**（`backgrounds/` 递归缩略图墙，分批填充 + mtime 缓存，双击即用）、**空白纸张**（嵌入 `PaperEditor`，按纸张 DPI 导出）。「从文件导入…」与拖拽按扩展名自动分流（单图 / 多图 / 单文档；混合与不支持类型只提示不改状态）。文档渲染在后台 `QThread` 执行，带递增代际 token（过期结果丢弃）、按源路径独立缓存目录、源文件 mtime/大小变化自动失效；关闭窗口只断连信号不阻塞等待，存活线程由模块级集合持有并在 `app.main` 退出前有界等待。主窗口记录 `_doc_template`（源文档全部页面 + 当前勾选页序），再次打开窗口恢复上次勾选与页序，无需重新渲染；换背景 / 手动改路径 / 载入其它预设时模板状态与摘要一起失效。新增 `tests/test_background_dialog.py` 覆盖模板映射、分流、勾选/排序/复制/删除/恢复、异步竞态与关闭安全、主窗口落地。
- **逐页上边距**：`HandwritingParams.page_top_margins`（`list[float] | None`，默认 `None`，旧预设/默认行为不变；与 `background_pages` 一样属于模板状态、不进预设）——多页模板首页常带标题 / 姓名栏、格线起点比后续页低时按页覆盖上边距：纯文本、段落 plain/mixed 路径按页取 `top_margin`，格子模式按页取首行起点 Y 并按每页实际可用行数分页；框选区域不继承。`HandwritingParams.validate` 拒绝非列表、负数、非有限值、布尔值与超过 2000 页的输入；预览降采样按比例缩放；GUI 上边距输入框显示首页值并在 tooltip 列出各页，手动改上边距或格子起点 Y、换背景/重新识别时退回单值。
- **格子「校准排版」**：`core/grid.py` 新增 `recommended_grid_font_size`（按格宽/格高约 0.75 倍推荐字号，上限 4096）与 `calibrate_grid`（逐页识别结果校验几何一致后，首页为基准，逐页 y0 不同则写 `page_top_margins` 并把行数设为自动；部分页失败/不一致时退回首页校准并给出说明）。GUI「格子对齐」组新增「校准排版」按钮：识别当前背景（多页逐页识别）→ 写入格子参数并启用 → 推荐字号 → 逐页上边距 → 更新状态行；失败给出手动填写提示。
- **格子「生成文字区域」**：`core/grid.py` 新增 `regions_from_grid` / `grid_region_count`（每格一个：格内居中、文本框；每行一个：整行宽、贴底基线 `valign="bottom"`；支持逐页 y0、`limit` 截断、坐标钳制到画布内）。GUI 新增「生成文字区域」按钮与粒度下拉（每格一个 / 每行一个），按全部背景页批量生成 `TextRegion`，默认上限 600 个并提示截断；只替换上次由该功能生成的区域（弱引用跟踪），手动框选与文档自动识别区域保留；改格距 / 重新校准 / 重新识别时仅清理尚未填字的占位区域，已填内容的区域保留（重新生成前若存在已填区域会先确认），换背景 / 清空区域 / 回填预设时同步清理；仅含空占位区域时不进入区域合成路径，格子预览保持逐页惰性栅格化。
- **空白纸张生成**：新增无 Qt 依赖的 `core/paper.py`（A4/B5 与横竖版尺寸预设、自定义宽高、底色、横线/方格/竖线/点阵纹路、线色线距与页边距、内容指纹复用，并把 DPI 写入 PNG pHYs 元数据）；GUI 在「背景与底图」窗口的「空白纸张」页嵌入 `PaperEditor`（`gui/paper_dialog.py`，另保留薄包装 `BlankPaperDialog`），生成后直接作为当前背景并随预设保存其 DPI。
- **背景 DPI 字段**：`HandwritingParams.background_dpi`（默认 300，30~1200 范围校验，纳入 JSON 预设；旧预设缺省 300 行为不变），用于把纸张与文档底图的 DPI 传递到 PDF 导出。

### Changed

- **Windows 单文件版启动画面**：onefile 构建接入 PyInstaller Splash：在 bootloader 自解压阶段立即显示 `ui/splash.png` 品牌启动画面与 Tcl 转圈动画（不伪造百分比、不显示解压文件名），主窗口首帧绘制后由 `app.py` 调用 `pyi_splash.close()` 关闭；文件夹版启动已足够快，不显示 splash。新增 `ui/splash.png`、spec 配置测试与 `_close_splash()` 单元测试。
- **运行时升级到 Python 3.15.3**：`.python-version`、`pyproject.toml` 的 `requires-python`（`>=3.15`）与 GitHub Actions 全部切到 Python 3.15；`uv.lock` 升级到带 3.15 预编译 wheel 的版本：numpy 2.6.0、scipy 1.18.1、lxml 6.2.1、pikepdf 10.21.0、pypdfium2 5.16.1、PyInstaller 6.22.3、pytest 9.2.0 等。旧锁的 lxml 6.1.1 在 3.15 下没有 wheel，会退回源码编译并因缺少 libxml2 头文件失败；刷新后全量安装、1021 项测试与 PyInstaller 双形态打包均在 3.15.3 下验证通过。
- **启动性能优化（SVG 图标 + 系统原生字体 + 延迟导入）**：移除主题 QSS 中 `QWidget` / `QMenuBar` 的固定 `font-family` 字体栈，改用 Qt / 系统默认 UI 字体，不再强制平台字体；`◀/▶/▼/×/🔒` 等依赖字体回退的符号改为随包 SVG 图标（翻页、折叠/展开、错误关闭、内置角色锁）：`CollapsibleSection` 与 `RegionDialog` 通过 `collapsed` 动态属性切换箭头 SVG，新增浅/深色 `arrow_left` / `arrow_right` / `close` SVG 与 `lock.svg` 并加入 PyInstaller 数据。启动路径改为延迟导入 numpy / Pillow / 文档渲染 / 背景与更新弹窗 / 更新器（设置命名空间常量拆到 `core/app_settings.py`，`GRID_REGION_LIMIT` 拆到 `core/grid_constants.py`）；`models` 的 `GridLayout` 校验与各功能方法按需导入，并通过 `main_window` 模块级 `__getattr__` 与惰性类解析保持旧测试/调用兼容。源码环境实测「导入→窗口可见」约由 2.6s 降至 0.85s（本机热启动）；新增 `tests/test_startup_imports.py` 守护启动不加载重型模块。
- **界面视觉重做（参考 motty）**：主题 token 与 QSS 全面更新为炭灰 / 冷灰白基底 + 薄荷绿强调 + 圆角卡片 + 细描边；新增品牌顶栏、预览卡片（顶部缩放工具条 + 底部翻页条）、卡片化折叠分组与固定底部导出操作区，导出 PDF 作为主按钮；界面字体栈由楷体换为现代无衬线（Windows 微软雅黑 / macOS 苹方 / Linux Noto Sans CJK）；深色模式同步重做。
- **移除整页手动框选与横线基线工具**：按产品评估，整页手动框选与预览框选高度重复，「文本框 / 横线」两套工具增加心智与维护成本，因此删除 `gui/manual_region_dialog.py`、`_on_manual_regions` / `_manual_regions` 跟踪与 UI 入口；预览框选、文档自动识别区域、格子「每行一个」批量生成（仍使用 `valign="bottom"` 贴底基线）保留。模板页序变化时统一用 `_user_regions` 跟踪预览框选区域做跟随 / 复制 / 丢弃；测试与使用指南同步移除手动框选内容，并保留 `valign` 引擎基线回归。
- **参数字段单一来源 `param_spec.py`（吸收 PR #4 的 param_spec 设计，按 main 现状重做）**：新增 `handwritesim/param_spec.py`——`PARAM_FIELDS` 按 `--help` 顺序声明 20 个 CLI flag（名 / 类型 / choices / help / action；**不含默认值**，默认以 `models.py::HandwritingParams` 为唯一真理）以及 13 个规整数值字段（排版 7 / 扰动 6）的 GUI 控件绑定；`cli.py` 的 `add_argument` 注册与 `explicit` 覆盖、`main_window.py` 的 `collect_params` / `_apply_params_impl` 改走 `add_cli_arguments` / `apply_cli_args` / `read_into` / `write_into`（两文件合计净减 76 行）。`--help` 与 `detect-grid --help` 输出逐字节不变，控件 / 布局 / 信号未动；`--no-antialias` 以 `store_true` 进表，仅显式给出时置 `False`。颜色（三字段共用一控件）、错字率（滑块 ×1e-5）、重写 / 涂改（下拉框下标映射）等含联动的字段，以及 `--font` 与输入项，按「零行为变化」保留手写并在模块 docstring 列明。**不含 PR #4 的 `fixed_advance`**。`ParamField.__post_init__` 收紧录入校验：`field` 须为合法标识符、`flag` 必填且为 `--` 开头的长选项、`widget` / `gui_kind` 成对且 `gui_kind` 须登记在读写表、`cli_action` 仅允许 `store_true`（`store_false` / `count` 会被 `apply_cli_args` 反转语义，直接拒绝）。新增 `tests/test_param_spec.py` 26 项（字段集合 ⊆ 模型、类型与注解一致、CLI parse→apply 往返、缺省不覆盖预设、`--help` 快照、假控件读写往返、真实 `Ui_Form` 控件名往返、13 类非法条目被拒、20 条字段全部通过校验）。
- **预览框选几何算法抽取为 `gui/geometry.py`（吸收 PR #4 的 geometry 设计）**：新增纯 Python、不依赖 Qt 的 `gui/geometry.py`：`SelectionGeometry.zone / adjust`（命中部位：四角→四边→内部→外部，8 向拖动 / 缩放、最小尺寸、钳制）与预览坐标换算（`display_geometry / display_area / rect_to_widget / map_to_source / source_to_widget_scale / effective_dpr`）。`ui.py::PreviewLabel` 改为委托并删除内嵌副本（净减 38 行），方法名、信号、游标映射与边界语义逐位不变（含 `QRect.contains` 对负尺寸矩形的归一化语义、`<=` 容差闭区间、`>= 4` 最小尺寸下界）。新增 `tests/test_selection_geometry.py` 29 项纯算法用例：移植 PR #4 的 7 项，补零 / 负尺寸、钳制边界、DPR 无关换算等，并以网格与 3000 次随机对照验证与旧 QRect 算法逐位一致。
- **SDT 胶囊栅格化支持抗锯齿并改为整条笔画向量化**：`sdt.draw_capsule` 按 `mask.dtype` 分流——bool 掩码仍是像素中心硬判定（旧版逐像素不变），uint8 掩码写入 `(r + 0.5 − dist)·255` 的覆盖率并对重叠胶囊取 max（相邻笔段圆头在关节处必然重叠，取 max 保持笔画粗细均匀；共线关节与一条整段胶囊逐位一致，不会出现 over 合成的深环）。引擎按 `antialias` 为 SDT 覆盖层选 dtype（格子单层 / 分层、段落、混排、区域全部路径），`_merge_sdt` 对 uint8 覆盖层取最大值。新增 `_draw_stroke_coverage`：uint8 路径把整条笔画按块向量化（每块只在自己的局部包围盒上计算，块大小使 `(段数, 高, 宽)` 临时数组 ≤ 200 万元素），算术语义逐位镜像逐胶囊实现（分段参数先按 Python float 计算再转 float32），随机折线 / 零长段 / 变宽 / 多块 / 跨边界 / 超大字号下均逐位相同，端到端 17 页参考图与逐胶囊版本逐像素一致。A4@150dpi 480 个 SDT 字：抗锯齿路径 0.97 s/页，比原逐胶囊硬边路径（3.8 s/页）快 3.9 倍——原先逐胶囊 numpy 调用的固定开销（笔画按 `em/80` 重采样，每字数百个几像素的胶囊）被摊平。
- **PDF 模板叠加的墨迹层改为引擎直接累积**：新增 `FastEngine.generate_with_ink_layers(params, cancel_check)`（`HandwritingEngine` 透传），在合成每页的同时把每批墨迹（覆盖率 × 真实墨色）以 Porter-Duff over 累积进 `core/ink.py::InkLayer`（预乘 `uint16`，`to_image()` 只在有墨像素上反预乘），恒有 `页面 == over(墨迹层, 底图)`（整数取整 ±1）。`engine.save_pdf(template=...)` 直接消费这一层，**移除** `pdf_overlay.ink_layer / ink_layers` 的「渲染页 − 底图」差集方案（PR #4 版差集还有全局对比度归一化，会让深底浅墨消失、黑色边缘被提亮）：现在浅色墨写在深底上原样保留，抗锯齿半透明边缘的 RGB 是真实墨色而非与底色混合后的颜色，叠加结果与查看器底色渲染无关；页数不符 / 叠加失败回退位图时改用真实渲染页（不再依赖墨迹层 RGB 通道恰好是整页）。墨迹层只在模板导出时分配（300 DPI 约 60 MB/页，耗时 +11%~34%），普通 PNG 导出与预览不受影响。
- **主题 / QSS 语义 token 重构**：新增 `gui/theme/`（`TOKENS` + 单份 `base.qss.tmpl` + `QPalette`），替换 `gui/ui.py` 中两份各约 240 行、逐行复制的 `_LIGHT_QSS` / `_DARK_QSS`：深浅主题共用一份模板，颜色、下拉箭头与字体栈全部来自 token；`apply_theme` 同时写入主题调色板，原生菜单 / 工具提示 / 文件对话框跟随主题；字体栈按平台优先使用楷体 / Kaiti SC（避免 macOS 回退宋体）。`is_dark_mode()` 的回退路径改用 `QStyle.standardPalette()`，避免被 `apply_theme` 写入的主题调色板反向污染；`ui.py` 按原路径重新导出全部主题 API，`main_window` 的预览边框与选区覆盖色改用 token；`HandWriteSim.spec` 打包 `base.qss.tmpl`。新增 `tests/test_theme_tokens.py`（token 键对称、模板占位符/无硬编码颜色、字体栈、两主题 QSS 仅颜色不同、调色板与系统判定不被污染），原有 `tests/test_theme_dark.py` 等测试保持通过。
- **关于对话框高分屏图标**：`gui/about_dialog.py` 头部图标按屏幕 `devicePixelRatio` 缩放并标记 DPR，Retina / 高 DPI 屏幕不再放大模糊。
- **macOS 系统日志屏蔽**：`app.py` 在导入 PySide6 / 初始化 AppKit 之前调用 `_silence_macos_panel_log()`，默认设置 `OS_ACTIVITY_MODE=disable` 屏蔽原生文件面板的 `NSOpenPanel overrides the method identifier` 无害日志；显式设置 `OS_ACTIVITY_MODE` 或 `HANDWRITESIM_KEEP_OS_LOG=1` 时保留系统日志。非 macOS 不做任何修改。
- **导入素材组入口收敛**：`gui/ui.py` 的「文档底图 / 背景图片」两行合并为「背景 / 底图」一行（路径框 + 「选择背景…」按钮 + 只读「当前模板」摘要），移除独立「生成空白纸张…」按钮（入口收进「背景与底图」窗口的空白纸张页）；主窗口新增 `_choose_background_dialog` / `_apply_background_request` / `_apply_document_request` / `_apply_simple_background`，旧 `_choose_background` / `_generate_blank_paper` 移除，`_import_document(path=None, mode=None)` 保留为直接调用路径并复用页面模板落地；`BlankPaperDialog` 保留为 `PaperEditor` 的薄包装。
- **Qt 绑定由 PyQt6 迁移至 PySide6**：全部 `PyQt6` 导入改为 `PySide6`，信号声明 `pyqtSignal` 改为 `Signal`；运行时依赖由 `PyQt6>=6.6` 改为 `PySide6-Essentials>=6.11,<6.12`（锁定 6.11.3：支持 Python 3.14、保留 macOS 13+ 与 Windows/Linux 平台矩阵，不引入 WebEngine 等 Addons；6.12+ 的 macOS 下限为 14+）；`HandWriteSim.spec` 适配 PySide6 的包布局与模块名，保持原有插件裁剪与行为不变。
- **启动导入顺序**：`gui/main_window.py` 将 PySide6 导入移到 `PIL.ImageQt` 之前，避免残留 PyQt6 的混合环境里 Pillow 先绑定 PyQt6 导致 Qt DLL 加载失败。
- **导出循环收敛**：`HandwritingEngine` 与 `FastEngine` / `HandrightEngine` 的 `save_all` 共用 `core/export.py::save_pages` 一处实现（不再三份各抄一遍），三个入口都支持可选的 `cancel_check` 页间取消。

### Fixed

- **更新包架构不匹配与不完整下载**：`download_file` 校验 `Content-Length` 实际收齐，截断即失败；`verify_downloaded_asset` 校验资产大小、GitHub `sha256:` 摘要、zip 布局（必须含 `HandWriteSim.exe` 与 `_internal/`）或 exe 的 `MZ` 头；`extract_onedir_update_archive` 拒绝越界路径与符号链接。更新对话框对形态不匹配的资产（快速启动版收到单文件 exe、单文件版收到 fast zip）均拒绝自动替换并提示浏览器下载，避免跨架构覆盖；单文件/文件夹更新的 VBS 启动脚本统一写为 UTF-16 LE + BOM，修复中文用户名或含空格 `TEMP` 路径下 wscript 按 ANSI 误读路径导致更新脚本未启动的问题；新增对应更新器、中文/空格路径与目录替换回归测试。
- **实际测试修复**：浅色主题预览画布改用浅色 `preview_bg`（原 `_palette_dark` 读取被 QSS 覆盖的控件调色板，恒判为深色）；欢迎引导改为可滚动并按卡片实际宽度补足换行高度（最小窗口 / 错误横幅下不再裁切说明或与按钮重叠）；窗口缩放与欢迎页切换后缩放百分比实时刷新；预设载入遇到类型错误字段会显示失败横幅而不是抛异常，失败后下拉框回退占位项；示例素材保留 sticky 资源回退提示；SDT 包回退以输入框为空时的内置包为当前资产；自动预览失败且无 sticky 提示时显示错误横幅；区域段落纳入与顶层段落相同的对齐 / 缩进 / run 校验；`measure_regions` 文本分页计入逐页上边距、格子测量失败不再被吞成单页可容纳；CLI/MCP 批量 PNG 导出拒绝 `--overwrite` 下输出目录内指向写根外的符号链接；`list-fonts` 在限制读根时过滤系统字体；MCP 响应转义非 UTF-8 可编码字符（孤立代理项不再使服务退出）并校验 `jsonrpc` 字段；`detect-grid` 不再创建 `--allow-write` 目录；JSON 参数 / 预设接受 UTF-8 BOM。新增对应回归测试（`test_preview_zoom.py` / `test_cli_agent.py` / `test_mcp_server.py`）。
- **审查修复（本轮）**：同页自动重渲染保留缩放 / 平移视口与区域调整框（换页 / 换背景 / 页面尺寸变化才回到适应窗口）；首次引导先选背景或字体时不提前切到空画布，缺字体 / 背景的自动预览给出可操作横幅；自动预览安静失败不再覆盖 sticky 的预设回退提示；MCP 工具超时后向在途任务发取消信号并在其结束前拒绝新调用，避免并发写同一输出；MCP initialize 固定返回实际支持的协议版本；格子多页测量 `document.fits` 正确返回 False；GitHub Actions 发布包携带 handwrite-cli / handwrite-mcp。新增对应回归测试（预览重渲染保留视口、安静失败、MCP 超时串行化、格子测量、CLI 白底清理与打包配置）。
- **自动预览与手动预览并发覆盖共享缓存**：渲染 worker 忙时，防抖自动预览 / 手动预览此前仍会先执行 `_downsample_preview`，把 `output/.preview_cache/bg_preview.png` 写坏导致正在渲染的线程报 `cannot identify image file`。现在 worker 运行期间直接跳过（手动预览沿用「任务进行中」提示），不在渲染中重算或覆盖共享预览缓存。
- **重新应用同一文档模板不再清空手动框选 / 格线生成 / 预览框选区域**：此前在「背景与底图」窗口打开已应用的文档模板后什么都不改直接点「应用」，主窗口 `_apply_document_request` 会无条件用模板自动区域替换整个区域列表，「手动框选…」「生成文字区域」按格子批量生成以及预览图上框选的区域全部丢失。现在 `_regions_for_document_request` 以 `DocTemplate.same_document_as`（`source` / 源文件 mtime / 大小 / DPI 全同，**不含处理方式**：切换「提取填空框 / 保留完整底图」不改变页面几何）分流：页序与处理方式都没变时原样保留当前区域列表（含用户对自动区域的改文字 / 删条目），手动 / 格线跟踪状态不动，**清空区域后原样重应用会恢复模板自动区域**（按「列表为空」启发式，列表非空时不恢复）；页序或处理方式变化时自动区域按请求重建，手动框选区域**与预览图上框选的区域**（新增 `_user_regions` 弱引用跟踪，与 `_manual_regions` 分开：后者重开对话框时会丢空文本框并给无色框随机赋色）一起经 `_carry_user_regions` 按「旧模板页 → 源页 → 新模板页」跟随——取消勾选的源页丢弃，同一源页的旧副本按顺序与新副本一一配对（沿用原对象，弱引用跟踪不断），新页序里多出的复制页各带一份深拷贝、多出的旧副本丢弃；**页序变化导致框选区域被移除时在模板摘要上提示「· 已移除 N 处框选区域」**（换文档时的清空属预期、不提示）；格线区域仍随格子基准失效（`_invalidate_background_grid_state` 既有设计，页序变化时整批清理；仅切换处理方式而页面路径相同时格距基准保留、格线区域仍清空）。自动区域上的改字**只在原样重应用时保留**，切换处理方式后按模板重建；对话框「源文档已修改」提示补充「重新应用会清除已画的手动 / 框选区域」。已知限制：删掉某条自动区域后原样重应用不恢复（列表非空，安全网不触发；绕法是切处理方式来回）。新增 `test_reapplying_same_template_keeps_manual_grid_and_user_regions` 与 `test_reapply_restores_auto_regions_and_carries_preview_regions` 覆盖原样重应用、取消勾选、复制页、调序、处理方式来回切换、副本减少、换文档与 DPI 变化，以及清空后恢复（含「列表非空不恢复」边界）、预览框选跟随 / 复制 / 丢弃与摘要提示、改字保留边界。
- **高亮填充率过滤，补齐 PR #4 高亮误判修复的最后一层（吸收 PR #4）**：`detect_highlight_boxes` 新增仅关键字参数 `min_fill_ratio`（默认 `0.0`，旧调用方行为不变），文档底图链路传 `HIGHLIGHT_MIN_FILL_RATIO = 0.55`：**未能确认盖住文字**的高亮框还要求密度不低于该值，以排除宽高比与行带无异、只有密度能区分的宽扁镂空图形（横幅式 logo、带框线装饰条，实测 0.15~0.30；真实色带 0.78~1.0）。密度按「有高亮像素的行」计——分母是这些行数 × 框宽，行间留白不进分母，`merge_close_boxes` 合并出来的多行高亮（无文本层扫描件 3 行色带、pitch 65px：按合并包围盒计仅 0.44）不会被误拒；单个连通域每行必有像素，与按包围盒计的填充率完全等价。盖住文字的框不做此检查——密集文字会把合法高亮的密度压到 0.49（#6 评审加的护栏用例），这正是荧光笔的本职用法。没有文本层的图片型 / 扫描 PDF 全部框都只能靠形状与密度判定，这层对它们尤其重要。**与 PR #4 的差异**：PR #4 对所有框一刀切 ≥0.55，会误杀密集文字高亮，故 main 只对未盖住文字的框过滤；实心紧凑色块仍归宽高比（≥2.8）排除。检测链路内整页高亮掩码与 RGB 转换各只做一次并复用（`_detect_highlight_boxes_raw` 接受预计算 mask 与 ndarray；`erase_highlight_boxes` 仍各自计算）。已知限制：无文本层扫描件中密度不足的合法高亮不再擦除——例如两行高亮的第二行只有一两个字、或密排文字的单行（密度 0.47~0.50）；方向是少擦而非误擦，可用手动框选补救。新增 7 个回归用例（镂空横幅被拒、实心块靠宽高比、盖字放行 / 未盖字镂空被拒、默认与旧实现差分一致、多行高亮不因行间留白被拒、内部整片空白的框线图形仍被拒、`pdf_to_images_with_regions` 确实以该常量调用检测）；用例引用 `HIGHLIGHT_MIN_FILL_RATIO` 而非字面量，常量被置 0 时 4 个用例失败。
- **抗锯齿掩码的笔画连通性（review 修复）**：新增 `engine_fast._stroke_labels`——笔画扰动按实心像素（覆盖率 ≥128）判定连通域，再把半透明边缘沿邻域归入所属笔画。修复抗锯齿默认开启时淡边把相邻笔画（乃至相邻字）粘成一个连通域、导致整字只拿到一个扰动参数、笔画扰动退化成整字刚性平移的问题；二值掩码路径与旧版 `ndimage.label` 逐值一致，全部前景像素（含淡边）仍参与扰动。新增 `test_antialias_mask_keeps_per_stroke_labels` 回归。
- **墨迹层浅色墨重叠反预乘溢出（review 修复）**：`ink.InkLayer.composite_at` 将预乘 RGB 夹紧到 `255 × alpha_out` 的不变量（预乘值与 alpha 各自取整不对称，最多可高出 127），`to_image()` 反预乘再做 255 上界保护。修复浅色 / 白色墨多次半覆盖叠加时反预乘算出 256 并回绕成 0（PDF 模板叠加层边缘突然变黑、与渲染页偏差可达 255）的问题。新增 `test_ink_layer_light_ink_overlap_does_not_wrap_rgb` 回归。
- **SDT 向量化极短段与逐胶囊逐位一致**：`sdt._draw_stroke_coverage` 对 `len2 ≤ 1e-6` 的段把 `dx/dy` 置零（与逐胶囊的 `t=0` 完全等价），修正仅替换 `len2=1` 时极小非零段分子不为 0 的偏差；新增 `test_vectorized_stroke_coverage_near_zero_segment_matches_per_capsule` 回归。
- **高分屏预览按设备像素渲染（吸收 PR #4）**：`PreviewLabel` 先按当前屏幕 DPR 换算目标设备像素缩放位图并标记 `devicePixelRatio`，Retina 上不再被系统二次放大而发虚；响应 `DevicePixelRatioChange` 与窗口 `screenChanged` 自动重渲染，高亮虚线框线宽按逻辑 2px 换算（不重复乘 DPR），框选坐标映射保持 DPR 无关。新增 `tests/test_preview_label.py` 三个 HiDPI 回归用例。
- **更新检查下载失败原因与指南 FAQ**：`core/updater.py::download_file` 异常分支记录 `_note_failure` 到 `last_error` 并写 warning 日志（此前只留笼统提示）；`gui/guide_dialog.py` 常见问题补充证书校验失败的处理步骤（系统受信任根证书 / `SSL_CERT_FILE` / `REQUESTS_CA_BUNDLE` / `CURL_CA_BUNDLE`）。
- **系统主题运行中切换不刷新主窗口**：`apply_theme` 统一只在 `QApplication` 层写调色板与 QSS，不再给主窗口留组件级样式表副本（`Ui_Form.setupUi` 的兜底应用改为 app 级、主题按钮改为调用 `apply_theme()`），因此 `app.py` 的 `colorSchemeChanged` 回调触发的 app 级更新会同步刷新已打开的主窗口与弹窗；传入窗口的旧调用点若持有主题 QSS 副本会被清除以恢复继承 app 样式表。新增回归测试覆盖系统主题更新路径、主题按钮循环与独立构造主窗口三种场景。
- **更新检查失败原因不可见**：此前「检查更新」失败只提示笼统的网络错误；现在 `updater.last_error` 保留最近一次失败原因（证书问题给出处理步骤，其它错误保留原始异常信息），成功一次后自动清空，关于对话框失败弹窗会显示该原因。
- **背景与底图窗口 / 页面模板复核修复**：删除复制出来的页面时只移除该行，不再把同源页其它已勾选副本改成未勾选，「复制」真正可重复使用；主窗口记住最近应用的空白纸张参数并在重开「背景与底图」窗口时恢复「空白纸张」页与样式，同一路径原样重应用保留当前 DPI，避免 200 DPI 纸张重开后被当成普通图片按 300 DPI 导出；模板页序列变化（即使首图路径不变，如取消勾选后续页 / 调序 / 复制）时显式让逐页上边距与格子基准失效；文档重新渲染失败或缓存对应源文件 mtime/大小已变时丢弃过期模板并清空列表、禁用「应用」，路径框改回旧文档也不再恢复过期缓存，`docx_to_pdf` 转换前清理上次输出避免把旧 PDF 误判为成功；后台文档渲染线程支持协作取消（PDF 页间检查 `cancel_check`，DOCX 转换子进程轮询并在取消时终止进程树），对话框关闭 / 重新加载与 `shutdown_active_workers` 均先请求取消，避免取消文档渲染后正常退出被误判为强制退出；另修复图片路径框回车误触「浏览…」（显式默认按钮为「应用」）、无自动区域时 `_import_document(..., "keep")` 退化为 extract、多页图片添加后未选中条目导致上下移/移除按钮不可用。新增对应回归测试。
- **手动框选逐区域参数丢失与换背景残留**：重开「手动框选…」时通过 item 携带原 `TextRegion` 引用（`_source`）继承除坐标、文字、颜色、纵向对齐与页码外的全部逐区域字段（角色、字体字号、边距、扰动/错字覆盖、段落等），删框或移框不再错配；预设回填换背景、手动选背景与生成空白纸张统一调用 `_drop_manual_regions`，移除旧手动标注并清空跟踪状态（自动识别区域保留），避免旧坐标被带入或画到新背景。补充重开继承、真实对话框移动保留引用与预设换背景回归测试。
- **PDF 导出 DPI 传递**：`HandwritingEngine.save_pdf` 的 `dpi` 缺省取 `params.background_dpi`（显式传入仍可覆盖）；GUI 在生成空白纸张、导入文档底图（200 DPI）与回填预设时同步记录背景 DPI，修复 A4 200/150 DPI 底图按默认 300 DPI 导出导致物理页面缩小为约 2/3 / 1/2 的问题。
- **高亮误擦彩色 logo / 校徽**：亮度下限 90→120，`detect_highlight_boxes` 支持页面字符框，仅保留盖住文字或呈行带形状的高亮并排除紧凑色块；`erase_highlight_boxes` 的残留清理限定在检测框外扩 4px 邻域（不再全页扫描同色像素），表内高亮残留通过 `scope_boxes` 保留清理能力。新增单元测试与带文本层 PDF 端到端回归。
- **关闭窗口/退出时后台线程崩溃**：PySide6 下解释器退出时析构仍在运行的 `QThread` 会触发 Qt `qFatal`。更新检查与更新下载 worker 改为守护线程（保留原 `start`/`cancel`/`isRunning`/`wait` 与 Qt 信号接口，可置位取消事件跳过后续备用源），渲染/导出 `RenderWorker` 支持页间协作取消；关闭窗口时取消并有界等待（2s），当前页渲染超过宽限期则**暂缓关闭**（不再硬退出），线程结束后自动关闭；停顿片刻后再次关闭视为放弃等待，紧随暂缓的重复点击（如界面卡住期间的补点）则被忽略；暂缓期间迟到的更新检查结果也不再弹提示，放弃等待后入口层不再重复整段宽限期。硬退出只保留在入口层 `app.main`（库代码不再调用 `os._exit`，避免嵌入 pytest 等宿主时把整个会话静默截断），并以可区分的退出码（3）和 stderr 告警标明「被迫终止」；宽限期内未结束的线程被登记保活（挂接前已结束的立即解除并断开一次性槽），窗口随后被回收也不会在运行中被析构。新增子进程级退出回归（更新检查阻塞中关窗、慢页暂缓关闭、渲染线程不响应取消、宿主 pytest 会话不被截断）与协作取消单测；`tests/conftest.py` 隔离测试期启动更新检查、把测试进程内的 `os._exit` 换成显式失败、只释放用例期间新建的顶层窗口（消除 PySide6 下隐藏窗口残留导致的套件变慢，且不误清理夹具共享的窗口）；`tests/test_preview_label.py` 改用 6 参 `QMouseEvent` 构造，消除 Qt 6.12 弃用告警。

## [0.6.3] - 2026-12-18

### Added

- **格子对齐（对齐 Rust v0.6.3，P0）**：新增 `GridLayout` / `GridDetection` 与独立格子排版路径，支持纯文本、段落、多 Run/角色混排与打印体格内排版；按行列落格，保留字号扰动、错字与笔画扰动，收尾标点挤末格、CRLF、满行后换行、后文重写跨页与画布行列裁剪均按格子语义处理；格子模式不参与字距/行距扰动与页边距，框选区域不继承主文档 `grid`。
- **背景格子识别**：新增 `core/grid.py::detect_grid`（Pillow + NumPy/SciPy，无 OpenCV 依赖），支持大图缩略识别、投影找线、漏线按序号补回、最小二乘等距校验与置信度；内置红作文纸真实回归，横线不等距稿纸与只有横线的信纸明确拒绝；GUI「按背景识别格子」一键回填参数，换背景自动作废旧格子。
- **格子 CLI / 预设**：`handwrite-cli detect-grid --background <纸张> [--json]`；预设序列化 `grid`（旧预设缺省 `None`），新增可直接使用的示例 `presets/楷书 红作文格子 对齐.json`。
- **Markdown 导入（P1）**：新增 `core/markdown_io.py`，将标题、段落、引用、嵌套有序/无序/任务列表、代码块/行内代码、表格、图片占位、分隔线及基础 HTML 转为现有 `Paragraph` / `TextRun` IR；GUI「导入 Markdown 正文文本 (.md)」显式选择并确认覆盖，CLI 新增 `--markdown`。公式本轮保留源码并给出去重 warning；代码/字面量 `$` 等设置 `no_math=True`，不误判为公式。
- **SDT 轨迹渲染（实验，默认关闭）**：新增 `sdt_enabled` / `sdt_pack_path` 与 `core/sdt.py`，支持自定义 zip/目录轨迹包（`<码点>.npy`，float32 `(N,4..)`、单字与包体积限制、损坏拒绝），仅替换手写汉字字形绘制；未覆盖字符、英文数字、打印体（角色/区域）与公式回退字体，字宽/行高/分页不变。开启后同 seed 可复现。
- **墨迹级后处理（实验，默认关闭）**：新增 `InkParams` / `params.ink` 与 `core/ink.py`，支持弹性形变、按连续墨迹行施加浓淡与干笔飞白；引擎新增局部 `uint8` alpha 覆盖率层契约与统一混合（`blend_alpha`，0~255 四舍五入混合、越界裁剪），打印体层/区域保持旧直写不参与后处理。
- **多页预览底图复用（P1）**：FastEngine 按「背景路径 + 文件 mtime/大小 + 目标尺寸」做有界 LRU 缓存，同背景多页只解码/缩放一次；不同背景或首页尺寸不一致仍走原加载/缩放路径，逐页像素与未缓存路径一致。
- **预设/模型实验字段**：旧 JSON/18 行文本预设缺 `grid` / `ink` / `sdt_*` 时分别按 `None` / `None` / 关闭处理；`HandwritingParams.validate` 拒绝非法 grid、越界 ink 参数及启用 SDT 但既无内置包又无自定义轨迹包的情况；`handright` 可选后端对格子/SDT/墨迹明确报错，不静默错排。

### Changed

- **Run 字号覆盖对任意角色生效**：Markdown 标题/代码块等富文本字号在段落流式与格子排版中均生效；GUI 编辑器往返保留小数 run 字号与代码 `no_math` 标记；降采样时整数像素字号保持旧四舍五入行为，小数标题字号保留一位小数。

### Fixed

- **docx 导入误报“首行缩进不能为负”**：Word 的 `w:hanging` / `w:hangingChars` 是悬挂缩进，python-docx 会将它暴露为负的 `first_line_indent`；此前会代入字号换算成负数，触发参数校验并拦截预览/导出。现按无首行缩进处理（与 Rust 解析忽略 hanging 的行为一致），并阻止样式链上的悬挂值回退为负；补充直接格式与样式链悬挂缩进的回归测试。
- **Markdown 解析边界**：行内 `<p>` / `</p>` / `<newpage>` 按 Rust 语义拆段（代码 span、行内公式、链接目的地与 HTML 标签内部除外）；HTML 属性与链接 URL 里的 `$$` 不再误触发块级公式；补齐 Setext 标题、自动链接、下划线/三重强调、删除线与 ATX 标题闭合 `#` 的 CommonMark 规则；缩进 4 空格的行不再误中断普通段落。
- **GUI 与预设**：导入 Markdown（及任意富文本回填）时每段前重置字符格式，修复标题字号、代码 `no_math` 泄漏到后续普通段落；载入无 `grid` 的旧预设或更换背景时（即使格子当前未勾选）清空旧格距控件；非法 `grid`/`ink` 预设拒绝回填而不被 QSpinBox 静默截断；`apply_params` 异常时恢复内部标志；重新启用合法格子时刷新状态行。
- **引擎与算法**：混合段落/区域按 Run 首次出现顺序分层，消除 `PYTHONHASHSEED` 对层扰动/墨迹种子的影响；手写区域内单 Run 样式与打印体 Run 统一走分层渲染，打印体不参与 SDT 与 ink；SDT 解析严格限制 float32 C 顺序；`postprocess_alpha` 与 `blend_alpha` 一致拒绝浮点 alpha；`detect-grid` 对损坏/非图片文件返回退出码 1 并提示手动填写。
- **第二轮复核**：Markdown 比较式里的 `<`（如 `1 < 2 $$x$$ 3 > 2`）不再被当作 HTML 标签吞掉公式或 `<p>`；表格体遇后续块级结构正确结束；单 Run 默认样式且 `Paragraph.text` 为空时改用 Run 文本排版（主段落/区域均生效），仅含区域段落（`region.text` 为空）的内容也会被导出校验正确识别。
- **第三轮复核**：修复极大首行缩进、过窄区域/边距、过矮页面导致 plain/mixed/纯文本排版零进度死循环与无限分页，并保证每行至少消费一个可见字符；修复区域段落 `runs` 序列化往返后变成 `dict`；修复资产根内 SDT 目录包便携保存后无法解析为绝对路径；损坏轨迹压缩流改为回退字体；GUI 拒绝非法的 `sdt_enabled`/`sdt_pack_path` 类型，单 Run 自定义字体样式保留，降采样区域保留 `table_index`。
- **第四轮复核**：HTML 标签判定按完整 CommonMark 标签语法校验，修复 `x<y $$z$$ >w` / `a<b <p>丙</p>` 无空格字母比较式仍误吞公式或段落标记；Markdown 表格要求分隔行含 `|` 且表头与分隔行列数一致，数据行多余单元格按表头截断；`font_size < 1` 在校验阶段拒绝；`id=1` 打印体在自定义 roles 漏列时于 mixed/grid/region 一致生效；GUI 用段内 U+2028 保留多行代码块/硬换行段落往返，不再被 Qt 拆成多个 Paragraph；`Paragraph.plain_text()` 对空 runs 回退 `text`。
- **第五轮复核**：Markdown 修复强调标记误删字面量/转义、行内代码首尾空格与尾部反斜杠被裁切或误触发硬换行、未闭合 `$$` 吞正文、多行注释泄漏、表格内公式与含 `]` 的代码 link、独立 `<noindent>` 失效，并消除未匹配 `<`/`[` 的二次复杂度扫描；引擎修复段落路径前导空行/紧行距丢后续行、打印区域多 Run 颜色统一化、区域显式样式被角色继承反向覆盖、角色 0 单 Run 忽略自定义样式与打印隔离；GUI 保留 Run 颜色、扩大 sigma/miswrite_rate 控件范围、同步缩放多页预览底图与角色间距/σ、避免微小区域字号取整为 0；模型/CLI 拒绝角色负间距、非有限数值与畸形嵌套预设，CLI 空 Markdown/缺失预设或 DOCX 干净报错且 `--save-preset` 延后到成功生成后。
- **第六轮复核**：段落/mixed 改逐行局部画布，修复 Above 小字/紧行距/重写跨行重叠时的行带错配与丢行；角色 word_spacing 在主文档单 Run/混排与区域分层生效，区域 σ 按字号缩放；区域扰动按整页裁剪，越出区域框的墨迹不再丢失；主文字 ink 种子固定为 `main`，空/他页区域不再改变首页纹理；`region.page > 2000` 与仅 `background_pages` 的底图校验修正。Markdown 支持嵌套强调闭合、链接 title 引号内括号、引用式/折叠式/快捷引用链接与图片、续行缩进与引用 lazy continuation、表格代码 `\\|`、真实 alt 属性、含撇号自动链接与超长列表标记回退，并消除嵌套强调/前导括号的二次扫描。GUI 按本次 worker 判断失败提示、翻页取消/拒绝跨页区域调整、提高 theta/sigma/miswrite/ink/grid 控件精度、角色编辑保留隐藏字段、坏角色预设原子拒绝并完整校验 run/path/text 类型；CLI 空 DOCX 不回退并受控处理自动背景副作用；SDT 极端 float32 轨迹溢出和重采样死循环防护。
- **第七轮独立 Review 加固**：旧文本预设导出对整数列写回整数、兼容整数值浮点读回，含小数 sigma 时明确拒绝并提示改存 JSON，修复 GUI 保存旧格式后无法载回；首启三个 σ 控件显示并采集模型默认 2，保留基线实际默认扰动。Markdown 修复段中引用定义整行被吞、公式源码 `\,`/`\{`/`\!`/`\_`/`\%`/`\\` 等反斜杠被反转义、ragged 列表项被误判嵌套；未闭合 `](` 目标括号扫描线性化，极深嵌套改为可读解析错误。格子预览与导出改为逐页惰性栅格化，预览仅渲染首页；CLI 覆盖成不同背景时作废旧 `grid`，`detect_grid` 不再把损坏图片吞成“没有格子”，GUI 显示真实失败原因，SDT 坏包在 CLI 返回参数错误码 2。验收记录修正旧路径兼容措辞并注明新窗口默认值与修复性像素差异。
- **第二轮独立复审后加固**：修复历史预设 `楷书 红作文纸.json` 的负上边距并测试全部自带预设可载入校验；验收记录旧预设数字修正为 10 个有效旧预设。Markdown 链接解析为每段预计算方括号与引号感知圆括号配对，并在引号内回退扫描使用共享预算，消除 `[a](`、`![a](`、带引用定义的未闭合 `[a` 等二次扫描卡顿，保持嵌套/转义/代码/title 等链接语义。阶梯式列表的 4 空格缩进改为当前项 lazy continuation、5 空格才成为子项，有序/无序均对齐 Rust；Setext `===` 后的引用定义恢复注册，表格后紧跟定义按 Rust 保留为可见数据行。
- **第三轮独立复审后加固**：修复链接预扫描把注释、公式、自动链接或行内 HTML 标签属性里的落单反引号误当代码跨度，导致同段后续链接/图片保留原始 Markdown 的回归；方括号配对改用按主循环规则遮罩的等长视图，URL 圆括号配对保持原始文本。行首单行 HTML 注释现在只隐藏注释本身并保留同行尾随正文，纯注释行与多行注释块不变；新增对应定向回归。验收记录收紧上一轮随机差分结论的适用范围并补记本轮测试结果。
- **右栏参数面板不再横向裁切**：`QDoubleSpinBox` 默认按范围最大值全部位数计算最小宽度，排版参数与格子对齐的数值框曾把滚动内容撑到约 650px，超过 400px 右栏后右侧扰动 σ、坐标与行步进输入框被裁掉。现仅对这两组的数值框启用水平可收缩策略并让值输入列共同拉伸，正常窗口（含最小 960×640）下内容最小宽度 359px、完整落在 390px 视口内且无横向滚动条；其余分组（含墨迹四项）保持原自然宽度，避免误压缩。右栏改为按需横向滚动，异常 DPI/字体放大时也不会永久藏住控件；新增全部分组展开的布局回归。
- **预设分组置顶并默认展开**：右栏分组顺序调整为「预设 / 文本内容 / 文字区域 / 笔迹角色 / 导入素材 / 笔迹仿真与版式」，高频的预设下拉与载入/保存按钮进入右栏后即可直接操作。旧版把预设默认折叠在底部；通过一次性的 `panel/layout_version=2` 迁移忽略旧的 preset 折叠记录，其它分组偏好保留，用户此后主动折叠仍正常记忆。
- **勾选启用格子对齐时自动识别背景**：首次启用（或换背景后重新启用、当前几何为空/无效）直接调用同一套 `detect_grid` 并回填格距，无需再点“按背景识别格子”；已有合法手调或预设格距保持不变，`apply_params` 回填预设期间不会触发识别覆盖。自动路径成功只更新状态行，失败也仅在组内提示手填、不弹模态框；手动识别按钮的失败/低置信度提示保持不变。

### Docs

- 新增 `docs/2026-12-17-rust-063-sync-acceptance.md`（Phase 1–5 验收、SDT 许可审计、性能记录）与 `docs/2026-12-17-pr4-triage.md`（PR #4 按需分件结论）；README 更新格子/Markdown/SDT/墨迹说明、CLI 与预设兼容性。
- **便携 zip 集成 SDT 轨迹包（按负责人要求）**：将 Rust v0.6.3 参考仓库的 `assets/sdt_trajectories.zip`（6763 个字形轨迹，5,896,642 字节）纳入本仓库 `assets/`，`build.ps1` 与 GitHub Actions 便携包均复制到解压后的 `assets/`。SDT 路径为空时自动解析并使用该内置包；便携包 GUI 默认显示实际路径，预设保存为相对路径 `assets/sdt_trajectories.zip`，解压到新目录仍可用。单文件 exe 不内嵌轨迹数据，未携带 `assets/` 时保留明确报错并允许选择自定义包。

## [0.5.1] - 2026-10-29

### Fixed

- **修复表格单元格的手写文字整体上移、压住单元格上边框**：单元格区域纵向此前按 pdfium 的 loose 包围盒生成，而 loose 框是「行高」（约 58px，字形仅约 33px）；渲染引擎从区域顶部起笔，于是手写落点比原印刷文字高十余像素、直接压在表格线上（真实 docx 实测）。现命中格纵向改以字形**紧包围盒**为基准（与擦字口径一致），手写回到原文字位置。
- **修复单字格出现「印刷字 + 手写字」双影**：单字格不参与字符流匹配（防跨页误匹配的既定规则），此前只生成区域、不擦除，底图残留的印刷字会与手写字重叠。现对带推断（未定位）的单元格按「字形中心落在单元格矩形内」逐字擦除，表格线照旧保留。
- 测试新增：区域纵向贴合紧包围盒（loose 与 tight 不同时的落点）、未定位格擦除自身印刷字形。

## [0.5.0] - 2026-10-29

对齐 Rust 版 0.5.0（`handwrite-sim` 0.4.3 → 0.5.0）：新增 **Word 表格识别导入** 与
**右侧操作栏重排**，并同步两个导入链路的修复。

### Added

- **Word 表格识别导入**：导入 `.docx` 底图时自动解析文档表格结构——表格线保留在底图，每个单元格文字提取为可编辑手写区域。
  - 支持跨列（`w:gridSpan`）与纵向合并（`w:vMerge`，续行格占位不出区域，未声明跨列时从上方覆盖格继承）；空单元格由「行带 × 列带」交集推算矩形；嵌套表格与文本框内容不泄漏进外层格。
  - 单元格高亮色映射笔迹角色（与表外高亮共用同一角色池）；无高亮时饱和彩色字色回退映射；`{{打印:...}}` 格生成印刷体区域；灰色高亮格整格保留印刷底图（不擦除、不生成区域）。
  - 跨页拆分的表格按页各输出自己的一半：每页只从上次消费位置起在页面字符流中做两指针子序列匹配，整表定位比例严格过半才消费，分割中的表钳制流游标（假段落匹配防护）。
  - 区域列表单元格带 `表N·` 前缀；区域对话框新增「此字体应用到整张表格」批量应用字体与字号；区域字体选择对**手写体**同样开放（不再限打印体）。
  - 已知限制：整行均为单字格的表格行（如序号行「一 / 二 / 三」）保持印刷底图（单字格不参与定位匹配以防跨页误匹配），其余行不受影响。
- **右侧操作栏重排（阶段分组 + 折叠）**：右栏按使用阶段分 6 组折叠——文本内容 / 文字区域 / 笔迹角色 / 导入素材 / 笔迹仿真与版式 / 预设；组头带箭头与计数（`文字区域（3）`、`笔迹角色（4）`），折叠状态写入 `QSettings` 记忆；四个「导入文件」入口（Word 正文 `.docx` / PDF·Word 打印底图 / 背景图片 / 字体）统一收进「导入素材」组并配语义说明。纯布局调整，功能与数据流不变。

### Changed

- **主题切换移入底部状态栏**：新增状态栏（左侧 `v{版本} · 关于与更新`、中间运行状态、右侧主题按钮），移除参数面板标题行的「ℹ️ 关于」与主题控件；主题支持「跟随系统 / 浅色 / 深色」三态轮转并持久化（`QSettings`）。
- **「选区角色」标记条按需显示**：编辑器无选区时整条隐藏，有选区才出现，避免无效点击。
- 折叠组启用时**不销毁**内容控件（编辑器焦点/选区、区域列表悬浮态、角色卡内部展开态均保活）。

### Fixed

- **修复「已安装 LibreOffice，导入 DOCX 底图仍提示需要安装」**：Windows 版 LibreOffice 安装时不会把自己加入 `PATH`，旧逻辑只做 `shutil.which("soffice")`，因此必然误判为未安装。现按 **PATH → 平台常见安装目录（Windows 两处 / macOS / Linux 包管理器）→ Windows 注册表 `LibreOffice\UNO\InstallPath`** 三级探测（与 Rust 版 `find_soffice` 对齐并补注册表）；无头转换使用独立临时用户配置目录（`-env:UserInstallation`），用户开着 LibreOffice 界面时也能稳定转换、不会把任务转交给 GUI 实例弹窗；仍找不到时错误信息列出「已检查的位置」与三条可执行解决办法。
- **修复「识别高亮填空」把跨行完整句子切成上下两个文字区域**：句子从行中间开始高亮、在下一行行首附近结束时，两行高亮条纹水平投影零重叠，原有 40% 重叠合并规则判为两块。现按换行签名（上行条纹是行尾、下行条纹是行首、同色、垂直间隙 ≤1.5×行框高）补合为单个区域；行尾/行首由行内字符占位判定，单趟原始框配对禁止链式吞并，且在表格分流之后进行、表内高亮不参与配对（防误擦表格线）。
- **修复 Word COM 转 PDF 成功结果被误判为失败**：COM 拉起的 Word 在最后一个文档关闭后可能自行退出，`$word.Quit()` 抛 RPC 0x800706BE，且 `powershell -Command` 下异常被捕获后退出码仍会变 1，覆盖成功转换。现收尾 Quit 容错（`try/catch`），并以 PDF 文件存在性显式决定退出码，与调用方判定口径一致。
- **修复表格单元格内 `{{...}}` 标签产生重复区域**：标签接管判定由「中心落在单元格内」改为「矩形相交」（标签框含 `{{打印:` 前缀等模板字符，比正文包围盒更宽，中心可能落在矩形外）；被接管的标签仍擦除标签框（单元格路径只擦除命中的正文汉字，模板字符会残留底图），但不再生成独立区域。
- **修复高亮/标签擦除误伤表格线**：单元格路径改为按字符包围盒逐字擦白（glyph 级），并让表内高亮框不整框擦白，表格线得以保留。
- **修复真实文档的表格线被擦成缺口**（LibreOffice/Word 渲染实测）：
  1. **字符擦除改纵向用紧包围盒**：pdfium 的 loose 包围盒高度是「行高」，`Table Grid` 这类行高≈行距的表格中，loose 框上下各压住一条边框，按 loose 擦会把整行边框擦出缺口；现纵向取字形紧包围盒（横向仍用 loose 前进宽度），字形照常擦净、边框完整保留。
  2. **标签擦除框对异常字体矩阵免疫**：`{{打印:...}}` 中的 `{ } :` 在 Word/LibreOffice 导出的 PDF 里字号可达 221pt、loose 框纵向跨整张表格，按 loose 擦标签会一次抹掉该列四条表格线；现纵向取紧包围盒并按中位数 2 倍剔除离群字形，标签的 `TextRegion` 高度也随之回到行高。`ExtractedChar` 新增 `tight_min_y/tight_max_y`（旧构造方式默认 0 → 自动回退 loose，向后兼容）。

## [0.4.4] - 2026-09-04

### Fixed

- **便携版自动更新重试与真·无窗口执行（修复独占锁未释放导致更新未覆盖及终端弹窗）**：
  1. **文件锁重试循环**：批处理引入 `:copyloop` 重试循环（最多 20 次，每次 500ms），等待旧版进程完全退出释放 Windows 内核文件独占锁后再覆盖，彻底解决单次复制卡锁失败；
  2. **彻底解决黑框终端弹窗**：改用 Windows 原生 GUI 子系统的 `WScript.Shell.Run`（`0` 隐藏模式）拉起批处理，避免底层 `CREATE_NO_WINDOW` 与 `DETACHED_PROCESS` 互斥触发控制台窗口；
  3. **退出即刻释放锁**：调用更新脚本后主进程立即强制退出，加速释放 `.exe` 文件句柄。

## [0.4.3] - 2026-09-04

### Fixed

- **版本检查多级容灾降级（彻底解决 GitHub API 403 限流与连接失败）**：
  GitHub REST API 对未鉴权 IP 有 60 次/小时频次限制，开发测试或共享代理出口 IP
  极易触发 `HTTP 403: rate limit exceeded` 导致检查更新报无法连接。现对齐 Rust 版引入多级容灾：
  1. 优先查询 GitHub REST API；
  2. API 受限或网络超时时，自动无缝降级至 GitHub Releases Atom 订阅源 + expanded_assets 资产页（走 github.com 网页域，免 API 频次限制）；
  3. 仍失败时通过网页 302 重定向探测最新 Tag；
  同时优化关于窗口状态文案，并新增单元测试锁定容灾降级逻辑。

## [0.4.2] - 2026-09-04

### Fixed

- **修复打包版检查更新永远失败**（`无法连接至 GitHub Releases API`）：
  `HandWriteSim.spec` 在 Windows 下误删了 `libssl-3-x64.dll` /
  `libcrypto-3-x64.dll`（CPython `_ssl.pyd` 的依赖），导致打包版所有
  `https`（检查更新 / 下载）必然失败。现仅剔除无用的 Qt DLL，保留
  OpenSSL，并新增 `tests/test_build_spec.py` 回归测试锁定。

## [0.4.1] - 2026-09-04

### Fixed

- **修复自动更新完成后弹出 ping 终端窗口**（与 Rust 版同根因）：
  更新批处理的 `ping 127.0.0.1 -n 2` 延时在 Win11 默认终端下会弹新终端窗口
  （CREATE_NO_WINDOW 不继承给孙进程）；改走 `wscript //B //Nologo` +
  `WScript.Sleep` 无窗口延时，新增回归测试锁定。Python 版无覆盖重试，
  原本只闪现一次，修后彻底无感。

## [0.4.0] - 2026-09-04

### Added

- **混排笔迹 / 多角色手写**：TextRun/Role 动态映射、docx 字体字号加粗提取、
  引擎多字体多色流式混排、打印体系统字体下拉、角色面板与划选标记
  （正文划选一键设打印 / 角色 / 清除，Word 高亮自动映射角色）。
- **PDF / DOCX 底图高亮区域自动识别并关联笔迹角色**：高亮色块连通域检测 /
  同色合并 / 整页擦白，`{{...}}`、`【...】` 占位标签扫描，PDF 文本层提取
  框内文字字号行距与缩进，跨页同色映射同一角色。
- **高亮导入确认对话框**：docx 导入可选「全部作为手写 / 打印手写混排」；
  文档底图可选「提取填空框 / 保留完整底图」；「关于」→「使用指南」对话框。
- **单文件升级包**：Release 每平台同步提供便携 zip + 单文件
  （`HandWriteSim-windows-x86_64.exe` 等），应用内自动更新只走单文件、
  下载后覆盖替换重启，无需解压整包。

### Fixed

- 预设空白 / 标题加粗识别 / 打印多字体混排 / 打印扰动。
- 预览降采样丢失加粗与多字体（重建 TextRun 保留样式），docx 字号改按
  文档内比例映射，打印体零扰动零错字。
- 字号校准对齐 Rust 版（全角紧包围盒上限，宁小勿溢）。
- 导入无标记文档时清理残留区域；全手写模式下 `{{tag}}` 不再抢角色。
- UPX 排除压不了的 DLL（CPython 3.14 的 `python3.dll`），消除构建 traceback。

### Docs

- 双版 README 对齐：Python 补高亮填空教程，Rust 补占位标签 / 划选操作 /
  Word 直导依赖说明，统一错字与导出措辞；Release 说明改用直接下载链接模板。

## [0.3.1] - 2026-08-24

- 新增关于对话框、Rust 重构版推荐与便携版自动更新功能。
- 修复渲染崩溃、CLI 预设覆盖与深色模式深度适配。
