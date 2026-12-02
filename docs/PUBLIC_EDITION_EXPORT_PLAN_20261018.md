# 私有采集版与公开手动导入版方案及 Workplan

> 状态：DRAFT，等待用户确认后进入实现批次。  
> 状态更新（2026-10-19）：上行 DRAFT 是原方案编写时状态；本地公开候选 r8m 已完成实施和隔离验收，见第 10、11 节。公开发行仍未获授权，许可证与完整开发依赖审查仍是未完成门槛。
> 范围：`tmall-dashboard` 的公开版导出，不改变私有版采集能力，不上传 GitHub，不写生产库。
> 2026-11-15 更新：公开版源码新增可选浏览器扩展 `integrations/taobao-data-download-helper/extension`。它只在用户浏览器中运行，不注册服务端路由，也不进入 `/api/collect/*`；公开版服务端仍保持无采集入口。

## 1. 目标与非目标

### 目标

1. 私有版继续保留现有采集、浏览器配置、凭据和生产数据能力。
2. 公开版只保留本地文件导入和本地分析闭环：导表、扫描、预览、字段映射、确认、批次记录、撤销、分析和导出。
3. 公开版**服务端**源码、启动导入、路由、静态资源、依赖和产物中不出现采集入口、浏览器配置、凭据或生产数据；可选浏览器扩展作为独立目录随源码分发，只在用户浏览器运行。
4. 公开版由私有源树按 manifest 生成，不维护第二套长期业务实现。
5. 导出结果可重复生成、可独立启动、可审计、可回滚。

### 非目标

- 不改变现有指标口径、数据库迁移语义或私有版采集协议。
- 不把历史缓存、生产 SQLite、Cookie、浏览器 UserData、账号密码或内部路径放入公开版。
- 不用“隐藏按钮”代替边界隔离，不用粗暴删除仍被导入兼容性依赖的 DMP/SYCM/万相台分析模块。
- 不在本批次补做未获授权的网络采集，不自动重试平台失败任务。

## 2. 当前确认基线

| 项目 | 当前事实 | 证据/状态 |
|---|---|---|
| 公开导出实现 | 已有 `release/public-manifest.yaml`、`scripts/export_public.py`、`scripts/verify_public_export.py`、`tests/test_public_export.py` | 源码已存在，测试通过 |
| 最新产物 | `E:\\tmp\\tmall-dashboard-public-20261019-r4` | `PUBLIC-EDITION.json` 记录 243 个受管理文件 |
| 记录树哈希 | `44068f9a184960e32a5fb5687d13873ae9f68e5907838b3a3ea05ee04eabce86` | 以元数据为准 |
| 导出单测 | `py -3 -m unittest tests.test_public_export -v` | 2 tests，PASS |
| 直接验证 | 当前失败：`PUBLIC_EXPORT_INVALID: forbidden path: data` | 探针在公开树下生成了 `data/import-inbox`，说明验证写入隔离仍需修复 |
| 真实导表闭环 | r4 曾在隔离数据库完成预览 200、确认 201、撤销 200，网络调用 0、生产库写入 0 | 作为历史证据复用，重新生成 r5 后必须重跑 |
| 发布状态 | 未上传 GitHub、未构建/发布公开安装包 | 保持不变 |

## 3. 架构方案

### 3.1 单一源树 + 生成式公开版

私有仓库是唯一长期维护源。`public-manifest.yaml` 负责白名单复制与排除；`export_public.py` 只在源目录之外创建全新目录，并执行少量明确的公开转换：

- `app.py`：不导入、不注册采集蓝图，不暴露采集页面。
- 设置服务与设置页面：移除采集凭据读写、掩码和加密依赖。
- 数据整合目录：只声明本地 CSV/Excel 手动来源。
- DMP/来源说明：把“采集来源”改成“本地导入来源”，不改变已有分析字段。
- 前端：移除采集页面、采集凭据表单和对应导航/资源。
- 生成公开 `config.yaml`、依赖、说明和 `PUBLIC-EDITION.json`。

### 3.2 边界规则

公开版必须同时满足四层边界：

1. **文件边界**：manifest 不复制采集脚本、浏览器脚本、凭据模块、生产数据、下载目录和 `.git`。
2. **导入边界**：`app.create_app()` 启动时 `api.collect_api` 不得进入 `sys.modules`。
3. **路由边界**：公开版存在 `/api/imports/*`，不存在任何 `/api/collect/*`。
4. **文本/资产边界**：源码、HTML、JS、CSS、文档、依赖和二进制扫描不得命中私有标记、内部路径或凭据字段。

### 3.3 导表闭环

`文件上传/本地扫描 -> 预览 -> 字段映射 -> 质量提示 -> 确认 -> 批次落库 -> 分析读取 -> 撤销/回滚`。所有验证使用临时 SQLite、临时输入目录和网络拒绝环境；不触碰 `data/dashboard.db`。

## 4. Workplan

### P0：冻结与隔离修复（最高优先级）

**依赖**：无。  
**交付**：干净基线、验证器写入隔离、r5 产物。

1. 记录私有源树哈希、工作树状态和 r4 元数据；不覆盖现有 WIP。
2. 修复 `verify_public_export.py` 的运行时探针，使数据库、扫描目录和临时文件全部位于 `tempfile.TemporaryDirectory()`，且验证结束后自动清理。
3. 增加回归测试：验证器对只读公开树运行两次都不留下 `data/`、`import-inbox/` 或其他生成文件。
4. 在全新空目录导出 r5，运行验证器两次，比较文件清单、文件数、树哈希和元数据一致。

**验收**：

```powershell
py -3 -m unittest tests.test_public_export -v
py -3 scripts/export_public.py --source E:\www\tmall-dashboard --output E:\tmp\tmall-dashboard-public-<stamp>-r5
py -3 scripts/verify_public_export.py --root E:\tmp\tmall-dashboard-public-<stamp>-r5
py -3 scripts/verify_public_export.py --root E:\tmp\tmall-dashboard-public-<stamp>-r5
```

期望：两次均输出 `PASS_PUBLIC_EXPORT`，公开树无 `data/`、`.git/`、采集脚本或凭据资产。

### P1：公开运行时合同

**依赖**：P0。  
**交付**：公开路由/依赖/配置合同。

- 固化应用启动探针：公开导入存在，采集模块未导入，采集路由为零。
- 固化新 SQLite 初始化、迁移、默认配置和本地扫描根目录行为。
- 固化导入服务对 CSV/XLS/XLSX/ZIP 的支持、映射模板、质量错误和批次状态。
- 检查桌面端只引用公开路由和公开静态资源。

**验收**：运行公开树的启动路由探针、`node --check`、桌面端类型检查和公开导入测试；不得出现对私有采集模块的动态导入。

### P2：公开导表用户流程

**依赖**：P1。  
**交付**：可演示的手动导表闭环。

- 使用最小 fixture 覆盖：有效文件、缺必填字段、重复键、数值/日期错误、映射模板和撤销。
- 同一输入分别验证 BASELINE（空库）、MODIFIED（确认批次）和 ROLLBACK（撤销后恢复）状态。
- 记录 HTTP 状态、批次 ID、行数、错误信息和数据库前后计数。

**验收**：预览 200、确认 201、撤销 200；网络调用为 0；生产库写入为 0；回滚后目标分区恢复原计数。

### P3：安全与发布审计

**依赖**：P1、P2。  
**交付**：可审计发布包。

- 路径、文本、二进制、AST、私有引用、许可证和依赖审计。
- 检查公开包不含 Cookie、账号密码、浏览器 UserData、内部盘符路径和生产数据。
- 生成 `PUBLIC-EDITION.json`：文件清单、单文件 SHA256、树 SHA256、版本、生成时间和 `source_root=private-source`。
- 建立 `VERIFICATION.txt`、`DIFF_FILE.patch`、可执行 `ROLLBACK.sh`；在可用 POSIX shell 中真实执行回滚，若环境没有 shell，记录命令和退出码，不冒充已执行。

### P4：安装包与跨环境验证

**依赖**：P3。  
**交付**：公开源码包与可选桌面包。

- 先验证源码分发；再决定是否构建桌面安装包。
- 解包后重复 P1/P3 扫描，确认安装包没有被打包工具重新带入私有文件或 `data/`。
- 在 Windows 干净目录验证安装、启动、手动导表和卸载/回滚。

### P5：文档与发布门禁

**依赖**：P4。  
**交付**：README、许可证、贡献说明、版本号、发布清单和变更记录。

- README 明确“手动导入版”，给出空库启动和导表步骤。
- 明确私有版不随包发布，采集和凭据由私有部署自行管理。
- 完成 `PROJECT-NOTES.md` 与 `EXECUTION-STATUS.json` 增补，记录产物路径、哈希、验证结果和限制。
- 只有用户明确给出仓库地址、组织、分支和许可证后，才执行 GitHub 发布。

## 5. 任务卡与依赖图

| ID | 任务 | 写入范围 | 依赖 | 完成标志 |
|---|---|---|---|---|
| T0 | 修复验证器写入隔离并补回归 | `scripts/verify_public_export.py`, `tests/test_public_export.py` | — | 双次验证无残留 |
| T1 | 生成干净 r5 并比对哈希 | `E:\\tmp\\...` 产物目录 | T0 | 两次导出清单/树哈希一致 |
| T2 | 公开启动与路由合同 | 公开产物、验证脚本 | T1 | 无采集导入/路由，导入路由存在 |
| T3 | 手动导表闭环复验 | 临时 fixture、临时 DB | T2 | 预览/确认/撤销三态通过 |
| T4 | 公开包安全审计 | 验证报告、发布清单 | T1/T2 | 私有路径/引用/资产零命中 |
| T5 | 回滚角色与脚本实跑 | transaction 目录 | T3 | 回滚后 SHA 等于 baseline |
| T6 | 安装包构建与解包审计 | `desktop/`, `packaging/` 产物 | T4 | 安装包重复通过 T2/T4 |
| T7 | 文档、记忆与发布门禁 | `OPEN_SOURCE_EDITION.md`, `PROJECT-NOTES.md`, 状态 JSON | T5/T6 | 记录完整，未授权发布保持停止 |

## 6. 统一验收矩阵

| 类别 | 命令 | 通过标准 |
|---|---|---|
| 导出单测 | `py -3 -m unittest tests.test_public_export -v` | 全部 PASS |
| 公开导出 | `py -3 scripts/export_public.py ...` | 新空目录成功，源树字节不变 |
| 公开审计 | `py -3 scripts/verify_public_export.py --root <out>` | `PASS_PUBLIC_EXPORT` |
| Python | `Get-ChildItem <out> -Recurse -Filter *.py \| % { py -3 -m py_compile $_.FullName }` | 无语法错误 |
| 前端 | `Get-ChildItem <out> -Recurse -Filter *.js \| % { node --check $_.FullName }` | 无语法错误 |
| 导表闭环 | 临时 DB + 网络拒绝探针 | 200/201/200，网络 0，生产写入 0 |
| 产物一致性 | 导出两次后比较 `PUBLIC-EDITION.json` | 文件清单、文件数、树哈希一致 |
| 回滚 | `ROLLBACK.sh <copy>` + 同一输入重跑 | 恢复 hash 等于 baseline，行为回到 BASELINE |
| 安装包 | 构建、解包、重复 T2/T4 | 不带私有资产，能启动并导表 |

## 7. 回滚与停止条件

- 导出失败：删除未完成的外部输出目录，不触碰源树。
- 验证失败：保留失败目录和原始输出，标记为不可发布；不得把旧 r4 重新命名为通过。
- 公开包泄露私有路径/数据：立即停止发布，销毁该外部包，回到 T0。
- 导表回滚失败：只在临时 DB 上继续诊断，禁止连接生产库。
- 无可用 POSIX shell：不宣称 `ROLLBACK.sh` 已执行，记录环境限制并把该项标为未验证。
- 未获得仓库/许可证/首发确认：完成源码验收即可，停止在发布门禁，不上传 GitHub。

## 8. 需要用户确认的决策

1. 公开版首发形式：仅源码压缩包，还是同时提供 Windows 桌面安装包。
2. 许可证：MIT、Apache-2.0 或其他明确许可。
3. 公开仓库地址、组织、默认分支和首发版本号。
4. 是否把 `data/import-inbox` 设为默认扫描目录；当前方案默认使用用户本机目录，不携带任何样例生产数据。
5. 是否允许在最终验收后执行 GitHub 发布；在确认前一律不上传。

## 9. 下一步执行顺序

1. 用户确认本方案和第 8 节发布参数（或明确“先只做源码版”）。
2. 执行 T0：修复验证写入隔离并补回归。
3. 执行 T1/T2：生成全新 r5，双次验证并完成启动合同。
4. 执行 T3/T4/T5：重跑导表三态、安全审计和真实回滚脚本。
5. 执行 T6/T7：按确认范围构建安装包、更新记录，最后再决定是否发布。

## 10. 实施续记（2026-10-19）

本节增补实际执行结果；保留上文 DRAFT/r5 历史，不把旧候选或旧步骤改写成已完成。本轮实际候选为 r8m。

### 已完成并实测

- 源码候选：`E:\tmp\tmall-dashboard-public-20261019-r8m`，249 个文件；`PUBLIC-EDITION.json` 的树 SHA256 为 `15ad0f0c8225410d3595b693487d1e2a5ec3f189edd97df5416b36333125856c`。当前复跑 `scripts/verify_public_export.py` 输出 `PASS_PUBLIC_EXPORT`，168 条路由，公开导入存在。
- 源码/构建验证（沿用 r8m-build 执行记录）：桌面 Vitest 5/5；导入/扫描 unittest 97/97；117 个 Python AST、62 个 JS 语法检查和 TypeScript 构建通过。`npm audit --omit=dev` 为 0 项生产依赖漏洞；完整 audit 报告 21 项开发依赖问题，尚未逐项定级处理。
- 打包后端事务：隔离临时 SQLite 的健康检查通过；预览 200/事实行 0，确认 201/事实行 1，撤销 200/事实行 0；采集路由 404。无生产数据库访问。
- Windows 安装器构建：`E:\tmp\tmall-dashboard-public-20261019-r8m-build\desktop\release\TmallDashboard-Public-Setup-2.0.2-x64.exe`，137,418,624 字节，SHA256 `53090D82BA9ABBA0072423EB96AB68990A8C6FEBC279DD7191BFD0AF0F28A025`。
- 安装器已在 `E:\tmp\tmall-dashboard-public-installer-test-r8m\install2` 静默安装并退出 0；安装后的桌面应用启动，`/healthz` 返回 200，隔离 APPDATA 下 `daily_data=0`、`import_batches=0`。安装目录中的后端二进制以相同临时导入探针通过 200/201/200、事实行 0/1/0、采集路由 404；安装版与解包版后端 SHA256 同为 `99D835519B20E84D42F3E3444D175555C6DDD9474EB29FB67AC64B9E9054105C`。静默卸载退出 0，程序和卸载器移除，临时用户数据库保留。
- 事务角色已实跑：回滚脚本由 Git Bash 执行退出 0；回滚副本哈希 `4CFE0962F1CF5FED77ED76A13C11B07CE12D455DB961F56FBC5A8C0ED3C511F8` 与基线一致。目标字段为 `release/public-manifest.yaml` 的 `include[]`，唯一新增项 `desktop/tests/backend.test.ts`；BASELINE/MODIFIED/ROLLBACK 的相同探针输出依次为 `false/true/false`，退出码均为 0。
- `DIFF_FILE.patch` 已修复并在 `core.autocrlf=false` 下从基线精确重建修改版，字节长度均 1555，SHA256 均为 `F39680614215506762BD289E2F05B19245A4EBCC6EE6B3FE995449EC85D3BF0A`。初次补丁校验错误及 CRLF 转换发现过程见外部 `VERIFICATION.txt`，均已纠正并复验。

### 发布门槛与未完成事项

- 当前状态是本地候选实施完成，不等于公开发行。仓库根目录没有 `LICENSE`、`COPYING` 或 `NOTICE`；许可证、公开仓库地址/组织/分支和首发参数均未指定。不得自行选择许可，不上传 GitHub。
- 开发依赖 audit 的 21 项告警尚未逐项处置；在公开发行决策前需确定其风险接受/升级策略。生产依赖 audit 为 0 不代表完整依赖审计完成。
- 未找到项目根目录 `EXECUTION-STATUS.json`，本次不创建或覆盖与数据采集恢复无关的状态文件；真实执行记录在本节、`PROJECT-NOTES.md` 和事务证据包。
- 保留失败候选 r8i/r8j/r8l，不得改标为通过。未对生产库、真实报表或平台接口执行操作。

## 11. 收尾复核（2026-10-19）

本节记录后续复核，不覆盖原始方案、候选失败记录或第 10 节的历史事实。

- 本地重跑 `py -3 -m unittest tests.test_public_export -v`：1 test，`OK`，退出码 0。
- 本地重跑 r8m 验证器：`PASS_PUBLIC_EXPORT`，树 SHA256 `15ad0f0c8225410d3595b693487d1e2a5ec3f189edd97df5416b36333125856c`，运行探针报告 168 条路由且公开导入存在，退出码 0。
- 在事务副本重跑相同字段探针：BASELINE `backend_test_in_manifest=false`、MODIFIED `true`、ROLLBACK `false`，各退出码 0。回滚脚本退出码 0；回滚副本 SHA256 与 BASELINE_FILE 相同（`4CFE0962F1CF5FED77ED76A13C11B07CE12D455DB961F56FBC5A8C0ED3C511F8`）。
- 新建独立重建副本后，`git -c core.autocrlf=false apply --check` 与 `apply` 均退出码 0；重建文件 SHA256 与 MODIFIED_FILE 同为 `F39680614215506762BD289E2F05B19245A4EBCC6EE6B3FE995449EC85D3BF0A`。
- 全工作树 `git -c core.autocrlf=false diff --check` 退出码 2，报告 119,055 行尾空白诊断，涉及既有大量工作树改动。没有对其做全仓格式化；该结果不能记为通过，也不能单独归因于本候选。
- r8m 的桌面安装、健康检查、临时库预览/确认/撤销、采集路由 404、卸载结果沿用第 10 节已经记录的隔离实测；本次没有重新构建安装器或重做安装流程。
- 本地候选实施验收完成；公开发行仍停止。许可证、仓库/组织/分支与首发授权未指定；完整 npm audit 的 21 项开发依赖发现未逐项处置。不得上传 GitHub，也不把上述未决事项写成已完成。

### 本次事务证据角色

- BASELINE_FILE：`E:\tmp\tmall-dashboard-public-edition-transaction-r8l\BASELINE_FILE`
- MODIFIED_FILE：`E:\tmp\tmall-dashboard-public-edition-transaction-r8l\MODIFIED_FILE`
- DIFF_FILE：`E:\tmp\tmall-dashboard-public-edition-transaction-r8l\DIFF_FILE.patch`
- VERIFICATION：`E:\tmp\tmall-dashboard-public-edition-transaction-r8l\VERIFICATION.txt`
- ROLLBACK：`E:\tmp\tmall-dashboard-public-edition-transaction-r8l\ROLLBACK.sh`
