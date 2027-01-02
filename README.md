# 手写模拟器（HandWriteSim）

把普通文本变成以假乱真的手写体图片：选择一款手写字体、一张信纸背景，程序会按真实的书写习惯排版并施加**字距、行距、字号、笔画位移、笔画旋转**等多种随机扰动，让每个字、每一页都独一无二。

提供 **图形界面（GUI）** 与 **命令行（CLI）** 两种使用方式，核心引擎基于 `numpy` + `scipy` 全向量化重写，预览渲染一页约 0.15 秒，实时交互流畅。

## 界面预览

主界面：输入文本、选择字体 / 背景、调整排版参数，右侧实时预览渲染效果，支持多页翻页与一键导出 PNG / PDF：

![Python 版主界面（浅色）](docs/images/gui-main.png)

深色模式：

![Python 版主界面（深色）](docs/images/gui-main-dark.png)

框选文字区域：在预览图上拖拽画框，框内文字独立排版渲染，支持手写体 / 打印体混排与逐区域参数覆盖：

![框选文字区域示例](docs/images/gui-region-select.png)

## 与 Rust 版的关系

本项目另有 [handwrite-sim](https://github.com/bamboostrip/Handwriting-sim-rs)（Rust 版）——纯 Rust 重写（ab_glyph + 自研笔画扰动引擎），两个版本功能保持同步：

| | Python 版 | Rust 版 |
| --- | --- | --- |
| 渲染引擎 | numpy + scipy（FastEngine） | 纯 Rust：ab_glyph + 自研笔画扰动引擎 |
| 界面 | PySide6 | Tauri 2 + Vue 3（系统 WebView 渲染；Rust 命令层复用核心引擎） |
| PDF 导出 | ✅（同步对齐） | ✅ **300 DPI 位图层 PDF**（printpdf + lopdf） |
| 错字率模拟 | ✅（同步对齐） | ✅ **错字率 + 划掉重写**（单线/双线/斜线/叉号四种涂改样式） |
| 框选文字区域 / 文档底图 | ✅（同步对齐） | ✅（该功能由 Rust 版先行实现，Python 版已对齐） |
| docx 导入 | python-docx | zip + quick-xml 自研解析（对齐/首行缩进） |
| 预览降采样 | PIL resize | fast_image_resize（SIMD，32MP 背景毫秒级） |
| 预览缩放 / 平移 / 聚焦区域 | ✅ 滚轮缩放、拖拽平移、区域聚焦（上限 200%） | ✅ |
| 首次引导 / 错误横幅 / 预设资源回退 | ✅ | ✅ |
| Agent / MCP / CLI | ✅ CLI `capabilities` / `validate` / `measure` / `list-fonts` + MCP stdio | ✅ |

> 两个版本功能保持同步（PDF 导出、错字率模拟 Python 版已对齐）。
> 由于 Rust 版性能优异，部分新功能可能由 Rust 版先行实现，随后同步到 Python 版。
>
> **Python v0.7.0 已对齐 Rust v0.6.3**：同步了 Rust 版的**格子对齐与识别、Markdown 导入、SDT 轨迹渲染（实验，便携包随附轨迹包）、墨迹级后处理（实验）与多页底图复用**；并在此基础上补齐**预览缩放 / 平移 / 区域聚焦、首次引导与错误横幅、预设资源回退、Agent CLI 与 MCP stdio 服务**。公式排版 / 符号图形标注仍列为后续独立排期。便携 zip 已按负责人要求附带 `assets/sdt_trajectories.zip`，可直接启用，也支持自定义轨迹包。Windows 同时提供**单文件版**（方便携带、直接打开）与**快速启动文件夹版**，应用内更新会按安装形态选择对应升级包。

## 技术栈

| 类别 | 选型 |
| --- | --- |
| 语言 / 运行时 | Python 3.15（`.python-version` 与 `requires-python` 锁定） |
| 依赖管理 | uv（`pyproject.toml` + `uv.lock`） |
| 界面 | PySide6（PySide6-Essentials，纯 Qt 控件 + 自动布局，无背景图片依赖） |
| 渲染引擎 | numpy + scipy（FastEngine，默认）；handright 8.2.0（可选经典后端） |
| 图像处理 | Pillow |
| PDF 导出 | img2pdf（300 DPI 位图层，PNG 无损嵌入）；PDF 文档模板为 pikepdf 矢量叠加（只加盖墨迹层） |
| PDF 栅格化 | pypdfium2（PDF 文档底图逐页渲染） |
| docx 解析 | python-docx |
| 测试 | pytest |
| 打包 | PyInstaller（Windows 快速启动 onedir 文件夹版；Linux/macOS onefile；`HandWriteSim.spec`） |

## 功能特性

### GUI（图形界面）

- **富文本输入**：多段文本、空行，所见即所得
- **段落排版工具**：左对齐 / 居中 / 右对齐 / 首行缩进（按 2 倍字体大小），支持整段应用
- **导入 docx**：自动解析段落对齐方式与首行缩进（支持 Word 的「首行缩进 2 字符」写法，沿样式链继承）；若文档带有高亮 / 背景色，导入时弹窗选择排版方式——「全部作为手写」忽略高亮整篇手写，「打印/手写混排」则高亮文字用手写体、未高亮文字保留打印体
- **划选标记与笔迹角色**：正文编辑器中划选文字后一键「设为打印 / 角色1 黄 / 角色2 绿 / 清除标记」，以背景色直观预览；「笔迹角色管理」为每个角色单独配置字体 / 颜色 / 扰动 σ，打印体角色强制零扰动零错字；Word 中首次出现的背景高亮自动映射为手写角色1，次出现映射为手写角色2……
- **背景与底图统一窗口**：「导入素材」组点「选择背景…」打开二级窗口，左侧按来源分五页——**本地图片**（单张）、**多页图片**（按列表顺序对应第 1、2… 页，超出页数复用最后一张）、**文档底图**（PDF / Word）、**内置素材**（`backgrounds/` 缩略图墙，递归子目录，双击即用）、**空白纸张**（A4/B5 等尺寸预设或自定义宽高、DPI、可编辑 `#RRGGBB` 底色 / 线条色（带取色器）、横线/方格/竖线/点阵纹路与「信纸横线 / 作文方格 / 竖排信笺 / 素纸」快捷模板，同参数按内容指纹复用文件，纸张 DPI 随预设保存；生成的文件保存在 `backgrounds/自定义纸张/`，可在内置素材墙直接复用）；「从文件导入…」或直接拖文件进窗口会按扩展名自动分流（1 张图片 → 本地图片，多张 → 多页图片，PDF/Word → 文档底图）。字体仍单独选择，支持 `.ttf` `.ttc` `.otf`
- **文档页面模板**：文档底图逐页渲染为缩略图，**勾选**决定哪些页成为模板页，**列表顺序即页序**，支持多选后批量拖拽排序 / 上移 / 下移 / **复制**（同一页可重复使用）/ 删除，以及重置；「提取填空框 / 保留完整底图」在窗口内直接选择；关闭窗口后再打开会恢复上次的勾选与页序（源文档修改后重新加载会重新渲染）。空白纸张与文档底图导出 PDF 时按各自 DPI 保持真实物理尺寸
- **文字颜色**：直接输入 `#RRGGBB` 十六进制颜色值
- **排版参数**：字水平间距、字竖直间距（行距）、字体大小，每个都带独立的随机扰动 σ
- **格子对齐**：「笔迹仿真与版式 → 格子对齐」可启用稿纸格内排版（起点 X/Y、格宽、格高、行步进、行列数、格内居中）；坐标均为背景原图像素，启用后按行列落格，字距/行距扰动与页边距不生效，框选区域不继承格子。**首次勾选启用时自动识别当前背景的格子并回填**，已有合法手调/预设格距保持不变；换背景时旧格子自动失效。支持收尾标点挤末格、CRLF、段落/runs/打印体与满页续排。
- **按背景识别格子**：首次启用自动识别；也可随时点「按背景识别格子」重新识别并回填参数，显示格宽/格高/行列/置信度；横线不等距稿纸、纯横线信纸、纯白纸会提示手填而不套用错误格距（Pillow + NumPy/SciPy 实现，**不引入 OpenCV**）
- **校准排版与生成文字区域**：「校准排版」按识别出的格子推荐字号并启用格子对齐；多页模板各页格线起点不同（首页带标题 / 姓名栏）时自动写入**逐页上边距**（`page_top_margins`，手动改上边距或起点 Y 退回单值；纯文本/段落路径同样按页生效）。「生成文字区域」可按当前格子批量生成文字区域：**每格一个**（格内居中）或**每行一个**（整行宽、贴底基线），默认上限 600 个；再次生成只替换上次生成的这一批，预览框选与文档自动识别区域保留；改格距 / 换背景 / 回填预设时同步清理
- **导入 Markdown（显式选择）**：导入 `.md` 为可编辑正文——支持标题字号、引用、嵌套有序/无序/任务列表、代码块/行内代码、表格、图片占位、分隔线与基础 HTML；代码片段保留 `no_math` 语义。公式本轮保留原文并给出提示（**不做公式排版**），不自动探测文件。
- **笔画扰动**：水平位移、竖直位移、笔画旋转三个独立扰动强度
- **写错字模拟**：错字率 0~30% 滑杆调节，错字划掉后按「右上方重写」（正上方略偏右、小一号、同一支笔加粗）或「后文重写」两种方式补写，涂改样式支持单线 / 双线 / 斜线 / 叉号
- **框选文字区域**：预览图上拖拽画框，文字在框内独立排版渲染，支持手写体 / 打印体混排；区域可指定所在页（如第 2 页框选）、列表悬浮高亮、单击显示可拖动 / 8 向缩放的调整框二次微调、双击重新编辑；表格导入生成的单元格区域在列表里带 **`表N·`** 前缀，区域对话框可一键「此字体应用到整张表格」
- **预览缩放 / 平移 / 聚焦区域**：预览区支持滚轮（含 Ctrl+滚轮 / 触控板）以光标为中心缩放（适应窗口 ~ 400%），中键或空白处左键拖拽平移，双击回到适应窗口；右上角提供「− / 适应 / 1:1 / +」缩放条与实时百分比，快捷键 Ctrl+0 / Ctrl+1 / Ctrl++ / Ctrl+-。缩放只改变显示视口，不改写区域坐标；换页 / 换背景自动回到适应窗口，同页自动重渲染保留视口。单击文字区域列表项会把该区域聚焦到预览中央（最多 200%）并进入可拖动 / 八向缩放调整框，便于逐框微调。
- **区域编辑对话框**：内置富文本段落编辑器（逐段对齐 / 首行缩进、行状态提示、一键导入 docx 段落）；字体文件对手写体与打印体都可单独指定；排版与扰动参数可逐区域覆盖（字距 / 行距 / 字号及 σ、笔画扰动、错字率与涂改样式、文字颜色、四向内边距），未设置项跟随主设置，打印体区域强制零扰动零错字；区域内容在所在页内排版，超出框选范围自然截断
- **导入 PDF / Word 文档底图**：任意 PDF（pypdfium2 栅格化）或 DOCX（Word COM / LibreOffice 转 PDF）在「背景与底图」窗口逐页渲染为多页背景，可直接勾选页面模板并在「打印稿」上框选手写填写，适合表格、试卷、实验报告等场景；**强烈推荐先在 Word 中另存为 PDF 再导入**，版式完全固化、像素级还原，避免 Word 直接导入受本机字体/渲染差异导致的表格错位；文档中的高亮色块或 `{{...}}`、`【...】` 占位标签会被自动检测——选「提取填空框」则擦除高亮底色、自动生成手写填空区域并按高亮颜色关联笔迹角色（复制页各带一份区域），选「保留完整底图」则原样保留色彩不生成填空（适合自带色块 / 表格样式的完整模板）
- **Word 表格识别导入**：导入 `.docx` 底图时自动解析表格结构——表格线原样保留在底图上，每个单元格的文字被提取为可编辑的手写区域；支持跨列（gridSpan）与纵向合并（vMerge，续行格不重复出区域）、空单元格按行列带推算矩形、单元格高亮 / 彩色字自动映射笔迹角色、`{{打印:...}}` 格生成印刷体区域、灰色高亮格整格保留印刷底图；跨页拆分的表格按页各自输出自己的一半，不重复不丢失（对齐 Rust 0.5.0 实现）
- **纯背景预览**：无需输入文字，选好背景（图片或导入文档）即可直接预览，方便先摆好版式再逐页框选
- **边距设置**：上 / 下 / 左 / 右 位置式布局，输入框位置即含义
- **边界提示（仅预览）**：开关 + 自定义颜色，非渲染区域半透明着色并绘制边距框线，直观看清文字实际渲染边界（默认关闭）
- **实时自动预览**：停止输入 300ms 后自动渲染，全程后台线程不卡界面；参数不完整时静默跳过
- **多页预览**：上一页 / 下一页 / 页码指示，自动分页
- **预览底色切换**：跟随主题 / 浅灰 / 深色三档，背景图与底色撞色时可切换以区分边界
- **预设系统**：预设文件夹（`presets/`）内预设可直接下拉切换，也支持保存 / 载入任意位置（JSON 格式，颜色为 `#RRGGBB`），旧版预设自动兼容
- **SDT 轨迹渲染（实验，默认关闭）**：「笔迹仿真与版式 → SDT 轨迹渲染（实验）」在便携 zip 中默认填入随附的 `assets/sdt_trajectories.zip`，勾选即可使用；也可改成自定义轨迹包（zip 或目录，内含 `<码点>.npy`）。只替换手写汉字的字形绘制，未覆盖字符/英文数字/打印体/公式回退字体轮廓，字宽、行高、分页不变。单独运行未携带 `assets/` 的 exe 时，启用但路径为空会明确报错而不是静默回退字体。
- **墨迹级后处理（实验，默认关闭）**：弹性形变、逐行墨色浓淡与干笔飞白；打印体角色/区域不参与后处理，固定 seed 可复现；关闭时与旧路径逐像素一致。
- **右栏六组折叠布局**：参数面板分为「预设 / 文本内容 / 文字区域 / 笔迹角色 / 导入素材 / 笔迹仿真与版式」六组；高频的「预设」置顶并默认展开（旧版底部折叠记录迁移一次，之后仍按用户选择记忆），组头带箭头、计数徽标与折叠记忆（`QSettings`）；导入入口（Word / Markdown 正文、背景与底图、字体）统一收进「导入素材」组并配语义说明；「选区角色」标记条仅在编辑器选中文字时出现
- **首次引导与冷启动兜底**：没有正文 / 背景 / 区域 / 预览时，预览区展示欢迎引导（三步说明 + 「用示例素材开始」「选择字体」「选择背景」「查看使用指南」）；「用示例素材开始」会优先载入内置示例预设并填入示例文案，开箱即可看到自然排版。缺少字体 / 背景 / 预设资源等问题改为预览区顶部可操作的**错误横幅**（带一键「选择字体 / 选择背景」入口），不再只能用模态弹窗提示。
- **现代主题与状态栏**：界面采用参考 motty 的炭灰 / 冷灰白基底 + 薄荷绿强调 + 圆角卡片布局（品牌顶栏、预览卡片、卡片化折叠分组、固定底部导出操作区）；底部状态栏左侧为「v{版本} · 关于与更新」，右侧一键轮转「跟随系统 / 浅色 / 深色」主题并即时生效、重启后保持（语义色 token 单一来源，深浅主题共用一份 QSS 模板，并通过 `QPalette` 让原生菜单 / 工具提示 / 文件对话框同步跟随）；界面字体直接使用系统原生 UI 字体（不写死 `font-family`），翻页 / 折叠 / 关闭 / 内置角色等图标使用随包 SVG。
- **文档模板 PDF 矢量叠加导出**：使用 PDF 文档模板导出 PDF 时，不再把整页重新栅格化，而是只把透明墨迹层盖到原始 PDF 页面上——模板的矢量 logo、文字、表格线与页面尺寸原样保留（按模板选页顺序输出，支持重复页、CropBox 与 0/90/180/270° 旋转）。墨迹层由引擎在合成时直接累积（字形覆盖率 × 真实墨色），抗锯齿的半透明边缘原样进入 PDF，浅色墨写在深底上也不会丢失。`extract` 模式擦除了高亮 / 表格印刷字、源文件不是 PDF，或文字溢出模板页数时自动退回位图导出，避免被擦内容“复活”或页序错乱
- **一键导出**：全部页面导出为 `0.png`、`1.png`……到所选目录（默认 `output/`），或一键导出 PDF——PDF 文档模板走矢量叠加，其余情况为 **300 DPI 位图层 PDF**（img2pdf，PNG 无损嵌入）

### CLI（命令行）

- 纯文本、docx 或 Markdown（`--markdown`）输入，批量生成手写图片
- `detect-grid --background <纸张> [--json]` 识别等距稿纸格子并输出参数（可读文本或 JSON）
- Agent 能力子命令：`capabilities`（JSON 能力清单）、`validate --preset <预设>`（校验参数并输出结构化报告）、`measure --preset <预设>`（测量文字 / 区域所需高度）、`list-fonts [--json]`（列出系统与 assets 字体）
- MCP stdio 服务：`handwrite-mcp`（或在源码环境 `uv run handwrite-mcp`），实现 `initialize` / `ping` / `tools/list` / `tools/call`，提供 `capabilities`、`validate_params`、`render_preview`、`export_png`、`export_pdf`、`measure_regions`、`list_fonts`、`detect_grid` 工具；支持 `--allow-read` / `--allow-write` 根目录限制与默认不覆盖已有文件
- 默认不覆盖已有文件 / 非空输出目录：再次导出需显式加 `--overwrite`（也可用 `--allow-read` / `--allow-write` 收窄可访问目录）
- 全部排版 / 扰动 / 颜色参数可用命令行指定
- 载入预设作为基础参数，命令行参数可覆盖
- `--save-preset` 生成后保存参数预设
- 未指定背景时自动生成纯白背景，可用 `--width` / `--height` 控制尺寸
- `--preview-only` 仅渲染第一页，快速查看效果
- `--pdf` 直接导出 300 DPI 位图层 PDF（替代图片导出）
- `--miswrite-*` 系列参数启用错字模拟（错字率 / 重写方式 / 涂改样式）
- `--no-antialias` 关闭笔画抗锯齿，回到 1-bit 二值掩码（用于与参考输出做像素比对）

MCP 客户端（Claude Desktop / Cursor 等）配置示例（便携包解压后把命令改为 `handwrite-mcp.exe` 的绝对路径）：

```json
{
  "mcpServers": {
    "handwrite-sim": {
      "command": "handwrite-mcp",
      "args": ["--allow-read", "D:/docs", "--allow-write", "D:/output"]
    }
  }
}
```


### 渲染引擎

- **高性能**：连通区域提取用 `scipy.ndimage.label`（C 实现），笔画扰动一次为全部笔画生成随机参数并做向量化坐标变换（旋转 + 平移），替代 handright 的逐像素 Python 循环
- **两种后端**：默认 FastEngine；可切换 `backend="handright"` 使用经典引擎对照
- **段落化排版**：标题居中、右对齐、首行缩进、空行占位，逐行流式跨页，与纯文本路径行为一致
- **真实书写习惯**：标点不换行（`end_chars`）、行首禁则字符（`start_chars`）等换行规则
- **随机性可控**：引擎与排版各自持有随机源，可传入 `seed` 复现结果
- **格子排版路径**：`grid` 启用时走独立的按行列落格路径，纯文本/段落/runs/打印体都保留样式与错字/字号/笔画扰动，收尾标点挤末格、后文重写可跨页
- **Markdown 导入**：标准库解析为现有 `Paragraph`/`TextRun`，不引入第三方 Markdown 依赖；标题/代码块等字号覆盖对任意角色生效
- **SDT 轨迹（实验）**：仅使用调用方提供的自定义轨迹包，覆盖字符按笔顺折线 + 笔宽/渐细扰动绘制，未覆盖走字体回退
- **笔画抗锯齿**：字形按 8 位覆盖率（PIL `"L"` 掩码）栅格化，笔画扰动时覆盖率随像素搬运，再按与 Rust `blend_alpha` 一致的整数公式混合进底色；放大 / 打印时字缘不再有硬阶梯。`HandwritingParams.antialias`（默认开启，不进预设）或 CLI `--no-antialias` 可回到 1-bit 二值掩码，输出与旧版逐像素一致
- **alpha 墨迹层（实验）**：笔画扰动后的局部 `uint8` 覆盖率层支持混合、弹性形变、逐行浓淡与飞白；关闭 ink 时常规合成同样走 `ink.blend_alpha_at`（稀疏版同一公式）
- **多页底图复用**：FastEngine 对同背景/同目标尺寸做有界 LRU 缓存（带文件 mtime/大小失效），跨页只解码/缩放一次，像素与未缓存路径逐页一致

## 环境要求与安装

- 操作系统：Windows（x64 / ARM64）、macOS 13+（Intel / Apple Silicon）、Linux（x86_64 glibc ≥ 2.34、aarch64 glibc ≥ 2.39）
- Python 3.15+（项目锁定 3.15）
- 包管理器：[uv](https://docs.astral.sh/uv/)

```powershell
# 一键安装全部依赖（自动按 .python-version 选择 Python 版本）
uv sync

# 如需开发/打包依赖（pytest、pyinstaller）
uv sync --extra dev
```

### 依赖清单

| 包 | 版本 | 用途 |
| --- | --- | --- |
| handright | 8.2.0 | 经典手写渲染后端（可选） |
| numpy | >=2.5.1 | 向量化渲染计算 |
| scipy | >=1.18.0 | 连通区域标记等 |
| pillow | >=11,<13 | 图像绘制与读写 |
| PySide6-Essentials | >=6.11,<6.12 | 图形界面（Qt6 绑定；6.11 系列支持 macOS 13+ 与 Python 3.15，6.12+ 需 macOS 14+） |
| python-docx | >=1.2.0 | docx 解析 |
| img2pdf | >=0.6.3 | PDF 位图层导出 |
| pikepdf | >=10.0 | PDF 文档模板矢量叠加导出 |
| pypdfium2 | >=4.30 | PDF 文档底图栅格化 |
| certifi | >=2026.11.20 | HTTPS 公共根证书兜底（检查更新 / 下载） |
| pytest | >=8.0（dev） | 测试 |
| pyinstaller | >=6.0（dev） | 打包 |

## 快速开始

### 启动图形界面

```powershell
uv run python main.py
# 或
uv run handwrite-gui
```

操作流程：输入文字 → 选择字体 → 点「选择背景…」在「背景与底图」窗口挑图片 / 文档模板 / 内置素材或生成空白纸张 → （可选）调整排版参数与颜色 → 点「预览」或直接「导出」。

### 便携模式（推荐）

exe 首次运行会自动在自身所在目录创建 `fonts/`、`backgrounds/`、`presets/` 三个文件夹：

- `fonts/`：把字体文件（`.ttf` / `.ttc` / `.otf`）放进去，选择字体时默认打开此目录
- `backgrounds/`：放背景图片，选择背景时默认打开此目录
- `presets/`：放预设文件，界面上的预设下拉框会列出此目录内的预设，一键切换

整个文件夹（exe + 资源目录）可以随意拷贝到任意位置，**所有相对路径都以 exe 所在目录为锚点**，无需修改任何路径。

### 命令行示例

```powershell
# 最简：微软雅黑字体，导出到 output/
uv run handwrite-cli "你好，世界！" --font C:/Windows/Fonts/msyh.ttc

# 指定背景与字号，多页文本自动分页
uv run handwrite-cli "第一页正文……第二页正文……" --font f.ttf --background bg.png --font-size 40

# 载入预设 + 命令行覆盖参数
uv run handwrite-cli --preset preset.json "文本内容" --font-size 48 --out output

# 导入 docx（解析对齐与首行缩进）
uv run handwrite-cli --docx 通知.docx --font f.ttf --background 信纸.png

# 导入 Markdown（公式保留源码并提示，需显式指定文件）
uv run handwrite-cli --markdown 笔记.md --font f.ttf --background 信纸.png

# 从稿纸背景识别格子（输出可读文本；加 --json 可程序化读取）
uv run handwrite-cli detect-grid --background "backgrounds/红作文 格子.webp"
uv run handwrite-cli detect-grid --background "backgrounds/红作文 格子.webp" --json

# 仅预览第一页
uv run handwrite-cli "你好" --font f.ttf --background bg.png --preview-only

# 生成并保存当前参数为预设
uv run handwrite-cli "你好" --font f.ttf --background bg.png --save-preset my.preset.json

# 直接导出 PDF（300 DPI 位图层）
uv run handwrite-cli "你好，世界！" --font f.ttf --background bg.png --pdf output/手写.pdf

# 开启错字模拟：5% 错字率，右上方小字重写，单线涂改
uv run handwrite-cli "很长很长的正文……" --font f.ttf --background bg.png --miswrite-rate 0.05 --miswrite-mode above --miswrite-style line
```

> 框选文字区域与 PDF / Word 文档底图为 GUI 功能（涉及画布交互），CLI 暂不提供。

## CLI 参数说明

| 参数 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `text` | 位置参数 | `""` | 要处理的手写文本 |
| `--docx` | 路径 | `""` | 导入 docx（解析对齐与首行缩进），与 text 互斥优先 |
| `--markdown` | 路径 | `""` | 导入 Markdown 为段落/样式 IR；公式保留源码并输出提示，代码片段 `no_math` |
| `--font` | 路径 | 必填 | 字体文件（`.ttf` / `.ttc`） |
| `--background` | 路径 | `""` | 背景图片；缺省时生成纯白背景 |
| `--width` / `--height` | int | 800 / 1200 | 纯白背景尺寸 |
| `--out` | 目录 | `output` | 输出目录 |
| `--preset` | 路径 | `""` | 载入预设（`.json` / `.txt` / `.preset`） |
| `--save-preset` | 路径 | `""` | 生成后保存参数为预设 |
| `--preview-only` | flag | 关 | 仅渲染第一页保存为 `preview.png` |
| `--font-size` | int | 36 | 字体大小 |
| `--word-spacing` | int | 5 | 字水平间距 |
| `--line-spacing` | int | 48 | 字竖直间距（行距，不含字高） |
| `--left/right/top/bottom-margin` | int | 30 | 四周边距 |
| `--word-spacing-sigma` | int | 2 | 字间距随机扰动 |
| `--line-spacing-sigma` | int | 2 | 行距随机扰动 |
| `--font-size-sigma` | int | 2 | 字号随机扰动 |
| `--perturb-x-sigma` | int | 2 | 笔画水平位移扰动 |
| `--perturb-y-sigma` | int | 2 | 笔画竖直位移扰动 |
| `--perturb-theta-sigma` | float | 0.05 | 笔画旋转扰动（弧度） |
| `--red` / `--green` / `--blue` | int | 0 | 文字颜色 RGB（0-255） |
| `--pdf` | 路径 | `""` | 导出 PDF 到指定文件（替代图片导出，300 DPI） |
| `--miswrite-rate` | float | 0.0 | 错字率 0~1（默认 0 关闭） |
| `--miswrite-mode` | enum | `above` | 错字重写方式：`above`（右上方小字重写）/ `rewrite`（后文重写） |
| `--miswrite-style` | enum | `line` | 涂改样式：`line` / `double_line` / `slash` / `cross` |
| `--no-antialias` | flag | 关 | 关闭笔画抗锯齿，回到 1-bit 二值掩码（与参考输出像素比对用） |

> `detect-grid` 是独立子命令：`handwrite-cli detect-grid --background <纸张> [--json]`。识别失败（横线不等距/只有横线/纯白）返回退出码 1 并提示手动填写；背景文件不存在返回 2。渲染时可直接使用含 `grid` 字段的预设；本轮不为每个格子参数暴露单独 CLI 开关。

## 预设文件格式

### JSON 预设（v2/v3，现行格式）

保存到 `.json` 时使用版本 2（无自定义 roles）或版本 3（含 roles），**只保存排版参数**（不含文本内容），颜色为 `#RRGGBB` 十六进制：

```json
{
  "version": 2,
  "params": {
    "color": "#000000",
    "font_path": "C:/Windows/Fonts/msyh.ttc",
    "background_path": "D:/信纸/横线信纸.png",
    "font_size": 36,
    "word_spacing": 5,
    "line_spacing": 48,
    "left_margin": 30,
    "right_margin": 30,
    "top_margin": 30,
    "bottom_margin": 30,
    "word_spacing_sigma": 2,
    "line_spacing_sigma": 2,
    "font_size_sigma": 2,
    "perturb_x_sigma": 2,
    "perturb_y_sigma": 2,
    "perturb_theta_sigma": 0.05,
    "end_chars": "，。",
    "start_chars": ""
  }
}
```

> 预设刻意**不包含** `text` / `paragraphs`：文本属于内容而非排版风格，载入预设时保留当前输入框内容。

可选的格子与实验字段（均向后兼容，旧预设缺字段时按 `grid: null`、`sdt_enabled: false`、`sdt_pack_path: ""`、`ink: null` 处理）：

```json
{
  "grid": {
    "x0": 331.09, "y0": 100.29,
    "cell_w": 178.36, "row_step": 292.73, "cell_h": 179.42,
    "cols": 20, "rows": 20, "center": true
  },
  "sdt_enabled": false,
  "sdt_pack_path": "",
  "ink": null
}
```

- `grid` 坐标/尺寸单位为**背景原图像素**；`cols/rows=0` 表示按画布自动推算，显式值也会裁剪到画布可容纳范围；`cell_h=0` 表示与 `row_step` 相同。示例见 `presets/楷书 红作文格子 对齐.json`。**不存在 `fixed_advance` 字段**，也不接受该字段。
- `ink` 启用示例：`{"enabled": true, "elasticity": 1.0, "density_jitter": 0.30, "dry_brush_probability": 0.60, "dry_brush_min_opacity": 0.55}`（各数值范围 0~1；默认关闭）。
- `sdt_pack_path` 指向轨迹包（zip 或目录）；留空时自动使用便携包随附的 `assets/sdt_trajectories.zip`。在便携包内保存预设时该路径会写成相对路径 `assets/sdt_trajectories.zip`，换机器解压后仍可解析。独立 exe 未携带 `assets/` 时，启用 SDT 必须显式指定自定义包。

### 兼容性

| 旧格式 | 载入行为 |
| --- | --- |
| JSON v1（`red` / `green` / `blue` 数字） | 自动转换载入，等价于新 hex 颜色 |
| 旧版 18 行纯文本（`.txt` / `.preset`） | 格式不变，照常载入 |
| 旧 JSON 预设缺少 `grid` / `ink` / `sdt_*` | 分别按 `None` / `None` / 关闭处理，行为与旧版一致 |
| 含 `fixed_advance` 或未知 `grid` 字段 | 非 Python 版字段被忽略/不生效；`grid` 内部未知字段会报校验错误，不会静默降级 |

旧版 18 行格式只支持整数列；整数值的 sigma（包括界面读回的 `2.0`）保存时会写回整数。当前界面也支持小数 sigma，这类设置如另存为 `.txt` / `.preset` 会明确提示无法无损保存，请改存 JSON；不会静默截断，也不会再写出保存后读不回的文件。默认的 `.json` 预设（v2/v3 + `#RRGGBB`，可含 `grid` / `ink` / 角色）完整保留小数。

## 项目结构

```
Handwriting-simulator/
├── main.py                      # GUI 启动入口（uv run python main.py）
├── pyproject.toml               # 项目元数据、依赖声明、脚本入口、uv 依赖覆盖
├── uv.lock                      # 依赖锁定文件
├── .python-version              # Python 版本锁定（3.15）
├── HandWriteSim.spec            # PyInstaller 打包配置（onefile，跨平台）
├── build.ps1                    # Windows 一键打包脚本
├── backgrounds/                 # 内置背景素材（随仓库分发，可自行替换）
├── presets/                     # 内置预设示例（JSON v2，相对路径引用资源）
├── fonts/                       # 运行时自动创建，用户自备字体（版权字体不入库）
├── ui/                          # GUI 资源
│   └── 3d.ico                   # 窗口图标
├── docs/
│   ├── images/                    # README 界面示例图
│   └── superpowers/               # 设计文档（段落化排版功能的设计与实现计划）
│       ├── plans/
│       └── specs/
├── src/handwritesim/            # 包源码（src 布局）
│   ├── app.py                   # GUI 应用入口（QApplication + MainWindow）
│   ├── cli.py                   # 命令行入口（argparse：生成 + capabilities/validate/measure/list-fonts）
│   ├── mcp_server.py            # MCP stdio 服务（JSON-RPC 2.0：initialize/tools/list/tools/call）
│   ├── agent_ops.py             # CLI/MCP 共用的无状态操作层（路径白名单 / overwrite 保护 / 渲染导出计量）
│   ├── core/                    # 核心逻辑层（不依赖任何 GUI 组件）
│   │   ├── models.py            # HandwritingParams / Paragraph 数据模型、校验、序列化
│   │   ├── paths.py             # 资产目录解析（exe 旁/项目根）与目录自动创建
│   │   ├── engine.py            # 引擎门面：统一接口，默认 fast 后端，可切 handright
│   │   ├── engine_fast.py       # FastEngine：numpy/scipy 高性能渲染
│   │   ├── engine_handright.py  # HandrightEngine：handright 经典后端
│   │   ├── grid.py              # GridLayout/GridDetection、格子几何裁剪与 Pillow 格线识别
│   │   ├── markdown_io.py       # Markdown → Paragraph/TextRun（标题/列表/表格/代码/公式提示）
│   │   ├── sdt.py               # SDT 轨迹包读取（内置/自定义）与笔顺折线栅格化（bool 硬边 / uint8 盒式滤波覆盖率，整条笔画向量化）
│   │   ├── ink.py               # uint8 覆盖率契约：稀疏/稠密混合、RGBA 墨迹层累积、弹性/浓淡/飞白后处理
│   │   ├── net.py               # HTTPS 证书信任：环境变量 CA / certifi 兜底 / 证书错误文案
│   │   ├── docx_io.py           # docx 解析：段落对齐 + 首行缩进（含样式链继承）、表格 body 元素流
│   │   ├── docx_tables.py       # docx 表格视图与单元格定位（跨页匹配 / 行列带矩形推断）
│   │   ├── doc_render.py        # PDF/DOCX 文档底图栅格化（pypdfium2 / Word COM / LibreOffice）+ 表格/高亮区域识别
│   │   ├── pdf_overlay.py       # PDF 文档模板矢量叠加：把 RGBA 墨迹层盖到原页面（CropBox / Rotate / 资源名避让）
│   │   ├── presets.py           # 预设读写：JSON v2 + 旧版文本兼容 + 相对路径双向转换
│   │   └── preset_assets.py     # 预设资源校验与缺字体/背景/SDT 包时的回退报告
│   └── gui/                     # 图形界面层
│       ├── ui.py                # Qt 界面构建（纯控件 + 自动布局 + 六组折叠面板；按原路径重新导出主题 API）
│       ├── theme/               # 语义色 token + 单份 QSS 模板（base.qss.tmpl）+ QPalette + 主题/折叠偏好
│       ├── collapsible.py       # 可折叠分组控件（标题计数 + 折叠态持久化）
│       ├── main_window.py       # 主窗口逻辑：参数映射、事件、预览降采样、框选区域与文档底图管理
│       ├── background_dialog.py # 背景与底图窗口：五种来源分流 + 文档页面模板 + 异步渲染
│       ├── paper_dialog.py      # 空白纸张编辑器（PaperEditor）与独立对话框
│       ├── viewport.py          # 预览视口纯函数：fit/manual、锚点缩放、累计平移、聚焦区域（对齐 Rust viewport.ts）
│       ├── welcome_panel.py     # 首次引导 / 空白工作区欢迎面板
│       ├── region_dialog.py     # 框选区域编辑对话框：段落编辑器 + 逐区域参数覆盖面板 + 整表字体
│       ├── workers.py           # QThread 后台渲染 / 导出，信号回传结果
│       └── resources.py         # 资源路径解析（开发 / PyInstaller 双环境）
└── tests/                       # pytest 测试
    ├── test_docx_io.py          # docx 对齐与缩进解析
    ├── test_docx_tables.py      # 表格结构解析与单元格定位匹配（跨页分割 / 合并格 / 带推断）
    ├── test_table_render.py     # 表格区域生成、字符级擦除、换行签名合并、高亮分流
    ├── test_doc_background.py   # 文档底图（PDF/DOCX 打印预览）与逐页背景
    ├── test_background_dialog.py # 背景与底图窗口：分流 / 页面模板 / 异步竞态 / 主窗口落地
    ├── test_docx_conversion.py  # docx→PDF 转换器探测（PATH/安装目录/注册表）与失败提示
    ├── test_engine.py           # 引擎接口、校验、参数序列化
    ├── test_engine_fast.py      # FastEngine 渲染与段落路径
    ├── test_grid.py             # 格子模型/预设/纯文本与段落落格、标点/CRLF/重写/分页
    ├── test_grid_detect.py      # 内置真实稿纸与合成漏线/贴边/非等距拒绝
    ├── test_markdown_io.py      # Markdown 语法结构、公式/代码隔离、warnings
    ├── test_sdt.py              # 自定义 SDT 轨迹包解析/安全限制/栅格化（含覆盖率与逐胶囊逐位一致）
    ├── test_ink.py              # 墨迹 alpha 后处理核心算法与确定性
    ├── test_antialias.py        # 抗锯齿覆盖率掩码、RGBA 墨迹层、PDF 叠加半透明边缘、预览/导出一致
    ├── test_background_cache.py # 多页底图复用、失效与逐页像素一致
    ├── test_gui_consistency.py  # GUI 预览/导出一致性回归
    ├── test_miswrite.py         # 错字划掉重写（错字率驱动）
    ├── test_pdf_export.py       # PDF 导出（img2pdf 位图层，300 DPI 页尺寸）
    ├── test_pdf_fidelity.py     # PDF 保真：墨迹层 / 矢量叠加 / 旋转与 CropBox / 回退
    ├── test_presets.py          # 预设读写、hex 颜色、相对路径往返、新旧格式兼容
    ├── test_preview_label.py    # 预览坐标换算（系统 DPI 缩放下框选不错位）
    ├── test_viewport.py         # 视口几何纯函数（对齐 Rust 场景逐项对照）
    ├── test_preview_zoom.py     # 滚轮缩放 / 平移 / 聚焦区域 / 欢迎引导 / 错误横幅 / 预设回退
    ├── test_cli_agent.py / test_mcp_server.py # Agent 子命令与 MCP stdio 协议 / 权限 / overwrite
    ├── test_preset_assets.py    # 预设资源校验与回退纯逻辑
    └── test_regions.py          # 框选文字区域（手写/打印混排）引擎
```

### 分层约定

- `core/` 不 import 任何 GUI 模块，GUI 与 CLI 共同依赖 core，保证命令行与图形界面行为一致
- 数据流：GUI/CLI → `HandwritingParams`（校验）→ `HandwritingEngine` → 图片
- 界面控件名沿用历史命名（`lineEdit_10` 等），`main_window.py` 通过对象名引用，与 `ui.py` 解耦

## 渲染引擎原理

### FastEngine（默认）

针对 handright 逐像素纯 Python 循环的性能瓶颈，用 numpy + scipy 重写：

1. **排版**：复用 PIL C 层 `ImageDraw.text` 逐字绘制（本就快，非瓶颈），逐字字号 / 行位高斯扰动，字符宽度按 `(字号, 字符)` 缓存
2. **连通区域提取**：`scipy.ndimage.label`（C 实现）一次得到所有笔画的像素标签，替代原 Python DFS
3. **笔画扰动**：对每个笔画用 numpy 向量化坐标变换（绕笔画中心旋转 + 平移），一次写回画布

### 段落渲染路径

`params.paragraphs` 非空时启用：每个段落独立排版（对齐 / 首行缩进），按行提取墨迹后逐行流式拼接跨页；行节奏与纯文本路径完全对齐，空行保留占位。居中按行测量水平置中；右对齐按行逻辑宽度（含尾部空格）平移到右边距。

### 区域渲染路径

`params.regions` 非空时，每个框选区域在其指定页内独立排版：区域文本按 `region.paragraphs`（或区域对齐 / 缩进设置）转为段落流，套用逐区域覆盖参数（未设置项跟随主设置；打印体区域强制零扰动、零错字），墨迹绘制限制在框选矩形内，超出部分自然截断、不跨页延伸。区域随机源独立（`random.Random(f"{seed}|region{i}")`），与主文本互不干扰，同 seed 下预览与导出逐像素一致。

### 格子排版与识别

`params.grid`（`GridLayout`）非空且 FastEngine 渲染主正文时走独立格子路径：第 k 个字符落在 `x0 + col*cell_w, y0 + row*row_step` 的 `(row,col)` 格；按 `cols/rows` 折行分页（不按像素宽度估算），画布裁剪保留 1px 浮点容差；保留字号扰动、错字、后文重写跨页与笔画扰动，字距/行距扰动和页边距在格子模式不参与；收尾标点（`end_chars` ∪ 常见全角收尾标点）满行时挤入末格右半，一格最多一个。段落每段另起一行，多 Run/打印体按 `(role_id,color)` 分层保留样式；框选区域不继承主文档 grid。

`detect_grid()` 用 Pillow 缩到工作宽 1100px，按亮度 <205 做横/纵投影，取连续阈值段峰值为线心；纵向 `regular_run` 按步进序号补漏线，最小二乘拟合线心并拒绝残差超过 `max(step*0.08, 1.5)` 的非等距网格；横向先用“横带内竖线贯穿率 ≥60%”识别格子行并同样等距校验/裁剪到画布内；返回 `GridLayout + 线数 + 置信度 + 原图尺寸`，无 OpenCV 依赖。

### Markdown 导入

`core/markdown_io.py` 以标准库解析 Markdown 为现有 `Paragraph`/`TextRun`（不引入第三方解析器）：ATX / Setext 标题按级别映射 `run.font_size`，正文默认首行缩进 2em，引用/列表/表格等前缀映射到现有 IR；支持自动链接、下划线/删除线/三重强调与 `<br>`、`<p>`（行内也可拆段）、`<noindent>`、`<img>` 等基础 HTML。公式（`$…$`、`$$…$$`、`\(…\)`、`\[…\]`）保留源码并给去重 warning，围栏/缩进代码、行内代码、HTML 属性与链接 URL 中的 `$` 不误判，代码/字面量 `$` 设置 `no_math=True`，表格按显示宽度用空格/`─┼─` 近似对齐。`<newpage>` 忽略并 warning。

### SDT 轨迹与墨迹后处理（实验）

- **SDT**：`sdt_enabled=True` 时打开 `sdt_pack_path` 指定的轨迹包（zip/目录，`<码点>.npy`）；路径留空则自动使用资产根目录下的 `assets/sdt_trajectories.zip`。仅对手写 CJK 统一表意文字中 `contains()` 的字符用笔顺折线替代字体轮廓；绘制保留字形墨迹框（字宽/行高/分页仍由原字体布局决定），未覆盖字符/ASCII/打印体角色与区域回退字体轮廓。抗锯齿开启时胶囊按 1 像素盒式滤波写覆盖率（`sdt.draw_capsule` 对 uint8 掩码），整条笔画按块向量化（`_draw_stroke_coverage`，与逐胶囊逐位一致），A4 页 480 个 SDT 字约 1 s（原硬边逐胶囊路径约 3.8 s）；关闭时仍是硬边判定。单个 npy ≤8MiB、包条目/解压体积有上限、损坏轨迹拒绝并回退字体。便携 zip 与本地 `build.ps1`、GitHub Actions 便携包都会带入仓库 `assets/sdt_trajectories.zip`；单文件 exe 不内嵌该数据。
- **墨迹后处理**：`params.ink` 启用时先把笔画扰动后的覆盖率掩码搬成 `uint8` alpha 层（抗锯齿下边缘为 1..254，二值下为 0/255），再调用 `core/ink.py` 做平滑位移场弹性形变（前向双线性 splat）、按连续墨迹行做浓淡（水平正弦 × band_gain）与概率干笔飞白（四方向渐浓 + 低分辨率纹理 n³），最后按 `blend_alpha` 以 0..255 覆盖率混合到 RGB；打印体层/区域不进入后处理但仍按覆盖率混合。关闭/无效果时与不开 ink 的渲染逐像素一致。

### 笔画抗锯齿与 RGBA 墨迹层

`HandwritingParams.antialias`（默认 `True`）决定页掩码的栅格化模式：开启时字形画在 PIL `"L"` 画布上得到 0..255 覆盖率，关闭时回到 `"1"` 二值画布（与旧版逐像素一致）。两条路径产出的页掩码统一为 `uint8`（二值即 0/255），`_perturbed_positions` 做笔画扰动时覆盖率随像素一起搬运，合成统一走 `ink.blend_alpha_at`：与 `blend_alpha` / Rust 共用同一整数公式 `(fill·a + dst·(255−a) + 127)//255`，重采样碰撞的重复位置取最大覆盖率；完全覆盖的像素直接写墨色（二值模式因此与旧版直写同样快）。段落路径逐行在局部画布绘制再拼回整页，跨行重叠处用 `ink.over_coverage` 合成——该公式与 PIL `"L"` 画布上 `draw.bitmap` 的混合取整逐值一致，所以段落 / 混排路径与纯文本整页画布逐像素相同（三层以上半透明墨迹重叠处因整数取整不满足结合律允许 ±1 级）。SDT 轨迹的覆盖层随同一开关选 dtype：开启时 uint8，`sdt.draw_capsule` 对每个胶囊按像素中心到轴线距离写 `rint(clip((r + 0.5 − dist)·255))` 并对重叠胶囊取 max（相邻笔段的圆头在关节处必然重叠，取 max 才不会像 over 合成那样出现深环），覆盖率 ≥ 128 的像素集合与硬判定完全相同；关闭时 bool 硬边。

`FastEngine.generate_with_ink_layers(params)` 在合成的同时把每批墨迹（覆盖率 × 真实墨色）以 Porter-Duff over 累积进 `ink.InkLayer`（预乘 `uint16` 保存，`to_image()` 反预乘为 RGBA），恒有 `页面 == over(墨迹层, 底图)`（整数取整 ±1，极端多层重叠 ±2）。PDF 模板叠加导出直接消费这一层，不再由「渲染页 − 底图」差集反推 alpha：浅色墨写在深底上不会消失、半透明边缘不会被二次混合提亮、叠加结果与查看器底色渲染无关。墨迹层只在 `generate_with_ink_layers` / 模板导出时分配（300 DPI 约 60 MB/页，耗时 +11%~34%），普通 PNG 导出与预览不付出这份开销；抗锯齿本身相对旧引擎的耗时差异在 ±5% 内。

### 多页底图复用

`FastEngine` 用有界 LRU（上限 8 项）按 `(路径, 目标尺寸, mtime_ns, 文件大小)` 缓存原尺寸 RGB 与目标尺寸数组：同一背景多页只解码一次、尺寸一致时零拷贝复用；不同背景仍逐页加载；首页尺寸不一致的页回退 LANCZOS 缩放到首页尺寸并计入独立缓存。文件被替换或触摸 mtime 后自动失效；可用 `clear_background_cache()` 与 `background_cache_stats()` 观察/清理。

### 随机性

- 排版随机源：`random.Random(seed)`，保证逐字扰动序列可复现
- 笔画扰动随机源：`numpy.random.default_rng(seed)`
- 预览与导出的随机行为一致（预览仅针对超大背景做参数等比缩放）

### 换行规则

- `end_chars`（默认 `，。`）：行尾遇到这些字符时不换行，避免标点孤悬行首
- `start_chars`：行首禁则字符

### 预览降采样策略

背景宽度超过 4096px 时，预览将背景缩放到 4096 宽，并**按同一比例缩放全部空间参数**（字号、边距、间距、扰动、角色/区域/Run 字号），保证预览与导出布局一致、行线不错位；格子坐标 `grid` 同样按比例缩放并保留浮点（不取整），行列数/居中开关不变；导出始终使用原始参数全分辨率渲染。

## 开发指南

```powershell
# 运行全部测试
uv run pytest

# 运行单个测试文件
uv run pytest tests/test_presets.py -v
```

当前测试覆盖：引擎生成 / 预览 / 导出、参数校验、段落往返序列化、docx 对齐与缩进解析、预设新旧格式兼容、hex 颜色解析，以及格子对齐/识别、Markdown 导入、自定义 SDT 轨迹、墨迹后处理、多页底图复用与对应 GUI/CLI 路径。

### 代码规范要点

- 核心逻辑放 `core/`，GUI 只做控件映射与任务调度
- 渲染 / 导出在 `QThread` 中执行，禁止在子线程操作控件
- 参数校验统一在 `HandwritingParams.validate()`，GUI 与 CLI 共用
- 数字输入框禁用滚轮改值（`NoWheelSpinBox`），避免与滚动面板冲突

### 设计文档

功能开发遵循「先设计后编码」流程，相关设计文档位于 `docs/superpowers/specs/` 与 `docs/superpowers/plans/`（如段落化排版的设计与实现计划）。

## 字体与版权

**仓库不随包分发任何字体**：手写体多为商业版权字体（如汉呈、华阳、云江等字库），开源分发需授权，故请用户自备字体。推荐以下**开源 / 免费可商用**的手写体（下载后放入 `fonts/` 即可）：

| 字体 | 协议 | 说明 |
| --- | --- | --- |
| 霞鹜文楷（LXGW WenKai） | OFL 1.1 | 开源可商用，最接近手写体观感 |
| 沐瑶随心手写体 | 免费可商用 | 灵动手写风格 |
| 站酷小薇 / 站酷快乐体 | 免费可商用 | 站酷字库出品 |
| 内海字体（NeiHai） | 开源 | 手写圆体 |

仓库内置的 `backgrounds/`（信纸、格子纸等）与 `presets/`（参数示例）均为原创素材，可自由使用与分发。

**SDT 轨迹包说明**：应负责人明确要求，便携 zip 现已附带从 Rust v0.6.3 参考仓库取得的 `assets/sdt_trajectories.zip`（6763 个 `.npy` 字形轨迹，5,896,642 字节）。仓库内副本位于 `assets/sdt_trajectories.zip`，便携包解压后位于 exe 同级的 `assets/`；单文件 exe 不内嵌，若脱离便携包单独运行，可把 `assets/sdt_trajectories.zip` 放到 exe 旁的 `assets/`，或在界面中选择自定义轨迹包。应用只读本地资产，不依赖 Rust 工作区路径。

## 打包发布

```powershell
# Windows（同时构建单文件版与快速启动文件夹版）
powershell -ExecutionPolicy Bypass -File build.ps1

# macOS / Linux（等价命令）
uv run --extra dev pyinstaller --noconfirm --clean HandWriteSim.spec
```

> 也可以直接在 GitHub Actions 中构建：推送 `v*` 标签或手动触发 `Build and Release` workflow（`.github/workflows/build.yml`），Windows 产出单文件便携 zip + 单文件升级 exe + 快速启动便携 zip，Linux / macOS 产出便携 zip + 单文件升级包，打标签时自动发布到 Release。

- Windows 产物：
  - `dist/HandWriteSim.exe`（单文件 GUI，方便携带、直接打开；启动时自解压所以稍慢）与 `dist/HandWriteSim-windows-x86_64.zip`（单文件便携包）
  - `dist/HandWriteSim-fast-windows-x86_64.zip`（快速启动文件夹版，解压即用，内含 `HandWriteSim.exe`、`_internal/` 运行库、CLI/MCP、预设 / 背景 / SDT 轨迹包，启动无需解包）
- Linux / macOS 产物：便携 zip 与单文件升级包（替换旧二进制即可）；自动更新界面在 Windows 上按安装形态匹配资产。
- **自动更新（按运行形态严格匹配，互不覆盖）**：
  - **单文件版**（含 ≤ v0.6.3 的旧更新器）只匹配 `HandWriteSim-windows-x86_64.exe` / `HandWriteSim.exe`，覆盖自身 exe 后重启，继续使用单文件版；不会下载 fast zip。
  - **快速启动文件夹版**只匹配 `HandWriteSim-fast-windows-x86_64.zip`；校验大小、SHA-256、zip 布局后，退出时替换 `_internal/`、主程序与 CLI/MCP，并合并 `fonts/`、`backgrounds/`、`presets/`、`assets/`（保留用户新增文件与 `output/`），失败回滚旧代码。它不会下载单文件 exe。
  - 找不到与当前形态匹配的资产，或下载到的包形态不匹配时，界面回退浏览器下载并拒绝自动替换。
- **单文件用户想改用快速启动版**（可选）：手动下载 `HandWriteSim-fast-windows-x86_64.zip` 解压到新目录，再把旧目录的 `fonts/`、`backgrounds/`、`presets/`、`output/` 拷到新目录；不迁移则继续自动更新单文件版。
- Windows 单文件版启动时会立即显示带转圈动画的品牌启动画面，解压完成、主窗口就绪后自动关闭；文件夹版启动已足够快，不显示启动画面。
- 便携模式：首次运行自动创建 `fonts/`、`backgrounds/`、`presets/` 目录，把资源放进去即可，整个文件夹可随意拷贝
- 打包配置见 `HandWriteSim.spec`，已按 `sys.platform` 跨平台适配：
  - imageformats 插件按平台文件名收集（`qjpeg.dll` / `libqjpeg.so` / `libqjpeg.dylib`）
  - 未使用 Qt DLL 的剔除清单仅 Windows 生效，其余平台保留避免启动失败
  - 图标仅 Windows 支持 `.ico`，Linux/macOS 使用默认图标
  - UPX 压缩仅非 macOS 平台启用（不破坏签名）
- 首次运行若被杀毒软件（如 Windows Defender）实时扫描拦截，等待扫描完成或将其加入白名单后即可正常启动（PyInstaller 打包程序的常见现象，并非程序问题）

## 常见问题

**为什么没有随包字体？**
手写体多为商业版权字体，开源分发需授权，故仓库不提供字体。请自备字体放入 `fonts/` 目录，或从上方「字体与版权」章节的开源字体清单中下载。预设中的字体路径为占位（如 `fonts/云烟体.ttf`），对应的字体文件放入后即可使用，也可以直接改用其他字体。

**为什么预览没有边界提示？**
边界提示默认关闭，勾选「边界提示(仅预览)」后按边距参数在预览图上着色并绘制框线，可自定义提示颜色（`#RRGGBB`）。

**载入预设后文本被清空了吗？**
不会。预设只包含排版参数，载入时保留当前文本输入框内容；仅当旧预设本身携带文本时才会回填。

**自动预览什么时候不触发？**
字体 / 背景缺失时静默跳过，不弹窗打断输入；未输入文字但背景就绪时会渲染**纯背景预览**（方便先摆版式再框选），输入停止 300ms 后触发。

**「检查更新」提示 TLS 证书校验失败怎么办？**
通常是代理 / 公司网关的 HTTPS 解密根证书不在 Python 的可信列表里。可关闭代理的「HTTPS 解密（MITM）」后重试；把代理根证书导入系统信任存储（macOS 为「钥匙串访问 → 系统」并设为始终信任）；或设置环境变量 `SSL_CERT_FILE`（也支持 `REQUESTS_CA_BUNDLE` / `CURL_CA_BUNDLE`）指向该证书的 `.pem` 文件后重启软件。软件在系统默认信任链之外会叠加 `certifi` 公共根证书，不会读取钥匙串里的全部证书来绕过系统信任策略；失败弹窗会显示具体原因（证书问题附上述建议）。

**macOS 终端里的 `NSOpenPanel overrides the method identifier` 是什么？**
这是 AppKit 内部的无害日志，与软件逻辑无关。macOS 上默认已通过 `OS_ACTIVITY_MODE=disable` 屏蔽；如需保留系统日志排查问题，设置环境变量 `HANDWRITESIM_KEEP_OS_LOG=1` 即可。

**导入 Word 文档底图需要什么环境？**
PDF 底图开箱即用（内置 pypdfium2 栅格化）；DOCX 底图需要本机装有 Microsoft Word（COM 自动化，仅 Windows）或 LibreOffice 其一。LibreOffice **无需加入 PATH**：程序会依次检查 PATH、各平台默认安装目录（如 `C:\Program Files\LibreOffice\program`、`/Applications/LibreOffice.app/Contents/MacOS`）与 Windows 注册表 `LibreOffice\UNO\InstallPath`；仍找不到时，报错里会列出已检查的位置与解决办法。手动改选图片背景时，文档底图状态自动失效。

**导入时弹出的「检测到高亮」对话框怎么选？**
- 导入 docx 到正文：选「全部作为手写」则忽略高亮整篇手写；选「打印/手写混排」则高亮文字用手写体、未高亮文字保留打印体。
- 导入 PDF / Word 文档底图：在「背景与底图」窗口选「文档底图」或直接拖入文件，可逐页勾选 / 排序 / 复制 / 删除模板页；选「提取填空框」会擦除高亮底色、自动生成手写填空区域并按颜色关联笔迹角色；选「保留完整底图」则不擦除、不生成填空区域，适合带色块 / 表格样式的完整模板。

**软件里能查看功能使用说明吗？**
可以。点底部状态栏左侧的「v{版本} · 关于与更新」→「📖 使用指南」，分章节介绍了快速上手、基础排版、docx 智能混排、文档底图与表格识别、错字模拟等内容。

**Word 表格导入后为什么有的格子没生成手写区域？**
表格识别按「行带 × 列带」定位单元格：整行都是单字格（如序号行「一 / 二 / 三」）时没有可定位的多字格提供行带，该行保持印刷底图（这是为避免跨页单字误匹配而设的已知限制）；灰色高亮格与空单元格也按规则保留印刷底图。其余单元格、合并单元格均可正常生成。

**框选区域里的文字超长会怎样？**
区域内容只在所在页的框选矩形内排版，超出部分自然截断、不会跨页延伸；区域编辑对话框内有单页截断提示。需要更多内容时可加大框选范围或另开区域。

## 试卷 / 表格文档高亮手写填空教程

适合**实验报告、试卷答题、各类申请表/登记表**等既有固定打印题干、又需在空白处手写填空的场景。

### 1. 文档制作与高亮标记
1. 在 Word（或 WPS）中打开文档；
2. 题目、表格、题干等保持**无背景色**（将原样保留为打印体底图）；
3. 选中需要手写填空的内容，用 Word 的**「突出显示文本颜色（高亮）」**标记背景色（如黄、绿、青等），或直接写 `{{...}}`、`【...】` 占位标签。

### 2. 导出 PDF 并导入（推荐）
- 在 Word 中「文件」→「另存为 PDF」；
- 在「导入素材」组点「导入 PDF / Word 打印底图」并选择该 PDF；
- **为什么推荐 PDF？** Word 直接导入依赖本机 Word（COM，仅 Windows）或 LibreOffice，受字体/渲染差异影响易错位；转 PDF 后版式固化，逐页像素级还原。

### 3. 智能自动识别
- 逐页渲染为高清底图，**自动擦除高亮底色**恢复干净纸面，并抹除 `{{...}}` / `【...】` 标签文字；
- 按全角字符紧包围盒校准原文字号、行距、缩进，在对应位置自动生成手写区域；
- 不同高亮颜色自动归类为「手写角色 1」「手写角色 2」，可在「笔迹角色」组中换字体/墨色。

### 3.5 Word 表格自动识别（0.5.0 新增）
直接导入 **.docx** 底图时（而不是先转 PDF），软件还会解析文档的**表格结构**，把每个单元格的文字变成独立可编辑区域：

| 单元格情况 | 处理方式 |
|---|---|
| 普通文字格 | 擦除原印刷字、生成手写区域，矩形贴合文字包围盒（保留表格线） |
| 跨列 `gridSpan` / 纵向合并 `vMerge` | 合并格只出一个区域；续行格占位不出区域 |
| 空单元格 | 由同行行带 × 同列列带推算矩形，生成空手写区域（可直接填内容） |
| 高亮 / 彩色字格 | 映射到对应手写角色（与表外高亮共用同一套角色配色） |
| `{{打印:文本}}` 格 | 生成**印刷体**区域（重排为规整打印字形） |
| 灰色高亮格 | 整格保留印刷底图（不擦除、不生成区域） |
| 整行都是单字格 | 保持印刷底图（单字格不参与定位匹配，防跨页误匹配） |

- 区域列表里表格单元格带 **`表N·`** 前缀（N 为文档中第几张表）；
- 在任一单元格的区域对话框里点 **「此字体应用到整张表格」**，可把当前字体与字号一次应用到该表全部单元格；
- 表格跨页被拆开时，每页只输出落在本页的那部分单元格，不会重复也不会漏。

### 4. 选框微调
- 右侧「文字区域」列表单击某项，或直接单击预览图上的区域，即可拖动整体平移、拖 8 向手柄缩放；
- 双击区域重新打开编辑属性。

### 5. 特殊需求
- **想保留背景色（不擦除、不生成填空）**：导入底图时选**「保留完整底图」**，原样保留色彩与文字，直接当普通背景。
- **模板带高亮但想通篇全手写**：用「导入 Word 正文文本 (.docx)」到正文时选**「全部作为手写」**，忽略全部高亮标记，无需手动清格式。
