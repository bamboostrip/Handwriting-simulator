"""启动路径导入回归：重型排版/图像模块必须延迟到首次使用。"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path


def test_main_window_import_does_not_load_heavy_modules() -> None:
    """仅导入主窗口时不得加载 numpy / PIL / scipy / 文档渲染 / 更新器与弹窗。"""
    code = (
        "import sys; import handwritesim.gui.main_window; "
        "heavy=[m for m in ('numpy', 'PIL', 'scipy', 'urllib.request', 'ssl', "
        "'handwritesim.core.updater', 'handwritesim.core.doc_render', "
        "'handwritesim.gui.background_dialog', 'handwritesim.gui.about_dialog', "
        "'handwritesim.gui.update_dialog') "
        "if m in sys.modules]; print(','.join(heavy))"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=Path(__file__).resolve().parent.parent,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "", f"启动导入仍加载重型模块: {proc.stdout.strip()}"
