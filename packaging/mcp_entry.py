"""PyInstaller 入口：handwrite-mcp（便携包内的 MCP stdio 服务可执行文件）。

只调用 handwritesim.mcp_server.main；协议与工具共享逻辑在包内。
"""

from __future__ import annotations

import sys

from handwritesim.mcp_server import main


if __name__ == "__main__":
    raise SystemExit(main())
