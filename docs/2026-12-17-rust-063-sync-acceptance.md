# Rust v0.6.3 同步验收记录（Python）

> 日期：2026-12-17
> Python 基线：`main` @ `6f7263d`（v0.5.1）
> 同步分支：`feat/rust-063-sync`（从 `6f7263d` 切出）
> Rust 参考：`D:\AllCode\rust\handwrite-sim` `master` @ `a6cefa7`（tag `v0.6.3`）
> PR #4：head `b005607`，**保持 Open，未合并、未 cherry-pick**；分件结论见 [PR #4 triage](2026-12-17-pr4-triage.md)

## 1. 验收摘要

| 测试 | 结果 |
| --- | --- |
| M0 基线（`main@6f7263d`） | `289 passed, 1 skipped in 40.17s`（记录见 `docs/2026-12-17-baseline-pytest.txt`） |
| Phase 1 后阶段性全量 | `417 passed, 1 skipped in 42.31s` |
| 首次最终全量 | `420 passed, 1 skipped in 44.54s`（唯一 skip 为仓库原有跳过项） |
| 第六轮 Review 加固后全量 | `475 passed, 1 skipped in 44.65s`（补齐第六轮边界测试后的结果；唯一 skip 为仓库原有跳过项） |
| 第七轮独立 Review 加固后全量 | **`489 passed, 1 skipped`**（补齐预设、Markdown、格子惰性栅格化与 CLI 回归后的结果，见 §3.1 第七轮） |
| 第二轮独立复审加固后全量 | **`491 passed, 1 skipped in 40.17s`**（补齐链接括号/引用预扫描、坏预设与阶梯列表回归；唯一 skip 为仓库原有跳过项） |
| 第三轮独立复审加固后全量 | **`493 passed, 1 skipped in 43.35s`**（补齐落单反引号与行首注释回归；唯一 skip 为仓库原有跳过项） |
| 右栏布局 / 预设置顶 / 自动识别 / 内置 SDT 集成后全量 | **`500 passed, 1 skipped in 54.27s`**（唯一 skip 为仓库原有跳过项） |
| Windows 打包 | `build.ps1` 成功；`dist/HandWriteSim.exe` ≈59.6 MB + `dist/HandWriteSim-windows-x86_64.zip`；打包 GUI 以 `QT_QPA_PLATFORM=offscreen` 启动后稳定运行（随后清理进程） |

**默认行为与兼容边界**：关闭新功能时，纯文本路径、`main` 的 **10 个有效旧预设**与 DOCX 导入在独立 review 的基线差分中逐像素一致；关闭/无效果 ink 仍为旧直写。`main` 共 11 个旧预设，其中 `楷书 红作文纸.json` 的 `top_margin=-5` 是历史坏数据（从未渲染成功），本轮已修为 0；分支新增的格子预设不计入旧预设。**段落、混排、区域路径有修复性像素差异，不再宣称所有旧路径逐像素不变**：分支补回连通行带切分丢掉的跨行字形底部墨迹；混排层处理按首次出现顺序，不再随 `PYTHONHASHSEED` 漂移；区域笔画扰动按整页边界裁剪，保留越出区域框但仍在页内的墨迹。新窗口三个 σ 控件显示并实际采集模型默认值 2，两个笔画偏移 σ 为 4；与基线实际默认扰动一致，但显示值不再是被空文本回退掩盖的 0。

## 2. 本轮完成范围

### Phase 1（P0）：格子对齐 + 背景格子识别

- **模型与校验**：`core/grid.py::GridLayout` / `GridDetection`；`HandwritingParams.grid: GridLayout | None`（旧预设缺省 `None`）；校验有限/非负、格宽 >1、行步进或格高 >1、行列 0~500、浮点行列/布尔类型；预设 JSON `grid` 往返并拒绝未知/非法字段。旧 18 行文本预设不受影响。
- **纯文本格子排版**：独立按行列落格路径，不用字宽/字距/行距/页边距；保留字号扰动、错字、后文重写与笔画扰动；收尾标点（`end_chars` ∪ 常见全角收尾标点）满行挤末格右半、一格最多一个；CRLF 不占格；满行后 `\n` 不额外跳行；后文重写正字占下一格并可跨页，不丢字；按 `cols/rows` 折行分页并把显式行列裁剪到画布可容纳范围。
- **段落 / runs / 打印体**：段落每段另起一行；纯文本段落、多 Run 分层、打印体角色（保留独立颜色/字体/零扰动）与手势字颜色均按 `(role_id,color)` 逐层保留；框选区域不继承主文档 `grid`。
- **检测**：`detect_grid(path|Image|ndarray)`：1100px 工作宽、亮度 <205 投影找线、漏线按序号补回、最小二乘等距拟合、格子行横带竖线贯穿判定、画布裁剪、置信度。真实红作文纸回归：

  | 内置背景 | 检出 x0 | 格宽 | 格高 | 行步进 | 行列 | 置信度 |
  | --- | --- | --- | --- | --- | --- | --- |
  | `红作文格子.webp` | 333.59 | 178.37 | 175.60 | 292.69 | 20×20 | 0.849 |
  | `红作文 格子.webp` | 331.09 | 178.36 | 179.42 | 292.73 | 20×20 | 0.846 |

  两者均在交接容差内（格宽/行步进 ±2、格高/x0 ±4、置信度 >0.5）；`作文 格子.webp`（横线 70~84px 不等距）与 `实线信纸.webp` 均返回 `None`。
- **GUI**：在原有「笔迹仿真与版式」组新增「格子对齐」子组：启用开关、起点 X/Y、格宽/格高/行步进（`QDoubleSpinBox`，单位背景原图像素）、列/行（0 显示「自动」）、格内居中开关、「按背景识别格子」按钮与状态行（置信度低/失败提示手填）。字段未启用时禁用；手动改字段更新状态；**换背景无论当前是否启用都清空旧格距并取消启用**；载入无 grid 的旧预设清空控件残留；重新勾选合法参数刷新状态行；非法 ink/grid 预设拒绝回填而不是被 spinbox 截断；`_scaled_run` / `_downsample_preview` 对 grid 等比缩放并保留浮点；`_collect_paragraphs` / `_set_paragraphs` 保留小数 run 字号与 `no_math`，并在每段前重置字符格式避免标题/代码格式泄漏到后续普通段落。
- **CLI**：`handwrite-cli detect-grid --background <纸张> [--json]`；失败退出码 1 并提示手填、缺背景文件退出码 2；JSON 字段可直接写入 `GridLayout`/预设。
- **示例与测试**：`presets/楷书 红作文格子 对齐.json`；新增 `test_grid.py`（38 项）、`test_grid_detect.py`（9 项）、`test_grid_gui.py`（13 项）与 CLI 检测测试。
- **依赖**：无新增第三方依赖；检测使用已安装的 Pillow + NumPy，**未引入 OpenCV**。

### Phase 2（P1）：Markdown 导入

- 新增 `core/markdown_io.py`（标准库实现，不新增依赖）：`MarkdownImport(paragraphs, warnings)`、`parse_markdown`、`load_markdown`（UTF-8/BOM；读取/编码失败给中文异常）。
- 支持：ATX / Setext 标题（1.6/1.4/1.25/1.12 字号）、正文 2em 缩进、引用、有序/无序/嵌套/任务列表与续行、围栏/缩进代码块（×0.85、`no_math`）、行内代码、表格（×0.9、显示宽度对齐、行内代码空格保留）、图片占位、链接文字、自动链接、强调/删除线（`*`/`_`/`~`，含 `***` 与 `__`）、分隔线、基础 HTML（`<br>`/`<p>`/`<noindent>`/`<img>`/`<newpage>` 忽略并 warning）；`<p>` 与 `<newpage>` 可在行内拆段，`<newpage>` 仍按 Rust 限制 warning；围栏代码/行内代码/HTML 属性/链接目的地/转义 `\$` 中的 `$` 不误判为公式。
- **公式边界**：`$…$`、`$$…$$`、`\(…\)`、`\[…\]` 保留源码输出（`\(…\)` / `\[…\]` 形式）并加入去重 warning（“尚未支持公式渲染，已保留公式源码：…”）；`$$…$$` 独立成居中段（在列表/引用中按前缀规则左对齐），不进行公式排版。代码类和字面量 `$` 标记 `TextRun.no_math=True`，为后续接公式扫描直接生效。
- **引擎/GUI/CLI 接入**：Run 的 `font_size` 覆盖对打印体与手写体均生效（标题/代码块在普通流式与格子排版中真实放大/缩小）；GUI「导入素材」组新增 `btn_import_markdown`，显式选择 `.md`；已有正文时先确认，取消不改内容；导入替换正文、保留已有文字区域；显示 warnings。CLI 新增 `--markdown`（与 `--docx`/位置文本互斥优先级：docx > markdown > text），公式/HTML 提示写 stderr，文件缺失返回 2。
- **差异**：使用标准库解析 Markdown 子集而非 `pulldown-cmark`，覆盖交接所列语法与 Rust 测试场景，极边缘 CommonMark 规则不保证逐条等价。

### Phase 3（P1，实验默认关闭）：SDT 轨迹渲染

- 新增 `core/sdt.py`：`SdtStore` 支持自定义轨迹目录/zip（`<码点>.npy`，zip 允许 `coords/` 前缀；目录支持 `coords/` 子目录）；float32 `(N,4..)`，累计 dx/dy，按 stroke_end/可选 char_end 切笔画；单字形 ≤8 MiB、包条目 ≤20000、解压总量 ≤256 MiB；坏包/坏轨迹可读拒绝/回退；字形缓存 4096；稳定 `glyph_seed`、`fit_strokes`、等距重采样、平滑坐标扰动、笔宽抖动、起收笔渐细、轻旋转与胶囊栅格化；`open_for_params` 支持按参数打开。
- 引擎接线：`sdt_enabled` 开启后对**手写 CJK 统一表意文字**且 `store.contains` 的字符，在既有字形墨迹框内用轨迹绘制替代 `draw.text`；未覆盖字符、ASCII/英文数字、打印体角色/区域与公式均回退字体轮廓；字宽/行高/分页不受影响；同 seed 确定。覆盖纯文本、段落、混合 runs、格子、框选区域与 ink 组合路径；`handright` 后端明确拒绝 SDT。
- **许可审计与交付范围（历史记录，已由后续负责人决定更新）**：上游轨迹包 `D:\AllCode\rust\handwrite-sim\assets\sdt_trajectories.zip` 包含 6763 个 npy，但仓库 LICENSE/README/docs 只说明**应用代码 MIT**，未给出轨迹数据来源或再分发许可（zip 也无元数据/版权说明）。按当时交接文档 §6 的要求，最初未复制、未内置；其后负责人明确要求将包集成到便携 zip，现已纳入仓库 `assets/` 并接入空路径默认解析，详见 §3.1 末尾。
- **GUI**：新增「SDT 轨迹渲染（实验）」子组：默认关闭的 `checkBox_sdt`、自定义包路径输入 `lineEdit_sdt_pack` 与 `pushButton_sdt_pack` 文件选择（zip；目录可直接粘贴路径），提示明确不内置轨迹包。预设 `sdt_enabled` / `sdt_pack_path` 往返（路径支持资产目录内便携相对化）。
- **测试**：`test_sdt.py`（12 项，解析/C 顺序限制/目录/zip/坏包/超限/确定性/空路径）、`test_sdt_engine.py`（8 项，替换/回退/ASCII 忽略/打印体角色与区域/区域内单 Run 打印体隔离/分页确定/与 ink 组合/损坏包抛错）。

### Phase 4（P1，实验默认关闭）：墨迹级后处理

- 模型：`InkParams(enabled=False, elasticity=1.0, density_jitter=0.30, dry_brush_probability=0.60, dry_brush_min_opacity=0.55)`；`HandwritingParams.ink: InkParams | None = None`；校验布尔与 0~1 范围；旧预设缺省 `None`；GUI 新增默认关闭的「墨迹后处理（实验）」子组（四项 0~1 输入）并往返预设。
- alpha 契约：`core/ink.py` 提供 `blend_alpha(alpha, fill, canvas, ox, oy)`（uint8 0..255、四舍五入整数混合、越界/负偏移裁剪、a==255 旧直写等价）、`apply_and_blend`、`postprocess_alpha`、`ink_bbox`、`ink_bands`、`effect_seed`（blake2b 稳定 64 位，跨进程确定）。
- 算法：弹性形变采用平滑随机场 + 前向双线性 splat；按连续非空行切墨迹带，逐带独立随机相位/增益做水平正弦浓淡；飞白按行概率触发（0 必不触发、1 必触发），四方向线性渐浓 × 低分辨率纹理 n³，`dry_brush_min_opacity` 生效；空层/关闭直通。
- 引擎接线：仅 `ink.is_active()` 时进入；对笔画扰动后的 bool 掩码生成初始 0/255 alpha 层再处理（`blend_alpha` 与整个后处理契约已支持任意 0..255 覆盖率输入）；纯文本/段落/混合 runs/格子/框选区域均接入；**打印体角色层与打印体区域保持旧直写、完全不参与后处理**；每个主层/区域按 `effect_seed(seed, tag, page_index, part)` 独立确定；不改变页数/画布尺寸。关闭/无效果时仍走原 `_perturb_mask*` 二值直写路径，**逐像素不变**。
- **限制说明**：现有字形栅格仍主要二值，初始 alpha 为 0/255；经过 ink 的形变/浓淡/飞白后才产生中间透明度。本轮未移植 PR #4 的 `pdf_overlay`，未引入 OpenCV；`handright` 后端明确拒绝 ink。初始栅格抗锯齿覆盖率与 PDF 叠加导出留待后续独立设计。
- **测试**：`test_ink.py`（11 项核心算法/公式/bands/确定性/边界）、`test_ink_engine.py`（9 项关闭逐像素、启用确定性与半透明、分页不变、打印体角色/区域隔离、混合区域打印 run 隔离、多行差异、格子组合）。
- **Review 加固**：混合段落/区域按 (role_id, color) 分层时改用首次 Run 出现顺序的列表/有序映射（不再依赖 set 迭代，输出不随 `PYTHONHASHSEED` 变化）；手写区域内单/多 Run 样式统一分层渲染，打印体 run 零扰动直写且不进 SDT/ink；`postprocess_alpha` 与 `blend_alpha` 同样拒绝浮点 alpha。

### Phase 5（P1）：多页预览底图复用

- FastEngine 新增有界 LRU（上限 8 项），键为 `(路径, 目标尺寸或 None, mtime_ns, file_size)`：`_first_background` 与 `_page_background` 共用原尺寸解码缓存；同路径同尺寸跨页直接复用；尺寸不同的文档页回退原 LANCZOS 缩放并缓存结果；文件被覆盖/触摸 mtime 后缓存自动失效；`clear_background_cache()`、`background_cache_stats()` 可观测/释放。
- 测试（`test_background_cache.py`，6 项）：单背景 ≥10 页只解码 1 次、0 次缩放、命中 ≥ 页数，与关闭缓存的旧路径逐页逐像素一致；`background_pages` 同路径复用；三种不同尺寸背景加载 3 次/缩放 2 次且逐页像素一致；文件替换后重新解码；LRU 条目 ≤8；清空后同 seed 输出一致。
- **基准记录**（本机 Windows、Python 3.14.6，单次运行，仅作量级参考）：1240×1754 白底、32px 微软雅黑、正文 7200 字、开启轻微笔画扰动，共 10 页：
  - 缓存启用：`1.045 s`，`tracemalloc` 峰值 `43.1 MiB`，`file_loads=1`、`cache_hits=10`、`resizes=0`
  - 关闭缓存（旧路径）：`1.352 s`，峰值 `49.2 MiB`
  - 约 23% 墙钟时间下降；测试对像素一致性要求严格，不依赖耗时阈值。

## 3. 与 Rust / 交接文档的有意差异与未决项

1. **SDT 内置包已交付**：负责人明确要求后，已将 `sdt_trajectories.zip` 纳入仓库 `assets/`，本地打包与 CI 便携 zip 均带入；`sdt_pack_path=""` 自动使用内置包，便携包 GUI 默认显示实际路径。单文件 exe 不内嵌该数据，脱离便携包且未携带 `assets/` 时仍明确报错并允许选择自定义包。
2. **公式只保留源码 + warning**：未同步 Rust v0.6.0–v0.6.2 的公式/符号图形/预览缩放引导/MCP/CLI 全套；公式在普通段落/格子中按字符占位，代码/字面量 `$` 带 `no_math` 保护。`no_math` 已贯通解析器和 GUI 编辑器，但 Python 尚无公式扫描器消费它。
3. **Markdown 解析器**：标准库子集实现，语法覆盖按交接范围与 Rust 用例移植；不等同于 `pulldown-cmark` 的全部边缘规则。
4. **alpha 初始覆盖率**：新增层契约与混合支持 0..255，但字形绘制仍以二值掩码起步，未做 glyph 抗锯齿覆盖率生成；ink 效果本身产生中间覆盖率。
5. **PR #4 未合入任何代码**：未引入 `fixed_advance`、OpenCV、背景二级窗口、PDF overlay、证书/主题重构；详见表决文档 `docs/2026-12-17-pr4-triage.md`。
6. **handright 可选后端**：仅 fast 后端支持 grid/SDT/ink；handright 对启用这些特性的参数抛出明确 `ValidationError`，不静默产生错误排版。

## 3.1 Review 轮修复记录

- **Markdown**：行内 `<p>`/`</p>`/`<newpage>` 真正拆段（代码 span/行内公式/链接目的地/HTML 标签内除外）；HTML 属性与链接 URL 中的 `$$` 不再触发块级公式；补 Setext 标题、自动链接、下划线/三重强调、删除线与 ATX 闭合 `#` 规则。
- **GUI**：每段插入前重置 `QTextCharFormat`，修复标题字号和 `no_math` 向后续普通段落泄漏；`apply_params` 对非法 grid/ink 先校验且 `finally` 恢复内部标志；旧预设/换背景清空失效格子控件（含未启用状态）。
- **引擎**：混合区域样式/颜色/打印体统一走分层通道（ink 启用时打印体仍直写，不参与后处理）；SDT 强制 float32 C 顺序；层顺序去除哈希随机化依赖；CLI `detect-grid` 对损坏/非图片文件返回 1 并给出可操作提示。
- **第二轮复核补充**：Markdown 中 `1 < 2 $$x$$ 3 > 2` 这类比较式里的 `<` 不再被误吞成 HTML 标签，`$$` 公式与 `<p>` 仍能正确识别；表格遇后续块级起始行及时结束；单 Run 默认样式、`Paragraph.text` 为空的段落/区域改由 Run 文本排版，不再因回落 plain 丢字；仅含 `region.paragraphs`（`region.text` 为空）的区域也计入导出校验的正文内容。
- **第三轮复核补充**：修复极窄区域/超大首行缩进/过窄边距/过矮页面下 plain、mixed、纯文本排版首行零进度导致同一行无限重排或分页无限产出的问题（首行放不下时退回首行缩进并保证每行至少消费一个可见字符，正常排版不变）；修复区域段落 `runs` 经 `to_dict/from_dict` 退化为 `dict` 导致 `plain_text`/渲染抛出 `AttributeError`；修复资产根内 SDT 目录包便携保存后因 `from_portable_path` 只接受文件而无法解析；损坏 zip 解压抛出的 `zlib.error/EOFError` 等统一回退单字字体；GUI `apply_params` 校验 `sdt_enabled/sdt_pack_path` 类型，`_collect_paragraphs` 保留单 Run 的非字号字体/文件/加粗样式，降采样区域保留 `table_index`。
- **第四轮复核补充**：HTML/自动链接判定升级为完整标签语法校验，修复无空格的字母比较式（`x<y $$z$$ >w`、`a<b <p>丙</p>`）仍被误当标签导致公式/段落标记丢失，同时保留带引号属性、闭合标签、注释与声明；表格要求分隔行含 `|` 且表头与分隔行列数一致（列数不一致不再强行补列伪装表格），数据行多余单元格按 GFM 截断；全局 `font_size < 1` 在校验阶段拒绝，避免 Pillow `truetype(size=0)` 抛裸 `ValueError`；`id=1` 打印体语义在自定义 roles 漏列 id=1 时也于 mixed/grid/region 一致生效；GUI 用段内 U+2028 行分隔符保留多行代码块/硬换行段落，编辑器往返不再被 Qt 拆成多个 Paragraph；`Paragraph.plain_text()` 对空 runs 一致回退 `text`。
- **第五轮复核补充（子代理审计 + 根代理复核）**：
  - **Markdown / CLI**：强调/删除线按 flanking、转义、代码 span 约束配对，修复 `a * b * c`、`_private_var` 误删标记；行内代码首尾空格与尾部反斜杠不再被裁剪/误判硬换行；未闭合块级 `$$` 回落普通文本不吞后续标题正文；块首多行 HTML 注释不再泄漏隐藏内容/标题；表格单元格内显示公式保留 `\[…\]` 并 warning；链接 label 内代码 span 的 `]` 不再破坏链接识别；独立 `<noindent>` 跨空行仍生效；未匹配 `<`/`[` 扫描消除二次复杂度（8000 个分隔符从秒级降至约 10ms 量级）；CLI 空 Markdown 不再回落渲染被忽略的位置参数文本。
  - **引擎**：段落路径前导空行按纯文本语义推进分页，不再把后续真实文本推出画布；空行推进/紧行距按实际字形 bbox 归属墨迹带，修复 `msyh`、`line_spacing=0` 时最后一行丢失及行归属错位；打印体区域多 Run 段落走分层绘制保留各 Run 颜色且零扰动/不进 ink；区域显式颜色、字体、字号、扰动/σ 覆盖在混排段落/区域分层中优先于角色继承；自定义角色 0 的单 Run 不再回落 plain（颜色/字体/打印体隔离/零扰动在段落与格子路径一致）；角色/区域的非零小数 `<1` 字号在校验阶段拒绝，避免 Pillow `truetype(size=0)`。
  - **GUI / 模型 / CLI**：Run 颜色经编辑器往返与 DOCX 导入不再丢失；sigma 控件扩展至合法大值范围，`miswrite_rate` 滑块覆盖 0~100%，回填不再静默截断；多页底图预览全部页等比缩放，角色字距/行距/σ 同步缩放，非零微小区域字号至少保留 1；角色负 `word_spacing`/`line_spacing` 校验拒绝；`from_dict` 未知嵌套字段与校验容器/元素类型统一为 `ValidationError`，全局数值拒绝 NaN/Inf/布尔/字符串；非法 `miswrite_*` 枚举在 `apply_params` 修改 UI 前原子拒绝；CLI 缺失/损坏预设或 DOCX 给出可读错误码，`--save-preset` 仅在内容校验与生成成功后落盘。
- **第六轮复核补充（子代理审计 + 根代理复核）**：
  - **引擎**：段落与 mixed 路径改为逐行局部画布绘制再裁剪，完全避免 `Above` 小字重写、紧行距、跨行重叠墨迹被连通行带错配/丢失；角色 `word_spacing` 在主文档单 Run/多 Run 混排中逐字生效（角色 0 单 Run 不再回落 plain），区域有效字距/σ 按区域字号缩放后写入局部角色；区域笔画扰动只按整页边界裁剪，越出区域框但在页内的墨迹可见且 ink 不丢字；主文字墨迹种子统一为 `"main"`，空区域或仅位于其它页的区域不改变首页纹理；`region.page > 2000` 按渲染页数上限拒绝；仅提供 `background_pages`、`background_path=""` 可通过校验。
  - **Markdown / CLI**：嵌套强调闭合（`**a *b***`、`*a **b***`）、链接 title 引号内括号、引用式/折叠式/快捷引用链接与图片引用、续行缩进不产生可见多余空格、引用块 lazy continuation、表格行内代码 `\\|`、`<img>` 引号属性内伪 `alt=`、含撇号自动链接；未闭合强调扫描与 `*a ` 重复模式、前导 `[` 后跟 `]` 的扫描恢复线性级别（约 10ms 量级）；超长有序列表标记按普通正文处理，不再触发整数位数上限；CLI 空 DOCX 不再回落位置参数文本，自动背景创建移入受控错误处理并在失败时清理、输入尺寸/字体在落盘前校验。
  - **GUI / 模型 / SDT**：导出失败提示按本次 worker 的 `quiet` 标志判断，自动预览残留不再吞掉导出错误；翻页/新预览/跨页拖拽取消区域调整或拒绝跨页写回；`perturb_theta_sigma`、sigma 控件、`miswrite_rate` 滑块、ink/grid 小数框提高精度，合法小数预设不再静默量化；角色编辑对话框保留隐藏的绑定高亮/字距/σ 字段；`apply_params` 使用完整模型校验兜底使坏角色预设原子拒绝且不抛裸异常；`Paragraph.text` 回退在有全空 runs 时仍往返保留；模型校验补齐 text/路径/background_pages/run 字段类型与有限性；SDT `fit_strokes` 用 float64 中间运算并校验有限性、`resample_stroke` 拒绝非有限弧长并增加步进前进保护，极端 float32 轨迹不再溢出成 inf 死循环。
- **第七轮独立 Review 加固（按复核结论修正）**：
  - **预设 / GUI**：GUI 的 `sigma` 仍允许小数，但旧 18 行导出对整数列写整数（`2.0 → 2`），`from_lines` 兼容整数值浮点写法；非整数 sigma 另存旧文本格式时明确拒绝并引导 JSON，不创建坏文件。新窗口显式显示并采集默认 `2/2/2/4/4`，去掉对空文本回退的依赖，保持基线实际默认渲染。
  - **Markdown 内容正确性**：引用定义只在块首收集，段中的 `[label]: url` 不再被吞掉或破坏段落；行内/块级公式的 LaTeX 反斜杠（`\,`、`\{`、`\!`、`\_`、`\%`、`\\` 等）在输出源码和 warning 中均保持原样。ragged 列表按当前项内容列动态判断同级/嵌套，`- a /  - b /   - c` 不再误嵌套，规范的 2/4 空格嵌套和有序列表仍保持正确。
  - **Markdown 健壮性**：链接目的地括号配对改为一次扫描并复用，未闭合 `](` 32,000 字符从约 80s 降为约 0.05s；极深嵌套的 `RecursionError` 包装为可读 `ValueError`，GUI/CLI 可正常提示。
  - **引擎内存**：格子放置清单按页惰性栅格化并直接逐页产出；多页预览只栅格化首页，PNG/PDF 导出逐页消费释放，不再一次性常驻全部页面 bool 掩码。区域合成仍需按页索引主文字掩码，保留列表路径。
  - **CLI / 检测 / SDT**：显式 `--background` 换成另一张纸时作废旧 `grid`（同路径保留）；`detect_grid` 只对正常解码后结构不合格的图片返回 `None`，不可读/损坏输入抛原始异常，GUI 显示“识别失败”，CLI 干净退出 1；`SdtError` 归入 `HandwritingParams.ValidationError`，坏轨迹包在 CLI 按参数错误返回 2。保留的 Markdown 子集差异（如 `~x~`、标题内独立 `$$…$$` 拆段、表格后裸行、单元格 `<br>`、Setext 续行空格）继续按“不保证全部边缘规则”处理。
- **第二轮独立复审后加固**：
  - **预设数据**：`楷书 红作文纸.json` 的历史负上边距 `-5 → 0`；新增测试要求全部自带预设都能载入并通过完整校验。旧预设兼容结论按真实口径修正为 10 个有效旧预设。
  - **Markdown 链接扫描**：为每段预计算方括号配对（跳过转义与完整代码 span）和引号感知的链接目的地圆括号配对；仅在候选起点落入全局引号区间时回退独立扫描，并由共享字符预算限界。`[a](`×16000、`![a](`×16000、`[a`×20000 且含引用定义分别约 0.10s / 0.14s / 0.04s；嵌套方括号、转义、代码 span、title 内括号、引号内链接等回归通过。当时随机 9,506 例与改动前一致的结论只适用于该批语料（未覆盖注释/公式/自动链接内的落单反引号），不外推到全部链接语义；遗漏由第三轮复审发现并修复。
  - **列表与引用边界**：阶梯缩进 0–5 空格现在与 Rust 一致：`e`（缩进 4）并入 `d` 项文字，`f`（缩进 5）成为 `d` 的嵌套子项，不再把二者都当顶层新项；有序列表同样对齐。Setext `===` 下划线后紧跟的定义恢复注册（与 Rust 一致），单独一行 `===` 仍是普通段落；表格后紧跟的定义按 Rust/pulldown-cmark 实测仍显示为表格数据行，不静默删除，保留该可见行为。区域+格子合成一次性索引全部主文字掩码、SDT 约 13ms/字及已声明的其它 Markdown 子集差异仍作为已知边界。
- **第三轮独立复审后加固**：
  - **链接预扫描回归**：`_matching_bracket_ends` 改为先在等长遮罩视图上配对；遮罩严格跟随主循环对反斜杠/公式（`$…$`、`$$…$$`、`\(…\)`、`\[…\]`）、行内 HTML 标签、自动链接和注释的跳过规则，并随 `allow_html` 切换。注释/公式/自动链接中的落单反引号不再让后面的链接、图片变成原始源码；行内 HTML 属性中的反引号同样隔离。链接目的地的圆括号预配对仍直接作用于原始 URL 文本，不受遮罩影响。与上一提交的 12,004 例带 `$`、反引号、注释、自动链接、HTML 标签的随机行内差分仅 5 例不同：4 例是预置的落单反引号回归，另 1 例是 HTML 标签属性含反引号时链接标签恢复正确解析；新增 6 类定向回归。
  - **行首单行注释**：`<!-- 注释 --> 正文` 现在保留同行“正文”，只跳过注释本身；纯注释行与多行注释块仍隐藏。引用定义预扫描也把带尾随正文的单行注释视为开启段落，避免紧邻定义被误吞。列表行内代码后的英文软换行空格（普通段落也受影响）、未闭合 `[^` 与反引号阶梯的旧二次扫描、引号预算耗尽后的字面链接、阶梯懒续行空标记等仍为已声明的非阻塞旧边界，本轮未扩大改动范围。
- **SDT 轨迹包纳入便携交付（负责人要求）**：把 `assets/sdt_trajectories.zip`（6763 个 `.npy`，5,896,642 字节，SHA-256 `2DAB19786696D02654D990931B8410F7ED64D34CC7252F405B2E50F0F30A3B53`）纳入仓库 `assets/`；本地 `build.ps1` 与 GitHub Actions Windows/Linux/macOS 便携 zip 都复制到解压后的 `assets/`。`bundled_sdt_pack_path()` / `resolve_sdt_pack_path()` 统一空路径解析：模型校验、引擎、GUI 默认路径和预设在便携包内都自动指向该包，显式自定义路径仍优先；预设保存为相对路径 `assets/sdt_trajectories.zip`。单文件 exe 不内嵌数据，未携带 `assets/` 时保持明确报错；测试覆盖内置包读取/渲染、GUI 默认路径、预设便携往返和缺失内置包错误。

## 4. 复现命令

```powershell
# 全部测试
.\.venv\Scripts\python.exe -m pytest -q

# 关键新增分组
.\.venv\Scripts\python.exe -m pytest -q tests/test_grid.py tests/test_grid_detect.py tests/test_grid_gui.py
.\.venv\Scripts\python.exe -m pytest -q tests/test_markdown_io.py tests/test_markdown_engine.py tests/test_markdown_gui.py
.\.venv\Scripts\python.exe -m pytest -q tests/test_sdt.py tests/test_sdt_engine.py
.\.venv\Scripts\python.exe -m pytest -q tests/test_ink.py tests/test_ink_engine.py
.\.venv\Scripts\python.exe -m pytest -q tests/test_background_cache.py

# 识别真实稿纸 / 导入 Markdown
.\.venv\Scripts\python.exe -m handwritesim.cli detect-grid --background "backgrounds\红作文 格子.webp" --json
.\.venv\Scripts\python.exe -m handwritesim.cli --markdown 笔记.md --font C:\Windows\Fonts\msyh.ttc --out output\markdown

# 打包
.\build.ps1
```

## 5. 交付文件清单（主要）

- 核心新增：`src/handwritesim/core/{grid,markdown_io,sdt,ink}.py`
- 核心修改：`models.py`（GridLayout/InkParams/sdt/no_math/run 字号）、`presets.py`（grid/sdt/ink 与便携路径）、`engine_fast.py`（格子排版/检测后处理接线/SDT/alpha ink/底图缓存）、`engine_handright.py`（不支持特性明确拒绝）、`cli.py`（`detect-grid`、`--markdown`）
- GUI：`gui/ui.py`（格子/SDT/墨迹子组、Markdown 导入按钮）、`gui/main_window.py`（模型映射、检测与换背景失效、Markdown 导入、预设回填、降采样缩放、no_math/小数 run 字号往返）
- 测试：`tests/test_grid*.py`、`tests/test_markdown_*.py`、`tests/test_sdt*.py`、`tests/test_ink*.py`、`tests/test_background_cache.py`，以及 `test_cli.py` / `test_presets.py` 增补
- 文档：本验收记录、`docs/2026-12-17-pr4-triage.md`、README、CHANGELOG `[Unreleased]`、`presets/楷书 红作文格子 对齐.json`
