# Production Runbook

This deployment keeps Flask + SQLite + the native frontend and runs behind Waitress.
It is intended for a trusted LAN or a reverse proxy that terminates TLS.

## Release Gate

Run these checks from the release checkout before changing the live process:

```powershell
py -3 -m unittest discover -s tests -q
Get-ChildItem frontend/ui_demo/assets -Filter *.js | ForEach-Object { node --check $_.FullName }
node scripts/validate_ui_demos.cjs
$env:DASHBOARD_USERNAME = 'operator'
$env:DASHBOARD_PASSWORD = '<long-random-secret>'
py -3 scripts/production_preflight.py --require-auth
py -3 scripts/production_smoke.py --port 8790
py -3 scripts/release_audit.py --database data/dashboard.db --strict
```

The authenticated preflight must report database integrity `ok`, all formal page
routes as HTTP 200, an external unauthenticated health request as HTTP 401, and
an authenticated external health request as HTTP 200.

The process smoke additionally starts the real Waitress WSGI process and checks
those same boundaries over HTTP before terminating the temporary process.

The release audit is intentionally read-only. It must report a clean worktree,
an integrity-checked database, and no mixed demo/real import batches before a
release artifact is handed off.

## Demo Data Isolation

Do not seed demonstrations into `data/dashboard.db`. Use the isolated target:

```powershell
py -3 scripts/seed_demo_data.py --demo-database
```

Tests and controlled recovery exercises may pass `--database <path>`. Writing
the repository production path requires the explicit
`--allow-production-database` override and should not be part of normal release
operations.

## Backup Before Migration

## Local Import Scanner

The scanner is local-only. Keep inbox folders inside
`IMPORT_SCAN_ALLOWED_ROOTS`; UNC/SMB paths, symlink folders, recursive
patterns, and files that are still changing are rejected. Configure jobs with
`/api/import-scans` and run the independent worker every minute:

```powershell
& .\.venv\Scripts\python.exe scripts/run_import_scanner.py --once
```

The worker acquires a SQLite lease, records every run and file fingerprint,
calls the canonical preview/quality/confirm flow, and never writes business
tables for blocked previews. Disable a job by setting `enabled=false` or by
calling `DELETE /api/import-scans/<id>`. The old schedule endpoints remain as
one-release migration shims and return `410 LEGACY_SCHEDULE_REMOVED`.

Create an online backup while the service is still running:

```powershell
py -3 scripts/backup_database.py --source data/dashboard.db
```

The command writes an integrity-checked snapshot below `data/backups/`, reports
SHA-256 hashes, and never mutates the source database. Keep the snapshot outside
the application checkout as an additional operational copy.

### 流量字段整批为 `--` 的静默缺失（2026-10-28 事故）

**症状**：某一天的 `daily_data` 里 `ipv` / `payment_conversion` / `cart_users` /
`uv_value` / `avg_stay_duration` 全为 NULL，而财务字段（`payment_amount` /
`net_sales` / `operating_profit`）完全正常。看板当天销售额对、流量全空。

**根因**：BI 对该日全部商品对流量类指标返回 `'--'`（这些指标由生意参谋回流
再计算，BI 当天可能尚未产出）。采集器 `_clean_numeric('--')` 返回 `None`，
字段被静默跳过；既有校验只比对**列数**（`set_display_requests` 回读 display
列表一致即通过），内容全是 `'--'` 发现不了，日志显示「失败字段 0」。

**2026-10-28 实测**：`bi_product_daily_raw.raw_data` 里 2047/2047 个商品的
`visitor` 都是 `'--'`；前一日 10-27 是 6/2025（0.3%）。全库扫描确认**仅此一天**
异常，其余每日缺失率 0~1.2%。

**已加护栏**：`collect_overview_full.py` 的 `_check_key_metric_presence()`
在入库前校验 6 个关键流量指标的非空率，低于 80% 直接 `return 2` **不写库**
（`import_to_dashboard` 会先删后写，半残数据会覆盖已有完整行）。阈值 80%
留足余量：正常日实测最低 98.8%。

**处置手法**：这类缺失通常是**采集时机**问题，不是数据永久丢失。直接在数据
产出后重采即可：

```powershell
.\.venv\Scripts\python.exe collectors\collect_overview_full.py 2026-10-28
```

2026-10-29 实测：重采后 `visitor` 非空率 0% → 99.9%，`ipv` 恢复 2045 行，
`fact_field_lineage` 33,473 → 70,202 行。

**排错提示**：不要去改 BI 页面的「视窗」来"修"这个问题。采集器每批都会主动
用 `saveTemplate` 设置 705 个字段（31 批 × 23 列），采完再恢复原视窗 ——
页面上显示哪些列**不影响采集结果**。`.tmp/overview_template_snapshot.json`
记录的是「采集前 BI 上的原视窗」，它长什么样与采集完整性无关。

### Database size and lineage archival（工具已就绪，默认不启用）

`data/dashboard.db` 在 2026-10-29 实测 **22.35 GiB**（`page_count × page_size`），
其中 `fact_field_lineage` 单表 **3414 万行**、内容 10.5 GB（占全库 75%），
2025 年 1739 万 / 2026 年 1671 万，每月约 **+194 万行**。
`scripts/archive_lineage_raw.py` 早已写好并有测试，但**没有任何定时任务调用它**，
所以库只增不减，每份备份都跟着变成 22GB。

**已提供定时任务脚本** `scripts/run_lineage_archive.ps1`（默认 dry-run）：

```powershell
# 只看计划，不删任何数据
powershell -NoProfile -File scripts\run_lineage_archive.ps1 -OlderThanDays 180
# 真正归档（先自动整库备份，再删行；结束后按提示手动 VACUUM）
powershell -NoProfile -File scripts\run_lineage_archive.ps1 -OlderThanDays 180 -Apply
```

注意两个前置约束，别直接 `-Apply`：

1. `services/source_resolution_service.py:330/531` **在线读取** `fact_field_lineage`
   （按 `shop_id + product_id + date` 精确查）。因此脚本把它归类为
   `DERIVED_TABLES`，默认**不归档**；`run_lineage_archive.ps1` 在 `-Apply`
   时才传 `--include-derived`。归档后，超出窗口日期的
   `/api/products/<id>/lineage` 会返回空血缘（前端目前无调用方）。
2. 归档是删行 + 需配套 `VACUUM`。`DELETE` 只把页标成空闲，文件不会自己缩小
   （实测 `freelist_count` 长期为 0，说明当前没有可回收空间，必须靠删数据）。

**2026-10-29 dry-run 实测影响面**（`-OlderThanDays 180`，截止 2026-05-02）：

| 表 | 归档行数 | 说明 |
|---|---|---|
| `fact_field_lineage` | 24,420,432（71.7%） | 主目标 |
| `daily_data_observations` | 784,909 | 同属受保护派生表 |
| `bi_product_daily_raw` | 13,421 | 默认就在归档范围 |

参考数据：近 90 天 lineage 仅 507 万行（15%），近 30 天 213 万行（6%）。
**归档 180 天前的数据不影响近期看板查询。**

备份侧现状：`data.backups` 硬下限是 **3 个已验证代**（`backup_retention.py`
的 `max(3, keep_newest)`，SAFE-01 契约），3 × 22GB ≈ 66GB 是常态占用。
`config.yaml` 的 `max_backup_total_gb` 已按实情校准到 80（原 20 永远达不到，
只会让 `over_capacity` 每次都告警、进而被当噪音忽略 —— 实测备份目录曾达 71GB）。
**要真正降下来必须给主库瘦身，调份数无用。**

### 每日备份改轻量（2026-10-29 已落地，替代 22GB 全库日备）

原 `TmallDashboard-DailyBackup`（03:00 全库快照）已**删除**，改为
`TmallDashboard-LightBackup`（03:10 跑 `scripts/run_light_backup.ps1`）：

| 对比项 | 全库日备（旧） | 轻量日备（现） |
|---|---|---|
| 单份体积 | 23 GB | **86 MB** |
| 保留策略 | 3 代 = 69 GB | 14 天 ≈ 1.2 GB |
| 覆盖内容 | 全表 | 85 张小表 + 全量 schema |
| 排除内容 | — | 15 张大表（3722 万行，可由采集重生成） |

排除依据：`fact_field_lineage`（3414 万行，占库 75%）、`daily_data_observations`、
`collector_data_staging`、`reconciliation_results`、`bi_product_daily_raw` 等
全部由采集器重新生成；真正不可重建的只有 `products`(1.0 万)、`app_settings`(18)、
`product_identity_map` 和目标/评审类小表，它们都在备份内。
包内另含 `light-*.schema.sql`（**所有**表含被排除表的 CREATE 语句），
所以结构级恢复始终可行。`daily_data`（108 万行，含 576 天销售历史）予以保留 ——
上游 BI 是否仍能回溯这个窗口尚未验证（2026-10-29 实测 BI cookie 已失效，无法实测）。

```powershell
# 手工跑一次轻量备份
powershell -NoProfile -File scripts\run_light_backup.ps1 -KeepDays 14
# 只看备份计划（哪些表进、哪些表排除，各多少行）
& <runtime-python> scripts\light_backup.py --source data/dashboard.db --list-tables
```

整库回滚点仍然存在，但改为**写前快照**：聚合脚本
（`aggregate_store_daily_task.ps1`）与标签回填在改库前自带快照，
针对性比每日全量强得多，也不长期占用空间。需要人工整库备份时仍可用
`scripts/run_daily_backup.ps1`（保留策略不变）。


## Start

Copy `.env.example` to a protected local environment file and set a unique
password. Set the credentials in the process environment, then use the checked launcher.
It fails closed when credentials or the database are missing, runs the
authenticated preflight before binding the port, and can create an online
backup before startup:

```powershell
$env:DASHBOARD_USERNAME = 'operator'
$env:DASHBOARD_PASSWORD = '<long-random-secret>'
& .\scripts\start_production.ps1 -BackupBeforeStart
```

Use the direct command only when a process supervisor needs to own Waitress:

```powershell
$env:DASHBOARD_USERNAME = 'operator'
$env:DASHBOARD_PASSWORD = '<long-random-secret>'
py -3 -m waitress --host=0.0.0.0 --port=5000 --trusted-proxy=127.0.0.1 --trusted-proxy-headers=x-forwarded-for wsgi:application
```

Expose only the required LAN or reverse-proxy network. If a proxy is used, it
must preserve `X-Forwarded-For` and terminate TLS before forwarding to Waitress.
The application treats forwarded requests as external and requires Basic Auth.

## Health And Rollback

Monitor `GET /healthz` with the configured Basic Auth credentials. A failed
database check returns HTTP 503. To roll back, stop Waitress, copy the selected
backup to `data/dashboard.db`, run the recovery drill against a copy, then start
Waitress and rerun the authenticated preflight:

```powershell
py -3 scripts/production_preflight.py --recovery-source data/backups/dashboard-<stamp>.db
Copy-Item data/backups/dashboard-<stamp>.db data/dashboard.db
py -3 scripts/production_preflight.py --require-auth
```

Do not edit the live SQLite file while Waitress is serving traffic.
