"""首次打开 / 空白工作区的欢迎引导面板。

主界面在还没有正文、也没有背景时显示它：三步说明 + 「用示例素材开始」
「选择字体」「选择背景」入口，避免第一次打开面对空白界面无从下手。

内容放在滚动区里：最小窗口下内容可以完整显示，若再出现错误横幅、系统字体
放大等挤压预览区高度的情况则出现纵向滚动条，而不是把卡片说明裁掉或让按钮行
压到卡片上。
"""

from __future__ import annotations

from PySide6 import QtCore, QtGui, QtWidgets


class WelcomePanel(QtWidgets.QScrollArea):
    """空白工作区的引导卡片；按钮通过信号交给主窗口处理。"""

    demo_requested = QtCore.Signal()
    font_requested = QtCore.Signal()
    background_requested = QtCore.Signal()
    guide_requested = QtCore.Signal()

    _STEPS: tuple[tuple[str, str, str], ...] = (
        ("01", "输入正文", "在右侧「文本内容」里粘贴或输入文字，支持多段与空行。"),
        ("02", "选择字体", "挑选一款手写字体；没有字体时可先用内置示例素材体验。"),
        ("03", "选择纸张", "内置信纸、方格纸或导入 PDF / Word 模板，作为手写底图。"),
    )

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("welcome_panel")
        self.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.viewport().setObjectName("welcome_viewport")
        self.viewport().installEventFilter(self)
        self._fitting = False

        content = QtWidgets.QWidget(self)
        content.setObjectName("welcome_content")
        self._content = content
        layout = QtWidgets.QVBoxLayout(content)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(14)
        layout.addStretch(1)
        self._root_layout = layout

        eyebrow = QtWidgets.QLabel("HANDWRITESIM  ·  快速开始", content)
        eyebrow.setObjectName("welcome_eyebrow")
        layout.addWidget(eyebrow)

        title = QtWidgets.QLabel("把普通文字，变成真实手写", content)
        title.setObjectName("welcome_title")
        title.setWordWrap(True)
        layout.addWidget(title)

        subtitle = QtWidgets.QLabel(
            "选一款字体、一张纸，剩下的交给手写引擎。三步就能得到第一张手写稿。", content
        )
        subtitle.setObjectName("welcome_subtitle")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)
        layout.addSpacing(8)

        steps = QtWidgets.QHBoxLayout()
        steps.setSpacing(12)
        self._step_descs: list[QtWidgets.QLabel] = []
        self._step_cards: list[QtWidgets.QFrame] = []
        for number, heading, desc in self._STEPS:
            card = QtWidgets.QFrame(content)
            card.setObjectName("welcome_step")
            card.setMinimumWidth(108)
            self._step_cards.append(card)
            card_layout = QtWidgets.QVBoxLayout(card)
            card_layout.setContentsMargins(14, 14, 14, 14)
            card_layout.setSpacing(7)
            num = QtWidgets.QLabel(number, card)
            num.setObjectName("welcome_step_number")
            num.setMaximumWidth(44)
            card_layout.addWidget(num, 0, QtCore.Qt.AlignmentFlag.AlignLeft)
            head = QtWidgets.QLabel(heading, card)
            head.setObjectName("welcome_step_title")
            card_layout.addWidget(head)
            body = QtWidgets.QLabel(desc, card)
            body.setObjectName("welcome_step_desc")
            body.setWordWrap(True)
            body.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop | QtCore.Qt.AlignmentFlag.AlignLeft)
            self._step_descs.append(body)
            card_layout.addWidget(body, 1)
            steps.addWidget(card, 1)
        layout.addLayout(steps)
        layout.addSpacing(8)

        actions = QtWidgets.QHBoxLayout()
        actions.setSpacing(8)
        self.btn_welcome_demo = QtWidgets.QPushButton("用示例素材开始", content)
        self.btn_welcome_demo.setObjectName("btn_welcome_demo")
        self.btn_welcome_demo.setProperty("primary", True)
        self.btn_welcome_demo.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_welcome_demo.clicked.connect(self.demo_requested.emit)
        actions.addWidget(self.btn_welcome_demo)

        self.btn_welcome_font = QtWidgets.QPushButton("选择字体…", content)
        self.btn_welcome_font.setObjectName("btn_welcome_font")
        self.btn_welcome_font.setProperty("ghost", True)
        self.btn_welcome_font.clicked.connect(self.font_requested.emit)
        actions.addWidget(self.btn_welcome_font)

        self.btn_welcome_background = QtWidgets.QPushButton("选择背景…", content)
        self.btn_welcome_background.setObjectName("btn_welcome_background")
        self.btn_welcome_background.setProperty("ghost", True)
        self.btn_welcome_background.clicked.connect(self.background_requested.emit)
        actions.addWidget(self.btn_welcome_background)
        actions.addStretch(1)
        layout.addLayout(actions)

        self.btn_welcome_guide = QtWidgets.QPushButton("查看使用指南 →", content)
        self.btn_welcome_guide.setObjectName("btn_welcome_guide")
        self.btn_welcome_guide.setProperty("link", True)
        self.btn_welcome_guide.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_welcome_guide.clicked.connect(self.guide_requested.emit)
        layout.addWidget(self.btn_welcome_guide, 0, QtCore.Qt.AlignmentFlag.AlignLeft)

        note = QtWidgets.QLabel(
            "也可以直接在右侧输入文字并选择字体 / 背景，预览会随输入自动刷新。", content
        )
        note.setProperty("hint", True)
        note.setWordWrap(True)
        layout.addWidget(note)
        layout.addStretch(1)
        self.setWidget(content)
        self._fit_step_descriptions()

    # ------------------------------------------------------------------
    # 自动换行标签的高度补偿
    # ------------------------------------------------------------------
    def _fit_step_descriptions(self) -> None:
        """按当前三列卡片宽度为自动换行的步骤说明预留足够高度。

        Qt 的布局只按 QLabel 的 sizeHint（按未换行文本宽度算出的单行高度）
        给卡片分配高度，而卡片内说明文字在窄窗口下会换成多行，超出部分被
        裁掉（最小窗口 960x640 时第三步说明只剩两行）。这里按实际可用宽度
        调用 heightForWidth 把最小高度补足，窗口尺寸变化时重新计算。
        """
        if self._fitting:
            return
        self._fitting = True
        try:
            layout = self._root_layout
            # 最小窗口（960x640）下预览区只有约 438px 高：把留白和分组间距收紧，
            # 否则三步卡片补足换行高度后会与下方按钮行重叠。
            compact = self.height() < 500
            margins = (
                QtCore.QMargins(24, 14, 24, 14) if compact else QtCore.QMargins(28, 24, 28, 24)
            )
            spacing = 8 if compact else 14
            changed = False
            if layout.contentsMargins() != margins or layout.spacing() != spacing:
                layout.setContentsMargins(margins)
                layout.setSpacing(spacing)
                changed = True
            viewport_width = self.viewport().width()
            available = viewport_width - margins.left() - margins.right() - 12 * 2
            card_width = max(108, available // 3)
            inner_width = max(40, card_width - 28)
            for card, body in zip(self._step_cards, self._step_descs):
                needed = body.heightForWidth(inner_width)
                if needed <= 0:
                    continue
                if body.minimumHeight() != needed:
                    body.setMinimumHeight(needed)
                    changed = True
                card_layout = card.layout()
                if card_layout is not None:
                    card_layout.invalidate()
                    card_layout.activate()
                    # 卡片自身高度不会因为内部说明标签的最小高度变化自动增长，
                    # 需把卡片最小高度同步为内部布局需要的高度，否则文字被卡片裁切。
                    card_need = card_layout.minimumSize().height()
                    if card.minimumHeight() != card_need:
                        card.setMinimumHeight(card_need)
                        changed = True
            if changed:
                layout.activate()
                self._content.updateGeometry()
        finally:
            self._fitting = False

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if (
            obj is self.viewport()
            and event.type() == QtCore.QEvent.Type.Resize
            and not self._fitting
        ):
            # 纵向滚动条出现/消失会改变视口宽度，需要重新计算说明行数与卡片高度。
            self._fit_step_descriptions()
        return super().eventFilter(obj, event)

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._fit_step_descriptions()


__all__ = ["WelcomePanel"]