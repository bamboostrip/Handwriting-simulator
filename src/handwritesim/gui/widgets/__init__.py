"""自定义控件集合。

从 ``gui.ui`` 拆出，按职责分文件：

- ``inputs``：禁滚轮的数字框 / 下拉框
- ``preview``：预览区（框选、拖动、8 向缩放）
- ``geometry``：预览区的命中与缩放算法（纯 Python，无 Qt 依赖，可单测）
- ``collapsible``：右栏六组折叠面板

``gui.ui`` 仍按原路径导出这些名字，旧调用点无需改动。
"""

from .collapsible import CollapsibleSection
from .geometry import SelectionGeometry
from .inputs import NoWheelComboBox, NoWheelDoubleSpinBox, NoWheelSpinBox
from .preview import PreviewLabel

__all__ = [
    "CollapsibleSection",
    "NoWheelComboBox",
    "NoWheelDoubleSpinBox",
    "NoWheelSpinBox",
    "PreviewLabel",
    "SelectionGeometry",
]
