"""使用指南对话框：分章节向用户简明介绍各功能用法。

入口位于「关于」对话框的「📖 使用指南」按钮。内容为模块级常量，
章节结构与文案可按版本功能演进直接增改；测试依赖 _SECTIONS 的标题关键词。
"""

from __future__ import annotations

from PySide6 import QtCore, QtWidgets

from ..core.updater import GITHUB_REPO_URL

# 高亮色块示意（自带底色，深浅主题下均可读）
_HL_YELLOW = 'style="background-color:#fff3a3;color:#3a3422;padding:0 3px"'
_HL_GREEN = 'style="background-color:#d6f5d6;color:#223a26;padding:0 3px"'
_HL_GRAY = 'style="background-color:#e6e6e6;color:#333333;padding:0 3px"'

_SECTIONS: list[tuple[str, str]] = [
    (
        "🚀 快速上手",
        """
<h3>三步变手写</h3>
<ol>
<li>✍️ 在<b>「文本内容」</b>组里输入或粘贴文字（支持多段、空行）</li>
<li>🎨 在<b>「导入素材」</b>组选择一款<b>手写字体</b>，再点<b>「选择背景…」</b>
打开「背景与底图」窗口挑一张背景（本地图片 / 多页图片 / PDF·Word 模板 / 内置素材 / 空白纸张）</li>
<li>📤 点「导出」得到整页 PNG，或「导出 PDF」——用保留完整底图的 PDF 模板时是<b>矢量叠加</b>：模板的 logo / 文字 / 表格线原样保留，只有你的手写是新加的；其它情况（含提取填空框擦除了印刷字）为 300 DPI 位图层 PDF</li>
</ol>
<p>💡 右侧参数面板分为 <b>预设 / 文本内容 / 文字区域 / 笔迹角色 / 导入素材 /
笔迹仿真与版式</b> 六组；高频的「预设」置顶并默认展开，点组头即可折叠或展开（折叠状态会被记住）。
停止输入约 0.3 秒后左侧会<b>自动预览</b>，改任何参数都能实时看到效果；
文字多了自动分页，用「◀ 上一页 / 下一页 ▶」翻页查看。</p>
<p>字体去哪找？软件不附带字体（版权原因），把 <b>.ttf / .ttc / .otf</b>
放进软件旁的 <b>fonts/</b> 文件夹即可，推荐开源的「霞鹜文楷」。</p>
""",
    ),
    (
        "✏️ 基础排版",
        """
<h3>让版面像真人写的</h3>
<ul>
<li><b>段落工具</b>：在「文本内容」组选中段落后一键 左对齐 / 居中 / 右对齐 /
首行缩进——标题居中、落款靠右，一眼不再假。</li>
<li><b>排版参数</b>：展开「笔迹仿真与版式」组，字距、行距、字号都带
<b>σ 随机扰动</b>，每个字的大小位置轻微抖动，告别机器人般的整齐。</li>
<li><b>笔画扰动</b>：水平 / 竖直位移 + 笔画旋转，模拟手腕不稳的笔迹。</li>
<li><b>边距</b>：上 / 下 / 左 / 右独立设置，输入框的位置即含义。</li>
<li><b>文字颜色</b>：填 <b>#RRGGBB</b> 十六进制值，换蓝黑墨水、红笔都行。</li>
<li><b>预设</b>：调好一组参数可「保存预设」，下次「载入预设」一键还原风格；
presets/ 文件夹内的预设会出现在下拉列表里。</li>
</ul>
<p>💡 拿不准文字写到了哪？勾选<b>「边界提示(仅预览)」</b>，非渲染区域会着色
并画出边距框线，只影响预览、不影响导出。</p>
<h3>预览缩放与平移</h3>
<ul>
<li>在预览区<b>滚轮</b>（或 <b>Ctrl + 滚轮</b> / 触控板）即可<b>以光标为中心缩放</b>，范围从「适应窗口」到 400%。</li>
<li>放大后：按住<b>鼠标中键</b>拖拽，或直接按住空白处<b>左键拖拽</b>平移；<b>双击</b>预览区回到适应窗口。</li>
<li>预览右上角提供 <b>− / 适应 / 1:1 / +</b> 与当前百分比；快捷键：<b>Ctrl+0</b> 适应、<b>Ctrl+1</b> 100%、<b>Ctrl + + / −</b> 缩放。</li>
<li>换页或换背景自动回到「适应窗口」；同一页自动重渲染会保留当前缩放与位置。</li>
<li>单击右侧区域列表项时，预览会<b>自动聚焦到该区域</b>（最多放大到 200%），方便拖动 / 八向缩放微调。</li>
</ul>
""",
    ),
    (
        "📥 进阶 · 导入 docx 混排",
        f"""
<h3>Word 里高亮一下，手写打印自动分流</h3>
<p>在<b>「导入素材」</b>组点<b>「导入 Word 正文文本 (.docx)」</b>可以把整篇 Word
导入正文（对齐、首行缩进原样保留）。如果文档里有<b>高亮 / 背景色</b>的文字，会弹窗让你选：</p>
<ul>
<li><b>全部作为手写（推荐）</b>：无视高亮，整篇都用手写体。</li>
<li><b>打印 / 手写混排</b>：<span {_HL_GRAY}>未高亮 → 打印体</span>，
<span {_HL_YELLOW}>高亮 → 手写</span>。适合"打印稿 + 局部手写"的作业。</li>
</ul>
<p>也可以反向操作：文字导入后，在正文编辑器里<b>划选</b>一段文字，点
「设为打印」「角色1 黄」「角色2 绿」直接改身份，背景色实时预览，
「清除标记」恢复默认。</p>
<h3>笔迹角色</h3>
<p>在<b>「笔迹角色」</b>组点「管理…」，每个角色都能单独配<b>字体 / 颜色 / 扰动强度</b>。
Word 中第一种背景高亮自动映射为<span {_HL_YELLOW}>手写角色1</span>、
第二种映射为<span {_HL_GREEN}>手写角色2</span>……多人合写一份稿子就这么玩。
打印体角色固定零扰动、零错字，规规矩矩。</p>
""",
    ),
    (
        "📄 进阶 · 文档底图与填空",
        """
<h3>把试卷 / 表格变成手写底稿</h3>
<p>「导入素材」组的<b>「选择背景…」</b>打开<b>「背景与底图」</b>窗口，左侧按来源分五页：
<b>本地图片</b>（单张）、<b>多页图片</b>（按列表顺序对应第 1、2… 页）、<b>文档底图</b>（PDF / Word）、
<b>内置素材</b>（backgrounds/ 缩略图墙，含子目录，双击即用）与<b>空白纸张</b>（尺寸 / DPI / 可编辑底色与线色 /
横线 / 方格 / 竖线 / 点阵纹路，支持「信纸横线 / 作文方格 / 竖排信笺 / 素纸」快捷模板；生成的纸张保存在
backgrounds/自定义纸张/，可在内置素材里复用）。也可以把文件直接拖进窗口，或点「从文件导入…」：
1 张图片 → 本地图片，多张图片 → 多页图片，PDF / Word → 文档底图，按扩展名自动分流。</p>
<h3>页面模板：勾选、排序、复制、删除</h3>
<p>文档底图会把 PDF / Word 逐页渲染成缩略图：<b>勾选</b>决定哪些页成为模板页，
<b>列表顺序即页序</b>，支持多选后批量拖拽排序 / 上移 / 下移 / <b>复制</b>（同一页重复使用）/ 删除，以及重置；
「提取填空框 / 保留完整底图」也在窗口内选择，不再二次弹窗。
关闭窗口后再打开会恢复上次的模板页序，无需重新渲染。</p>
<h3>Word 表格自动识别（新）</h3>
<p>导入 <b>.docx</b> 底图时，软件会解析文档里的<b>表格结构</b>并逐格定位：
表格线原样保留在底图上，每个单元格的文字被提取为<b>可编辑的手写区域</b>。</p>
<ul>
<li><b>合并单元格</b>支持跨列（gridSpan）与纵向合并（vMerge），续行格不重复出区域；</li>
<li>单元格里涂<b>高亮</b>（或用彩色字体）会自动映射到对应<b>手写角色</b>；</li>
<li>格内写 <b>{{打印:...}}</b> 生成<b>印刷体</b>区域；灰色高亮格则整格保留印刷底图；</li>
<li>区域列表里表格单元格带 <b>表N·</b> 前缀，一眼看出属于第几张表；
在单元格的区域对话框里点<b>「此字体应用到整张表格」</b>可一次改完整张表的字体与字号。</li>
</ul>
<p>💡 已知限制：整行都是单字格的表格行（如「一 / 二 / 三」）保持印刷底图，
其余行不受影响。</p>
<h3>高亮 = 填空框（自动识别）</h3>
<p>在 Word / PDF 里把要手写填的位置涂上<b>高亮色块</b>（或写
<b>{{...}}</b>、<b>【...】</b> 占位标签），导入时程序会检测到并弹窗：</p>
<ul>
<li><b>提取填空框（推荐）</b>：高亮底色被擦白，自动生成手写填空区域，
不同高亮颜色还会关联到不同笔迹角色。</li>
<li><b>保留完整底图</b>：原样保留所有颜色，不生成填空框——
适合本身带色块 / 表格样式的完整模板。</li>
</ul>
<h3>框选文字，想让字在哪就在哪</h3>
<p>勾选「框选文字」后在预览图上<b>拖出一个矩形</b>：框内文字独立排版，
可选手写体或打印体，字体、字号、颜色、对齐、边距、错字率都能逐框单独设置
（不设就跟随全局）。单击列表项可拖动 / 八向缩放微调，双击重新编辑，
还能指定这个框出现在第几页。</p>
<p>💡 不输正文也能先看纯背景——先摆好版式，再逐页框选。</p>
<h3>格子对齐与校准</h3>
<p>「笔迹仿真与版式 → 格子对齐」勾选启用后按稿纸格子一行一列落笔（首次勾选会自动识别当前背景格线）。
识别后可点<b>「校准排版」</b>：按格高推荐字号、启用格子对齐；多页模板各页格线起点不同（如首页带标题 / 姓名栏）时，
自动写入<b>逐页上边距</b>，手动修改上边距或起点 Y 会退回单值。</p>
<p><b>「生成文字区域」</b>可按当前格子批量生成文字区域：<b>每格一个</b>适合作文纸 / 表格填空，
<b>每行一个</b>适合整行书写（文字贴住行底基线）；再次生成只替换上次生成的这一批，预览框选与自动识别区域保留。</p>
""",
    ),
    (
        "🧩 进阶 · 错字模拟",
        """
<h3>假装写错了再改</h3>
<p>「写错字」面板让稿子更有"人味"：</p>
<ul>
<li><b>错字率</b>滑杆：0～30%，按比例随机挑字"写错"。</li>
<li><b>重写方式</b>：
<ul>
<li><b>右上方重写</b>——错字划掉后在右上方补一个小一号的正确字（更像真人）；</li>
<li><b>后文重写</b>——划掉后在后面重写一遍。</li>
</ul></li>
<li><b>涂改方式</b>：单横线 / 双横线 / 斜线 / 叉号，四种划掉姿势。</li>
</ul>
<p>框选区域还能<b>逐框单独设错字率</b>：正文规规矩矩，某一段"赶工潦草"，
效果更自然。打印体区域永远零错字。</p>
""",
    ),
    (
        "💡 小技巧与常见问题",
        f"""
<h3>小技巧</h3>
<ul>
<li><b>预览底色</b>：背景图与界面撞色时，点「预览底色」在「跟随主题 / 浅灰 / 深色」之间切换，
看清图片边界。</li>
<li><b>主题切换</b>：底部状态栏右侧一键轮转 <b>跟随系统 / 浅色 / 深色</b>，
左侧「关于与更新」可查看版本、检查更新与打开本指南。</li>
<li><b>便携模式</b>：fonts/、backgrounds/、presets/ 三个文件夹都在软件旁边，
整个文件夹拷到哪台电脑都能用。</li>
<li><b>找不到字体？</b>：软件不附带版权字体，推荐开源可商用的
「霞鹜文楷」「沐瑶随心手写体」等，放入 fonts/ 即可。</li>
<li><b>导出</b>：PNG 按页输出 0.png、1.png……到 output/；用 PDF 文档模板时
PDF 为矢量叠加（模板内容原样保留，页面尺寸 = 模板页面尺寸；若模板选的是
「提取填空框」且擦除了高亮 / 表格印刷字，或文字溢出模板页数，会自动退回
位图层），其余情况为 300 DPI 位图层，打印清晰。</li>
</ul>
<h3>常见问题</h3>
<ul>
<li><b>预览没反应？</b> 字体 / 背景没选时会静默跳过，先检查这两项。</li>
<li><b>Word 底图导入失败？</b> PDF 底图开箱即用；DOCX 底图需要本机装有
Microsoft Word 或 LibreOffice 其一。</li>
<li><b>载入预设后文字没了？</b> 预设只保存排版参数，不包含文本内容。</li>
<li><b>检查更新提示证书校验失败？</b> 多为代理 / 公司网关的 HTTPS 解密所致：
把代理的根证书导入系统受信任根证书（macOS 钥匙串 / Windows 受信任的根证书颁发机构）
并设为始终信任，或设置环境变量 <b>SSL_CERT_FILE</b>（也支持
<b>REQUESTS_CA_BUNDLE</b> / <b>CURL_CA_BUNDLE</b>）指向该证书的 .pem 文件后重启软件。</li>
</ul>
<p>更多细节见项目 README：
<a href="{GITHUB_REPO_URL}">{GITHUB_REPO_URL}</a></p>
""",
    ),
]


class GuideDialog(QtWidgets.QDialog):
    """功能使用指南：左侧章节导航 + 右侧富文本说明页。"""

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("使用指南")
        self.resize(780, 560)
        self.setMinimumSize(640, 440)

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        body = QtWidgets.QHBoxLayout()
        body.setSpacing(10)

        self.list_sections = QtWidgets.QListWidget(self)
        self.list_sections.setFixedWidth(208)
        self.list_sections.setHorizontalScrollBarPolicy(
            QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        for title, _html in _SECTIONS:
            self.list_sections.addItem(title)
        self.list_sections.currentRowChanged.connect(self._show_section)

        self.text_page = QtWidgets.QTextBrowser(self)
        self.text_page.setOpenExternalLinks(True)

        body.addWidget(self.list_sections)
        body.addWidget(self.text_page, 1)
        layout.addLayout(body, 1)

        row_bottom = QtWidgets.QHBoxLayout()
        btn_close = QtWidgets.QPushButton("关闭", self)
        btn_close.setProperty("primary", True)
        btn_close.setMinimumWidth(80)
        btn_close.clicked.connect(self.accept)
        row_bottom.addStretch(1)
        row_bottom.addWidget(btn_close)
        layout.addLayout(row_bottom)

        self.list_sections.setCurrentRow(0)

    def _show_section(self, row: int) -> None:
        """切换章节：显示对应富文本页。"""
        if 0 <= row < len(_SECTIONS):
            self.text_page.setHtml(_SECTIONS[row][1])
