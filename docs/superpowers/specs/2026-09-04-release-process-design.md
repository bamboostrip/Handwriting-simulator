# 发布流程规范（Python 版）

为避免以后推送版本出问题（漏改版本号、Release 缺更新介绍、资产不全、
自动更新失效），发版一律按本规范执行。机制与 Rust 版对齐
（`CHANGELOG.md` + `packaging/release-body.md` + 单文件资产）。

## 版本号位置（共 3 处，发版时同步改）

| 文件 | 字段 |
| --- | --- |
| `src/handwritesim/__init__.py` | `__version__`（软件内显示与更新比对的唯一来源） |
| `pyproject.toml` | `version` |
| `uv.lock` | 项目自身的 `version`（改完前两处后跑 `uv lock` 自动同步，勿手改依赖项） |

版本号遵循 SemVer：新功能加 minor（如 `0.3.1` → `0.4.0`），纯修复加 patch。

## CHANGELOG（更新介绍的唯一来源）

- `CHANGELOG.md` 按 Keep a Changelog 维护：开发期间记到 `## [Unreleased]`，
  发布时移入 `## [x.y.z] - 日期` 小节（必须与 tag 版本一致，不带 `v`）。
- Release 页面的 `## 更新内容` 即该小节原文；软件内更新弹窗展示同一节
  （`trim_release_notes_markdown` 自动截掉下载说明样板）。
- 若某次打 tag 时 CHANGELOG 缺对应小节，工作流自动回退到 git 提交列表，
  不会发空 Release——但属于事故，发布检查清单里要确认。

## 打 tag 即发布

```powershell
git push origin main
git tag v0.4.0
git push origin v0.4.0
```

- tag 必须打在已推送的 `main` 提交上（先推分支再打 tag）。
- Action（`.github/workflows/build.yml`）行为：三平台构建 →
  Windows 产出单文件便携 zip + 单文件升级 exe + 快速启动文件夹版 zip
  （`HandWriteSim-fast-windows-x86_64.zip`），Linux / macOS 产出便携 zip + 单文件升级包 → 拼 Release 说明
  （CHANGELOG 小节 + `packaging/release-body.md`，`{TAG}` 自动替换）
  → 发布 7 个资产。`files: artifacts/**/*` 缺一不可。
- Windows 保留两种形态：单文件版（`HandWriteSim-windows-x86_64.exe`，方便携带）与
  快速启动文件夹版（fast zip，启动更快）。`HandWriteSim-windows-x86_64.exe` 必须继续发布：
  旧版及单文件版更新器只匹配 `.exe`，用于替换自身；缺少该资产会导致单文件用户自动更新退化。
- 自动更新按运行形态严格匹配：快速启动版（目录内含 `_internal/`）只匹配
  `HandWriteSim-fast-windows-x86_64.zip`，校验大小 / SHA-256 / zip 布局后做目录级替换；
  单文件版只匹配单文件 `.exe`。找不到匹配资产或形态不符时回退浏览器/拒绝替换，
  绝不跨形态覆盖。任一资产缺失都会让对应形态的自动更新退化——发版后必须分别验证。

## 发布检查清单

1. `pytest` 全绿（含 `test_updater.py`）。
2. 三处版本号一致，且 `CHANGELOG.md` 有对应版本小节。
3. 推分支、打 tag、推 tag。
4. Actions 三平台构建全绿（约十几分钟）。
5. 打开 Release 页确认：更新内容为 CHANGELOG 原文、7 个资产齐全、
   下载直链可点（`{TAG}` 已替换）。
6. 用旧版单文件/单文件版点「检查更新」，确认只下载单文件 exe 并替换，仍为单文件版。
7. 用快速启动文件夹版点「检查更新」，确认只下载 fast zip 并正确替换 `_internal/`。

## 回滚

发版搞砸不要删 tag 重打（用户可能已收到更新提示）：修好后加 patch
版本重新走一遍本流程。
