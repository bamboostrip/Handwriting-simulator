"""PyInstaller 入口：handwrite-cli（便携包内的 CLI 可执行文件）。

只调用 handwritesim.cli.main；真正的参数解析与操作共享逻辑在包内。
"""

from __future__ import annotations

import sys

from handwritesim.cli import main


if __name__ == "__main__":
    raise SystemExit(main())
