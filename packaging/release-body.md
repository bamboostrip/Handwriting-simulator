## 产物下载

> 点击链接直接下载本版本对应文件，无需翻找页面底部 Assets。

- Windows 快速启动完整包 ([HandWriteSim-fast-windows-x86_64.zip](https://github.com/bamboostrip/Handwriting-simulator/releases/download/{TAG}/HandWriteSim-fast-windows-x86_64.zip))：解压即用（内含 `HandWriteSim.exe`、`_internal/` 运行库、CLI/MCP、预设 / 背景与 SDT 轨迹包），启动无需解包，启动更快
- Windows 单文件版 ([HandWriteSim-windows-x86_64.exe](https://github.com/bamboostrip/Handwriting-simulator/releases/download/{TAG}/HandWriteSim-windows-x86_64.exe))：直接打开、方便携带，下载后替换旧的 `HandWriteSim.exe` 即可；单文件便携完整包 ([HandWriteSim-windows-x86_64.zip](https://github.com/bamboostrip/Handwriting-simulator/releases/download/{TAG}/HandWriteSim-windows-x86_64.zip))：首次使用解压即用（内含单文件 exe + 预设 / 背景 / fonts 目录）
- Linux 便携完整包 ([HandWriteSim-linux-x86_64.zip](https://github.com/bamboostrip/Handwriting-simulator/releases/download/{TAG}/HandWriteSim-linux-x86_64.zip))；单文件升级 [HandWriteSim-linux-x86_64](https://github.com/bamboostrip/Handwriting-simulator/releases/download/{TAG}/HandWriteSim-linux-x86_64)，替换旧二进制后 `chmod +x`
- macOS 便携完整包 ([HandWriteSim-macos-arm64.zip](https://github.com/bamboostrip/Handwriting-simulator/releases/download/{TAG}/HandWriteSim-macos-arm64.zip))：Apple Silicon；单文件升级 [HandWriteSim-macos-arm64](https://github.com/bamboostrip/Handwriting-simulator/releases/download/{TAG}/HandWriteSim-macos-arm64)，直接替换旧二进制

## 说明

- 便携包解压即用（可执行文件 + `presets/` 预设 + `backgrounds/` 背景 + `fonts/` 字体目录），整个文件夹可随意移动 / U 盘拷贝。
- Windows 快速启动版的应用内自动更新只下载 `HandWriteSim-fast-windows-x86_64.zip`：校验通过后替换 `_internal/`、主程序与 CLI/MCP，并合并默认资源，保留用户新增的字体 / 背景 / 预设和 `output/`；不会下载单文件 exe。
- Windows 单文件版（含 ≤ v0.6.3 的旧更新器）继续通过 `HandWriteSim-windows-x86_64.exe` 自动更新并覆盖自身 exe，继续使用单文件版；不会下载 fast zip，也不会被改成文件夹版。两种形态都保留，按使用习惯选择；单文件用户想改用快速启动版时，手动把 fast zip 解压到新目录，再把旧目录的 `fonts/`、`backgrounds/`、`presets/`、`output/` 拷过去即可。
- 首次运行会自动创建缺失的 `fonts/`、`backgrounds/`、`presets/` 目录。
- 字体请自备：商业字体版权原因发布包不含字体，下载后放入 `fonts/` 即可，推荐免费可商用的霞鹜文楷（LXGW WenKai）。
- 预设中的字体路径（如 `fonts/云烟体.ttf`）为占位名称，放入对应字体文件后即可直接使用，也可以改用其他字体。
