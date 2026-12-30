# PR #4 落地差距盘点与收尾

> 盘点日期：2026-12-30
> 盘点对象：`bamboostrip/Handwriting-simulator#4`，head `b005607`（base `6f7263d`，状态仍为 Open）
> 对照基线：`main` @ `c608398`（merge-base 之后 34 个提交）
> 方法：按 PR 自述的 7 组功能 + 自述未提及的文件逐项在 main 中找等价实现并给出 文件:行号 证据；分流明确拒绝的项另行核对 main 未偷偷带入。
> 处置原则不变：**PR #4 不合并、不整包 cherry-pick**；本文只记录剩余差距与本轮收尾。

## 一页结论

PR #4 的 7 组功能在 main 上**已基本落地**，且 2026-12-17 分流列出的 P0 / P1 / P3 阻塞项在 main 中均已修复并有测试：

| 分流项 | main 落地提交 | 阻塞项修复证据（审计所引行号） |
| --- | --- | --- |
| 背景与底图窗口 / 页面模板 / 多选 / 拖拽排序 | c267e76、38b488d、e999d20 | 请求代际 token `_doc_token` + `_abandon_doc_worker`（background_dialog.py:1377-1446）；线程由模块级 `_ACTIVE_WORKERS` 持有到 `finished` |
| 手动框选 / 逐框分色 / 基线贴底 | 5dcc1b8、64f5b94、e72d87c | 手动框应用时 `kept = 非手动区域 + new_regions`（main_window.py:961-966）；换背景 / 模板页序变化统一 `_set_page_top_margins(None)`（:1448-1456、1525-1527） |
| 格子识别 / 校准排版 / 生成区域 / 逐页上边距 | 9da2861、a9d3c3e | 用 `GridLayout` + `detect_grid`（Pillow / NumPy / SciPy）重做，无第二套 `fixed_advance` |
| PDF 矢量叠加 / DPI 传递 | 6a5837f、60b3031、1251bd3 | `_page_matrix` 处理 CropBox + `/Rotate`、`_unique_xobject_name` 避冲突、alpha 直接来自引擎 `InkLayer` |
| 抗锯齿 | 5309266、fba0d7c、c608398 | 按 `ink.py` uint8 契约重做 |
| 证书信任 / macOS 日志 / 主题 / HiDPI | e999d20、6e11c30、1ad3eff、1251bd3 | 钥匙串全量信任方案明确拒绝（net.py:16-19） |
| 高亮误擦 logo / 校徽 | 85ac125 | 亮度 120 + 文字覆盖 / 行带形状 + 残留清理限定邻域；**填充率一层当时未搬（见 G1）** |

🚫 分流拒绝项核对：OpenCV、`fixed_advance`、钥匙串全量信任、`ink_layer` 差值反推 / MediaBox 铺满 / 资源名覆盖、横线纸识别——main 全树均无。

## 真实差距清单与处置

| # | 差距 | 盘点 | 处置 |
| --- | --- | --- | --- |
| G1 | `_detect_highlight_boxes_raw` 无填充率过滤；无文本层的图片型 / 扫描 PDF（`text_boxes=[]`）只靠宽高比兜底，挡不住宽扁镂空图形（横幅 logo、带框线装饰条） | ❌ | **本轮落地**。只对「未盖住文字」的框过滤——PR #4 对所有框一刀切 ≥0.55 会误杀 #6 加的密集文字护栏（填充率 0.49）；生产链路传 `HIGHLIGHT_MIN_FILL_RATIO = 0.55`。密度按「有高亮像素的行」计，合并多行高亮不因行间留白被误拒；用例接入生产常量与接线。+7 用例 |
| G5 | 参数字段在 cli.py / ui.py / main_window 三处手写（PR #4 `param_spec.py`） | ❌ | **本轮落地**。20 个 CLI flag + 13 个数值字段 GUI 绑定走 `param_spec.py`；含联动字段保留手写；`--help` 逐字节不变；不含 `fixed_advance`；`ParamField` 校验收紧。+26 用例 |
| G6 | 预览框选命中 / 缩放算法内嵌 ui.py，无纯算法单测（PR #4 `geometry.py`） | ❌ | **本轮落地**。抽到 `gui/geometry.py`（纯 Python、无 Qt），与旧 QRect 算法逐位一致对照。+29 用例 |
| G8 | `.gitignore` 缺 `.workbuddy/` | ❌ | **本轮落地**（连同 `.workbuddy-ai/`） |
| G2 | `detect_grid` 无可调参数（PR #4 `GridParams`） | ❌ | **暂缓**：与「识别不了就明确拒绝、绝不强行套用」的设计相悖；等真实识别失败样例积累后再决定是否开高级面板 |
| G3 | 文档页缩略图无识别线叠加预览 | 🟡 | **暂缓**：main 已把识别移到主窗口「格子对齐」组，手动框选画布可叠加格线；是否在对话框缩略图上叠加待 UX 需求 |
| G4 | 缩略图加载走完整高亮 / 表格分析（PR #4 `render_pages()` 纯栅格化快速路径） | ❌ | **暂缓**：需两阶段缓存一致性设计；有大文档卡顿反馈再做 |
| G7 | 无忙碌光标反馈（PR #4 `gui/cursor.py` BusyCursor） | 不适用 | **不做**：PR #4 的 WaitCursor 崩溃面来自它自己新增的 `setOverrideCursor` 调用，main 没有该风险面；引入反而新增面 |
| G9 | 两份设计文档未入 docs/ | ❌ | **不原样补入**：内容描述的是已被替换的实现（OpenCV、`fixed_advance`、差值 alpha、MediaBox 铺满），会误导 |

## 本轮落地明细

- 测试：main 基线 751 passed / 2 skipped → **813 passed / 2 skipped / 0 failed**（+62：G1 7、G6 29、G5 26）。
- 独立 review：16 条开发者声明全部经独立手段核实（HEAD 版几何算法逐字抽出做 8 万次差分 0 失败；`--help` 33 个 action 逐属性比对 0 差异）；1 条 🟡（填充率算在合并框上导致扫描件多行高亮被误拒）已在提交前修复并补 2 个用例。
- 终审（全新上下文，针对已提交范围）：默认参数与 HEAD 版模块 7800 次随机差分 0 不一致、`min_fill>0` 只做减法；几何用真实 QRect 对照 0 不一致；`--help` 2683 字节完全相同；结论「没有问题可以 push」。补 3 条 🟢：填充率用例接入生产常量与接线（常量置 0 时 4 个用例失败）、去掉 PIL 二次 convert、`ParamField` 校验收紧（含 `flag=None` 拒绝）。
- 修改：`core/doc_render.py`、`gui/ui.py`、`cli.py`、`gui/main_window.py`、`.gitignore`、`CHANGELOG.md`；新建 `gui/geometry.py`、`param_spec.py`、`tests/test_selection_geometry.py`、`tests/test_param_spec.py`。
- 已知保留项（既有问题，非本轮引入，为守零行为变化未动）：`param_spec._read_text_float`（原 `main_window._float_of`）读 `QDoubleSpinBox.text()` 而非 `value()`，非 `.` 小数 locale 下会回退默认值；排版组 placeholder「5/48/36/30」与模型默认值本就不一致。建议另开低优先级 issue。
- G1 已知限制：无文本层扫描件中密度不足的合法高亮不再擦除——例如两行高亮的第二行只有一两个字（实测 0.47）、密排文字单行（0.49~0.50）；方向是少擦而非误擦，可用手动框选补救；第 2 行 15% 宽以上（≥0.56）即通过。

## 二次独立核实（同日晚，三个只读子代理分域审计）

目的：不沿用第一轮结论，对 PR #4 全部 57 个文件按 `git diff main pr4-remote` 的 **+ 行**重新逐条核对。main 基线 `8cfb7ff`（813 passed / 2 skipped），PR #4 head 未变（`b005607`）。

| 域 | 结论 |
| --- | --- |
| 小 / 中文件（app / cli / workers / about / updater / paper / net / engine / models / doc_render / spec / pyproject / guide） | + 行全部为已拒绝项（OpenCV、`fixed_advance`、钥匙串）、已重做项（PySide6、协作取消、DPI、`render_pages`）或 main 超集；无新发现 |
| engine_fast / pdf_overlay / param_spec / paper / updater / net / cli | 除已知项外无新发现；PR #4 两处自身缺陷（`_MIN_COVERAGE` 死常量、区域内混排 union 丢颜色）main 已修 |
| background_dialog / main_window | 15 项差异：12 项为 main 有意取舍或低价值 UX；**3 项需处置（N1–N3）** |
| manual_region_dialog / ui / widgets / theme / tests | 控件与方法集完全一致，token 37 键 / QSS 占位符 34 个相同；**2 项小差距（N4–N5）**，A1 同 N1；PR #4 测试语义 main 已覆盖，仅 2 处「已实现、缺测试」（N6） |

### 新发现与处置

| # | 差距 | PR #4 证据 | main 现状 | 处置 |
| --- | --- | --- | --- | --- |
| N1 | 重新应用同一文档模板时丢失手动框选 / 格线生成 / 预览框选区域 | 手动标注存模板页 `manual` 字段，随勾选 / 排序 / 复制走（background_dialog.py:1246-1329） | `_apply_document_request` 无条件 `_regions = 自动区域` 并清空跟踪（main_window.py:1532-1534）；用户画完框再打开窗口点「应用」即全丢 | **已落地（`2bc6644` + 跟进）**：同文档同页序同 mode 原样保留（区域列表整体不动；清空后原样重应用恢复自动区域）；页序 / mode 变化时手动框选**与预览框选**一起按「旧模板页 → 源页 → 新模板页」跟随（取消勾选页丢弃并在模板摘要提示「已移除 N 处框选区域」、复制页各带一份）；格线区域仍随格子基准失效（既有设计）。设计评审与逐条实证见 `2026-12-30-pr4-n1-design-review.md`。遗留：删掉某条自动区域后原样重应用不恢复（对话框「恢复自动识别区域」选项待用户反馈） |
| N2 | 渲染页磁盘清单缓存（`sha1(路径\|mtime\|大小\|dpi)` + `pages.json`，跨会话命中） | background_dialog.py:841-929 | 仅对话框实例内 `_templates` 字典 + 主窗口 `_doc_template`，换文档 / 重启后重渲染 | **暂缓**：main 的 worker 渲染 + 识别一体，缓存需连带持久化 regions 并按识别算法版本失效（否则 G1 这类检测改进会被旧缓存吞掉）；与 G4 同属「有大文档卡顿反馈再做」 |
| N3 | 手动框选允许空文本框（先排版后填字） | background_dialog.py:562、1283 | `ManualRegionDialog` 本身允许空文本，MainWindow 层 `if not text: continue` + 「请至少在其中一个框内填写文字」拒绝（main_window.py:930-933、959-961） | **待产品确认**：预览框选路径已支持空占位区域（指南「不输正文也能先看纯背景」），手动框选拒收不一致；改动约 5 行 |
| N4 | 区域列表项显示「前 12 字预览…」而非仅 `N 字` | main_window.py:718-721 | `:1093` 显示 `{len(text)}字` | 可做（3 行），UX 改进 |
| N5 | 窗口图标 `QIcon(path)` 直接加载多档位 ICO，按 DPR 选档 | ui.py:69 | `icon.addPixmap(QPixmap(path))` 只喂一张（ui.py:486-488） | 可做（1 行），需先确认 ICO 含多档位 |
| N6 | 「已实现、缺测试」：`_page_top_margin` 越界回退单值；`ManualRegionDialog._fit_to_view / _auto_fit` 整页适应 | test_page_top_margin_helper、test_dialog_fits_page_into_view | 行为在，无直接断言 | 可补 2 个用例 |
| N7 | 使用指南未提「笔画抗锯齿 / PDF 叠加保留半透明边缘」 | guide_dialog.py:27 | 功能已实现（README:111 已写） | 文档补一句 |
| — | 可忽略（main 有意取舍或低价值）：背景摘要显示尺寸 + 路径 tooltip、多页列表显示 W×H、350ms 防抖自动加载、空文件 / 零页友好提示、首次打开定位「内置素材」、生成区域前预估数量、对话框内「清除本页标注」按钮、导入分流容忍策略、手动横线行高取识别结果、「背景未就绪」提示、路径框 placeholder、手改上边距后改回校准值自动恢复逐页列表 | | | 不做 |

## 建议后续

1. PR #4 可评论链接本文后关闭（状态：已被 main 按需吸收，剩余项均为有意暂缓 / 拒绝）。
2. G3 / G4 / N2 由用户反馈触发；G2 需先收集识别失败样例。
3. N3 待产品确认；N4 / N5 / N6 / N7 为低成本小改，可随手做；N1 遗留的「恢复自动识别区域」对话框选项按反馈决定。
4. 「已知保留项」两条可开 issue 跟进。
