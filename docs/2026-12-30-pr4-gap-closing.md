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
| G1 | `_detect_highlight_boxes_raw` 无填充率过滤；无文本层的图片型 / 扫描 PDF（`text_boxes=[]`）只靠宽高比兜底，挡不住宽扁镂空图形（横幅 logo、带框线装饰条） | ❌ | **本轮落地**。只对「未盖住文字」的框过滤——PR #4 对所有框一刀切 ≥0.55 会误杀 #6 加的密集文字护栏（填充率 0.49）；生产链路传 `HIGHLIGHT_MIN_FILL_RATIO = 0.55`。密度按「有高亮像素的行」计，合并多行高亮不因行间留白被误拒。+6 用例 |
| G5 | 参数字段在 cli.py / ui.py / main_window 三处手写（PR #4 `param_spec.py`） | ❌ | **本轮落地**。20 个 CLI flag + 13 个数值字段 GUI 绑定走 `param_spec.py`；含联动字段保留手写；`--help` 逐字节不变；不含 `fixed_advance`。+12 用例 |
| G6 | 预览框选命中 / 缩放算法内嵌 ui.py，无纯算法单测（PR #4 `geometry.py`） | ❌ | **本轮落地**。抽到 `gui/geometry.py`（纯 Python、无 Qt），与旧 QRect 算法逐位一致对照。+29 用例 |
| G8 | `.gitignore` 缺 `.workbuddy/` | ❌ | **本轮落地**（连同 `.workbuddy-ai/`） |
| G2 | `detect_grid` 无可调参数（PR #4 `GridParams`） | ❌ | **暂缓**：与「识别不了就明确拒绝、绝不强行套用」的设计相悖；等真实识别失败样例积累后再决定是否开高级面板 |
| G3 | 文档页缩略图无识别线叠加预览 | 🟡 | **暂缓**：main 已把识别移到主窗口「格子对齐」组，手动框选画布可叠加格线；是否在对话框缩略图上叠加待 UX 需求 |
| G4 | 缩略图加载走完整高亮 / 表格分析（PR #4 `render_pages()` 纯栅格化快速路径） | ❌ | **暂缓**：需两阶段缓存一致性设计；有大文档卡顿反馈再做 |
| G7 | 无忙碌光标反馈（PR #4 `gui/cursor.py` BusyCursor） | 不适用 | **不做**：PR #4 的 WaitCursor 崩溃面来自它自己新增的 `setOverrideCursor` 调用，main 没有该风险面；引入反而新增面 |
| G9 | 两份设计文档未入 docs/ | ❌ | **不原样补入**：内容描述的是已被替换的实现（OpenCV、`fixed_advance`、差值 alpha、MediaBox 铺满），会误导 |

## 本轮落地明细

- 测试：main 基线 751 passed / 2 skipped → **798 passed / 2 skipped / 0 failed**（+47：G1 6、G6 29、G5 12）。
- 独立 review：16 条开发者声明全部经独立手段核实（HEAD 版几何算法逐字抽出做 8 万次差分 0 失败；`--help` 33 个 action 逐属性比对 0 差异）；1 条 🟡（填充率算在合并框上导致扫描件多行高亮被误拒）已在提交前修复并补 2 个用例。
- 修改：`core/doc_render.py`、`gui/ui.py`、`cli.py`、`gui/main_window.py`、`.gitignore`、`CHANGELOG.md`；新建 `gui/geometry.py`、`param_spec.py`、`tests/test_selection_geometry.py`、`tests/test_param_spec.py`。
- 已知保留项（既有问题，非本轮引入，为守零行为变化未动）：`main_window._float_of` 读 `QDoubleSpinBox.text()` 而非 `value()`，非 `.` 小数 locale 下会回退默认值；排版组 placeholder「5/48/36/30」与模型默认值本就不一致。建议另开低优先级 issue。
- G1 已知限制：无文本层扫描件中各行宽度参差很大的多行高亮（平均宽度不足最宽行约 65%）仍会被密度过滤拒绝——方向是少擦而非误擦，可用手动框选补救；正常段落（仅末行短）0.65~0.8 通过。

## 建议后续

1. PR #4 可评论链接本文后关闭（状态：已被 main 按需吸收，剩余项均为有意暂缓 / 拒绝）。
2. G3 / G4 由用户反馈触发；G2 需先收集识别失败样例。
3. 「已知保留项」两条可开 issue 跟进。
