# Rust v0.6.3 同步代码独立 Review 交接文档

> 文档日期：2026-12-18  
> 用途：交给外部/独立专业 reviewer 审查 `feat/rust-063-sync` 分支的同步代码  
> 仓库：`D:\AllCode\pythone-project\Handwriting-simulator`  
> 当前分支：`feat/rust-063-sync`（本地分支，尚未 push）  
> 当前 HEAD：`38f0bfe9b3bd0b473debb1a851e4c24ea0ef78ec`（`fix: resolve sixth review compatibility gaps`）  
> Python 基线：`main` @ `6f7263d`（v0.5.1）  
> Rust 参考：`D:\AllCode\rust\handwrite-sim`，`master` @ `a6cefa7`（tag `v0.6.3`，只读参考，不要在审查中修改）

本文档是**给 reviewer 的审查地图和风险清单，不是“代码没有问题”的结论**。此前六轮内部复核和自动化测试只能说明已被覆盖的用例通过，不能替代独立审查。请以代码、可复现实验、Rust 参考行为和原始交接需求为准，对本文档中的任何声明都保持怀疑并自行验证。

---

## 1. 审查目标与立场

请独立判断以下问题：

1. 这次 `v0.6.3` 同步是否在 Python 版本中正确实现了约定范围，是否存在数据丢失、错误解析、渲染错位、崩溃、死循环、状态不一致或兼容性回退。
2. 新功能与旧功能组合时是否仍然正确：grid / regions / runs / printed / SDT / ink / 背景缓存 / 多页导出 / Markdown / DOCX / GUI / CLI。
3. 新增模型字段、预设序列化和 GUI 控件是否破坏旧预设、旧渲染路径或旧 CLI 行为。
4. 是否存在测试盲区、只针对内部实现编写的脆弱断言、平台相关假设或看似通过但实际不可用的路径。
5. 当前已知的非目标/限制是否被清楚隔离，是否仍有超出范围的半成品暴露给用户。

请优先报告**可复现、影响明确**的问题；不要只做风格建议。若发现的问题属于有意不迁移的 PR #4 功能，请标注为“范围外”而不是缺陷，除非实现与文档承诺相矛盾。

---

## 2. 审查对象与快速获取方式

### 2.1 分支和提交链

从 v0.5.1 基线到当前 HEAD：

| 提交 | 说明 |
| --- | --- |
| `6f7263d` | v0.5.1 main 基线 |
| `9da2861` | Rust v0.6.3 同步主体：grid / Markdown / SDT / ink / 底图缓存 / GUI / CLI |
| `e6ef1e5` | 第一轮内部 review 加固 |
| `85df5c6` | 第二轮内部 review 修复 |
| `528afc3` | 第三轮：排版零进度死循环、区域 runs 序列化、SDT 目录便携路径、GUI 样式保留等 |
| `528e49f` | 第四轮：Markdown HTML 标签/表格/字号校验、打印体 `id=1` 一致语义、GUI 多行段落 |
| `81e39bc` | 第五轮：Markdown 语义边界、渲染带归属/打印隔离、GUI 精度与校验、CLI 副作用等 |
| `38f0bfe` | 第六轮：逐行局部画布、区域扰动整页裁剪、角色字距/区域 σ、Markdown/ GUI / CLI / SDT 边界加固 |

总 diff（`6f7263d..HEAD`）：**34 files changed, 9951 insertions(+), 395 deletions(-)**。

```powershell
cd D:\AllCode\pythone-project\Handwriting-simulator
git status --short
git log --oneline --decorate 6f7263d..HEAD
git diff --stat 6f7263d..HEAD
git diff 6f7263d..HEAD -- src/handwritesim/core/engine_fast.py
```

> 当前分支只在本地，另一台机器上的 reviewer 需要先由仓库负责人 push 或提供 bundle/patch。Rust 参考仓库不要修改。

### 2.2 代码地图

| 模块 | 主要职责 | 重点入口/区域 |
| --- | --- | --- |
| `src/handwritesim/core/models.py` | 参数、角色、Run、段落、区域、序列化与校验 | `HandwritingRole`、`TextRun`、`Paragraph`、`TextRegion`、`InkParams`、`HandwritingParams.validate/from_dict/to_dict/effective_roles` |
| `src/handwritesim/core/grid.py` | 格子模型与背景格线检测 | `GridLayout`、`grid_metrics`、`is_closing_punct`、`detect_grid` |
| `src/handwritesim/core/markdown_io.py` | 标准库 Markdown 子集导入 | `parse_markdown`、`load_markdown`、`MarkdownImport`、`_MarkdownParser` 的块/行内/表格/公式/HTML/引用定义逻辑 |
| `src/handwritesim/core/sdt.py` | 自定义 SDT 轨迹包读取、拟合、重采样、栅格化 | `SdtStore`、`parse_npy_bytes`、`fit_strokes`、`resample_stroke`、`open_for_params` |
| `src/handwritesim/core/ink.py` | 墨迹 alpha 后处理、混合、确定性种子 | `InkParams`（定义在 models）、`blend_alpha`、`postprocess_alpha`、`apply_and_blend`、`effect_seed`、`ink_bbox`、`ink_bands` |
| `src/handwritesim/core/engine_fast.py` | Fast 引擎：排版、grid、regions、runs、SDT、ink、预览/导出、背景 LRU | `FastEngine`/`HandwritingEngine` 的 `generate_pages/generate/render_preview/save_all/save_pdf`；`_layout_paragraph*`、`_paragraph_page_masks*`、`_grid_*`、`_region_params`、`_draw_region_layers`、`_pages_with_regions`、`_first_background/_page_background`、`_apply_ink_mask_to_canvas` |
| `src/handwritesim/core/engine_handright.py` | 旧可选后端 | 对 grid/SDT/ink 的明确拒绝行为 |
| `src/handwritesim/core/presets.py` | JSON / 旧 18 行文本预设读写与便携路径 | `load/save/load_json/save_json`、便携相对路径转换 |
| `src/handwritesim/cli.py` | CLI：导出、预览、PDF、预设、Markdown/DOCX、`detect-grid` | `main`、`_detect_grid_cli`、`--markdown`/`--docx`/`--preset`/`--save-preset` 分支 |
| `src/handwritesim/gui/ui.py` | 界面控件与参数输入 | grid/SDT/ink 子组、sigma/miswrite/theta/ink/grid 数值控件、预览控件 |
| `src/handwritesim/gui/main_window.py` | GUI 状态、导入导出、后台 worker、预览降采样 | `collect_params`、`apply_params`、`_validate_ui_preset_fields`、`_set_paragraphs/_collect_paragraphs`、`_import_docx`、`_downsample_preview`、`_start_worker/_on_preview_ready/_on_failure`、`_on_region_item_clicked/_on_region_geometry_changed/_show_page`、`_show_region_highlight` |
| `src/handwritesim/gui/role_manager.py` | 角色编辑/管理对话框 | `RoleEditDialog.result_role`、字段保留逻辑 |

---

## 3. 同步范围（需求视角）

以下是本次同步声称完成的范围。Reviewer 应同时核对原始交接文档 `docs/2026-12-17-rust-063-sync-and-pr4-handoff.md`、Rust 参考实现以及实际代码，不要只依据本表。

### Phase 1：格子对齐与背景格子识别

- `HandwritingParams.grid: GridLayout | None`；旧预设缺省 `None`。
- `GridLayout` 字段（起点、格宽/格高、行步进、行列数、格内居中），校验有限/非负/正整数等。
- Fast 引擎独立格子排版：按行列落格，处理字号扰动、错字与后文重写、收尾标点挤末格、CRLF、满行换行、跨页重写、画布行列裁剪；区域不继承主文档 grid。
- `detect_grid`：Pillow + NumPy/SciPy，1100px 工作宽、亮度投影、漏线补回、等距拟合、置信度；真实红作文纸案例；非格子/横线信纸返回 `None`。
- GUI 控件、换背景失效旧 grid、旧预设清理残留、状态行、手动画框；CLI `detect-grid`。
- 无 OpenCV 新依赖；示例预设 `presets/楷书 红作文格子 对齐.json`。

### Phase 2：Markdown 导入

- 新增标准库实现 `core/markdown_io.py`，无新增第三方依赖；`parse_markdown/load_markdown`（UTF-8/BOM）。
- 支持标题、段落、引用、嵌套有序/无序/任务列表、围栏/缩进代码块、行内代码、表格、图片占位、链接、强调/删除线、分隔线、基础 HTML（`<br>`、`<p>`、`<noindent>`、`<img>`、`<newpage>` 忽略并 warning）、引用式/折叠式/快捷引用链接及图片引用。
- 公式：`$…$`、`$$…$$`、`\(…\)`、`\[…\]` 保留源码并去重 warning；不实现公式排版。
- GUI 导入入口、CLI `--markdown`、文本优先级：`--docx` > `--markdown` > 位置文本；空 Markdown / DOCX 不回落位置文本。
- 注意：这是 CommonMark/GFM 的**标准库子集**，不是 `pulldown-cmark` 全量兼容实现；reviewer 应报告在已声明支持特性上的错误，同时把子集限制与实现缺陷区分开。

### Phase 3：SDT 轨迹渲染（实验，默认关闭）

- `HandwritingParams.sdt_enabled=False`、`sdt_pack_path=""`；自定义 zip/目录包（`<码点>.npy`，float32 `(N,4..)`，单字/包体积/压缩条目上限等）。
- 仅替换**手写 CJK 统一表意文字**且轨迹包包含该字的字形绘制；ASCII/未覆盖字符回退字体；打印体角色/区域和公式等隔离；宽度/行高/分页不因轨迹改变；同 seed 确定。
- `open_for_params` 仅支持自定义轨迹包，不内置上游轨迹 zip：上游轨迹数据的来源/再分发许可未确认，按交接文档 §6 处理；空路径启用时报明确错误。
- Reviewer 应特别检查压缩包解析安全边界、异常回退、极端数值、内存/CPU 上限、自定义包路径/便携路径和显示一致性。

### Phase 4：墨迹级后处理（实验，默认关闭）

- `HandwritingParams.ink: InkParams | None=None`；模型字段 `enabled/elasticity/density_jitter/dry_brush_probability/dry_brush_min_opacity`。
- `core/ink.py`：`blend_alpha`（uint8 0..255、整数四舍五入混合、负/越界偏移裁剪）、`postprocess_alpha`（弹性形变、行带浓淡、飞白）、`apply_and_blend`、`effect_seed`（稳定哈希）、`ink_bbox`、`ink_bands`。
- 仅 active ink 进入；主文字、段落、mixed、grid、regions 均要正确接入；打印体层/区域保持直写，不进 ink/SDT。
- 关闭/无效果 ink 应保持旧二值直写路径逐像素一致；本轮不移植 PDF overlay；字形初始栅格仍以二值为主，深色覆盖率由 ink 后处理产生。

### Phase 5：多页预览底图复用与预览缩放

- FastEngine 背景有形 LRU 缓存（上限 8），键包含路径、目标尺寸、mtime_ns、文件大小；缓存失效与 stats/clear 接口。
- `background_pages` 多页背景路径校验与逐页加载；单背景多页复用；不同尺寸背景逐页缩放正确。
- GUI `_downsample_preview`：大背景等比缩放、多页底图全部生成缩略图、grid/regions/runs/角色间距与 σ 同步缩放、微小非零区域字号不低于 1、预览与导出坐标换算。

### 跨模块接线

- `--pdf`、`--preview-only`、`--save-preset`、`--preset`、`--docx`、`--markdown`、`detect-grid` 的 CLI 分支和退出码。
- GUI Run 颜色/加粗/字号/字体/no_math 往返；DOCX 导入带颜色、角色、高亮映射；预设保存/加载保持 float 精度；后台 worker 生命周期与失败提示。
- `engine_handright` 对新特性明确抛 `ValidationError`，不静默产生错误排版。

---

## 4. 默认行为与兼容性契约

Reviewer 应把这些当作回归检查基线：

1. 不启用 `grid`、`sdt_enabled`、`ink` 时，旧预设与旧渲染路径保持原行为；旧 JSON/18 行文本预设缺新字段时分别按 `None`/关闭处理。
2. `ink` 关闭或无有效效果时走旧路径，与旧输出逐像素一致（已有对照测试，但请独立验证是否覆盖所有新分支）。
3. `printed=True` 或 `role_id==1`（即使自定义 roles 漏列 id=1）必须是零扰动、零错字、不进 SDT/ink；手写与打印同色不能错误合并层。
4. 预设应支持迁移：路径相对化/复原（包括 SDT 目录包、grid、背景文件等）不能破坏旧格式；字形/颜色/角色/区域/表格索引/换行符不能因 GUI 往返丢失。
5. CLI 错误应可控返回非零并写 stderr，不留下失败生成的背景/预设等副作用；GUI 导出失败必须提示用户。
6. 同一 seed 的 preview/generate/save_all/save_pdf 内容语义应一致，不因 `PYTHONHASHSEED`、缓存命中、路径或进程变化漂移（除文档明确声明的不保证项）。
7. 字体/操作系统：当前测试主要面向 Windows 系统字体（`msyh.ttc`、`simhei.ttf`、`simsun.ttc`、`simkai.ttf` 等）；缺字体测试会 skip。若 reviewer 在其它平台运行，请单列平台相关失败，不要与逻辑错误混淆。

---

## 5. 明确的非目标、未迁移项与已知设计边界

以下不是本轮同步承诺的完整功能；若发现实现漏了这些不算回归，但若代码把它们伪装成已支持或造成新特性副作用，应报告。

1. **PR #4 未合入任何代码**：不迁 `fixed_advance`、OpenCV、背景二级窗口、`pdf_overlay`、证书/主题重构等；详见 `docs/2026-12-17-pr4-triage.md`。PR #4 保持 Open，未合并、未 cherry-pick。
2. **公式仅保留源码 + warning**：未迁移 Rust v0.6.0–v0.6.2 的公式/符号图形/预览缩放引导/MCP/CLI 全套；`no_math` 已贯通解析器/GUI，但 Python 尚无公式扫描器消费它。
3. **SDT 内置轨迹包不随仓库分发**：上游 `assets/sdt_trajectories.zip` 许可未确认；仅自定义包导入，空路径启用明确报错。
4. **初始 alpha 抗锯齿覆盖率未实现**：字形绘制起步是二值掩码；ink 后处理本身可产生 0..255 中间覆盖率。
5. **Markdown 是子集解析器**：目标是覆盖交接范围与 Rust 回归用例，不等同 `pulldown-cmark` 的全部边缘规则；当前已补常见引用式链接，但仍存在极端嵌套/畸形语法差异的可能，请区分“已声明支持的语义错误”和“超出子集范围”。
6. **handright 可选后端**：仅 fast 支持 grid/SDT/ink；handright 对启用这些特性的参数抛明确 `ValidationError`。
7. **角色间距语义**：主文档混排按 Run 角色优先使用 `role.word_spacing`（否则全局）；`role.line_spacing` 作为区域经 `_region_params` 继承的有效行距，主文档段落行距使用全局 `params.line_spacing`。请对照 Rust layout 行为确认此边界。
8. **GUI 冒烟限制**：当前 CI/本地自动化以 `QT_QPA_PLATFORM=offscreen` 为主，真实桌面 DPI、窗口管理器、文件对话框、人工交互观感未由自动化完全覆盖。

---

## 6. 历史内部复核摘要（仅作导航，不是结论）

`81e39bc` 之前完成了五轮内部复核；`38f0bfe` 为第六轮。新增测试 475 通过/1 skipped；历史修复很多，主要集中在以下容易再次出问题的点，建议 reviewer 反向攻击而非假定已修好：

- **引擎/渲染路径**
  - 前导空行、紧行距、`Above` 小字重写、跨行重叠墨迹的逐行局部画布分配；check plain vs paragraphs vs mixed 一致性。
  - 区域显式覆盖 vs 角色继承；区域扰动 `clip=False` + 整页裁剪；ink alpha 窗口越界；σ 随区域字号缩放。
  - 主文字 ink seed、空区域/其它页区域不影响首页纹理。
  - 打印区域多 Run 颜色、角色 0 单 Run 自定义样式、自定义 roles 漏列 id1。
- **边界/健壮性**
  - 极大缩进/窄区域/过矮页面零进度或无限分页；`region.page > 2000`；多页背景校验。
  - 负数/NaN/Inf/布尔/字符串/未知字段的校验契约；`from_dict` 嵌套异常；`apply_params` 原子性。
  - SDT float32 极值溢出和 resample 非前进死循环；损坏 zip/目录/npy 回退、路径便携。
  - Markdown 未匹配分隔符性能、引用定义/嵌套强调/标题括号/表格管道/自动链接等边界。
  - GUI worker 静默标志、跨页区域调整、精度控件、角色编辑隐藏字段、空 runs 的 `Paragraph.text` 回退。
- **已知仍可能存在争议的点**
  - 逐行局部画布使全量测试耗时明显上升（历史记录约 28s → 当前约 45s）；请评估大段文本/长文档的性能和内存是否可接受。
  - 复杂 Markdown 嵌套/引用定义在非顶层容器、跨行 title、转义等边缘行为需以子集承诺衡量。
  - 旧基线行为与新路径的像素级一致性主要靠测试锁定，缺少自动化的 Rust 运行时差分测试；reviewer 应添加独立探针。

---

## 7. Reviewer 重点检查清单

### A. 兼容性回归（最高优先级）

- [ ] 用 `main@6f7263d` 的旧预设（18 行文本格式与旧 JSON，含自定义文字/区域/角色但无新字段）在分支上加载并渲染，对比旧版本输出/页数/像素；确认 `grid=None`、`ink=None`、`sdt_enabled=False` 时完全走旧语义。
- [ ] 检查 `handright` 后端在旧参数下仍可用；启用 grid/SDT/ink 时错误是否清晰且不会静默降级。
- [ ] 旧预设缺少新字段、含旧颜色 `red/green/blue`、相对路径、资产根外路径时的兼容性。
- [ ] 新预设经 GUI/CLI/JSON 往返后，float 精度、角色隐藏字段（highlight/word/line spacing/σ）、run 颜色/字体/加粗/no_math、表格索引、多行文本是否保持一致。

### B. 引擎与分页（`engine_fast.py`）

- [ ] plain / paragraphs / mixed 三路径在空行、紧行距、超长首行缩进、极窄宽度、极大字号、上下边距过大的输入上：不丢字、不死循环、页数与墨迹归属合理。
- [ ] `Above` 误字重写、`rewrite` 模式、double_line/slash/cross 涂改、小字带上界/下界与跨页；测试三路径和 grid/regions 组合。
- [ ] 角色 `word_spacing`、字号/字体/颜色/σ/扰动、打印体 id1/自定义打印体角色、缺失 roles 定义时的回落是否一致；Run 显式字号/字体是否可被正确覆盖。
- [ ] 区域显式 color/font/size/σ/perturb/theta/miswrite 与角色继承的优先级；跨页区域；`region.paragraphs` 与 `region.text`；text 与 runs 序列化；区域边缘裁切、页面边界和 ink 组合。
- [ ] `grid` 行列/裁剪/标点挤压/CRLF/重写跨页/多 Run/打印/ink/SDT 组合；非法 grid 与旧预设清理逻辑。
- [ ] 背景缓存键、mtime/大小变化失效、多页不同尺寸、背景页仅 `background_pages`、LRU 上限与 memory；预览 vs 全分辨率导出是否坐标一致。
- [ ] `PYTHONHASHSEED` 不同进程、重复调用、缓存开关、preview/generate/save_all 输出一致性与 seed 生命周期。
- [ ] 性能/内存：长文档（数千~数万字）、大量段落、超大字号/σ、高分辨率多页、空行攻击、大面积 ink、SDT 大字形包。

### C. SDT 与 Ink（`sdt.py`/`ink.py`）

- [ ] zip/npy 解析：zip bomb、重复/大小写/`..`/绝对路径条目、损坏压缩流、截断/畸形 npy header、非 C 连续、float 非 float32、shape/长度/单字上限、`char_end` 语义、NaN/Inf/极大 float32 轨迹；错误是否统一安全回退。
- [ ] 轨迹缩放/定位、空轨迹、单点、退化笔画、绘制越界/负坐标、确定性栅格化、缓存/资源释放。
- [ ] Ink：alpha dtype/范围/负偏移/零尺寸/越界裁剪、空层、关闭/无效果直通、强扰动出框、打印体隔离、行带/飞白边界、seed 稳定性、与 SDT/grid/区域组合。

### D. Markdown / 导入（`markdown_io.py`、CLI/GUI 集成）

- [ ] 对照 Rust 已实现子集和原始交接范围，构造独立用例覆盖：标题/Setext、嵌套列表/引用/任务、围栏/缩进代码、行内代码/空格/反斜杠、链接/图片/title/引用式与快捷引用、自动链接、HTML 属性/注释/标签、表格列数/截断/转义管道/代码/公式、`$$` 块与行内公式、`no_math`、硬/软换行、转义、Unicode/中文/emoji、多行标题。
- [ ] 内容丢失/多字/错误文字/错误段落缩进/错误字号 run/警告去重/未闭合定界符/`<p>`/`<newpage>`/`<noindent>` 行为；超长输入、重复分隔符、超深嵌套、恶意输入 CPU/递归。
- [ ] UTF-8 BOM、CRLF、非法编码、缺失文件、空文档、仅注释/分页标签、空 DOCX；CLI 优先级（docx > markdown > positional）、退出码、stderr、无失败副作用；GUI 导入后的编辑器往返与实际导出。

### E. GUI / 模型 / 预设（`gui/*`、`models.py`、`presets.py`、`cli.py`）

- [ ] worker 忙闲/自动预览静默标志是否按本次任务隔离；导出图片/PDF 失败、成功、取消、连续输入、预览未完成、`_auto` 残留。
- [ ] 多页预览切换、新预览到达、区域调整中翻页/跨页/删除/切换列表项/鼠标拖动，是否写错页或残留调整框；预览降采样后坐标/比例。
- [ ] 控件数值范围、精度、单位（percent/px/rad）、边界输入、空文本/非法颜色/缺失字体背景；`collect_params`/`apply_params` 是否丢失或量化合法值；`ink` 关闭时 `None` 的旧契约。
- [ ] 坏预设/坏角色/坏 `grid`/坏 `ink`/坏 `sdt_*` 是否在修改状态前原子拒绝并只抛 `ValidationError`；角色编辑对话框保留未展示字段。
- [ ] CLI `detect-grid` 成功/失败/损坏图/缺背景/JSON 字段；`--preset`、`--save-preset`、`--pdf`、`--preview-only`、`--markdown`、`--docx` 的边界与失败副作用。

### F. 打包与发布面

- [ ] `build.ps1` 在干净环境可重新构建；PyInstaller 打包是否包含新增模块/资源/预设/图标/版本资源，zip 是否可直接解压运行。
- [ ] 最新 exe offscreen 启动后是否长期存活、无启动异常；如条件允许，在真实 Windows 桌面手工验证新控件、导入 Markdown/DOCX、SDT 自定义包、 ink 开关、多页预览/导出 PDF。
- [ ] README / CHANGELOG / 验收文档描述与代码实际行为、依赖、默认值是否一致；是否有未记录的环境要求或绝对路径依赖。

---

## 8. 运行环境、复现命令与当前实测记录

### 8.1 环境

- 项目目录：`D:\AllCode\pythone-project\Handwriting-simulator`
- 虚拟环境：`.\.venv\Scripts\python.exe`（Python **3.14.6**）
- 操作系统/字体：Windows，系统字体目录 `C:\Windows\Fonts`；测试依赖的常见字体缺失时会 skip。
- 不要求修改 Rust 参考仓库；不需要网络即可运行本地测试（除非 reviewer 自行安装工具）。

### 8.2 命令

```powershell
cd D:\AllCode\pythone-project\Handwriting-simulator

# 当前版本/状态
git rev-parse HEAD
git status --short

# 全量测试（当前实测：475 passed, 1 skipped, 44.65s）
.\.venv\Scripts\python.exe -m pytest -q

# 分组回归
.\.venv\Scripts\python.exe -m pytest -q tests/test_grid.py tests/test_grid_detect.py tests/test_grid_gui.py
.\.venv\Scripts\python.exe -m pytest -q tests/test_markdown_io.py tests/test_markdown_engine.py tests/test_markdown_gui.py
.\.venv\Scripts\python.exe -m pytest -q tests/test_sdt.py tests/test_sdt_engine.py
.\.venv\Scripts\python.exe -m pytest -q tests/test_ink.py tests/test_ink_engine.py
.\.venv\Scripts\python.exe -m pytest -q tests/test_background_cache.py
.\.venv\Scripts\python.exe -m pytest -q tests/test_engine_fast.py tests/test_miswrite.py tests/test_print_zero_perturbation.py

# 打包（约 2~3 分钟）
.\build.ps1

# 打包 GUI 冒烟（PowerShell；6 秒后主动清理）
$env:QT_QPA_PLATFORM='offscreen'
$p = Start-Process -FilePath (Resolve-Path 'dist\HandWriteSim.exe') -PassThru
Start-Sleep -Seconds 6
$p.HasExited
Get-Process -Name HandWriteSim -ErrorAction SilentlyContinue | Stop-Process -Force
```

### 8.3 当前已有证据（reviewer 应复测）

| 项目 | 当前记录 |
| --- | --- |
| 全量测试（HEAD `38f0bfe`） | **475 passed, 1 skipped in 44.65s**；唯一 skip 为仓库原有跳过项 |
| 基线测试记录（`main@6f7263d`） | 记录见 `docs/2026-12-17-baseline-pytest.txt`（289 passed, 1 skipped） |
| 打包产物 | `dist/HandWriteSim.exe` 62,479,834 bytes；`dist/HandWriteSim-windows-x86_64.zip` 102,576,931 bytes |
| 打包冒烟 | 最新 exe 以 `QT_QPA_PLATFORM=offscreen` 启动 6 秒仍存活，随后清理进程 |
| 历史复核 | 6 轮内部 review，更多细节见 `docs/2026-12-17-rust-063-sync-acceptance.md` 与 `CHANGELOG.md` |

说明：全量测试较早期版本明显变慢（当前约 45s，旧记录约 28s），部分来自为修复跨行墨迹归属而改为逐行局部画布渲染。请 reviewer 独立评估长文本/生产渲染的性能与内存是否可接受。

---

## 9. 现有自动化测试分布与盲区

新增/相关测试文件：

- `tests/test_grid.py`：格子模型/布局/标点/多 Run/打印/ink/SDT 组合
- `tests/test_grid_detect.py`：背景识别与真实稿纸回归
- `tests/test_grid_gui.py`：格子 GUI、预设回填/失效、预览缩放、精度/角色/失败状态/区域调整
- `tests/test_markdown_io.py`：解析器和 Markdown 边界回归
- `tests/test_markdown_engine.py`：Markdown 到 Fast 引擎渲染
- `tests/test_markdown_gui.py`：Markdown 导入编辑器和 Run 属性往返
- `tests/test_sdt.py`、`tests/test_sdt_engine.py`：SDT 解析/拒绝/渲染/回退/隔离
- `tests/test_ink.py`、`tests/test_ink_engine.py`：ink 算法、alpha、隔离、组合
- `tests/test_background_cache.py`：背景缓存命中/失效/LRU/像素一致
- `tests/test_engine_fast.py`、`tests/test_miswrite.py`、`tests/test_print_zero_perturbation.py`、`tests/test_regions.py`、`tests/test_presets.py`、`tests/test_cli.py` 等：引擎、错字、打印隔离、区域、预设与 CLI 回归

已有测试大多是 Python 单元/回归测试；**没有自动调用 Rust 二进制的全量差分测试**，Rust 参考主要用于人工对照和移植期望。请 reviewer 特别寻找“测试通过但需求/ Rust 行为不一致”“只断言私有实现细节”“只覆盖 Windows 字体或 offscreen 路径”的盲区。

---

## 10. Reviewer 交付格式建议

请在审查报告中给出：

1. **总体结论**：是否建议合并/发布；按严重度列出阻断项。
2. **发现列表**，每条尽量包含：

| 字段 | 要求 |
| --- | --- |
| ID / 严重度 | P0（崩溃/数据损坏/严重安全/发布阻断）、P1（主要功能错误/兼容性破坏）、P2（边界错误或可复现性能问题）、P3（低风险/可改进） |
| 状态 | confirmed bug / needs confirmation / design question / out-of-scope |
| 区域 | 模块、文件:行号、相关提交或需求条款 |
| 环境与复现 | OS/Python/font/seed/命令或最小脚本；尽量提供最小输入与完整步骤 |
| 实际结果 | 错误栈、退出码、页数、像素/bbox/哈希/日志等可验证证据 |
| 期望结果 | 对照 Rust 行为、交接需求或文档承诺说明依据 |
| 影响与建议 | 触发条件、用户可见影响、可能修复方向/回归测试建议 |

3. **已验证的方面**：列出实际运行过的命令、测试分组、手工/打包检查及结果（包括未能验证的环境项）。
4. **测试/需求缺口**：建议补充的测试与可能的实现风险，不要把纯假设写成 confirmed bug。

请勿修改 `D:\AllCode\rust\handwrite-sim` 参考仓库；对当前仓库的试验性改动请使用独立分支/临时目录，并在报告中注明 commit 或工作区状态，避免把审查探针改动与正式修复混淆。

---

## 11. 相关文档索引

- `docs/2026-12-17-rust-063-sync-and-pr4-handoff.md`：原始同步范围、PR #4 取舍与交接约束
- `docs/2026-12-17-rust-063-sync-acceptance.md`：当前同步验收记录、Phase 1–5 实现细节、已知差异与六轮内部复核记录
- `docs/2026-12-17-pr4-triage.md`：PR #4 分件结论（未合入部分）
- `docs/2026-12-17-baseline-pytest.txt`：v0.5.1 基线测试记录
- `README.md` / `CHANGELOG.md`：用户可见功能、默认行为、未发布变更记录
