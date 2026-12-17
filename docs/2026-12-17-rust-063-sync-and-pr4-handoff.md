# Rust 0.6.3 功能同步与 PR #4 按需整合：开发交接

> 日期：2026-12-17
> 目标仓库：`bamboostrip/Handwriting-simulator`（Python / PyQt6）
> Python 基线：`main` @ `6f7263d`（v0.5.1）
> Rust 参考：`bamboostrip/Handwriting-sim-rs` @ `a6cefa7`（v0.6.3）
> 外围 PR：[bamboostrip/Handwriting-simulator#4](https://github.com/bamboostrip/Handwriting-simulator/pull/4) @ `b005607`，保持 Open，不合并

## 0. 先看结论

1. **先同步 Rust，再评估 PR #4；不要先合并 PR。** PR #4 有想法、也有可用素材，但它不是 Rust 同步的替代品；当前 57 个文件、+9313/-1624 的体量混入了太多主题，并且存在已确认的缺陷。
2. **格子对齐是最高优先级，也是决定 PR #4 去留的前置项。** 只实现 Rust 的 `GridLayout` + 专门的格子排版，不引入 PR 的 `fixed_advance` 作为第二套方案。
3. **PR #4 只做“按需取材”。** 拆分后的小 PR 才进入 review；格子相关部分等 Phase 1 完成后再对照新模型评估。背景窗口、手动框选、PDF 叠加导出等属于独立产品能力，不阻塞 Rust 同步。
4. **本轮建议范围 = Rust v0.6.3 的主要增量：** 格子对齐/识别、Markdown 导入、SDT 轨迹渲染（实验）、墨迹级后处理（实验）、多页预览底图复用。v0.6.0–v0.6.2 的公式、符号图形、预览缩放/引导、MCP/CLI 等列为后续独立工作流，不作为本轮 PR #4 评估的阻塞项（见 §3 的优先级说明）。
5. **硬约束：** 老预设、老调用、默认关闭的实验功能保持原行为；不因同步功能顺手引入 OpenCV 或重构主题/网络层；每个能力都要有可复跑测试和默认关闭的回归证明。

## 1. 背景与决策

Python v0.5.1 已对齐 Rust v0.5.0 的表格识别导入和右栏重排。此后 Rust 继续演进到 v0.6.3，加入格子对齐、Markdown 导入、SDT 轨迹渲染、墨迹级后处理等能力；Python 尚未同步这些变化。

同时，社区 PR #4 提交了一套 Python 端的“模板工作流”：统一背景/底图窗口、格线识别与校准、手动框选、PDF 矢量叠加导出、抗锯齿及一些附带修复。它与 Rust 的格子工作**目标部分重合，但不是同一套设计**：

- Rust 有真正的 `HandwritingParams.grid: Option<GridLayout>` 和专门的 `layout_grid_text` / `layout_grid_paragraphs_styled`，按行列落格，覆盖纯文本与段落正文，并处理收尾标点、CRLF、非等距拒绝、漏线恢复、边界裁剪等。
- PR #4 只在原有流式排版上加 `fixed_advance` 固定水平步进，仍受首行缩进、居中/右对齐和字/行距随机扰动影响；检测算法也放宽到 ±25%，没有补漏线和最小二乘校验。

如果先合 PR，后面同步 Rust 时 Python 会同时存在两套格子语义，并同时修改引擎、模型、预设和界面，维护成本反而更高。因此负责人决定：**先把 Rust 能力同步好，再基于同步后的代码按需评估、拆分合并 PR #4 中有价值的部分。**

## 2. 参考基线与材料

| 项目 | 位置 / 提交 | 用途 |
| --- | --- | --- |
| Python 基线 | `main` @ `6f7263d`（v0.5.1） | 开发分支起点、回归基线 |
| Rust 参考 | `master` @ `a6cefa7`（tag `v0.6.3`） | 行为与数据结构的参考实现 |
| Rust 格子核心 | `crates/core/src/core/grid.rs`；提交 `748c700`、`762903f`、`5c42953`、`21096a4` | Phase 1 主要参考 |
| Rust 格子测试 | `crates/core/tests/grid_engine.rs`、`grid_detect_background.rs` | 真实稿纸与像素级落格验收参考 |
| PR #4 | head `b005607`，base `6f7263d` | 只读参考；不 cherry-pick 整包 |
| 本机 Rust 检出（可选） | `D:\AllCode\rust\handwrite-sim` | 阅读/运行参考实现；以提交号和 GitHub 链接为准 |

参考仓库：<https://github.com/bamboostrip/Handwriting-sim-rs>（v0.6.3 发布说明：<https://github.com/bamboostrip/Handwriting-sim-rs/releases/tag/v0.6.3>）。

## 3. 同步范围与优先级

| 优先级 | 能力 | 来源 | Python v0.5.1 现状 | 本计划 |
| --- | --- | --- | --- | --- |
| **P0** | 格子对齐 + 背景格子识别 | Rust v0.6.3；`grid.rs`、`engine.rs`、`layout.rs`、`models.rs` | 无格子模型；普通流式/段落排版 | **Phase 1，必须完成** |
| P1 | Markdown 导入 | Rust `markdown_io`；v0.6.3 | 支持 docx 正文，不支持 Markdown | Phase 2，推荐本轮完成 |
| P1 | SDT 笔迹轨迹（实验） | Rust v0.6.3；`sdt_enabled`、`sdt_pack_path` | 无 | Phase 3，默认关闭 |
| P1 | 墨迹级后处理（实验） | Rust v0.6.3；`ink` | 无；当前掩码以二值绘制为主 | Phase 4，依赖 alpha/覆盖率渲染层，默认关闭 |
| P1 | 多页预览复用底图 | Rust `c332cf0` | 引擎每页重新取底图/缩放 | Phase 5，可作为独立小项穿插 |
| 后续 | LaTeX/OMML 公式、符号图形、预览缩放/引导、MCP/Agent 等 | Rust v0.6.0–v0.6.2 | 未对齐 | **后续独立排期，本轮不阻塞** |

说明：

- “P1 推荐本轮完成”是工程建议；如果人力有限，必须先交付 P0，再依次做 §10 的里程碑。不要为了赶 PR #4 评估而压缩 Phase 1 的验收。
- 后续项中的公式能力会改变 Markdown 公式处理方式，因此 Phase 2 先保留公式源码并明确列为限制，不要求本轮实现公式排版。
- 本计划只同步用户可见行为与 Python 对应实现，不包含 Rust 仓库的 Tauri/前端/构建配置。

## 4. Phase 1：格子对齐与格子识别（P0，最先做）

### 4.1 参考与目标文件

主要参考：[Rust grid.rs](https://github.com/bamboostrip/Handwriting-sim-rs/blob/a6cefa7/crates/core/src/core/grid.rs)、[Rust engine.rs 入口](https://github.com/bamboostrip/Handwriting-sim-rs/blob/a6cefa7/crates/core/src/core/engine.rs#L888-L978)、[Rust 真实稿纸测试](https://github.com/bamboostrip/Handwriting-sim-rs/blob/a6cefa7/crates/core/tests/grid_detect_background.rs)。

Python 建议改动范围（最终文件名可调整，但职责必须清晰）：

- 新增 `src/handwritesim/core/grid.py`：`GridLayout`、`GridDetection`、`detect_grid()`、格子排版共用的度量/校验工具。
- `src/handwritesim/core/models.py`：`HandwritingParams.grid`、校验、预设序列化。
- `src/handwritesim/core/engine_fast.py`：纯文本、段落（plain/mixed/runs）的格子排版入口；预览降采样参数缩放。
- `src/handwritesim/gui/main_window.py`、`gui/ui.py`：格子对齐控件、“按背景识别格子”按钮、参数写入/回收、换背景作废旧格子。
- 可选但建议：`src/handwritesim/cli.py` 增加与 Rust 对齐的 `detect-grid --background <纸张>` 识别入口；输出格式实现前先定契约。
- 测试：新增 `tests/test_grid.py`、`tests/test_grid_detect.py`（或等价命名）；扩展 `tests/test_presets.py`、`tests/test_engine_fast.py`、相关 GUI 测试。

**不要新增或暴露 `fixed_advance` 字段。** 格子路径只使用 `grid` 对象。PR #4 的 `fixed_advance` 只作为反面样例，不进入模型、预设或 UI。

### 4.2 数据模型契约（建议）

```python
@dataclass
class GridLayout:
    x0: float = 0.0        # 第 1 格左边界（背景原始像素）
    y0: float = 0.0        # 第 1 行格子顶边
    cell_w: float = 0.0    # 格宽 = 横向步进
    row_step: float = 0.0  # 行步进（相邻行格子顶边距离，含行间空隙）
    cell_h: float = 0.0    # 格子高（用于字形垂直居中；0 = 与 row_step 相同）
    cols: int = 0          # 0 = 按画布宽度自动推算
    rows: int = 0          # 0 = 按画布高度自动推算
    center: bool = True    # 字形居中；False 时贴格子左边界落笔

@dataclass
class GridDetection:
    grid: GridLayout
    vertical_lines: int
    horizontal_lines: int
    confidence: float
    image_size: tuple[int, int]
```

落地前需和现有风格核对字段类型（像素坐标统一以背景原图坐标为准），但语义必须与 Rust 对齐：

- `HandwritingParams.grid: GridLayout | None = None`。
- 旧预设无 `grid` 时按 `None` 处理，行为与当前逐字节/逐像素一致（至少保持输出一致）；预设保存/载入可往返。
- 非法值不可静默变成可用值：检查有限值、`x0/y0 >= 0`、`cell_h >= 0`、`cell_w > 1`、`row_step/cell_h` 至少一个 >1、`cols/rows <= 500` 等，与 Rust `GridLayout::is_valid` 同口径。
- 坐标单位是底图原始像素；预览降采样时所有几何值按比例缩放（保留浮点，不做整数截断），导出使用原始值。

### 4.3 排版行为（必须与 Rust 对齐）

实现独立的格子排版路径，而不是在旧排版里改步进：

1. 第 k 个字符落在第 k 格：第 `(row, col)` 格左上角为 `(x0 + col*cell_w, y0 + row*row_step)`；按 `cols/rows` 换行、分页，而不是按像素宽度估算。
2. `center=True` 时按当前字形的实际尺寸（考虑字号扰动后的字号）在格内横向/纵向居中；`center=False` 时贴格子左边界落笔。行高固定由 `row_step/cell_h` 控制，不受 `line_spacing/word_spacing` 或页边距影响。
3. **字号扰动、写错字、笔画扰动保留**（与 Rust 一致）；**字距、行距扰动不参与格子模式**。不要重新引入 `word_spacing_sigma`、`line_spacing_sigma` 对格位的漂移。
4. 纯文本与段落（含 `runs` 混排、导入的 docx/Markdown 正文）都走格子路径：
   - 每段另起一行；上一段刚好满行时不再额外空一行；
   - 保留各 run 的角色字体、字号、颜色、打印体等样式；
   - 段落对齐、首行缩进不参与（格位优先）；打印体仍保持零扰动/零错字语义；
   - 文本区域内部的独立排版不继承主文档 `grid`，除非另立需求；Rust 当前格子能力针对主正文/段落。
5. 收尾标点挤格：行满时 `，。、；：！？）》」』】”’…—·` 等收尾标点挤进本行最后一格右半，一格最多挤一个；连续第二个收尾标点仍另起一行。`end_chars` 与固定常用集合取并集（参照 Rust `is_closing_punct`）。
6. 写错字的“后文重写”模式：正字占下一格；跨行/跨页时按格子语义推进，不得把原格或下一行首格挤掉。
7. 换行与边界：CRLF 的 `\r` 不占格；正在满行时紧跟的 `\n` 只结束当前行，不额外跳一行；`cols/rows` 自动或显式值都要按画布实际可容纳范围裁剪；**不能出现字符已被消费但没有可绘制的格位**；本页写不下时溢出到下一页第一格。
8. 公式：Python 当前未同步公式排版，`$...$` 先按普通字符占格（与 Rust 格子模式语义一致）；后续接入公式后也不得在格子模式里把公式拆进多格。
9. 预览与导出：同一 seed、同一归一化参数下，预览降采样与全分辨率导出的落格结果一致；特别测试固定步进/格宽在非整数缩放下不得取整丢失（PR #4 的 `int` 截断是反例）。`handright` 可选后端不要求支持；遇到不支持的格子参数要明确报错/提示，不能静默回退错排。

### 4.4 背景格子识别

按 Rust `detect_grid` 的逻辑移植，使用 Python 现有 Pillow/numpy/scipy 实现，**不因本功能引入 OpenCV**：

- 大图先等比缩到工作宽度上限（Rust 为 1100px；保留独立 x/y 缩放比），降低全尺寸扫描成本。
- 灰度化后按“明显暗于纸面的像素”（Rust 亮度阈值约 205）统计每列/每行的线条得分，选局部极大并合并粗线为线心；横/纵投影阈值分别按页宽/页高的约 25%，且至少 2 分（以 Rust 实际常量为准）。
- 线心序列用 `regular_run` 按步进对齐，支持漏线按序号补回；纵向/横向分别做最小二乘直线拟合，残差超过 `max(step*0.08, 1.5)`（缩略图坐标）则判定识别失败。不要退回 PR 的“相邻间距在中位数 ±25% 内即可”。
- 用横带内竖线贯穿情况判断格子行（`band_is_cell` 思路），同时处理纯方格纸；明确拒绝只有横线的信纸；裁剪到画布内的完整格行/列；拟合截距为负时夹回 0，避免识别成功后参数校验失败。
- 输出 `GridLayout` + 线数 + 置信度 + 原图尺寸；置信度只作 UI 提示，不替代校验。
- 内置真实背景回归：`backgrounds/红作文格子.webp`、`红作文 格子.webp` 应识别出稳定的格宽/格高/行步进/20 列/20 行（参考 Rust 测试期望值，允许合理像素误差）；`backgrounds/作文 格子.webp`（横线不等距）与 `实线信纸.webp` 必须是 None/失败，不得给可用布局。至少再补合成漏线、满版贴边、边界裁剪、非等距拒绝 4 类单测。

### 4.5 GUI / 预设 / 交互

- 在版式/参数区新增“格子对齐”组（或现有六组中合适的一组）：开关、起点 x/y、格宽、行高、行步进、列数、行数、居中开关；数值含义与原图坐标要在 tooltip 说明。不要只提供“等距落格”勾选框。
- “按背景识别格子”按钮：根据当前背景调用检测；成功则写入控件并显示格宽/格高/行列/置信度；置信度低或失败时提示用户手填，不报错崩溃。
- 换背景/换预设/手动改相关参数时，旧 `grid` 结果必须失效或重新校验，不能把旧格距套到新纸上。
- 预设系统保存/载入 `grid`；旧预设保持 `None`。CLI 若本轮加 `detect-grid`，把结果以可读文本或 JSON 输出，不改变现有渲染 CLI 行为。
- 输入校验错误要在界面/CLI 给出可操作提示；不要让非法 `grid` 进入渲染线程。

### 4.6 Phase 1 完成标准（Definition of Done）

- [ ] 像素级测试证明：纯文本、普通段落、带 runs 的段落、分页溢出、CRLF、满行标点、后文重写都能按行列落格。
- [ ] 真实内置稿纸识别回归通过；Rust 已拒绝的不等距稿纸在 Python 同样被拒绝；无 OpenCV 依赖。
- [ ] 旧预设/无 `grid` 的路径回归通过；默认行为不变。
- [ ] GUI 控件、预设往返、换背景失效、预览缩放一致性的测试通过。
- [ ] `pytest -q` 全量通过；文档、CHANGELOG 和用户可见说明更新。

## 5. Phase 2：Markdown 导入

参考 Rust v0.6.3 的 `markdown_io`（提交 `ce37f35`、`024ff29`、`c47bf74`）及其测试；目标是把 Markdown 解析成 Python 现有的 `Paragraph` / `TextRun` IR，复用排版、编辑器和导出链路，不做独立渲染器。

交付内容：

- 新增 `src/handwritesim/core/markdown_io.py`：解析 Markdown → `Paragraph` 列表 + warnings（如有）；必要的头部/字号/粗体/对齐/首行缩进尽量映射到现有 `Paragraph` / `TextRun` 能力，不存在的样式不要伪造。
- 支持范围对齐 Rust：标题、正文段落、引用、有序/无序/任务列表（含嵌套）、代码块、行内代码、表格（等宽文本近似）、图片占位、分隔线、基础 HTML（`<br>`、`<p>`、`<noindent>`、`<img>`）、行内/块级公式语法识别。
- 代码块、行内代码、HTML 属性、列表前缀等不能误当公式；如本轮不接公式排版，LaTeX 公式保留原文并给出“尚未支持公式渲染”的 warning；同时为代码类 run 保留 `no_math` 语义，后续接公式时直接生效。`<newpage>` 按 Rust 当前限制给出 warning，不做强制分页。
- GUI 在内容区增加“导入 Markdown（.md）”；不是自动探测，必须用户显式选择；覆盖已有正文/区域前按现有导入惯例先确认。CLI 可增加 `import-markdown`（非阻塞项，GUI 为主）。
- 不改变默认空白项目/旧文本行为。测试至少覆盖：各语法结构、公式/代码隔离、HTML/列表/表格、转义字符边界、标题字号与缩进、warnings；将 Rust 测试用例翻译成 Python fixture，不依赖外部网络。

## 6. Phase 3：SDT 轨迹渲染（实验，默认关闭）

参考 Rust `3755d36`、`949fb91`、`cd1b615`、`0c0cba5` 等提交及 `sdt` 相关模块/测试。

- 新增 `HandwritingParams.sdt_enabled: bool = False`、`sdt_pack_path: str = ""`（空 = 内置轨迹包）；预设保存/载入；旧预设缺省关闭。
- 阅读并确认轨迹数据格式/来源/许可证（zip 内 `<码点>.npy`，常用汉字 6763 个）；**许可证或可再分发权不明确时不得把内置包打进 Python 包**，只保留自定义导入能力或阻塞本阶段并上报负责人。Python 打包（PyInstaller/hatch）需把资产纳入并测试。
- 轨迹只替换“手写汉字”的字形栅格化路径：按笔顺折线绘制，带平滑坐标扰动、笔宽变化、起收笔渐细；未覆盖字符、英文数字、公式、打印体（含角色打印体）等按 Rust 规则回退现有字体管线。字宽/行高/分页结果不因 SDT 改变。
- 只在 `sdt_enabled=True` 时生效；关闭时输出与当前一致。多角色手写汉字共用同一 SDT 风格是已知设计，不要擅自为每个角色加载不同轨迹包。
- 测试：数据加载/损坏包拒绝/大小限制、未覆盖字符回退、打印体不回退成轨迹、关闭时回归、预设往返；GUI 开关标“实验”。

## 7. Phase 4：墨迹级后处理（实验，默认关闭）

参考 Rust `3755d36`、`37c65e0`、`a4d1547`、`69dc3d4`。

- 模型增加 `ink: InkParams | None`（或等价结构）：`elasticity`、`density_jitter`、`dry_brush_probability`、`dry_brush_min_opacity`；参数范围与默认值按 Rust 对齐，预设可往返，默认关闭。
- 渲染路径：先按笔画扰动生成 alpha/覆盖率墨迹层，再做弹性形变、按连续墨迹带（行）施加浓淡与低频斑驳的干笔飞白，最后 alpha 混合到背景；打印体区域/角色不参与后处理；关闭时逐像素/逐字节保持旧输出。
- **前置依赖：Python 当前掩码管线需先支持覆盖率（0..255）并统一预览/导出合成。** PR #4 里的覆盖率/alpha 改动可作为实现参考或候选提取件，但不得整包合并：它的 `pdf_overlay.ink_layer` 归一化会二次混合，且 RGB/alpha 语义需要重做。先为引擎内部完成 alpha 层契约与测试，再接入 `ink`。
- 参数/过程要可重复（固定 seed 下一致）、性能可接受；不能改变字宽/行高/分页。测试覆盖关闭时逐像素一致、打印体不变、单行/多行浓淡差异、飞白概率 0/1 边界、预设非法值拒绝。
- 此项不要求同步 PDF 矢量叠加导出；PNG/现有 PDF 导出与预览均从同一 alpha 合成结果生成。

## 8. Phase 5：多页预览底图复用（P1，可独立穿插）

参考 Rust `c332cf0`。Python `_page_background()` 目前每页重新打开/转 RGB/必要时缩放底图，多页文档有重复成本。优化为相同背景/尺寸跨页复用已加载底图；不改变任何渲染像素。验收：同 seed 同参数下逐页 PNG 与优化前逐像素一致；多页（至少 10 页）场景记录内存/耗时；跨不同背景及尺寸不一致时回退原路径。此项可由另一位开发者与 Phase 2/3 并行，避免和 Phase 1 的引擎改动抢同一函数：先提接口/测试，等 Phase 1 落地后 rebase。

## 9. PR #4 的按需评估规则（同步完成后执行）

先重申：**PR #4（`b005607`）不合并、不整包 cherry-pick；作者若拆分出新 PR，先感谢并标记待审，不抢跑合入。** 同步完成后再按下表逐项决定。

| PR #4 部分 | 处置 | 条件 / 说明 |
| --- | --- | --- |
| 格子识别、`fixed_advance` 校准、逐格生成区域 | **不合入原实现** | 已被 Phase 1 的 `grid` 模型取代。可吸收“横线纸支持、逐页上边距（首页页眉导致起点不同）、每格/每行生成区域”的需求，但在新 `GridLayout` 上重新设计小 PR，不得保留两套格子字段/按钮。 |
| 背景与底图统一窗口、页面多选/排序/复制、模板恢复 | **可择机拆小 PR** | 等同步分支稳定后单独评估；先修异步载入竞态、QThread 关闭生命周期、状态恢复（`keep/extract`、逐页参数）问题，并补对应测试。 |
| 手动框选、逐框文字/颜色、横线基线区域 | **可拆小 PR** | 独立于 Rust 同步；必须修“手动区域非空时吞掉自动高亮/表格区域、但底图已擦除”的组合问题，并补“手动+自动”组合测试。 |
| 抗锯齿覆盖率、PDF 矢量叠加导出、DPI 保真 | **暂缓 / 拆分重做** | 覆盖率层可为 Phase 4 提供思路；PDF 叠加单独评估。已知 PR 的 `ink_layer` alpha 会二次混合、浅/白墨在深色底图会消失、页旋转/CropBox 未处理、资源名可能覆盖；未修复前不得合。 |
| 证书/钥匙串、macOS 日志、主题、纸张 DPI、打包依赖 | **不并入同步，独立评估或拒绝** | 证书改动把钥匙串中未受信任的全部证书当信任根，有安全风险；主题/按钮重构与后续 UI 对齐可能冲突；OpenCV 5.1.0.95 在锁定 wheel 上只列 macOS 15+，不应为检测功能拖累跨平台；A4 200/150 DPI 空白纸导出 DPI 未传递的问题要单独修。 |

### 9.1 评审时已确认的 PR #4 阻塞项（保留给后续评审核对）

以下针对 `b005607`，不是对作者动机的评价；修复或拆分后应重新验证：

- `background_dialog.py`：文档 A 渲染中切到 B，B 被忽略；A 完成后旧页面会填入 B 的界面并套用旧模板。`closeEvent` 只 `wait(5000)` 后丢线程引用，线程仍运行时有析构崩溃风险。
- `main_window.py`：`extract` 模式下只要手动区域非空就不再追加自动检测区域，而底图已擦除高亮/表格文字，导致内容丢失；切换背景时旧逐页上边距可能残留。
- `pdf_overlay.py`：`ink_layer` 用全局最大对比度归一化且使用已混合 RGB 作为源色，实测黑色边缘 120 → 约 184、浅灰实心 128 → 约 192；白/浅墨在深色纸上 alpha=0。`_draw_layer` 用 MediaBox 和 `(0,0)` 铺满，未处理 `/Rotate` 与 CropBox，旋转页面会错位/变形。
- `net.py`：macOS 导出钥匙串全部证书后作为 CA 载入，绕过系统信任策略。
- `paper.py`/主窗口：选择 A4 200/150 DPI 空白纸仍按 300 DPI 导出，物理尺寸缩小。
- `pyproject.toml`/`uv.lock`：只为格线识别新增 `opencv-python-headless>=5.1.0.95`，锁文件 macOS wheel 为 `macosx_15_0_*`；`pikepdf` 被新代码直接 import 但未声明为项目依赖。

## 10. 推进顺序与里程碑

1. **M0 基线（先做）**
   - 从 Python `main@6f7263d` 建同步分支；记录当前 `pytest -q` 基线；不把 PR #4 分支拉到工作分支上。
   - 确认本文件 §3 的范围；把后续项（公式、符号、MCP、预览 UX）建成独立 issue，不在本轮夹带。
   - 先写数据模型/预设兼容性测试骨架，明确 `grid`/`ink`/`sdt`/`no_math` 字段契约。

2. **M1 格子（阻塞 PR #4 格子相关评估）**
   - 先完成 `GridLayout` 模型 + 纯文本格子排版；再扩到段落/runs；再接 GUI/预设/CLI。
   - 并行可行性：模型与界面字段/检测接口先对齐后，检测算法可由另一人基于 Rust 测试独立实现；但都不得自造 `fixed_advance`。
   - 通过 §4.6 全部验收后，方可开始评估 PR #4 的格子相关替代方案（横线/逐页边距/区域生成）。

3. **M2 Markdown 导入**（依赖现有 `Paragraph`/`TextRun`，不依赖 Phase 1 完成，但建议在 M1 后合入以减少冲突）
4. **M3 SDT（实验）**：先做许可证/资产确认，再实现；默认关闭。
5. **M4 覆盖率/alpha 管线 → 墨迹级后处理（实验）**：先把 alpha 契约和回归测好，不要为通 ink 直接引入 PR 的 overlay 代码。
6. **M5 P1 收尾与 PR #4 复核**
   - 完成 §4.6 / 各阶段验收；跑全量测试与打包验证。
   - 输出一页 PR #4 triage 结论：哪些拆件接受、哪些关闭、哪些重写；对已拆分的新 PR 逐项 review。评估时以 `6f7263d` 同步后的 `main` 为新 base，不沿用旧 base 的 diff 判断。
7. **M6 后续 parity（不阻塞本轮）**：按需另立 issue/设计文档处理公式、符号、MCP、预览缩放与组件重构。

## 11. 通用质量门槛

- **默认行为不变**：所有新功能可选；无 `grid`、`sdt_enabled=False`、`ink=None`、未导入 Markdown 时，现有测试与关键输出保持一致。预设旧 JSON 可加载。
- **确定性**：同一 seed 的预览/导出、分页、重复渲染具有确定性；随机数消耗顺序新增分支时要有意设计并测试（尤其写错字/字体扰动）。
- **测试分层**：核心几何/算法单测 + 真实资源回归（内置稿纸、字体、背景）+ 最小 GUI 交互测试；不能只测 helper/开关。测试用现有 `tests/` 的 pytest + 离屏 Qt 模式，不依赖网络/系统字体。
- **依赖克制**：优先 numpy/scipy/Pillow + 标准库；不为格线识别引入 OpenCV（见 Phase 1），不为 UI 顺带引入新主题/网络重构。新增依赖必须说明跨平台 wheel、许可证、打包体积，写入 PR 说明。
- **跨平台打包**：涉及内置资产（SDT 包、主题模板等）时同步 `HandWriteSim.spec`/打包配置；至少在 Windows 本地跑通，macOS/Linux 依赖 CI 或手动验证清单。
- **文档随功能**：每个里程碑更新 `CHANGELOG.md` 的 Unreleased、README/使用指南及预设示例；新字段的兼容性写入说明。
- **不改写旧后端**：默认 `FastEngine` 验收；可选 `handright` 后端不支持的新能力要在文档/错误消息明确说明，不允许静默输出错误结果。

## 12. 给接手开发者的第一组待办

- [ ] 阅读本文件 §0–§4，并从 Rust `grid.rs` / `engine.rs` / `grid_engine.rs` / `grid_detect_background.rs` 对照确认接口。
- [ ] 在同步分支提交 Phase 1 的模型/校验/预设兼容测试（先红后绿），不要先写 UI。
- [ ] 实现 `GridLayout` 与纯文本格子排版，拿 Rust `grid_engine.rs` 的逐字像素断言改写成 Python 测试。
- [ ] 扩到段落/runs/导入正文格子，补齐收尾标点、CRLF、重写、分页、预览缩放测试。
- [ ] 移植检测算法并用内置 `backgrounds/` 做真实回归；确认无 OpenCV 新增依赖。
- [ ] 更新 GUI/预设/CLI，完成 Phase 1 验收记录和变更日志。
- [ ] 再把 PR #4 按 §9 分件评估；格子相关新需求另行小 PR，不回退到 `fixed_advance`。

## 13. 默认假设与待负责人拍板

以下是撰写时的默认安排；如负责人没有另行指示，开发者按默认执行，不需要等待回复：

| 事项 | 默认安排 | 如拍板不同则影响 |
| --- | --- | --- |
| 本轮是否同步 v0.6.0–v0.6.2 的公式/图形/MCP/预览 UX | **不纳入本轮阻塞范围**，先交付 v0.6.3 相关 P0/P1 | 若全量对齐，需要另立大阶段和设计，不能压进本计划 |
| Markdown 公式 | 本轮保留源码 + warning，不做公式排版 | 若要求公式就绪，需先做公式独立项目，再升 Phase 2 验收 |
| SDT 内置轨迹包 | 先做许可证与打包审计；不通过则只做自定义导入或阻塞该阶段 | 可能影响 SDT 交付范围与发布时间 |
| CLI 范围 | 格子识别 CLI 为建议项；Markdown/GUI 优先 | 若必须 CLI 对齐，需把命令契约加入对应验收 |
| 预览底图复用 | 推荐做，可独立并行/后置，不阻塞格子与 PR 评估 | 放弃则多页预览性能仍维持现状 |
