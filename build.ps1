# Build the GUI as a Windows executable (onefile) plus a fast-start folder build and portable zips.
# Usage: powershell -ExecutionPolicy Bypass -File build.ps1
# Output:
#   dist/HandWriteSim.exe                       (single file; startup must unpack bundled files)
#   dist/HandWriteSim-windows-x86_64.zip        (portable bundle around the single-file exe)
#   dist/HandWriteSim-fast/HandWriteSim.exe     (folder build; dependencies in _internal/, starts fast)
#   dist/HandWriteSim-fast-windows-x86_64.zip   (portable zip of the fast-start folder build)
#   dist/handwrite-cli.exe                      (CLI agent; also copied into both portable bundles)
#   dist/handwrite-mcp.exe                      (MCP stdio agent; also copied into both portable bundles)

$ErrorActionPreference = "Stop"

$root = $PSScriptRoot
$dist = Join-Path $root "dist"
$staging = Join-Path $root "staging"
$onedir_dist = Join-Path $root "dist-onedir"
$onedir_build = Join-Path $root "build-onedir"

function Copy-BundleResources([string]$Target) {
    New-Item -ItemType Directory -Force "$Target\fonts", "$Target\backgrounds", "$Target\presets", "$Target\assets" | Out-Null
    # 背景源素材已统一为 webp（体积小质量高），直接拷贝
    Copy-Item -Recurse (Join-Path $root "backgrounds\*") "$Target\backgrounds\"
    Copy-Item -Recurse (Join-Path $root "presets\*") "$Target\presets\"
    # 便携包随附 SDT 轨迹包（单文件 exe 不内嵌；应用从 exe 旁 assets/ 自动发现）
    Copy-Item -Recurse (Join-Path $root "assets\*") "$Target\assets\"
    # 本地字体目录（存在则全部携带，供自用）
    if (Test-Path (Join-Path $root "fonts")) {
        Copy-Item -Recurse (Join-Path $root "fonts\*") "$Target\fonts\" -Force
    }
    Copy-Item (Join-Path $root "packaging\fonts-README.txt") "$Target\fonts\README.txt"
}

function Copy-AgentExes([string]$Target) {
    # CLI / MCP 可执行文件由 HandWriteSim.spec 的 onefile 构建（Agent Analysis）产出；
    # 便携包（单文件 zip 与 fast-start 文件夹 zip）都要携带，供 Agent 通过子进程调用。
    foreach ($name in "handwrite-cli.exe", "handwrite-mcp.exe") {
        $src = Join-Path $dist $name
        if (-not (Test-Path $src)) {
            throw "缺少 Agent 可执行文件：$src（应由 HandWriteSim.spec 的 CLI/MCP 入口产出）"
        }
        Copy-Item $src "$Target\"
    }
}

Remove-Item -Recurse -Force $dist, (Join-Path $root "build"), $onedir_dist, $onedir_build -ErrorAction SilentlyContinue

uv run --extra dev pyinstaller --noconfirm --clean HandWriteSim.spec

# 组装单文件便携包：exe + 预设 + 背景 + fonts 目录 + assets/
Remove-Item -Recurse -Force $staging -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force $staging | Out-Null
Copy-Item (Join-Path $dist "HandWriteSim.exe") "$staging\"
Copy-AgentExes $staging
Copy-BundleResources $staging

$zip = Join-Path $dist "HandWriteSim-windows-x86_64.zip"
Remove-Item $zip -ErrorAction SilentlyContinue
Compress-Archive -Path "$staging\*" -DestinationPath $zip -Force
Remove-Item -Recurse -Force $staging

# 文件夹版（onedir）：启动不需要解包，适合本机长期使用。
$env:HANDWRITESIM_ONEDIR = "1"
try {
    uv run --extra dev pyinstaller --noconfirm --clean --workpath $onedir_build --distpath $onedir_dist HandWriteSim.spec
} finally {
    Remove-Item Env:HANDWRITESIM_ONEDIR -ErrorAction SilentlyContinue
}

$fast = Join-Path $dist "HandWriteSim-fast"
Copy-Item -Recurse (Join-Path $onedir_dist "HandWriteSim") $fast
Copy-AgentExes $fast
Copy-BundleResources $fast

$fast_zip = Join-Path $dist "HandWriteSim-fast-windows-x86_64.zip"
Remove-Item $fast_zip -ErrorAction SilentlyContinue
Compress-Archive -Path "$fast\*" -DestinationPath $fast_zip -Force
Remove-Item -Recurse -Force $onedir_dist, $onedir_build -ErrorAction SilentlyContinue

Write-Host ""
Write-Host "Build finished:"
Write-Host "  $dist\HandWriteSim.exe                 (single file, $(('{0:N1}' -f ((Get-Item (Join-Path $dist 'HandWriteSim.exe')).Length / 1MB))) MB)"
Write-Host "  $zip  (portable bundle)"
Write-Host "  $fast\HandWriteSim.exe  (fast-start folder, $(('{0:N1}' -f (((Get-ChildItem $fast -Recurse -File | Measure-Object Length -Sum).Sum) / 1MB))) MB total)"
Write-Host "  $fast_zip  (fast-start portable bundle)"
Write-Host "  $dist\handwrite-cli.exe / $dist\handwrite-mcp.exe  (CLI / MCP agent, included in both bundles)"
Write-Host "Use the fast-start folder (or its zip) for local use; keep the single-file exe for compatibility."
