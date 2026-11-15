# 仓库卫生与可复现提交计划（2026-11-15）

> 本文只做**提交分组、验证方法和回滚说明**，不修改业务逻辑。
> 逐文件清单：`reports/repo-hygiene-20261115/commit_groups.csv`
> 可直接提交清单：`reports/repo-hygiene-20261115/A_PRODUCT.txt` 等
> 验证工具：`scripts/verify_clean_clone.py`
> 审计工具：`scripts/repo_hygiene_audit.py`（只读，可重复运行）

## 1. 结论

审计时（提交前）工作区有 **423 个条目**未提交：109 修改、7 新增、306 未跟踪、1 删除。
其中 **169 个产品项 + 12 个探针 = 181 个应进入快照提交**，**83 个是本机私有资产**，**154 个是应忽略/可删除的生成物**，**5 个必须人工确认**，**12 个是一次性探针（先提交现状，后续归档）**。

最关键的阻塞不是“文件多”，而是 **5 个已跟踪文件 import 了未入库模块**：

| 导入方 | 缺失模块 | 类型 |
|---|---|---|
| `app.py:18` | `api/landing_api.py` | 启动即失败 |
| `app.py:32` | `api/product_attributes_api.py` | 启动即失败 |
| `app.py:44` | `api/new_item_api.py` | 启动即失败 |
| `api/product_overview_api.py:211` | `services/product_tier_service.py` | 调用该路由时失败 |
| `tests/test_core_tracking_api.py:25` | `collectors/collect_sycm_item_flow_v6.py` | 该测试运行时失败 |

另有 3 个 **有意的公私边界**（`private_pages_registry`、`private_source_types`），均有 `try/except ImportError` 保护，不应算缺陷。

## 2. 分组

| 组 | 含义 | 数量 | 处理 |
|---|---|---:|---|
| `A_PRODUCT` | 产品源码/测试/文档/脚本 | 169 | `git add` |
| `B_FEATURE_WIP` | 已跟踪文件的独立功能改动 | 0 | 当前无 |
| `C_PRIVATE_KEEP` | 本机私有资产 | 83 | 保留，绝不提交 |
| `D_IGNORE_ADD` | 生成物/夹具/门禁日志 | 154 | 加 `.gitignore`，确认后删除 |
| `E_REVIEW` | 含部署值/安全/业务信息 | 5 | 逐个确认 |
| `F_ARCHIVE_LATER` | 一次性截图/验证探针 | 12 | 先提交现状，后续移到 `scripts/archive/` |

`C_PRIVATE_KEEP` 里体积最大的是 `standalone/`（约 122 MB，含 `core-tracking.exe` 与数据快照），它属于分发产物，不应进主仓库；私有采集实现仍在独立仓库 `collectors/`（主仓库 0 tracked）。

## 3. 需要人工确认的 5 个文件

| 文件 | 风险 | 建议 |
|---|---|---|
| `config.yaml` | 含本机库路径、备份容量、阈值 | 确认是否要把这些值写进公开仓库；可改为 `config.example.yaml` |
| `AGENTS.md` | 含“94 个未提交改动 / 记忆更新到 10-23”等易漂移状态 | 更新为当前事实，或删掉状态数字 |
| `docs/PRODUCTION_RUNBOOK.md` | 含服务器路径、端口、部署细节 | 确认公开范围；必要时脱敏 |
| `docs/PROJECT_REMEDIATION_REPORT_20261011.md` | 含安全缺陷与利用描述 | 公开仓库建议脱敏或保持私有 |
| `docs/BI_BENCHMARK_LEARNINGS_20261023.md` | 含真实业务对标数据 | 按“代码/业务数据分离”原则，建议保持私有 |

## 4. 提交步骤（快照优先，不追求历史漂亮）

目标：先让 **HEAD 可独立运行**，再做逻辑拆分。历史可以在后续用 `git rebase -i` 整理，但不要为了拆提交而继续拖延落地。

### 4.1 预检

```powershell
git status --short | Measure-Object
git --version   # 需要 >= 2.25 才支持 --pathspec-from-file

# 确认没有把私有目录加进索引
git check-ignore -v collectors/ data/ standalone/ .lifecycle-txn-fixture/
```

### 4.2 只暂存 A + F + 删除项

```powershell
git add --pathspec-from-file=reports/repo-hygiene-20261115/A_PRODUCT.txt
git add --pathspec-from-file=reports/repo-hygiene-20261115/F_ARCHIVE_LATER.txt
git add -- scripts/utils.py      # 已跟踪删除：utils.py -> import_cleaners.py
```

如果 Git 版本不支持 `--pathspec-from-file`：

```powershell
Get-Content reports/repo-hygiene-20261115/A_PRODUCT.txt |
  ForEach-Object { git add -- $_ }
Get-Content reports/repo-hygiene-20261115/F_ARCHIVE_LATER.txt |
  ForEach-Object { git add -- $_ }
git add -- scripts/utils.py
```

### 4.3 提交前守卫

```powershell
# 1) 索引里不得出现私有/生成物
git diff --cached --name-only |
  Select-String '^(\.lifecycle-txn-fixture/|\.settings-center-transaction/|standalone/|tmall-gate-logs-|\.review|_lead_channel|docs/collect-status\.html)'

# 2) 不得出现业务数据库/备份
git diff --cached --name-only |
  Select-String '(\.db$|^data/|^reports/)'

# 3) 看提交规模
git diff --cached --stat | Select-Object -Last 5
```

以上三条应全部**无输出**。

### 4.4 提交

```powershell
git commit -m "chore(snapshot): capture runnable system before repo hygiene"
```

### 4.5 验证（必须做）

```powershell
# 快速自洽检查：约 15-20 秒，不需要 node_modules
python scripts/verify_clean_clone.py --ref HEAD --level static

# 完整 fast 门禁：会在临时 clone 里 npm ci，约 5-10 分钟
python scripts/verify_clean_clone.py --ref HEAD --level fast --install-deps
```

`static` 通过的标准：

- `ref import resolution`：0 hard；
- `tracked files depending on untracked modules`：0 hard；
- `pytest_collect`、4 个静态门禁、`validate_ui_demos`、`js-syntax` 全 PASS。

当前（提交前）运行结果是 **FAIL**，正是上面 5 个未入库模块；提交 A 组后应变为 **PASS**。

### 4.6 回滚

提交只在本地，未推送：

```powershell
git reset --soft HEAD~1   # 撤销提交，改动仍在索引
# 或
git reset HEAD~1          # 撤销提交并取消暂存，工作区不变
```

不要用 `git clean -fdx`：它会删除 `collectors/`、`data/`、`standalone/`、`frontend-build/`、`.venv/`。

## 5. 建议补充的 .gitignore

这些是当前 154 个 `D_IGNORE_ADD` 的主要来源。确认无用后再删除，不要先删。

```gitignore
# 测试/事务夹具与门禁日志（可重新生成）
/.lifecycle-txn-fixture/
/.settings-center-transaction/
/tmall-gate-logs-*/

# 独立分发产物（含业务数据快照，绝不入库）
/standalone/

# 本地审核/扫描中间产物
/.review_diff.patch
/.git_review_diff_files.txt
/.review_files.txt
/_injection_scan.txt
/_lead_channel.py

# 由 scripts/build_collect_status_page.py 生成
/docs/collect-status.html

# 一次性验证探针
/scripts/verify_market_fixes.js
```

> `standalone/` 是「源码 + exe + 数据快照」混合目录。当前建议整体不入库；若要把 `server.py`、`web/`、`tools/` 作为产品源码版本化，先拆出 `_MEI*/`、`*.exe`、`*.db`，只提交源码子集。

## 6. 私有边界（P0 的第 2 层）

主仓库现在依赖三块“不在主仓库里的东西”：

1. `collectors/`：独立 git 仓库，主仓库 0 tracked；
2. `services/private_pages_registry.py`、`services/private_source_types.py`：被 `.gitignore` 排除，但有 `try/except ImportError` 兜底；
3. `standalone/`：122 MB 分发产物。

建议：

- `collectors/` 改为 **submodule**（钉 commit）或内部 wheel（钉版本），不要靠“本机恰好有”；
- 两个 `private_*` 模块保持“公开版缺失 + 导入保护”，但要在 `README` 或 `AGENTS.md` 里写明这是设计，不是漏提交；
- `standalone/` 只走 Release 附件，不进 Git。

## 7. 后续（不属于本次快照）

1. 把 12 个 `F_ARCHIVE_LATER` 移到 `scripts/archive/`，并加一条“只读探针”说明；
2. 给 `config.yaml` 做 `config.example.yaml` 模板；
3. 把 `AGENTS.md` 里的“94 个未提交改动”改成动态命令，而不是写死数字；
4. 拆分 `period-review-live.js`（231 KB / 156 个函数）；
5. 给 legacy API 标 `deprecated` 并补路由级测试；
6. 把 110 张表收敛出 canonical fact 层，并给 `fact_field_lineage` 安排归档任务。

## 8. 本次实测（2026-11-15）

| 场景 | 结果 |
|---|---|
| `HEAD` 干净 clone，`--level static` | 18.6s；ref 导入 0 hard；静态门禁全过；`pytest --collect-only` 收集 1230 个用例 |
| `HEAD` 干净 clone，`--level fast --install-deps` | 345s；`QUALITY_GATES_OK`；pytest 1225 passed / 4 skipped / 1 deselected |
| 当前工作区（未提交） | `tracked files depending on untracked modules`：5 hard / 8 total；`static` 退出码 1 |
| 本机全量 `pytest tests` | 1613 collected / 1611 passed / 1 failed（门禁环境变量用例）/ 1 skipped |

差异说明：干净 clone 比本机少 383 个用例。其中 335 个来自 27 个未入库测试文件，12 个来自 4 个被 `.gitignore` 排除的私有测试文件，其余来自本地私有模块带来的参数化差异。所以“本机 1611 通过”不能证明 CI 覆盖了同样的范围。

`fast` 的通过证明 **HEAD 本身是自洽的**；当前工作区失败只因为 5 个未入库模块。把 A 组提交后重跑，`worktree parity` 应变为 PASS。

## 9. 产物位置

| 产物 | 路径 |
|---|---|
| 逐文件分组 CSV | `reports/repo-hygiene-20261115/commit_groups.csv` |
| 分组摘要 | `reports/repo-hygiene-20261115/summary.md` |
| A 组清单 | `reports/repo-hygiene-20261115/A_PRODUCT.txt` |
| F 组清单 | `reports/repo-hygiene-20261115/F_ARCHIVE_LATER.txt` |
| 私有资产清单 | `reports/repo-hygiene-20261115/C_PRIVATE_KEEP.txt` |
| 待忽略清单 | `reports/repo-hygiene-20261115/D_IGNORE_ADD.txt` |
| 待确认清单 | `reports/repo-hygiene-20261115/E_REVIEW.txt` |
| 提交前验证（static） | `reports/clean-clone-20261115-static-v3/` |
| 完整 fast 门禁验证 | `reports/clean-clone-20261115-fast/` |
| 审计脚本 | `scripts/repo_hygiene_audit.py` |
| 验证脚本 | `scripts/verify_clean_clone.py` |

> `reports/` 已被 `.gitignore` 忽略，这些是本地证据，不会进入提交。

## 10. 提交结果（2026-11-15 12:47–12:52）

| commit | 内容 |
|---|---|
| `362ad3c` | `chore(snapshot)`：180 files，+23236/-848；3 个 API、2 个 service、27 个测试文件、rival-new 与 core-tracking 进入版本库 |
| `957023f` | `fix(tests)`：5 个 collector 契约模块在无 `collectors/` 时 `pytest.importorskip` |
| `8c240aa` | `fix(tests)`：4 个 collector-only 测试组加 skip；core-tracking 跳过前清理临时库 |
| `c20d085` | `test(gates)`：9 条前缀 allowlist + `private_collectors_missing` 条件 |
| `e668b33` / `532797e` | `.gitignore`：门禁夹具、standalone、私有评审文档 |
| `3129112` | AGENTS 记忆索引与 clean-clone 检查 |
| `8cd5b5a` | config/runbook 评审后提交 |

**验证对象（代码提交 `8cd5b5a`，干净 clone）**

- `--level static --allow-worktree-drift`：PASS
- `--level fast --install-deps`：`quality_gates_fast` PASS（310.2s）；整体 exit 1 仅因并发工作区还有 4 个未入库导入
- pytest：**1462 passed / 40 skipped / 1 deselected / 247 subtests**（298.7s）
- 40 个 skip 全部走 `EXISTING_PLATFORM_EXTERNAL_NOT_VERIFIED`，没有 `GATE_SKIP_FORBIDDEN`
- 报告：`reports/clean-clone-20261115-final7-fast/`

**提交后处理结果（2026-11-15 14:00–15:20）**

- 3 个 `E_REVIEW` 已处理：`AGENTS.md`、`config.yaml`、`docs/PRODUCTION_RUNBOOK.md` 已提交（`3129112` / `8cd5b5a`）
- 2 个私有评审/业务文档已加入 `.gitignore`，保留本机：`PROJECT_REMEDIATION_REPORT_20261011.md`、`BI_BENCHMARK_LEARNINGS_20261023.md`
- 生成物、门禁日志、`standalone/` 已加入 `.gitignore`，未跟踪项从 247 降到 8
- 剩余 8 个未跟踪文件和 16 个修改文件属于并发万相台维度功能，仍由另一会话编辑，**本快照未提交**
- `collectors/` submodule 化仍待决策

