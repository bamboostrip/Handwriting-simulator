# PR #4 N1 修复的设计评审与实证（commit `2bc6644`）

> 日期：2026-12-30
> 对象：`2bc6644 fix(regions): 重新应用同一文档模板不再清空手动框选 / 格线生成 / 预览框选区域`
> 方法：设计评审子代理（真实 `_choose_background_dialog` 路径 8 个场景）提出问题清单后，**由主代理用独立脚本逐条复现**（offscreen Qt + 真实 `MainWindow`，`%TEMP%\hs_verify_problems.py`），只把复现成功的写进本文。
> 结论：设计方向与量级合适（S1 语义：同模板原样重应用 = 区域列表无操作），**不重做**；下列 9 项问题针对性开发。

## 一、实证结果

| # | 问题 | 复现证据（脚本输出摘录） | 严重度 | 处置 |
| --- | --- | --- | --- | --- |
| V1 | 「清空区域」后原样重应用，自动区域不恢复 | 清空 → 重应用后 `_regions=[]` | 中：用户无法发现恢复路径 | **修**：分支 1 安全网——列表为空且请求带自动区域 → 返回 `request.regions`。按「空」启发式，docstring 写明 |
| V1b | （对照）keep→extract 来回能恢复 | 来回切换后 3 条自动区域回来 | — | 说明 V1 的死角「可绕但不可发现」；不单独处理 |
| V2 | 删掉某条自动区域后反悔，原样重应用不恢复 | 删「自动2」→ 重应用后仍 `['自动1','自动3']` | 低 | **本轮不修**：P1 启发式覆盖不到（列表非空）；S3 式「模板所有重建 / 用户所有保留」改造大且「删掉的算谁的」无解；彻底方案是对话框加「恢复自动识别区域」选项（~15 行），有反馈再加。现有绕法：切处理方式来回 |
| V3 | 自动区域上改字 / 改字号：原样重应用保留，切处理方式后丢失 | 原样重应用 `text=='用户改字'` ✅；keep→extract 后回 `'自动1'` | 低：切处理方式本就是「重来」，但 docstring「用户对自动区域的改动全部保留」是过度承诺 | **修措辞 + 补显式断言**：只在原样重应用时保留；行为不改 |
| V4 | 预览「框选文字」与「手动框选…」画的框，调序时一个跟随一个消失 | 同在页 2：调序 [2,1,3] 后 `(1,'手动二','manual')` 保留，预览框选消失 | 中：用户眼里都是「我画的框」 | **修**：新增 `_user_regions` 弱字典跟踪预览框选区域，分支 2 与手动框同样按源页跟随 / 复制 |
| V5 | 取消勾选页时该页手动框消失，摘要 / 状态栏无任何提示 | 摘要 `'doc.pdf（模板 2 页）'`、状态栏 `'就绪'`，页 2 手动框已不在列表 | 中：静默丢数据 | **修**：丢弃 / 重排 >0 时在模板摘要标签（`lineEdit_14`，只写不读）追加「· 已移除 N 处手绘区域」。不用状态栏（会被预览「渲染中…」覆盖）、不弹窗（过重） |
| V6 | 若 P3 走「把预览框选登记进 `_manual_regions`」的 1 行捷径：同页混合时重开手动框选会丢掉空文本的预览框 | 同页 [`('', '')`, `('同页带字手动框', '#1f6feb')`] → 应用后空文本框消失、带字框保留（单放一个空框会命中「请至少填写文字」早退，不触发） | 约束 | **P3 必须用独立 `_user_regions`**：`_on_manual_regions` 会 `if not text: continue` 丢空文本框、`parse_color('')` 失败后随机赋色 |
| V7 | helper docstring 20 行是文件离群值 | 其余 121 个方法：中位数 1 行、最长 8 行（`_connect_once`）；且混入了历史（属 commit message）、格线失效边界（属 `_invalidate_background_grid_state`）、已知限制（属 docs） | 低 | **修**：压到 ≤8 行；身份判定拆成 `DocTemplate.same_document_as`（与 `_template_is_fresh` 同住 background_dialog.py），重映射拆成 `_carry_user_regions`；`entries`→`pinned`；顺手去掉 `pending_copies` 计数（主循环后按 `last[source]` 克隆多出的复制页，语义等价） |
| V8 | 对话框 `_store_template` 在 mtime/size 为 0 时**就地改写**主窗口的 `_doc_template` | 打开对话框前 `(0, 0)` → 后 `(1798638757372959000, 8)` | 无害 | **不修**：这个副作用恰好让主窗口的模板与 `request.template` 的 stat 一致；改成拷贝反而会让 `(0,0)` 的模板在首次重应用时判成「不同文档」而清空手动区域。记录为已知耦合 |
| V9 | 对话框「源文档已修改」提示未说明重新应用会清除手动 / 框选区域 | 文案仅 `"源文档已修改：请点击「加载页面」重新渲染"` | 低：与 V5 同属「静默丢数据」 | **修**：补半句「重新应用会清除已画的手动 / 框选区域」 |
| V10 | （对照）导出参数与区域列表一致 | `collect_params().regions` 与 `_regions` 逐项相同 | 无问题 | — |

## 二、「同一文档」判定与架构结论（不需开发）

- `(source, mtime, size, dpi)` 与代码库既有口径同源（`_template_is_fresh` 比较 `(mtime, size)`，缩略图缓存按 mtime 做 key），对「是否重渲染」精度刚好；页内容哈希要每次开对话框读整个 PDF，代价不匹配。
- **不把手动标注搬进 `DocTemplate`**（PR #4 做法）：~120–180 行 + 中等风险，且必须先决定 `template.manual` 持有同一批对象还是副本——这正是 S1 / S2 的分叉。P3（12 行）拿到 80% 收益。触发重做的条件：用户要求在对话框里看到 / 清除手动标注；做 N2 磁盘缓存需持久化标注；映射出现第三个消费者。

## 三、本轮开发清单

| 项 | 改动 | 文件 | 测试 |
| --- | --- | --- | --- |
| P1 | 分支 1：`not self._regions and request_regions` → 返回 `request_regions` | main_window.py | 清空 → 原样重应用 → 恢复；清空 → 画 1 个手动框 → 原样重应用 → 不恢复（固化启发式边界） |
| P3 | `_user_regions: WeakValueDictionary`；`_on_region_selected` 登记；分支 2 把 manual ∪ user 一起按源页重映射 / 复制并按来源登记克隆；`_clear_regions` / `_apply_simple_background` / 分支 3 同步清空 | main_window.py | 预览框选（含空文本、无颜色）在 [1,2,3]→[2,1,3] 后 page 变 2 且身份不变；取消勾选其源页后丢弃；复制页各带一份且不进 `_manual_regions`；重开手动框选不会把它带进对话框 |
| P2 | helper 返回丢弃计数；`_apply_document_request` 在 `lineEdit_14` 摘要后追加「· 已移除 N 处手绘区域」（N>0 才显示） | main_window.py | 丢弃后摘要含提示；原样重应用后提示消失 |
| V9 | 「源文档已修改」两处文案补「重新应用会清除已画的手动 / 框选区域」 | background_dialog.py | 现有 `test_failed_reload_discards_stale_template…` 若断言文案则同步 |
| V7 | docstring ≤8 行并修正「全部保留」措辞；`same_document_as` / `_carry_user_regions` 拆分；`pinned`；去 `pending_copies` | main_window.py, background_dialog.py | 行为不变，现有用例必须全绿 |
| 文档 | CHANGELOG N1 条目改写；差距盘点 N1 行更新 | CHANGELOG.md, docs | — |

不在本轮：V2（对话框「恢复自动识别区域」选项）、V8（已知耦合）、S3 改造。

## 四、独立复审（跟进改动）与遗留

- 复审结论「可以 commit」：`_carry_user_regions` 独立参考实现比对 35,721 场景 0 失败（含 manual / user 混合、空文本、无色、越界、反复来回 10 次无翻倍）；`_regions` 全部写点与 `_manual_regions` 全部清空点逐一核对，无漏登记；`lineEdit_14` 全仓库只写不读。
- 按复审补齐：`_on_region_selected → _user_regions` 接线用例（此前删掉该行套件仍全绿）；docstring / CHANGELOG 补「仅切处理方式、页面路径相同时格距基准保留但格线区域仍清空」；现有用例里过时的「已知限制」注释改写。
- 信息项：克隆现在统一放在 carried 末尾（之前紧跟基底），混合来源时各区域列表索引变化，而 `engine_fast` 每区域扰动种子按 `region{index}` 派生——同 seed 输出与调序前不逐位一致（调序本身就会重排自动区域索引，属固有行为）。
- 遗留 backlog：`_apply_params_impl` 预设换背景时只 `_drop_manual_regions` / `_drop_grid_regions`，预览框选区域随自动区域一起留在新背景上——这是改动前就有的行为（此前预览框选不被任何字典跟踪），与其 docstring「旧坐标会被带入新背景」的顾虑不一致，待单独处理。
