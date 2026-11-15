# tmall-dashboard 完整优化方案：单店内部运营工作台

> 日期：2026-10-17（Asia/Shanghai）  
> 状态：方案与现状验证已交付；实施尚未授权，未执行生产恢复、采集、归档或业务代码修改。  
> 基线：`4b5fc426259551d53b46f5b03f459eb35fc90756` **加当前工作区改动**，不能只用 HEAD 复现。分析开始时为 88 个已修改文件、6 个未跟踪文件。  
> 用户确认：**单店内部使用，先稳数据和体验；没有主动暂停采集任务。**  
> 本方案不替代 [数据库架构契约](E:/www/tmall-dashboard/DATABASE_ARCHITECTURE.md) 或 [设计系统](E:/www/tmall-dashboard/DESIGN_SYSTEM.md)。

## 0. 决策摘要

当前不适合继续以“加页面、加图表”为主推进。正确顺序是：

**保存基线并验证安全快照 → 恢复运行 → 完善备份与恢复保障 → 修正数据语义 → 收口发布门禁 → 提升核心任务体验 → 有测量依据地优化性能与结构。**

本轮最重要的新增结论：

1. **默认 Web 实例当前不可达**：5000 无监听，直连健康检查失败；8 个项目 Windows 任务处于 Disabled。不是简单的 UI 问题。
2. **禁用原因未知**：Task Scheduler Operational 日志未启用，不能根据任务状态断言是谁禁用、何时禁用。脚本仅显式默认禁用备份任务，不能解释其他任务的停用。
3. **采集在停用之外还存在前置失败**：10-14 的 BI 日志同时记录登录失败和 cookie 写入 PermissionError。直接全量启用任务并不能证明采集恢复。
4. **数据缺失被包装成确定值**：推广接口实际返回 817 个商品的间接成交为 0，原始事实却缺失；接口仍为 `available`，缺失字段列表为空。
5. **恢复演练存在假阳性**：隔离 WAL fixture 源库 2 行，恢复副本只有 1 行，但 `run_recovery_drill()` 返回 `ok=true`。正式 `backup_database()` 使用 SQLite backup API，不应与有问题的文件复制演练混为一谈。
6. **性能热点已缩小**：概览约 24ms；复盘 context 两次样本约 1.70s / 2.13s、111 条 SQL；推广响应未压缩约 1.02MB。先优化这些热点，而不是换数据库。
7. **导入扫描还有两个新确认的边界缺口**：隔离fixture中，旧worker失去job租约后仍成功提交事实；崩溃遗留旧file token后，正常扫描连续两轮均报告completed却未导入。既有续租/围栏修复仍有效，但未覆盖这两个真实控制流。

### 非目标

- 不迁移 React/Vue、不引入微服务、消息中间件或分布式缓存。
- 不做多租户平台化；保留现有店铺隔离保护，但不以多店改造拖延单店稳定性。
- 不更改历史费比/净费比、账单/归因成交、月内周/ISO 周的业务定义。
- 不删除 legacy 接口、历史数据、既有记忆或页面能力。
- 不因 NULL 就补 0，不因渠道归因不完整而均摊多商品计划。
- 不直接对业务库运行浏览器写门禁、迁移、清理或恢复覆盖。
- 本轮不自动启用任务、不改权限、不安装依赖、不生成新的定时任务。

## 1. 证据、范围与局限

### 1.1 证据等级

- **R：动态复现**，执行真实函数/API 或隔离 fixture 得到确定输出。
- **O：现场观察**，当前机器任务、配置、数据库只读快照。
- **S：静态证据**，已核对当前代码及入口，尚未完整动态复现。
- **P：设计提案**，需用户任务验收，不应包装成已发现的运行缺陷。

### 1.2 实际覆盖

核对了运行入口、任务配置与日志、默认业务库、指标与复盘链路、导入扫描、备份与留存、前端数据请求、类型检查、测试入口和 CI。业务库通过 SQLite `mode=ro` / `query_only=ON` 读取；性能/API 探针先在临时库初始化应用，再将请求数据库连接替换成只读连接，不对业务库执行初始化迁移。

完整证据目录：

[本次证据目录](C:/Users/Administrator/.codex/visualizations/2026/10/17/01a148a9-d0e9-7ad1-acf4-6b9350ec4ca5/tmall-optimization)

关键文件：

- [任务配置快照](C:/Users/Administrator/.codex/visualizations/2026/10/17/01a148a9-d0e9-7ad1-acf4-6b9350ec4ca5/tmall-optimization/scheduled-tasks.json)
- [运行环境证据](C:/Users/Administrator/.codex/visualizations/2026/10/17/01a148a9-d0e9-7ad1-acf4-6b9350ec4ca5/tmall-optimization/runtime-evidence.json)
- [只读数据/API 探针](C:/Users/Administrator/.codex/visualizations/2026/10/17/01a148a9-d0e9-7ad1-acf4-6b9350ec4ca5/tmall-optimization/deep-probe.json)
- [WAL 恢复演练复现](C:/Users/Administrator/.codex/visualizations/2026/10/17/01a148a9-d0e9-7ad1-acf4-6b9350ec4ca5/tmall-optimization/wal-recovery-probe.json)
- [独立租约对抗审查与复现](C:/Users/Administrator/.codex/visualizations/2026/10/17/01a148a9-d0e9-7ad1-acf4-6b9350ec4ca5/tmall-optimization/adversary-review.md)
- [数据库只读维护报告](C:/Users/Administrator/.codex/visualizations/2026/10/17/01a148a9-d0e9-7ad1-acf4-6b9350ec4ca5/tmall-optimization/db-maintenance-report.json)
- 各检查的 `*.result.json`、`*.stdout.txt`、`*.stderr.txt` 保存命令、退出码和原始输出。

### 1.3 本次没有证明的事项

- 未进行真实浏览器全页视觉/键盘验收、并发压测或完整 CI 矩阵。
- 未审计其他系统是否还有独立调度；未验证所有外部数据源现时登录状态。
- 未证明任务禁用与 Low Integrity、代理或登录失败之间的因果关系。
- 未恢复现存 4GB 备份进行整库演练；仅在隔离小库证明恢复校验缺陷。
- 数据库 `quick_check=ok` 只能说明相应结构检查通过，不代表指标完整或经营口径正确。
- 耗时是本机只读 test client 的 **2 次样本**，不是线上 P95；同时存在其他检查负载，未计浏览器渲染、HTTP 网络和实际 gzip 传输。

## 2. 现状基线与优先级

| ID | 优先级 | 等级 | 当前事实 / 风险 | 处理方向 |
|---|---|---|---|---|
| OPS-01 | P0 运行恢复 | O/R | 5000 无监听；`curl --noproxy '*'` 返回连接失败，退出 7；8 个任务 Disabled | 先恢复唯一服务入口，再逐源恢复自动链路 |
| OPS-02 | P1 | O | 10-14 BI 登录失败、cookie PermissionError、没有触发任何任务；运维日志未启用 | 前置探测、故障分类、通知、缺日补偿 |
| SAFE-01 | P1，上线/清理前阻断 | R/O | WAL 演练漏已提交行仍成功；备份配置 `max_backups: 1`，当前指定目录只有一份 .db | 一致性快照、恢复业务校验、多代留存 |
| DATA-01 | P1 | R | 推广 NULL→0，817 行全为 0，接口却 `available` | 字段级可用性与确定性 NULL 语义 |
| DATA-02 | P1 | R/O | 9 月复盘提示 141 款有销售未分类商品、约 59,522 元净销未参与品类拆分；数据只到10-15 | 完整性、分类治理与对账闭环 |
| ENG-01 | P1 | R/S | 类型检查2错；桌面测试依赖缺失；本地 test_all 未覆盖 CI 全部关键门禁 | 本地/CI一致、依赖可复现、环境诊断 |
| JOB-01 | P1 | R/S | 隔离复现：失租旧worker仍提交；带旧token的崩溃文件连续两轮被跳过。发现阶段耗时仅静态确认 | 事务内job/file fencing、真实控制流回收与幂等 |
| PERF-01 | P2 | R | `/assets/` 的7天缓存被 after_request 的 no-store 覆盖 | 统一资源版本，再恢复受控缓存 |
| PERF-02 | P2 | R | 月复盘 context 111 SQL、约1.7–2.1s；推广商品响应约1.02MB | 分块/重复计算治理、汇总与明细分离 |
| UX-01 | P2 | P/S | 已有动作状态机、请求 token、复盘懒加载；应围绕任务效率完善而非重写 | 数据状态就地解释、操作反馈、闭环入口 |
| ENG-02 | P2 | O | 复盘前端3856行；部分服务1000+行；类型检查白名单有限 | 按业务边界渐进拆分、逐模块类型约束 |
| STORE-01 | P2 | O | 约3.78GiB/96张用户表；staging共198084行，其中127381行符合当前预览过期规则 | 审核归档、校验后清理，不先VACUUM |
| GOV-01 | P2 | O | 旧报告、Python版本、成本缺失等记录与当前状态有差异；94项WIP | 事实版本化、任务证据、原有WIP保护 |

P0 只表示当前默认 Web 运行链路需要先恢复，不把所有改进都升级成“严重漏洞”。

### 2.1 已有能力，必须保留而不是重做

- Flask API / service / repo 分层、应用工厂、SQLite WAL、请求级耗时日志。
- 指标元数据和 `metric_availability`：复用 [指标定义](E:/www/tmall-dashboard/services/metric_definitions.py)，不另建一套重复指标引擎。
- 来源血缘、原始数据、归档目录和保护表策略。
- 店铺授权、管理员写保护、采集资源归属、导入租约与围栏、数据库 mutation generation。
- 共享日期状态、语义 token、请求 token 防旧响应覆盖、刷新回执、复盘参考区懒加载。
- 动作状态机：`draft → pending_execution → executing → observing → pending_review`，以及阻塞/取消/复盘分支。

上轮通过的162项定向测试，和本轮大范围测试，都说明项目已有相当完整的基础；本方案不是“从零建设”。

## 3. 目标与可验收指标

下列数值为**建议验收目标，不是当前承诺或已达成事实**。人员、预算、可用停机窗口、通知渠道及异机备份位置均未指定。

| 目标 | 建议验收标准 | 测量方式 |
|---|---|---|
| 服务可用 | 启动、退出登录/重启场景按选定部署形态验收；连续3次启动健康检查200；数据库路径一致 | 直连healthz + 启动日志 + 数据库身份 |
| 每日更新 | 正常登录前提下，13:00前完成T-1必要源，或明确显示阻塞原因；连续3个调度周期验证 | 源×业务日期覆盖矩阵，不能只看任务exit 0 |
| 通知有效 | 已被识别的事件5分钟内送达；检测延迟另计；恢复后关闭，同一事件不刷屏 | 故障注入、送达回执、恢复事件；巡检自身停用需独立观察入口 |
| 指标可信 | 缺失/部分/真实0/分母0/不同粒度5类fixture全部符合契约；导出与页面一致 | 字段级契约及UI断言 |
| 恢复能力 | 暂定RPO≤24h、RTO≤60min；恢复后校验关键表行数、最新日期和摘要 | 隔离恢复演练，计时；数值需用户确认 |
| 交互 | 1秒内给反馈；20次快速切日期不出现旧结果覆盖；保存失败不丢内容 | 浏览器延迟/失败注入 |
| 性能 | 在固定快照、固定硬件上：核心轻接口P95≤800ms，复盘context P95≤1500ms或相对同协议基线P95改善≥30%且无功能退化 | 30次串行；并发度5、总100请求；冷热分开，先冻结最终门槛 |
| 首屏 | 目标主区可用≤2.5s；次要区分块加载 | 浏览器实际可交互时刻，非仅HTML返回 |
| 发布 | 相同最终代码的必选门禁0失败；资源警告不被静默吞掉；已有测试范围不缩水 | 本地/CI统一清单、全量终局回归 |

数据正确性、安全和可恢复性为硬门禁；性能目标可在第一轮基准后调整，不能用减少正确性检查换取速度。

## 4. 目标架构与边界

```text
Windows任务/选定常驻宿主
  ├─运行探测：服务 / 浏览器 / 登录 / 路径写权限 / 任务Enabled
  └─采集执行器（单源互斥、日期范围、重试预算）
       → raw/staging（来源、批次、哈希、业务日期）
       →质量校验→发布事务→canonical facts + lineage + mutation generation
                            ├─指标语义/可用性/对账
                            ├─API：摘要 / 列表 / 明细
                            └─已有外部只读消费者

前端共享状态（日期/品类/请求代次/刷新回执）
  →概览→推广/商品→动作→观察→复盘

运维侧：任务状态 + 数据覆盖 + 告警送达 + 一致性备份 + 恢复演练
```

保持单机 SQLite + Flask + 原生 JS。Web 常驻入口可复用现有 Waitress / WSGI 能力；不要同时维持多个不明归属的后台服务。Electron 是否为日常入口仍需明确，但不要求为恢复单店 Web 功能改造桌面架构。

### 4.1 指标契约：兼容扩展，不破坏旧字段

复用现有 `api_response`、`metric_definitions`、`data_status`，为缺口增加字段级状态。建议形态：

```json
{
  "indirect_payment_amount": null,
  "metric_availability": {"indirect_payment_amount": "missing-fields"},
  "metric_coverage": {
    "indirect_payment_amount": {"observed_rows": 0, "expected_rows": 817}
  },
  "missing_fields": ["indirect_payment_amount"],
  "source_grain": "product",
  "source_window": {"start": "2026-10-12", "end": "2026-10-15"}
}
```

该JSON是**拟议契约示例**。817是本次聚合结果行数；正式实现必须定义 expected_rows 对应事实行、商品还是日期，不能混用分母。明细行与汇总分别给覆盖信息。

规则：全缺失→null；全部真实0→0；部分缺失→可选“已知部分合计”并明确partial，不伪装完整值；分母0→不可计算；不可比窗口不出变化率。保留 `level`（周期覆盖）和 `usable`（决策可用性）分离。不同指标可用性不同，不能因为缺一个可选字段让全页全部变黄。

### 4.2 数据发布与缓存契约

- 事实写入、批次状态、必要审计与generation尽可能在同一提交边界内完成。
- 已有generation机制先盘点所有实际写入口，补齐遗漏，不新增Redis。
- 缓存键包含店铺、品类、窗口、对比方式和generation；生成失败不继续返回无法辨认的新旧混合结果。
- 浏览器静态缓存独立于业务数据缓存：HTML及时校验，带可靠内容版本的资源长缓存，API按权限及业务语义处理。

### 4.3 数据库和下游契约

- `daily_data`、`store_daily_facts`、推广事实不能互相替代；跨渠道求和必须防重。
- 历史整月与日窗口保持粒度校验；现有月度兜底保护已存在，不应当成未修漏洞重写。
- 不重命名或删除下游已消费字段；任何迁移先列下游canary，再实施加法迁移。
- 留存先校验归档manifest/SHA/行数/日期，再决定purge；保护observation和lineage。

## 5. 分项方案

### 5.1 运行恢复：先验证，不盲目启用

实施时按顺序执行：

1. 导出任务XML、运行配置、进程与监听端口，记录现有启停状态；保存现有代码/WIP快照，不能直接reset或全量stash。
2. 确认日常入口和唯一业务库路径。5000不可达是本次事实，不代表其他路径或其他设备上的部署也不可达。
3. 核对项目Python完整性标签。`.venv/Scripts/python.exe`实测Low Mandatory Level，且本轮无法写外部证据目录；只对目标解释器/必要目录做最小修复，禁止全盘授权或关闭安全机制。不能据此直接认定它就是10-14 cookie写失败的唯一原因。
4. 核对回环请求代理：本轮桌面后端测试默认环境失败，设置进程级 `NO_PROXY=localhost,127.0.0.1,::1` 后同一用例通过。将回环直连落实在测试/启动入口，而不是关闭全机代理。
5. 先在隔离库验证选定常驻入口。**生产启动本身可能触发init_db迁移**：启动前必须完成T03安全前置，即创建独立、无裁剪的一致性快照并验证恢复，核对待执行迁移；不能等Web恢复后才补备份。随后对业务实例启动，绑定loopback，保留现有局域网认证保护。复用已有WSGI入口，不另造第二套服务。
6. 9223有监听不等于登录有效。分别检查BI、参谋、万相台登录和cookie文件可写性；需验证码时明确提示用户，不绕过验证。
7. 单源、单日期小批次验证→检查覆盖与批次→再逐项恢复必要任务。备份恢复校验先于生产补数；回补与日常采集互斥。
8. 连续3个计划周期确认正常，期间只通知新故障/恢复/需人工操作。

任务日志关闭使历史归因受限。恢复时开启必要审计并记录操作者、配置摘要和变更时间；这是避免再次“不知道为何停了”的关键。

### 5.2 采集与补数可靠性

为每个源展示五种独立状态：任务是否启用、运行是否存活、最近运行结果、事实覆盖到哪天、关键字段是否完整。

- 建立日期级缺口队列；只有发布成功且覆盖验收后才关闭缺口。
- 登录失败、权限失败、配额耗尽、网络失败分开处理；认证错误不无限重试，限流遵从来源限制。
- 续跑复用checkpoint；重复触发有幂等键和互斥锁；锁释放放finally，超时与取消也落终态。
- 巡检从用户能感知的“数据是否可用”出发，不能只看collector_runs最新一次是否成功。手动补数后更新可解释状态。
- 通知渠道未指定：实现通道接口和dry-run测试，真实发送前确认目标，不擅自绑定外部接收方。
- 检测延迟和送达延迟分开验收。巡检自身停止、整组任务禁用、主机离线无法由同一停用链路自报；先核对可复用的独立观察入口。没有独立入口时明确显示“未覆盖”，不承诺无人值守探测，也不为单店默认引入分布式监控平台。

导入扫描的补强必须覆盖真实执行顺序：`_upsert_discovered → _claim_discovered_file → preview → confirm`。当前stale importing被改成discovered但保留旧token，新worker随后无法claim；不能只测试直接调用claim。失租校验必须与业务写入处于同一事务保护边界，单独在confirm前touch仍有检查与提交之间的竞争窗口。续租覆盖发现/哈希/读取/解析；file imported、批次与事实状态要一致；无进展的竞争/失租要给明确原因，不能以completed+全零计数掩盖。

### 5.3 备份与恢复

正式备份已有SQLite backup API，继续复用。**不要直接调用现有backup_database做无副作用试验**：它还带目录裁剪，实施演练必须使用全新的隔离备份目录或显式无裁剪模式。

恢复演练改为一致性快照而不是仅copy2主文件。成功必须同时满足：

- integrity/quick_check通过；
- 关键表行数与选定快照一致；
- 最新业务日期、批次、关键汇总与快照manifest一致；
- 迁移前后兼容性通过，恢复应用能读取核心页；
- WAL中已提交但未checkpoint的数据仍在；
- 失败备份不顶替上一份已验证备份。

当前配置只保留1份，且Python按数量/容量裁剪与PowerShell的“7日+4周”描述存在多套策略。统一到一个策略源；拟保留至少3代已验证快照，重大迁移前再保留独立保护副本。当前单份约3.78GiB，不能在20GiB上限下承诺7日+4周完整不压缩备份。异机/异盘位置未指定，待选定后增加脱机副本及定期恢复演练。

### 5.4 数据质量与产品主档

先修“确定性展示”，再谈补采：

- 推广间接成交缺失应先如实呈现，补采能力与来源字段另行验证。
- 不重算平台ROI冒充官方数值；明确分子/分母/归因窗口。
- 覆盖检查到字段，而非仅某天有没有一行数据；比较窗口两侧一致。
- 分类治理复用商品主档：列出未分类、冲突分类、虚拟链接和未知身份；批量确认需预览和审计。
- 在品类拆分中提供“未分类”残差行，明确它与全店总额的关系，不偷偷丢掉。
- 9月141款/59522元是该月快照结果，不是永恒固定名单。
- 月复盘现有data_status、warning/info分级继续复用。成本本轮仅验证两个字段非空，下一步按成本桶逐项校验，不把非NULL当正确。

### 5.5 体验：围绕运营的一条工作路径

保留页面与路由，不首先做全站换肤。分四条任务验收：

| 用户任务 | 应看到/做到什么 | 验收重点 |
|---|---|---|
| 每日巡店 | 数据截至时间、是否完整、关键异常、待执行动作 | 不把旧数据展示成“今天实时” |
| 调整推广 | 分清账单与归因、识别缺失、查看商品/计划证据 | 表格、卡片、导出同口径；NULL不显示0 |
| 周/月复盘 | 先看覆盖和可比性，再看差异，再生成行动 | 切周期不混数据；失败不丢手工内容 |
| 修复数据 | 看到缺口原因、处理入口、重试结果与关闭条件 | 不把HTTP200当采集成功；不重复导入 |

具体优化：关键状态就地解释；重试只影响失败模块；保留前一次成功数据时显式标旧；刷新等所有声明参与的加载结算；保存与定稿按钮体现状态；导出附窗口/来源/生成时间；未分类数据提供修复入口。复用已有动作状态机和复盘系统，不另建任务系统。

可访问性沿用既有tokens与组件：键盘焦点、Esc/遮罩、弹窗焦点恢复、表头语义、窄屏/200%缩放、长中文、浅深色。**这些是验收清单，不是本轮已证实所有项都有缺陷。**

### 5.6 性能：从已测热点下手

| 请求（本机只读探针） | 2次样本 | SQL/连接 | 未压缩响应 | 判断 |
|---|---:|---:|---:|---|
| 10-01~15 概览 | 23.80 / 24.00ms | 5 / 3 | 2080B | 不值得先做数据库迁移 |
| 同期日矩阵 | 4.14 / 3.22ms | 2 / 1 | 9677B | 保持；注意覆盖正确性 |
| 10-12~15 商品推广 | 62.81 / 64.34ms | 6 / 5 | 1019434B | 817行全量响应；先查渲染/重复字段成本 |
| 9月复盘context | 1699.62 / 2125.48ms | 111 / 2 | 423301B | 需要按素材块分解耗时与重复查询 |

措施：

1. 先冻结数据快照、请求集、硬件、入口和阈值，分别记录SQL时间、序列化、gzip字节、页面渲染。串行至少30次；并发度5时总100次；冷启动和预热后分开报告，P95使用nearest-rank并声明样本数。错误率以全部发起请求为分母，超时不能从报告中剔除美化结果；30%改善按同协议基线P95比较，不能使用本次2次探针代替。现有JSON gzip已实现，不重复建设。
2. 复盘按素材块计时，合并相同窗口/品类的重复聚合；首屏摘要与非首屏明细拆开，保留既有参考区懒加载。
3. 推广列表与汇总拆契约：分页后KPI必须仍是全筛选集，不能把当前页求和当全店。保留旧响应兼容或用显式版本，导出完整数据走独立通道。
4. 大表先采用稳定分页/分批渲染；虚拟滚动仅在测到DOM瓶颈后采用，不能破坏键盘/复制/导出。
5. 现有request token已防部分旧响应覆盖，新增取消机制用于减少无用请求，不宣称已有页面完全没有竞态保护。
6. 静态资源使用单一manifest/内容版本，URL与内容不可变绑定，不只是把可变文件加一个查询参数。HTML版本与shell动态加载一致后，再启用长缓存。至少保留上一发布资源；旧页面发布后懒加载仍取自身版本，资源缺失时提示整页更新，不能静默混用。
7. 日表按店铺+日期查询已命中`idx_daily_date`。不批量加索引；每个候选索引要有实际调用、EXPLAIN、耗时与写放大对比。

### 5.7 数据增长与留存

当前maintenance报告：staging符合预览过期条件127381行，monthly payload 4361行，daily raw 4920行；这不是已经删除的数量，也不能推算释放空间。

执行前先修恢复链路，统一UTC/业务日期边界。preview输出固定候选ID、内容摘要、截止时间与保护条件manifest；apply只处理批准集合，并在删除事务内重新验证记录未变、未被保护/引用。变化项拒绝或跳过并报告，不因新数据到达而扩大删除集合。按源/批次小批归档，验证SHA/行数/范围及恢复后再purge。`collector_checkpoints`策略为compact但执行器不支持，应明确标“未实现”并作策略决策，不能显示为已完成治理。

保护表不动。当前freelist为0，不能把“执行VACUUM”当免费优化；是否需要压缩必须在归档后测量，并预留空间和停机窗口。外部只读消费者继续可查询被承诺的业务范围。

### 5.8 工程与发布

- 先修2处类型门禁，再扩范围；不能为过关关闭checkJs或缩小白名单。
- 桌面vitest当前缺`@rollup/rollup-win32-x64-msvc`，是依赖环境失败，不能定性为业务用例失败。用锁文件在干净环境重装验证，不直接删除用户node_modules。
- 本地test_all未包括完整pytest补集、前端tsc、桌面测试/构建及完整浏览器/发布步骤；拆fast/integration/release三层，但共享权威清单。
- 测试HTTP回环请求显式绕过代理；不要更改全局代理配置。
- `test_smoke.py`在导入时复制本机业务库，测试依赖本机数据且复制不含WAL。改为确定性fixture；真实数据只读回归作为独立、显式套件。
- 资源警告目前被pytest转为unraisable warnings；修关闭资源并在门禁中明确fail策略。
- CI直接依赖清单与生产完整lock的用途对齐；生产/打包验证必须覆盖同一锁定闭包。
- 复盘大模块按渲染/请求/状态/编辑/导出边界渐进拆，先锁行为后移动。一次提交不要同时改指标、拆文件、换UI。

## 6. 分期与资源估算

估算以一名熟悉项目的工程师为口径，**不是工期承诺**；外部登录、数据来源、通知账号和人工验收等待不计入。任务卡合计约20–33工程人日，独立复核另预留3–5人日；顺序投入通常分5–8周完成。可先只执行阶段A/B。

| 阶段 | 顺序 | 主要交付 | 放行条件 |
|---|---|---|---|
| A 运行恢复与基线 | 首先 | OPS-01、ENG-01前半、SAFE-01安全前置 | 默认实例可用；备份可验证；工作区可追溯；未盲目全启用 |
| B 数据与任务可信 | A后 | OPS-02、DATA-01/02、JOB-01、SAFE-01完整 | 缺失值/覆盖/租约契约过关；3个调度周期可解释 |
| C 体验与性能 | B契约冻结后 | PERF-01/02、UX-01 | 核心4条用户任务验收；性能基准改善且口径不变 |
| D 持续交付与增长治理 | 恢复能力具备后 | ENG-02、STORE-01、GOV-01、ENG-01终局 | 合并后完整门禁；归档可回放；事实文档同步 |

依赖图：

```text
WIP可追溯 + 环境诊断
  ├─OPS-01 隔离启动验证 ──┐
  ├─SAFE-01 安全前置 ────┴─生产启动→OPS-02 小批采集/通知→3周期观察
  │                └─完整一致性恢复验收→STORE-01 归档执行
  └─DATA-01 指标契约 ── DATA-02 对账/分类 ── UX-01
                     └─PERF-02 摘要/明细拆分
PERF-01 资源版本 ── 受控缓存
以上各批次 ── ENG-01 终局门禁 + GOV-01 证据更新
```

单店场景不需要同时派很多writer；共享指标契约、迁移和前端总入口应串行。若未来采用多agent，契约冻结后才按互斥写域分工，独立审核者不得复用作者的通过结论。

## 7. 实施任务卡

所有卡均以第1节基线与用户已确认范围为背景。负责人姓名未指定，以下为职责角色。**“新增测试/脚本”是计划交付物，目前不存在，不能把计划命令当作已执行验证。** 同文件重叠任务串行实施。

### T01 / OPS-01：恢复唯一服务入口（1–2人日；运维/后端）
- 背景与目标：5000不可达，任务Disabled；先让默认内部工作台稳定启动。
- 写域/锚点：[启动器](E:/www/tmall-dashboard/scripts/start_dev_server.py:1)、[WSGI入口](E:/www/tmall-dashboard/wsgi.py:1)、[任务安装器](E:/www/tmall-dashboard/scripts/install_collector_tasks.ps1:55)；系统任务和解释器权限单独审批。
- 交付：环境诊断报告、原配置导出、一个受控启动入口、逐任务恢复记录；不得直接全部Enable。
- 验收：直连healthz 200；重启3次无双实例；展示实际DATABASE_PATH；隔离测试通过后才生产启动。
- 依赖/回滚：环境诊断与隔离启动可先行；生产启动前必须完成T03无裁剪快照/恢复安全前置并审阅迁移，T03不依赖生产Web运行。先保存配置/任务XML；失败恢复启动配置，不覆盖数据库。禁止全机降安全、关闭代理。

### T02 / OPS-02：采集失败与补数闭环（2–3人日；后端/运维）
- 锚点：[采集启动器](E:/www/tmall-dashboard/scripts/auto-collect.ps1:347)、[通知入口](E:/www/tmall-dashboard/scripts/collector_healthcheck.py:78)、[采集运行服务](E:/www/tmall-dashboard/services/collector_run_service.py:1)。
- 交付：前置检查、失败分类、日期缺口、重试预算、送达与恢复事件；通知目标待确认。
- 验收：新增`tests/test_collection_recovery_contract.py`；登录失效、cookie不可写、限流、重复触发、补数成功各有正反例；失败不写成功终态，重复请求不重复发布。增加巡检自身停用用例：独立入口实际发现，或明确报告未覆盖，不许伪造通知通过。
- 依赖/回滚：T01和T03安全前置；恢复到逐源手工运行，保留checkpoint，不丢缺口。

### T03 / SAFE-01：备份与恢复真实性（2–3人日；后端；独立审核）
- 锚点：[恢复演练](E:/www/tmall-dashboard/scripts/production_preflight.py:56)、[正式备份](E:/www/tmall-dashboard/scripts/backup_database.py:27)、[保留策略](E:/www/tmall-dashboard/scripts/backup_retention.py:69)、[配置](E:/www/tmall-dashboard/config.yaml:13)、[日备入口](E:/www/tmall-dashboard/scripts/run_daily_backup.ps1:1)。
- 交付：一致性快照、业务manifest、恢复结果、单一留存策略；实验目录与真实backup目录隔离。
- 验收：新增`tests/test_wal_recovery_contract.py`；源2行/WAL第二行未checkpoint→恢复2行；损坏/漏行必须失败；失败备份不得删除上一份已验证副本；保留3代目标与20GiB上限冲突时显式报错/告警，不静默删保护副本。
- 依赖/回滚：生产写入/归档前完成；回滚只撤新实现和配置，保留所有新增已验证备份，不以旧单文件copy覆盖现库。

### T04 / DATA-01：推广缺失语义（2–3人日；后端+前端）
- 锚点：[推广repo](E:/www/tmall-dashboard/repos/promotion_repo.py:134)、[推广service](E:/www/tmall-dashboard/services/promotion_service.py:33)、[API](E:/www/tmall-dashboard/api/promotion_api.py:10)、[KPI](E:/www/tmall-dashboard/frontend/ui_demo/assets/promotion-live.js:206)。
- 交付：兼容的字段可用性契约、覆盖元数据、表格/卡片/导出同义；保留现有接口旧字段。
- 验收：新增`tests/test_promotion_missingness.py`；全NULL→null+missing-fields，真实0→0+available，部分缺失→partial，分母0→null；商品/计划/渠道分别测；历史ROI公式不被顺手替换。
- 依赖/回滚：契约先冻结；前后端同批发布。若回滚代码会重现误导性0，临时隐藏受影响指标并明确不可用，不恢复错误展示。

### T05 / DATA-02：覆盖、分类与对账（1–2人日；后端/运营）
- 锚点：[未分类检测](E:/www/tmall-dashboard/services/period_context_status.py:33)、[复盘汇总](E:/www/tmall-dashboard/services/period_context_metrics.py:404)、[商品身份](E:/www/tmall-dashboard/services/product_identity_service.py:162)。
- 交付：按源/字段/日期的覆盖矩阵、未分类修复清单、残差说明和对账样本。
- 验收：新增`tests/test_data_quality_reconciliation.py`；全店=互斥品类+未分类（允许已声明差异且显式显示）；日期缺一天/字段全缺不能判完整；更改分类有前后快照与审计。
- 依赖/回滚：T04；分类变更按明确商品集合回退，不全表还原；不改已有标签含义。

### T06 / JOB-01：单文件长导入安全（1–2人日；后端；对抗审核）
- 锚点：[租约续期](E:/www/tmall-dashboard/services/import_scan_service.py:604)、[扫描执行](E:/www/tmall-dashboard/services/import_scan_service.py:736)、[stale文件转态](E:/www/tmall-dashboard/services/import_scan_service.py:535)、[文件claim](E:/www/tmall-dashboard/services/import_scan_service.py:592)、[确认导入](E:/www/tmall-dashboard/services/import_service.py:858)、[批次事务](E:/www/tmall-dashboard/repos/import_repo.py:64)。
- 交付：长文件租约契约、业务写事务内job/file归属校验、同文件幂等、真实旧token回收、故障注入报告；不能仅增加TTL或confirm前单独touch掩盖问题。手工导入签名保持兼容，扫描内部传递受信claim上下文。
- 验收：扩展`tests/test_import_scan_service.py`；单文件超过120s、发现阶段过期、preview后租约接管、检查到提交间竞争、携真实旧token崩溃、业务提交后文件终态前崩溃、续租DB busy均有用例。失租旧worker新增事实/批次为0，继任者一次恢复且重复扫描不新增batch；活跃持有者不可被回收；不要求生产等待120s，使用可控时钟和真实临时数据库提交。
- 依赖/回滚：与T02写域协调；故障时暂停自动扫描、保留人工导入和checkpoint，不回滚成无围栏版本。

### T07 / PERF-01：资源版本与缓存（1–2人日；前端/后端）
- 锚点：[统一响应钩子](E:/www/tmall-dashboard/app.py:255)、[静态资源路由](E:/www/tmall-dashboard/app.py:373)、[shell版本](E:/www/tmall-dashboard/frontend/ui_demo/assets/shell.js:100)。
- 交付：单一manifest或等价内容版本、HTML/动态资源一致的缓存策略。
- 验收：扩展`tests/test_app_factory.py`及前端runtime测试；HTML不长期缓存；内容版本URL不可变；修改任一受管资源版本必变。覆盖旧标签页延迟懒加载、新标签页、发布中途加载及回滚四种场景；保留上一发布资源，缺失时明确要求整页更新。
- 依赖/回滚：先版本后缓存；回滚优先恢复no-store，保留上一资源版本。

### T08 / PERF-02：复盘热点与推广列表（2–3人日；后端/前端）
- 锚点：[复盘聚合](E:/www/tmall-dashboard/services/period_context.py:87)、[context路由](E:/www/tmall-dashboard/api/period_reviews_api.py:238)、[推广列表](E:/www/tmall-dashboard/repos/promotion_repo.py:41)、[前端全量渲染](E:/www/tmall-dashboard/frontend/ui_demo/assets/promotion-live.js:894)。
- 交付：分块计时、重复查询清单、固定基准、摘要/明细契约、分页或分批渲染。
- 验收：新增`scripts/benchmark_readonly.py`和`tests/test_promotion_pagination_contract.py`；按第5.6节同协议的串行30次/并发5共100次报告，包含错误率/超时/冷热分离；KPI/导出不随分页改变；窗口/类别/排序稳定；优化前后聚合摘要一致；性能达第3节冻结目标。
- 依赖/回滚：T04字段契约；使用兼容开关保留旧聚合路径，不切换数据库架构。

### T09 / UX-01：运营闭环与状态体验（2–3人日；前端/运营验收）
- 锚点：[推广加载](E:/www/tmall-dashboard/frontend/ui_demo/assets/promotion-live.js:1327)、[复盘加载](E:/www/tmall-dashboard/frontend/ui_demo/assets/period-review-live.js:3602)、[动作状态机](E:/www/tmall-dashboard/services/actions_service.py:24)、[请求scope](E:/www/tmall-dashboard/frontend/ui_demo/assets/runtime/request-scope.js:4)。
- 交付：第5.5节四条任务路径、状态文案、失败重试、导出上下文与分类修复入口。
- 验收：新增`scripts/smoke_operational_workflows.cjs`；对隔离fixture做20次乱序响应/断网/422/500；最终画面匹配最后筛选；保存失败保留输入；键盘与200%缩放可操作；截图和操作录屏作为证据。
- 依赖/回滚：T04/05契约，避免和T08/T11同文件并行；功能开关或单批撤回，保留全部原路由。

### T10 / ENG-01：统一门禁与可复现环境（2–3人日；工程/QA）
- 锚点：[类型错误1](E:/www/tmall-dashboard/frontend/ui_demo/assets/runtime/date-range-store.js:487)、[错误2](E:/www/tmall-dashboard/frontend/ui_demo/assets/runtime/date-range-store.js:685)、[本地入口](E:/www/tmall-dashboard/scripts/test_all.ps1:16)、[CI](E:/www/tmall-dashboard/.github/workflows/quality-gate.yml:44)、[桌面回环测试](E:/www/tmall-dashboard/tests/test_desktop_backend.py:69)、[业务库复制测试](E:/www/tmall-dashboard/tests/test_smoke.py:35)。
- 交付：fast/integration/release一致清单、解释器/依赖/代理预检、确定性smoke fixture、资源警告归零；错误日志可定位。
- 验收：现有前端类型/桌面测试通过；完整pytest包含smoke；浏览器门禁显式启动隔离服务；CI Windows/macOS Python3.14 Node24通过。无新增skip、无降低类型检查范围、无删除反向测试。
- 依赖/回滚：T01环境确认，分阶段先恢复基础门禁；不要为减少红灯而删除检查，环境变更限项目范围。

### T11 / ENG-02：热点模块拆分（2–4人日；前后端）
- 锚点：[复盘前端](E:/www/tmall-dashboard/frontend/ui_demo/assets/period-review-live.js:1)、[状态聚合](E:/www/tmall-dashboard/services/period_context_status.py:78)、[导入服务](E:/www/tmall-dashboard/services/import_service.py:1)、[类型范围](E:/www/tmall-dashboard/tsconfig.json:21)。
- 交付：先一个模块试点；明确数据/渲染/交互边界，纯函数有输入输出契约；分批扩大checkJs。
- 验收：已有API输出/事件/DOM选择器契约不变，核心场景截图无意外变化；测试旧实现会失败的新增行为不混入纯移动批次；每次拆分单独可撤回。
- 依赖/回滚：T04/08/09对应模块稳定后；git revert该批次，资源版本同步。

### T12 / STORE-01：留存执行与可恢复归档（1–2人日；数据/运维）
- 锚点：[维护报告](E:/www/tmall-dashboard/scripts/db_maintenance.py:99)、[留存规则](E:/www/tmall-dashboard/scripts/enforce_retention.py:27)、[架构保护表](E:/www/tmall-dashboard/DATABASE_ARCHITECTURE.md:209)。
- 交付：只读预览、人工批准manifest、小批归档、恢复抽查、保护表未变证据；compact策略明确暂缓或实现。
- 验收：现有留存测试加UTC边界、预览后记录更新/被引用/新记录到达fixture；apply只处理获批manifest候选，事务内重验，不扩大范围；归档可读、SHA匹配；备份无效时拒绝apply；外部只读canary通过；不得宣称清理行数等于释放磁盘字节。
- 依赖/回滚：T03必须通过；生产apply需明确批准。恢复归档到隔离副本核验后再制定补回，不直接覆盖活库。

### T13 / GOV-01：证据与工作区治理（0.5–1人日；主控/维护者）
- 锚点：[规则入口](E:/www/tmall-dashboard/AGENTS.md)、[长期记忆](E:/www/tmall-dashboard/.workbuddy-ai/memory/MEMORY.md)、[历史整改](E:/www/tmall-dashboard/docs/REMEDIATION_WORKPLAN_20261011.md)。
- 交付：每项问题验证日期/适用版本/状态/测试链接；保留旧文并标已失效；业务/数据/配置分批追溯。
- 验收：94项原WIP没有被丢弃；新测试被追踪；发布说明与最终代码一致；未知事项不被填写成默认事实。
- 依赖/回滚：贯穿全程；不修改GraphFlow托管块，不创建重复数据库结构文档。

## 8. 验收执行表

以下为实施阶段命令模板，**不是本轮已经全量通过的结果**。使用独立临时目录，不把测试服务指向业务库。

```powershell
$ROOT = 'E:\www\tmall-dashboard'
$PY = Join-Path $ROOT '.venv\Scripts\python.exe'
Set-Location -LiteralPath $ROOT
$env:NO_PROXY = 'localhost,127.0.0.1,::1' # 仅当前进程及子进程

# 快速门禁
& $PY (Join-Path $ROOT 'scripts/check_css_syntax.py') --strict
& $PY (Join-Path $ROOT 'scripts/check_design_system.py') --strict
& $PY (Join-Path $ROOT 'scripts/check_css_tokens.py') --strict
& $PY (Join-Path $ROOT 'scripts/check_event_binding.py') --strict
node (Join-Path $ROOT 'desktop/node_modules/typescript/bin/tsc') -p (Join-Path $ROOT 'tsconfig.json') --noEmit
node (Join-Path $ROOT 'scripts/test_frontend_runtime.cjs')
node (Join-Path $ROOT 'scripts/validate_ui_demos.cjs')

# 完整后端；先完成T10的smoke fixture隔离
& $PY -W error::ResourceWarning -m pytest (Join-Path $ROOT 'tests') -q -W error::pytest.PytestUnraisableExceptionWarning
npm test --prefix (Join-Path $ROOT 'desktop')
npm run build --prefix (Join-Path $ROOT 'desktop')
```

每条命令立即检查`$LASTEXITCODE`；不能只看最后一条。浏览器验收另在明确的临时库/测试端口启动服务，并执行 [CI权威清单](E:/www/tmall-dashboard/.github/workflows/quality-gate.yml) 中browser、production_smoke、release_audit；未经T10隔离改造，不直接复制粘贴完整运行。

新增测试任务可执行命令均为：`& $PY -m pytest (Join-Path $ROOT 'tests/<任务卡指定文件>') -q`，期望退出0且所有指定正反例被收集。新增浏览器脚本为`node (Join-Path $ROOT 'scripts/smoke_operational_workflows.cjs')`，期望退出0并输出每条任务路径证据。新基准脚本必须有`--database`、`--readonly`、`--repeat`、`--concurrency`和`--output`参数，拒绝无显式只读保证的业务库操作。

### 防止“测试通过但测试无效”

- 缺失值fixture注入旧NULL→0实现时必须转红。
- WAL恢复fixture注入旧copy2实现时必须出现2→1，测试转红。
- 租约fixture恢复无提交前围栏实现时必须检测到旧worker提交。
- 缓存fixture保留旧after_request覆盖时必须失败。
- 每条告警配不触发条件和恢复条件，禁止“永远告警”通过验收。

## 9. 发布与回滚策略

1. **保存现有WIP**：记录HEAD、diff、未跟踪文件及必要忽略配置的安全副本；不擅自提交、推送、stash、reset。
2. **一批一个目的**：先加失败用例，再修，实现与验证绑定；数据修复、结构拆分、UI变化不要混在同一批。
3. **数据库加法迁移**：新增字段/索引先兼容旧读者；删除/重命名另立项目，不在本方案默认范围。
4. **代码回滚≠数据回滚**：代码按批次撤回；数据依据批次血缘与审计补偿。绝不直接用旧备份覆盖含新数据的活库。
5. **开关降级**：性能新路径可退旧路径；错误指标降级为不可用而不是假值；扫描故障可暂停自动扫描而保留手工导入。
6. **任务回滚**：恢复原XML和启停状态；记录改动前后，防止重复任务/重复worker。
7. **合并终局复验**：全部目标批次合入后跑完整门禁；只接受最终代码结果，不拼接各分支的历史绿灯。

## 10. 本轮实际测试结果

| 检查 | 实际结果 | 解释 |
|---|---|---|
| 上轮5组定向测试 | 162 passed / 32 subtests | 已记录的上轮结果，本轮不冒充重新执行 |
| 本轮扩大pytest范围 | 961 passed / 1 failed / 1 deselected / 107 subtests / 6 warnings | 明确排除test_smoke.py，且deselect真实日期选择器浏览器用例 |
| 唯一失败定向重试 | 设置进程级NO_PROXY后1 passed | 同一桌面后端测试；不能据此把上条整套结果改成“全绿” |
| 前端runtime | exit0，FRONTEND_RUNTIME_OK | 已执行 |
| UI静态契约 | exit0，9 API-backed pages validated | 已执行 |
| 四项静态门禁 | CSS语法/设计系统/token/事件绑定均exit0 | 本轮重新执行并保存输出 |
| 前端tsc | exit2，TS2339两处 | 日期选择器487/685行 |
| 桌面vitest | exit1，MODULE_NOT_FOUND | 缺Rollup Windows原生依赖，尚未进入业务测试 |
| maintenance只读检查 | exit0，quick_check=ok | 未DELETE、未VACUUM |
| WAL恢复反例 | 源2行/恢复1行/ok=true | fixture内证明现有演练校验不足 |
| 独立租约对抗 | 失租后旧worker仍imported_count=1；崩溃旧token连续两轮imported_count=0 | 使用真实服务和临时库，退出0；不是生产事故统计 |
| 默认Web直连 | curl exit7，HTTP_STATUS=000 | 5000当前无监听；代理请求502不能当应用返回 |
| 浏览器视觉/全量CI | 未执行 | 不出具视觉通过或生产发布通过结论 |

排除test_smoke的原因：其导入阶段直接copy2本机业务主库，约4GB且不含WAL，无法作为可复现、独立的质量基线；本轮未冒险把该结果混入全量通过数。

本轮工具错误也保留：初始`.venv` Python写外部证据目录PermissionError，改由同版本基础解释器管理日志句柄；测试仍使用项目`.venv`。一次控制台GBK编码失败，改为UTF-8/ASCII安全输出重跑。一次任务NextRun为空的格式化错误已改为空值安全序列化。它们不是业务修复。

## 11. 需要明确的实施决策

已确认：单店内部使用；优先数据与体验；任务停用不是用户主动安排。

仍需在相关批次开始前确认：

1. 日常入口为浏览器5000、桌面版，还是两者都用？恢复默认Web是当前建议，不推定桌面实例状态。
2. 是否批准阶段A对解释器最小权限、服务启动、任务逐项启用的实际变更？本次仅调查和方案。
3. 告警接收渠道/接收人、异机备份位置、RPO/RTO和可用维护窗口。
4. 未分类商品由谁确认标签；间接成交是否有可授权采集来源。
5. 工程投入与阶段C/D是否本期实施。

建议下一次执行授权限定为：**先执行阶段A，恢复单店默认服务并建立可验证备份；逐源验证后恢复必要采集任务，不做数据清理、不改指标公式、不直接全部启用。**

## 12. 方案自检

- 对象始终为`E:\www\tmall-dashboard`及其已配置运行链路，没有转去改外部产品。
- 旧报告的已修问题未机械复列为当前未修漏洞；新增风险有证据等级。
- 已有业务代码/配置/数据库未由本方案实施修改；仅新增方案与审计产物。
- 性能数字明确是样本，目标明确是建议，外部系统与历史归因明确未知。
- 每个实施任务有写域、依赖、交付、验收和回滚；生产写动作需后续明确授权。
- 独立架构对抗复核已完成；已采纳生产启动前备份、巡检失效的独立观察、陈旧归档审批保护、跨发布资源不可变性、固定性能采样协议五项修订。


## 13. 实施检查点 — 2026-10-17 16:05

**历史状态更正（增补，原文保留）**：开头及第 11/12 节“尚未授权/仅方案”描述的是方案编写时点；其中实施授权状态【已作废，2026-10-17】，原因是用户随后明确要求“完整方案的所有实施”，并另行允许项目专用运行环境、验证后逐项恢复任务、单源小范围真实采集及指定 CloakBrowser。不是授权任意清理生产数据、变更账号、绕过验证码或放宽权限。范围仍是 T01–T13 全部，不以已完成批次替代。

| 任务 | 本检查点实际状态 | 下一验收 / 证据 |
|---|---|---|
| T01 | 受控 Waitress 与任务包装器已独立审核并合入；生产连续三次启动 healthz=200，最终仍服务于同一业务库 | implementation/T01-deployment/three-starts.json；注销/重启场景与长期运行仍未验收 |
| T02 | 专用 Python3.14、浏览器归属/reuse_only、前置检查已合入；BI登录与Cookie文件回读验证成功；2026-10-16 真实5条采样取得并在隔离库重复导入无重复行 | single-source-20261017-160203；采样非1873条全量且成本字段缺失，不宣称日覆盖完成；recovery候选独立审核有两P1，修复中，生产自动采集未恢复 |
| T03 | WAL一致性与多代留存已合入；4GB正式无裁剪备份及迁移前后隔离恢复校验完成，总527.08秒；正式任务包装器小库验证成功 | production-scale-recovery.json；DailyBackup 实测 Disabled→Ready→回滚Disabled→重新Ready，Limited不变；已开始真实备份，执行结果待确认，不能先写成功 |
| T04 | 7a9115b 修订候选独立复验通过，NULL/0/partial规则与ROI保留 | 等T07兼容资源发布后前后端同批合入；主工作区尚未应用此批 |
| T05 | 尚未实施 | 在T06修订后冻结覆盖/分类/对账契约；不猜商品分类 |
| T06 | c6b2b85 候选129测试/33子测通过，但独立审核发现claim前失租仍completed全0 | review/T06-review.md；需修复后重新审核，不认定通过 |
| T07 | 不可变资源版本候选在独立worktree实现与测试中 | 须证明旧标签延迟加载旧版本、新标签新版本、原子切换、回滚、缺失410；首次迁移需整页刷新 |
| T08 | 尚未实施 | 固定只读基准协议与性能/分页契约 |
| T09 | 尚未实施 | 四条运营路径、乱序/失败/键盘/200%缩放浏览器证据 |
| T10 | 专用依赖运行环境已建立，但统一门禁代码尚未实施 | 类型两错、smoke fixture、桌面依赖与最终Win/mac矩阵仍待修/验证 |
| T11 | 尚未实施 | 等对应行为批次稳定后纯拆分，不混改业务 |
| T12 | 尚未实施生产归档 | 先做审批manifest范围和事务内重验代码；生产apply仍须明确批准 |
| T13 | 持续增补证据；原WIP未reset/stash/主分支提交 | 发布说明、最终合并全量门禁、原WIP逐项保护审计仍未完成 |

### 当前续作索引
- ACTIVE_OBJECT：E:\www\tmall-dashboard 全方案及其已配置运行链路。
- LAST_CONFIRMED_RESULT：BI Cookie已保存且登录验证成功；5条真实单日采样与隔离导入已验证；DailyBackup唯一选定任务已恢复并正在实际运行。其他8任务XML在本次备份任务变更前后完全一致。
- NEXT_EXECUTABLE_ACTION：检查已运行的 TmallDashboard-DailyBackup（开始时间2026-10-17 16:03:15，父PowerShell PID44416、Python PID46648/19192），等待同一次执行结束，读取原始日志/退出码/备份manifest；不因等待超时重启任务。继续T02/T06 P1修订复审，T07完成后审核并与T04同批发布。
- INPUT_PATHS：本方案；implementation/T03/daily-backup-deployment/deployment.json；implementation/review/T02-recovery-review.md；implementation/review/T06-review.md；各writer冻结commit与四角色证据。
- ACCEPTANCE_EVENT：该次备份任务 LastTaskResult=0、数据库快照及manifest可校验；其他任务XML不变；代码候选必须独立反例转绿和最终主工作区验证后才记完成。

未指定事项仍保留为未指定：外部通知目标、异机备份位置、商品分类人工确认者、正式RPO/RTO与维护窗口。外部通知未配置不能声称已送达；主机/API/巡检同时停止的盲区不得伪称已覆盖。


### 实施增补 — 2026-10-17 16:26
- T04/T07：17 文件同批发布完成，healthz=200；HTML no-store、资源 immutable 且 SHA 与候选一致；DevServer 任务 XML 未改变。主项目定向回归 87 passed / 44 subtests / exit0（23.09秒），不是最终全量门禁。首次升级前已打开的旧页需整页刷新，未自动打开或导航浏览器。
- T06：失租提交边界修订 342a1c4 已独立复审通过并合入，主项目 132 passed / 33 subtests / exit0；随本次服务重启生效。
- T02：recovery 修订 eff9901 等待独立复审；外部采集器尚未改写。真实5条/总1873条仅验证链路，不代表完整日期/成本覆盖，不启用生产采集任务。
- T03：DailyBackup 仍为16:03:15开始的同一次执行，16:25观察 Running/267009；快照与sidecar已存在，但不提前认定任务成功。修正 run_daily_backup.ps1 的 UTF-8 BOM，Windows PowerShell5实际相同缺库输入：原版中文乱码exit1→新版中文可读exit1→隔离回滚乱码exit1；原拒绝行为不变，未重启正在执行的备份。
- T05 正在独立工作树实现覆盖/分类事务；T10 正在隔离工作树统一门禁。均尚未合入，不借用作者测试声明生产完成。
- NEXT_EXECUTABLE_ACTION：继续观察同一次DailyBackup并读最终日志/退出码；复审T02 eff9901；审核外部采集器原子发布设计；随后推进T05/T10，T08/T09/T11/T12仍待实施。全方案目标保持active。
- INPUT_PATHS：implementation/T04-T07-deployment/deployment-result.json、main-tests.stdout.txt；implementation/T06/main-integration/tests-final.stdout.txt；implementation/T03/ps5-encoding/VERIFICATION.txt；implementation/review/T02-recovery-review.md。
- ACCEPTANCE_EVENT：备份同次执行退出0且manifest验证；新候选独立反证与主项目回归通过。未指定通知目的地/异机备份/人工分类确认者保持未指定。


### 实施增补 — 2026-10-17 16:52
- T03：16:03:15 启动的同一次 DailyBackup 已完成，LastTaskResult=0、Ready，下次 10-18 03:00。日志16:28:07结束、耗时1492秒；备份 dashboard-daily-20261017-160316.db 为4,060,172,288字节、SHA256 ab9b3778062d3e8715b42533200ef73a1b96ed50ad0f80db2ecd4d850fe78651、96表、integrity ok；9任务XML复核不变。正式管理代数仅1/3，未声称三代/异机备份完成。
- T02：eff9901 recovery 独立复核通过并合入主目录，103 tests/34 subtests通过，尚未因本批重启服务，勿声称正在运行的服务已载入。原子发布 S2 e6589a5 独立攻击验证通过，仅批准作为 S3 前置；外部 main/retry 集成尚未完成，生产采集任务保持未启用。
- T02 最新用户授权已执行：新建个人视窗“采集专用1017”(981956)，只配置 gmv/netGmv/visitor/netHpCost/saleCost/profit/tghfZd。相同日期2026-10-16、店3828498662、page1/size5：原视窗成本两列各0/5→专用视窗各5/5非NULL→恢复原默认935934后各0/5；三次总数均1916（历史1873仅历史样本，禁止硬编码）。原有8视窗完整JSON逐项不变，新增1；无业务库写入、无浏览器打开/导航。journal状态RESTORED；首次只读TLS EOF保留exit1，修正为只读有限重试后exit0，变更接口不盲重放。
- T05：6623a6a 语义独立复核PASS，原3反例转绿、44 tests/17 subtests通过；真实完整context单次29.165秒构成部署HOLD，尚未合入。T08正在优化并要求相对原基线正式验收，不能以回归后的29秒放宽门槛。
- T10：9eb5a24作者隔离fast通过，但独立发现继承PYTEST_ADDOPTS可隐藏必跑用例的P1，暂不放行；revision-v2修复与复审进行中，不以作者green代替最终门禁。
- ACTIVE_OBJECT：E:\www\tmall-dashboard 全部T01–T13，目标仍active，范围未收缩。
- LAST_CONFIRMED_RESULT：真实备份成功；BI专用视窗成本字段可读且原选择恢复、旧视窗未变；T05语义通过但性能阻断；T10独立P1修复中。
- NEXT_EXECUTABLE_ACTION：完成T10 revision-v2独立复核；按S2独立PASS推进S3设计/集成，同时T08保持真实质量语义优化与基准验收。采集仍需全分页一致性证明、native收据/重试接通和受控验收，不凭5条样本恢复计划任务。
- INPUT_PATHS：implementation/T03/daily-backup-deployment/actual-run-summary.json；implementation/T02-runtime/collector-safety/dedicated-view/result.json与四角色；implementation/review/t02-s2-independent/REPORT.md；implementation/review/T05-review.md；implementation/review/T10-review.md。
- ACCEPTANCE_EVENT：独立反例、完整主目录回归与各批次真实验收满足后逐项发布；T09/T11/T12与最终浏览器/CI验收仍未完成。外部通知目标/异机备份/RPO-RTO/分类人工确认者保持未指定；无生产purge授权。


### 实施增补 — 2026-10-17 本轮真实验收
- 最新授权已执行：个人视窗981956“采集专用1017”保留，用户原选择935934已恢复；原8视窗未改未删。相同5条输入成本字段BASELINE各0/5、MODIFIED各5/5、ROLLBACK各0/5，均exit0。后续单次响应取得1916行/1916唯一商品、1汇总行，净货品成本与销售费用1916行均非NULL；访客1852非零、40真实零、24原值“--”。仅人口范围完整，不宣称所有35映射字段齐全或访客数完整，不以--充0。无业务库写入、无自动打开或导航BI；完整probe后9视窗逐项不变且原选择恢复。
- T10 a2b340a独立v2复审PASS并按精确preimage合入25文件；主目录1158 tests、196 subtests、1个浏览器节点明确移出fast，静态与类型门禁通过。缺少的Rollup Windows native依赖按lock精确版本/SRI补齐、lock未改；desktop19 tests及build通过。首个真实browser-pytest失败OWNED_BROWSER_EXITED，后续integration/release尚未跑；不得宣称全门禁通过。
- T10浏览器诊断：仓库Chromium1187继承Low Mandatory Level，原样启动crashpad 0xffff7001；改用BASEPY或恢复真实APPDATA均未解决。相同文件逐个SHA验证复制到已授权专用runtime根后可启动并产生DevToolsActivePort，但stderr仍有sandbox访问错误，尚不能声称renderer正常。未改ACL、未禁用sandbox、未使用用户Cloak；v3受控路径与真实renderer验证正在执行。5000/9223前后进程分别39492/29528一致。
- T08 A9708b702独立33反例PASS、原始旧/新/回滚验证已记录；并未合入或宣称性能达标。已追加批准context overview/full显式质量等级合同，不将未计算血缘审计伪装成完整。B/C进行中；原full审计1.5秒目标未达到的事实保留，正式业务context基准尚待验收。
- T02 S3-SR独立single_response_v1协议、main/retry原生凭证集成在隔离worktree实施；S3-AV的访客--可用性仍需字段/API合同验证，生产采集任务未恢复。外部原始collector保持未改。
- T12真实旧实现负例在临时库确认：preview1后改旧行并新插1行，未批准apply删除2行；不是生产操作。新方案设计两阶段精确manifest安全事务与归档读穿透，未批准生产purge，当前暂停设计写作优先T10 v3。
- ACTIVE_OBJECT：E:\www\tmall-dashboard 完整T01–T13，goal仍active，未收缩范围。
- LAST_CONFIRMED_RESULT：BI专用视窗创建/原选择恢复及1916行范围校验；T10主目录非浏览器门禁通过但真实浏览器启动失败；T08 A独立通过、B/C继续。
- NEXT_EXECUTABLE_ACTION：复核T10专用浏览器renderer实测与v3，修正后从browser-pytest恢复integration/release；独立审核S3-SR候选与T08 B/C，继续剩余T09/T11/T12。
- INPUT_PATHS：implementation/T02-runtime/collector-safety/dedicated-view四角色及single-response-probe/result.json；implementation/T10/main-integration/resume-release/commands.json、chrome-diag-dedicated.json；implementation/review/T08-A/REPORT.md；implementation/T08/QUALITY-LOADING-ARCHITECTURE.md。
- ACCEPTANCE_EVENT：各冻结候选独立验证后主目录真实集成/发布门禁通过；逐项完成全T01–T13，不以准备、单次备份或浏览器端口启动替代完整验收。


### 实施增补 — 2026-10-17 当前验证与用户备份答复
- 用户明确“没有异机备份”：近期继续本机多代及恢复验证；异机容灾未配置、未完成，整机/同盘故障风险保留。不重复索要共享路径，不将本机备份称异机容灾。
- T03第二次实际DailyBackup：17:19:48手动启动既有Limited任务，17:24:18报System.OutOfMemoryException，LastTaskResult=1/Ready。dashboard-daily-20261017-171950.db为0字节，无有效manifest，不计入代数；未重试、未删除失败证据。首份16:03:16有效备份仍保留，管理有效代数仍1/3，不等于三天自动调度验收。首次资源检查可用物理约2GB、提交约548MB，稍后恢复至物理约2.56GB/提交约1.87GB；这些是检查时快照，不能据此断言OOM唯一根因。未关闭用户程序、未扩大页文件或改变任务配置。
- T10 v3在真实pinned库下发现PWDEBUG/npm别名及下载镜像环境注入仍生效，独立FAIL保留；v4 73cefeb修复后实际旧1→新0→回滚1→重应用0，独立PASS并精确合入6文件。专用Chromium复制SHA一致、真实HTTP200/DOM nonce/JS42，未更改ACL/禁用sandbox/使用用户Cloak。
- T10主目录续验：changed contracts、Node browser contract及browser-pytest通过；core-pages在lifecycle卡片超时exit1，其余integration/release未执行。真实fixture仅daily8天而月表空，独立确认原因；两文件最小修复seed_database monthly_data从这8天真实聚合（1600/800/80），保留complete_months=0、data_accumulating、两项能力false，未篡改生产页面或弱化断言。相同2测试BASELINE 2failed/1→MODIFIED 2passed/0→ROLLBACK 2failed/1→REAPPLIED 2passed/0，原始文件回滚hash一致。额外外店及范围外月份污染反例独立PASS，2文件已按精确preimage合入；资源紧张未重跑core-pages，不宣称全门禁绿。
- T08 B 9ef305的unknown scope曾被NULL==NULL合并并导出，独立FAIL保留。2b66fd6修复5文件，主控重用原实际前端反例及后端scope反例：BASELINE后端/前端1/1→MOD0/0→真实ROLLBACK1/1→REAPPLY0/0；6个已知scope篡改均409且不启动昂贵计算。B完整业务JSON前后相等，独立PASS，T05/A/B尚未合入，不宣称P95达标。C继续；仅批准共享表分页最小接管，已有products本地排序语义不得破坏。
- T02 S3-SR初版b2e44独立FAIL：提交后stdout错误被误记质量失败、run B可借run A首次native_context。修订0ef68d0冻结，作者147 tests/123subtests通过；独立复验进行中，不据作者green部署。AV仍为精确设计，真实1916行中24个访客--继续未知不充0，完整35字段尚未证明，采集任务未恢复。
- T12新隔离worktree opt-retention-safe/分支codex/opt-retention-safe已就位，T03四个前置文件native SHA匹配；该树缺S3 native服务，当前不能声称A14 verifier兼容已验收。禁止生产purge，等待可验证完整基线。T09/T11和最终Win/mac CI仍未完成。
- ACTIVE_OBJECT：E:\www\tmall-dashboard 全T01–T13，范围不缩减，目标active。
- LAST_CONFIRMED_RESULT：T10v4与fixture两文件已精准合入；B scope修复独立PASS；第二代实际备份OOM失败且资源不足，未重试。
- NEXT_EXECUTABLE_ACTION：先复核资源余量及SR v2独立报告，资源足够后从失败core-pages续跑真实integration/release（新日志、复用既有fast证明）；继续C/AV/T12，不并发启动备份与重型性能测试。保持业务库和用户BI原状。
- INPUT_PATHS：implementation/T03/daily-backup-deployment/generation-02/actual-result.json；implementation/T10/main-integration-v4/integration-release/commands.json；implementation/T10/fixture-lifecycle/main-integration/manifest.json及四角色；implementation/review/T10-fixture/REPORT.md；implementation/review/T08-B-scope-repair/REPORT.md；implementation/T02-runtime/collector-safety/S3-SR/revision-v2。
- ACCEPTANCE_EVENT：实际同输入三态、独立复验及主目录集成/发布门禁都满足后逐项放行，全部T01–T13尚未完成。异机容灾按用户答复记未具备；不能把已知限制改为完成。


### 实施增补 — 2026-10-17 真实门禁续验及无异机备份边界
- 用户最新明确“没有异机备份”：本机多代与恢复演练继续，异机备份未配置、未完成；整机/同盘损坏风险保留。不会再索要共享目录，也不将本机备份称为异机容灾。当前已验证有效管理备份仍1/3；第二次DailyBackup OOM失败/0字节的原始证据保留，未重试或删除。
- 主目录四项最小T10修复已独立PASS后逐项按原始SHA精确合入：api/data_api.py的_reject_legacy_shop_scope将weekly/monthly交给既有共享作用域校验（已知主店可用，未知店仍422）；gate_fixture.py补采集器真实空sycm表DDL；app._latest_release显式关闭抛出的HTTPError流；gate_fixture.py补第二个纯catalog商品以执行既有批量复制断言。相关测试同步，无生产数据库写入/服务重启/用户BI操作。各候选原生四角色、真实回滚和失败尝试均保留。
- 批量复制fixture四角色在T10/fixture-batch-copy：同输入作者测试BASELINE exit1（两测试失败）→MODIFIED exit0（两测试通过）→实际ROLLBACK exit1→REAPPLIED exit0；独审真实API目录1/2/1行，全部daily/monthly/sycm tuple三态完全相同，计数8/1/0、销量1600，商品002没有日/月事实。补丁原生重建精确、回滚SHA复原。不是给生产制造销量/完整月份。
- 独立报告：T10-scope-period REPORT SHA8104af1ced5ec44534a1539cfe4027f31dc8ecfa7a71e35f9d1ab1e3c68b9268；T10-small-followups SHAab792ef638fa377d5f1d95584e1259e34b6aded15c1352e6b05eb61d0fdef6ff；T10-fixture-batch SHA1fd49288bca45542e42ea4d755d07b8ca6b478e0c0a01a1d0d7774745b05960c。
- 主目录resume-followups：82 tests/77subtests通过，browser-pytest与core-pages通过，PRD首次在两行批量复制前置失败。补第二catalog行后resume-batch-copy：82 tests/77subtests再次通过（20.19s）、main-browser-contract通过、core-pages36组合再次通过；PRD越过批量复制继续到229行selectOption而失败exit1。实际data-date-preset是隐藏div，现役日期组件是按钮/新picker，旧测试select/calendar/trigger契约已过时。没有删除断言/强制隐藏元素点击/报全绿。正在独立定位可见UI与既定行为的最小迁移边界；后续capability/交互/对比度/发布门禁尚未执行。服务stderr该轮为空；专用浏览器31304正常退出，隔离服务所有者19748。原始失败日志保留在T10/main-integration-v4/resume-batch-copy。
- S3-SR修订0ef68d0独立PASS：旧提交后stdout错误及跨run借用context反例转绿；报告SHAfb1ee104accab22767a5c8a3e83d0673b12cdf0c96925396362d571510b14225。尚未合入部署。AV1精确方案已批准（availability_json两列、持久producer证明、NA与0分离、同事务预登记）；作者轻量88tests/121subtests通过，仍待完整四角色与独立复验。真实1916行的24个访客--不可充0；AV2/AV3和完整35字段覆盖仍未验收，任务未恢复。
- T08-C f65b9bc独立PASS，报告SHAaa33814728b407ab2094fd955acc72b2258b37e540674f3803b3cc83ef7a4bd5：同输入后端/前端1/1→0/0→回滚1/1→重建0/0；跨页全筛选KPI/完整CSV/真实0与NULL/WAL并发generation隔离已验。T05/A/B/C仍未合入；正式P95性能未验。只读benchmark harness505ae9d冻结，11tests/5subtests只是合成测试，未执行正式4GB采样，不能当性能达标。
- T09四路径任务卡37601c42ff57402bb5a4331ed3c32200d98811ef26c4300ca9abdf3c356639b3已读并批准限定五个现有JS和两新增测试文件；仅轻量实现/fixture，重点98%假覆盖、过期请求、跨周期保存草稿、批量采集HTTP错误不得报成功。无真实分类/采集触发；T11未完成。
- T12独立树A实现进行中，27个临时库/路径/类型测试只是阶段结果。S3依赖原生预检失败保留；另行三方组合10文件无冲突仅外部副本，尚未测试/合入，不能声称A14兼容。生产purge无授权，未执行。最终Windows/macOS CI仍未跑。
- ACTIVE_OBJECT：E:\www\tmall-dashboard 全T01–T13；目标active，范围未缩减。
- LAST_CONFIRMED_RESULT：四项T10最小修复独立PASS且主目录精确合入；82/77合同及36页面组合再次通过；PRD发现旧日期控件契约失败。无异机备份已归档；首代有效、第二代失败保留。
- NEXT_EXECUTABLE_ACTION：从browser-prd日期可见交互契约差异继续最小修复与三态复验，再续跑未执行门禁；并行推进轻量AV1/T09/T12，正式benchmark与备份串行、不竞争资源。不操作用户BI、不凭局部门禁恢复采集任务。
- INPUT_PATHS：implementation/T10/main-integration-v4/resume-batch-copy/commands.json及stderr；implementation/T10/fixture-batch-copy四角色及main-integration/manifest.json；implementation/review/T10-fixture-batch/REPORT.md；implementation/T09/T09-task-cards.md；implementation/T02-runtime/collector-safety/S3-AV/PARENT_APPROVAL.json。
- ACCEPTANCE_EVENT：实际同输入三态、独立复验、完整主目录集成与各批次真实验收逐项满足；目前全T01–T13未完成。无异机备份是用户确认的现实限制，不伪造完成。


### 实施增补 — 2026-10-17 并行实施、日期门禁与真实性能 smoke
- 完整T01–T13仍在实施，不把子体启动、局部green或方案落盘算完成。主控复用三个隔离子体，分别承担T09/AV独审、T12安全归档、T10日期/菜单与AV2消费者设计；根保留合入权，重型浏览器/性能/备份串行。用户没有异机备份的事实保留，不再重复询问；有效管理备份仍1/3，第二次OOM失败未重试。
- T10日期实际缺陷已修复并独立验证：系统日期锚点不再被API最新数据日覆盖；四个自然周期在可见控件可选；自定义草稿取消/Esc不提交，preset关闭旧picker。6文件精确preimage合入，root独审报告dc30f7eb40b562aa925077c96d067d2c4146a0c3738a44e02b5671abed95dadc；同输入BASELINE1/MODIFIED0/ROLLBACK1/REAPPLIED0。179tests/77subtests通过，后续不把计数与旧套件相加。
- 日期smoke旧横向24px断言不能接受合法视口夹紧。v1候选独审拒绝offscreen/oversize两误放行，原FAIL保留；revision-v2加入有限数字、可见锚点、完整视口/包含关系、精确8px夹紧，17独立正反控通过，同输入1/0/1/0，1文件精确合入。报告67d4ec2ac724fbdc26710e4a308fed3d67530a45ac4a5311e1e126ac99631b27末尾v2 PASS，不覆盖开头v1 FAIL。
- 主目录resume-date-anchor-v2已真实终结exit1：4静态门禁、日期runtime、browser-pytest、core-pages、browser-prd和browser-capability均exit0；core-interactions唯一报告overview/390x844 trend menu input在视口外点击超时。后续contrast/popover/date/release未跑。定位到overview-live hidden切换+absolute/right0/width250在手机header换行可能左越界；这是待真实几何确认原因，未force点击或删断言。独立子体正在隔离fixture/browser只读取证，未接用户9223/5000。
- AV1初版182fe9独审发现BI访客NA+独立manual100/BI买家2未保持原mixed-source转化0.02，实际错误NULL，FAIL报告1bd3ffa45489686f8e87940df14263325ece39c97677f0a73b1c91a12404a6eb保留。作者58aef0b1修订shared effective_derivations，原反例作者四态1/0/1/0，当前独立复验进行中；尚未合入/部署。AV2精确消费者任务卡已保存，A/B/C仍未实施；AV3未接线，外部collector和计划任务未改。
- T09 da04独审发现迟到idle覆盖trigger accepted导致重复采集；74e14cc两文件M4修订作者与独审原完整IIFE反例转绿。但独审新增own run断网期间完成且later run成为latest时永久锁定：121次刷新仍无own detail查询，故不能放行。独审终态/跨源/网络小fixture继续，作者待精确修订；原失败不覆盖。实际页面/键盘200%验收仍未完成。
- T08 D harness755a1bf修订经独立Windows真实子进程deny-write及精确回滚四态通过，允许零WAL但持有输入/sidecar/SHM强制锁并拒绝非空WAL或身份变化。真实4GB prepare此次成功；第一次run默认GBK读UTF8 SPEC报UnicodeDecodeError exit1，保留driver日志。仅设置父及worker PYTHONUTF8=1后原冻结spec重试，session8470已终结exit0，24组（4请求×2版本×3阶段）56计时样本均零错，预热另计。before/after快照SHA ab9b3778062d3e8715b42533200ef73a1b96ed50ad0f80db2ecd4d850fe78651一致。formal=false、所有正式gates仍false，不宣称性能验收。
- smoke context候选单次cold1460.2659/warm1843.9452ms，5并发样本P95 6232.4042ms；同协议对照1772.6471/2147.1561/8046.036ms。样本太少不作最终P95，且提示尚无充分30%改善证据。真实冻结源为ef28/f65，不用当前HEAD替代，读only业务快照无迁移/写入。正式30/30/100、SQL profile、浏览器端耗时及默认编码可移植性仍待验。
- T12 PARTIAL A候选9文件冻结5bb8dd08692517a140e3bc4838fc0b2998b181df19e062d4675fcdcecd3d113b；真实旧预览1后修改原行/插新行无批准删除2行exit1→候选APPROVAL_REQUIRED保留2行exit0→实际rollback再次删2行exit1→重施保留2行exit0。5个小步测试通过；上次12failed/47passed旧证据保留，未全量复跑。A14/native依赖、合法staging迁出正控和B archive-aware reader未完成，不部署、不生产purge。
- ACTIVE_OBJECT：E:/www/tmall-dashboard 全T01–T13，目标active，不缩减范围。
- LAST_CONFIRMED_RESULT：日期与锚定最小修复已合入，多项真实浏览器门禁通过但手机菜单交互失败；只读4GB性能smoke执行完成、输入哈希不变；T09新恢复性问题及AV1独审继续。
- NEXT_EXECUTABLE_ACTION：先由runtime子体完成菜单真实几何探针并释放浏览器窗口，再按精确任务卡小改/三态/独审；safe子体完成AV1独审后修T09 own-run恢复；plan子体冻结T09复审并继续T12准确依赖。正式benchmark和备份不与浏览器重型任务竞争。
- INPUT_PATHS：implementation/T10/main-integration-v4/resume-date-anchor-v2；implementation/T08/bench/root-smoke-v2-20261017-181251/SPEC.json及RESULT.json；implementation/review/AV1-root；implementation/T09/M4-state-fence；implementation/T12/A-candidate/HANDOFF.md；implementation/T02-runtime/collector-safety/S3-AV/AV2-design/TASK_CARDS.md。
- ACCEPTANCE_EVENT：各候选独立真实旧新回滚反证、主目录合入后完整门禁及各批次真实验收全部满足；现仍不满足。不得把异机容灾、采集自动恢复、正式性能、最终Windows/macOS CI标为完成。


### 实施增补 — 2026-10-17 正式性能运行与最新独审
- 前一smoke已完成：RESULT.json SHA557f948328498c72c5779829a358c1840dfd58ae532f36339956d4dc756e2bd0，24组56已发计时样本零错误、formal=false、正式通过门槛0；warmup另计，输入SHA不变。主控随后新建独立正式目录（指针review/T08-D-harness/active-formal-v2-path.txt），固定ef28/f65、同4请求、cold30/warm30/concurrent100×5线程、父/worker PYTHONUTF8=1。exec session81337已开始，最近实际poll仍live；18:30:06 partial记录212批，推进至context-business cold，尚无最终RESULT.json/终态，不提前判PASS/FAIL。后续必须继续同句柄，不因等待超时重启。
- D默认编码修订997ba066另立p2-utf8，不改正式正在执行的755脚本或SPEC：6处read_text明确UTF8。runtime独审在真正cp936/PYTHONUTF8=0/-Xutf8=0执行9例，原编码失败→新通过→实际rollback失败→重施通过，AST除encoding之外等价，报告review/T08-D-utf8/REPORT.md SHA640cb8cd77d07382b0a4513f093dab75fd6c5ddbade5d7c8fd07e5a8587add0f。它不证明本轮正式性能默认环境通过，正式仍显式UTF8。
- 手机菜单真实几何已取证：390触发器right189.25、menu left -60.75/width250、首input完全负坐标，普通click超时；桌面click成功，但两端Esc都不关闭。主控已看实际390截图确认裁切。探针owned service4672/browser51576均实查退出，未接用户BI。plan writer仅overview-live菜单生命周期+components.css限定样式+新Node测试冻结manifest be327196fd65893d20b4a7d92ffea46ebd0ccf36888e152b40be4574751b460a；复用现役popover原语保留同节点/监听，真实Node三态1/0/1/0，main未改。runtime独审准备320/390/1366/短屏真实browser，必须等正式性能释放窗口；原截图存在页面等待加载，不据此称整页数据正常，新探针要等待相关API/有效fixture日期。
- T09修订7e30c7d（M4-detail-recovery）独立状态机PASS：现役/api/collect/runs/<id>真实持久详情只接受同run/source终态解除保护，不能foreign或超时自动解锁。plan独立完整IIFE34项含7终态、错id/source/null、404/403/500/offline恢复、迟到详情与并发刷新通过；真旧74e 19恢复失败exit1→新0→实际rollback精确2native SHA→旧1→重施0。报告review/T09/DETAIL-REVIEW.md SHA22dd74dd9b89d9eb110b9fd5683b8ea5adb9b369bd1de1731a6d755281ce0819。原oracle同时own succeeded却要求foreign负控锁定的矛盾已独立拆分说明，旧证据保留。完整T09浏览器/键盘/缩放/录屏未验，未主目录合入/真实采集。
- AV1 v2独审原两反例修好但新增numeric更新后fact=.02/resolver=.2；v3 c3a521修后原19控通过，却新增缺直接率AV链仍fact有值/resolver missing/无lineage。两者为已存在的AV一致性缺口，不误称本次回归。纯legacy无AV同类继承缺口明确非本批阻断且保持旧行为，不静默扩域。v4 ee7414d8e5d3e9afa3aa66dcbc6dfd61790bb359作者已冻3文件，manifest674bf2280ea3f89d9296d7508663102f52a2585fb803f5496f7ef720dc8f6fa7，作者原19+新8和52tests/40subtests、实际1/0/1/0已过，当前safe独审待完成。新增真实AV派生provenance/lineage、零分子0、零分母NULL且不伪造reported观测；source field_complete只代表源字段完整，不能与所有派生一致性混淆。AV2-A尚未开写、AV3未接通、生产任务未恢复。
- T12发现helper要求不存在的parent_run_id（真实已审schema用requested_by='retry:<id>'），以及把artifact.path改到retention-archives会违反现役read_artifact可信根。这些为当前A未完成缺口，原PARTIAL A冻结保留。主控已批准仅5文件隔离composition运行闭包（db_migrations/publisher/completion/collector_run/retry），不盲合10文件、不修改main；helper按同shop/source真实requested_by failclosed，不加虚构列。artifact仅复制+catalog+SHA/readback，保留原path/原文件，不扩大读取根、不称释放空间。plan继续真实B staging reader及两条历史迁出读回/A14 native receipt和retry_diff不变验证。无生产purge授权。
- 主目录T05→T08-C只读preimage预检：6层26文件链条无断点，24文件原像可匹配；app.py/tests/test_category_mode.py因当前主目录其他修订不匹配，需要精确合并保留。报告review/T08-main-preflight/preflight-182143.json，不是已合入、不覆盖WIP。T09 overview后续须与菜单局部合并，不能整文件覆盖。
- ACTIVE_OBJECT：E:/www/tmall-dashboard 全T01–T13；目标active，不缩小。
- LAST_CONFIRMED_RESULT：真实smoke24组零错且hash不变；正式benchmark81337正在context cold；T09详情恢复34独立控PASS；手机越界真实复现/候选待browser；AV1v4待独审。
- NEXT_EXECUTABLE_ACTION：继续poll同一81337直到终态并核对全部样本/门槛/输入hash；结束后先分配runtime菜单真实browser独占窗口。safe继续AV1v4独审与只读context profiling脚本准备（真正4GBprofile等另一个串行窗口）；plan继续已批准T12。T09/T05/T08最终合入需预检合并冲突、独审及实际门禁，不因子体完成自动上线。
- INPUT_PATHS：implementation/review/T08-D-harness/active-formal-v2-path.txt；implementation/T08/bench/root-smoke-v2-20261017-181251/RESULT.json；implementation/review/T09/DETAIL-REVIEW.md；implementation/T10/overview-trend-menu/HANDOFF.md；implementation/T02-runtime/collector-safety/S3-AV/AV1/revision-v4；implementation/T12/DEPENDENCY-CLOSURE-TASKCARD.md；implementation/T08/CONTEXT-PROFILING-NEXT.md。
- ACCEPTANCE_EVENT：所有T01–T13真实独审与主目录完整门禁、正式性能及备份/采集运行验收完成；目前仍未满足。无异机备份为用户确认边界，管理有效备份仍1/3。GraphFlow仅gf_read/gf_edit/gf_exec/gf_macro可用，无context/plan/index工具；本轮使用定向gf_read，未虚称刷新索引。


### 实施增补 — 2026-10-17 18:57 已合入菜单、AV2-A独审与主机资源门槛
- 本轮状态核对不是全方案完成。全T01–T13目标继续，原WIP不重置、不覆盖、不提交。用户确认无异机备份的限制仍保留，生产采集未恢复、生产purge未获精确批准；未打开/导航用户BI、未重启5000生产服务。
- 正式T08 benchmark81337已terminal exit0，不再误记运行中：1280计时样本+80预热、24组、零请求错误，输入4GB snapshot SHA ab9b3778062d3e8715b42533200ef73a1b96ed50ad0f80db2ecd4d850fe78651及sidecar身份不变。root raw-journal审计ROOT-AUDIT.json独立重算4项FAIL：推广并发P95 1959.3528ms（参考1634.9416，反而慢19.84%）；context cold1852.4505/warm1902.3608/concurrent5865.313ms，改善12.17%/12.67%/27.99%，未达1500ms或30%门槛。零错不等于性能通过。
- root只读单次context profile38536已terminal exit0，原SPEC/f65源/强锁保持，HTTP200/quality overview，instrumented1677.5055ms，不能当正式P95。实际market535.72ms、products236.42、quality262.41，嵌套不可相加。profile hash eb33与formal candidate cold0真实一致；正式cold候选12种hash/参考11种，warm/并发各单hash。小fixture证实旧新都存在并列榜单成员和同长词根grade不确定性；未保留大库响应体，不能声称全部hash差异仅排序造成。已批准单独H0 tie合同，safe冻结051a4fc（三文件），待plan独审；没有把固定hashseed当修复。P1推广外部profile仅初稿未自测、未跑4GB。
- 菜单候选be327196独立真实browser四尺寸36/36、旧/新/回滚/重施1/0/1/0通过；root重新检查native preimages、实际Node三态/回滚后精确合入overview-live.js/components.css/新test三个文件。main-integration manifest保留原字节。不把menu候选中的早期browser=PENDING字段当最终事实，独审REPORT c7bb1e3b为最新证据。
- 第一次resume-trend-menu因shell.css原像变化立即exit1，未擅自覆盖。实际是date-contract尾部另增24行desktop macOS样式，非本组作者，保存observed-concurrent-shell原样副本/差异/新SHA d7ed91b3f5d27685f3a332b283b983a3bcd6e4a481f0e7e1513439cafa5f51e5，再以当前源重验。resume-trend-menu-preserved-wip session52683 terminal exit1：四静态门禁、Node/date、syntax、browser-pytest/core-pages/PRD/capability/core-interactions均0；旧手机菜单失败已真实消失。随后ui-contrast在启动前被安全guard拒绝旧--no-sandbox，不能说实际色彩对比度已经测过。
- root仅替换audit_ui_contrast.cjs289/338两个caller option为headless:true，保持gate_browser本身严格sandbox/pinned/禁止CDP及其他全部字节。独立完整VM三模式、实际gate9反例、故意差对比度仍红、1/0/实际rollback1/reapply0通过（REPORT SHA48b7140d）。两调用修复已精确合入；新的resume-contrast-launcher在browser-pytest得到Chrome DLL 0x5AF页面文件太小/exit7，非业务失败。owned服务22200、browser26032均退出，fixture删除。此轮以后contrast/popover/date/release仍未完成。
- 主机实际commit52.25/53.44GB=97%；用户说已关闭部分软件后复查仍98%、余量约0.6–0.7GB，后来约1.7GB。物理可用内存不等于commit余量。无本任务残留gate浏览器可清理（第一次进程筛选把当前pwsh自己的命令误计1，识别后不据此杀进程）；有不属于本任务账本的其他验证服务/进程，未关闭、不改分页文件/安全设置。重型浏览器/4GB串行门禁等待足够资源；轻量SQLite按root→runtime顺序执行，不把内存失败标PASS。
- AV1v4 ee7414d独审PASS。AV2-A初版1d14b root真实反例：观测10不变，fact+lineage999却available999/known，FAIL。v2 ba22d5修数值后原3控过，但root新12形状控6例AttributeError，保留失败。v3 d103732仅原service/test两文件显式形状校验，root独审实际3原数值控+12顶层形状控+9嵌套形状控全过，坏行unknown/null同时另一健康商品7；真实baseline1→modified0→ROLLBACK.sh0且native SHA恢复→rollback1→reapply0。root再次执行两测试文件78passed/104subtests，不能与作者46/66重复相加。报告review/AV2-A-root/v3/REPORT.md SHA20a916093ce761bc6395b075b565d414606e9bf445f535adf6da7657700dc81d。仅共享投影helper通过，B/C消费者和AV3生产链仍未完成/未放行。
- T09状态机7e30独审34控PASS，但真实browser runner c762预审发现两P1：PWDEBUG/npm别名继承会启inspector；setDates操作已隐藏旧日期input；另goals barrier未验证目标DOM。plan只读/真实pinned模块与Node反证，未启动浏览器；safe正按现役visible picker与环境边界修原4file域，原5页面不抢写。不能把preflight2/0/2/0当四运营路径完成。
- T12 A+B冻结85102f8，作者74定向+9旧回归+2subtests，真实旧无批准删2→新阻断留2、旧staging读回0→新读回2，两个1/0/1/0，原artifact路径和文件保留copy+catalog。5文件native闭包仅隔离overlay，不能整文件覆盖main/S3。已派runtime独立攻击digest/TOCTOU/跨店source/reader/坏archive/receipt/retry/canary；尚未独审/合入/生产purge。
- ACTIVE_OBJECT：E:/www/tmall-dashboard 完整T01–T13。
- LAST_CONFIRMED_RESULT：菜单合入后原core-interactions实际通过；对比度caller安全修复独审并合入；AV2-A v3独审通过；正式性能4项FAIL；资源不足阻断最新真实browser启动。
- NEXT_EXECUTABLE_ACTION：runtime串行T12小SQLite独审；safe修T09预审P1；plan先静态H0审核。复查commit有足够余量后从原未完成ui-contrast及后续popover/date/release继续真实门禁，保留全部原失败；AV2-B接入前需f65后台消费者精确基线组合，不盲合。
- INPUT_PATHS：implementation/T10/main-integration-v4/resume-trend-menu-preserved-wip；implementation/T10/contrast-launcher/main-integration；implementation/T10/main-integration-v4/resume-contrast-launcher；implementation/review/AV2-A-root/v3；implementation/T08/bench/root-formal-v2-20261017-181956；implementation/T08/context-profile/root-real-20261017-184149；implementation/T08/H0-ties；implementation/review/T09-browser-preflight；implementation/T12/AB-candidate。
- ACCEPTANCE_EVENT：所有T01–T13独审、最终主目录完整门禁及真实采集/备份/性能/运营验收满足；目前未达到，目标active。GraphFlow只用实际可用gf_read，无context/plan/index可用，不虚称刷新索引。


### 实施增补 — 2026-10-17 23:30 内存复查与剩余浏览器门禁执行结果
- 用户关闭部分软件后，实际内存提交占用复查为61%，物理可用12902MB；未修改页面文件/系统设置、未关闭用户BI。旧94131句柄失效且实际进程/端口消失，保留 interruption NOTPASS 记录后才重启剩余步骤。
- 新99443已terminal exit1：四静态/Node/date/syntax通过；真实对比度交互态109组合需修0且stdout无页面ERROR，浏览器正常关闭。popover、date-picker、production-preflight、production-smoke均exit0。release-audit唯一blocker dirty_worktree（134 changed/46 untracked/0 deleted），临时数据库integrity ok，无已跟踪敏感artifact。不得靠清理/提交存量WIP或放松strict让门禁变绿。此处smoke作用于隔离fixture，不是生产链验收。
- owned服务32332、browser17072、node29720及5800监听均不存在；临时fixture已删除。source-before逐路径复查结果见T10/main-integration-v4/resume-remaining-contrast-recovery/terminal-audit.json；独立新输入/新文件不能被此已知路径复查覆盖。未把发布失败算全门禁通过。
- 独立Node VM另证实contrast脚本8种执行异常会吞掉后exit0，有限动作超时缺失，是真实门禁缺陷；不是本次109探针实际发生错误。原REPORT-TASK-CARD SHA1fe12efdc20d19f079ece7fa75f2e1091b45784dd1eb57598fbd63f6fccb9f05；已分配plan隔离候选修复，不改main/阈值/20页/安全browser约束。
- T09 P2 5eac45 独审原18控+新增9金额边界控PASS，实际旧1/新0/可执行rollback1/重施0，报告SHAa4f68e8d5516c8133c8bddabe0fac332de756be5ee329e8fcbf797473d6808b7；仅prebrowser，真实四运营路径/200%/媒体验收尚未完成。
- T12原AB独审明确FAIL：metadata []/null/数字/字符串触发真实API500，非503。作者两文件修订07e4f16b已冻结（manifest6461797c2491ec3fca87df5f80e1fca353abdbad980f4a693664e09e950abe13），作者74测试、27shape与真实500→503→500→503；runtime正在独立复审，未合入或生产purge。
- H0并列稳定性051a独审PASS：16 IDs/5seeds/4态，untied payload与阈值保持，REPORT SHA2fe2d711639553c45b2a988d4e5b03c9610e3208a6ff85f09710eb03310b80ca。不能算性能通过；原T08四项性能FAIL仍未解决。P1推广诊断88fc1d9已小fixture自测，实际4GB诊断未跑；H1/H2新增外部诊断08416d仅静态落盘未自测。
- AV2-B1依赖卡已列六消费者和八未合依赖，只有设计；AV2-A虽独审PASS，B/C/AV3真实采集闭环仍未完成。生产采集任务尚未恢复、有效本机备份1/3，无异机备份条件仍保留。
- ACTIVE_OBJECT：E:/www/tmall-dashboard 完整T01–T13。
- LAST_CONFIRMED_RESULT：内存改善且真实剩余浏览器检查运行通过；release因dirty_worktree阻断，非内存故障；独立测试发现contrast执行异常假绿需修。
- NEXT_EXECUTABLE_ACTION：runtime复审T12新两文件；plan隔离修contrast假绿；safe待轻Python窗口自测H1/H2。root在轻测试完成后串行执行既有P1只读推广诊断，再分配真实T09浏览器验收；不得重启BI/恢复未验收任务。
- INPUT_PATHS：implementation/T10/main-integration-v4/resume-remaining-contrast-recovery；implementation/review/T10-contrast-exception；implementation/T12/metadata-shape-v2；implementation/review/T09-browser-preflight/revision-independent/p2-exact-goals；implementation/T08/promotion-profile；implementation/T08/context-profile/h1-h2。
- ACCEPTANCE_EVENT：完整T01–T13独审、合入后最终门禁和采集/备份/性能/运营实际验收；尚未达到。目标active，不标全完成。


### 实施增补 — 2026-10-17 23:32 备份文件当前缺失（更正当前可用性）
- 【当前状态更正】旧记录“有效本机备份1/3”仅表示16:03生成后曾校验通过，不能继续当作当前可恢复备份。root实际启动原冻结P1推广只读诊断（script SHA88fc1d9235e66cd5b56911db58d48649105648711f1b9d3e139615b787b55dc2），23:29:47立即exit1：Windows deny-write/delete handle返回Errno2，原SPEC的 data/backups/verified-20261017-1548/generation-01.db不存在；这是文件缺失，不是权限不足，不放宽ACL重试。
- 实际复查daily-20261017-160316.db亦不存在；generation和daily的manifest/WAL/SHM仍在，旧phase-a内也只见sidecars。backups下171950.db长度0，不能作为有效备份。两个子目录LastWrite23:02:03只是目录元数据，不足以证明删除时间/执行者。用户明确回复没有移动或清理。
- 生产 data/dashboard.db 文件仍在，4060172288bytes，LastWrite16:25:06；只核对文件存在/属性，未据此声称内容完整或数据安全。本轮未访问/修改生产DB内容、未重建/覆盖缺失路径、未改原SPEC或冻结脚本、未把生产库代作快照。E盘FreeSpace67562319872bytes。
- 原失败literal保留T08/promotion-profile/root-real-20261017-232947.{stdout.txt,stderr.txt,exit.txt}；新诊断目录不能当完成结果。runtime正只读调查项目备份/清理日志及实际任务触发证据，原因未明；不把代码中存在删除逻辑当作已执行证据。
- T12 v2独审已PASS，原19控、真实API500→503、正常200/foreign404/corruptgzip503保持，原probe未改，实际旧1/新0/rollback1/reapply0；REPORT SHAa143235914360dc10bc22dc953936314e9290350ccf7c6328b0be2c3e1c5eb04。仅reader候选验证，不是生产清理验收。
- safe H1/H2外部诊断小fixture首次失败原因：inspect.isfunction解引用Werkzeug代理触发默认app迁移，被只读保护拒绝；改为FunctionType类型判别后真实8 totals/3 aliases/6 scope与source/write/network负控通过，等待最终冻结；尚未跑大库。plan contrast异常假绿候选仍实施中。
- ACTIVE_OBJECT：同一E:/www/tmall-dashboard T01–T13。LAST_CONFIRMED_RESULT：浏览器恢复但发布dirty_worktree；两份原验证DB文件缺失/生产主DB文件在。NEXT_EXECUTABLE_ACTION：只读查明缺失来源，保留原证据；不在原路径重建旧文件冒充同一SPEC身份，待可用合法新快照后另立诊断证据；并行隔离修contrast不触碰生产。ACCEPTANCE_EVENT未满足，目标仍active。


### 实施增补 — 2026-10-17 23:37:41 新备份与contrast真实验收
- 上一目标回合分类progress：真实内存复查、剩余浏览器执行、备份缺失的新事实均改变了下一动作。目标完整T01–T13保持，未缩成测试脚本或调度完成。
- root 84930已terminal0，2026-10-17 23:32:13~23:35:42通过现役backup_database(prune=False)生成全新路径 E:/www/tmall-dashboard/data/backups/recovery-20261017-233213/dashboard-verified.db。mode=ro/query_only/BEGIN同一读事务的源manifest与备份全96表逐值校验、integrity_check=ok，4060172288bytes，SHA07d9f4c09f8e7323dcd955f95f5e90874c5faef39f59750c5f1dfbb719d60912。生产主文件SHA前后均e676b90f38af81defcb728f5221c8d721554ed98029e55c70b9f8341acdf0458，未裁剪/迁移/改旧路径。backup-result.json和execution.json保留完整证据。
- 新备份是当前状态的独立只读快照，不是找回旧generation-01身份。与历史daily160316侧车比较schema相同，只有import_previews 4→5及mutation_generation内容哈希变化；其余94表的完整manifest相同。新旧snapshot SHA不同，不能让原SPEC强锁检查放行、不能混入旧1280性能结果。当前有一份新验证快照；自动管理目录三代/恢复演练/异机备份未因此算完成，缺失原因依旧未知。
- 只读缺失调查冻结review/backup-missing-readonly/REPORT.md SHAae1760b20fb9cc2dee64c53f1b785fc66a7cf0922d970e0a907213ff09f4d684。历史成功pruned=[]；17:19备份17:24内存失败；默认裁剪非递归不能直接解释子目录generation缺失；任务历史通道未启用。目录mtime不能证明删除时刻/执行者，不归咎用户。
- contrast异常假绿候选独审root原14控：正常门禁0/坏contrast1保持，8执行异常旧假绿→新exit1；实际oracle BASELINE1/MODIFIED0/可执行ROLLBACK1/REAPPLIED0，原生SHA恢复，阈值/20页/3mode/探针定义保持。报告8ea3b3144a1ec947a3b827ee86a834fe1e04356bc0c0620bb8af5c658b8bcd75。精确合入script+新Node test两文件，script SHA6f32773c3210ad15a3bfcfedcaaaae9fa731c24b92eac96b32989c0c3646d9c7，actions5秒+异常计失败+finally资源释放，无放松sandbox。
- 单独注册quality_gates.json新增fast contrast-execution-contract，紧邻gate-browser-contract。safe独审原24项/顺序/顶层值保持、唯一ID/argv，实际四态1/0/1/0，报告d69b445a69bb3ad8f62abe33b0cbdc7a4ae200a87159b30dff5526543ae00165；精确合入一个JSON，SHA d022d188f0d5b60e225e6a05868203beb13ed5cec18dadbfbb3d1ff2c229e979。
- root66469实际执行现役Python selected_gates→commands→execute选中的注册测试exit0，然后原命令node scripts/audit_ui_contrast.cjs --states exit0：109交互组合需修0，AUDIT_EXECUTION states errors=0。源前后哈希集合相同；owned服务35628/port4635均不存在，fixture已删。日志T10/contrast-exception/main-real-states，完整最终fast/integration/release仍待所有功能合入，不将这两个通过冒称全门禁。
- T09已核对5eac45源码/pinned Chromium1187/ffmpeg1011和原四角色不变；root释放浏览器后明确授权safe依次执行M1-M4各一次完整原runner。M1/M2/M4原20乱序屏障，M3原7节点，不谎称全路径都有20；每条原生200%/键盘/暗色/媒体解码阈值不变。只有进程真正结束或handle不存在才可重启，不因观察超时另起实例。
- AV2-B1正式授权runtime六消费者+一新test，d103+f65精确依赖原像，同响应快照、聚合前投影、store独立basis、filtered不得借store、真0/NA/legacy/CSV全验收；写域不含B2/C/T09/T12。已释放轻SQLite小库窗口。plan仅设计新快照新SPEC派生诊断，不得修改旧SPEC/旧结果/强锁/源hash保护。H1/H2小fixture冻结脚本627a4b296fb1256f42a31f9633982f9fb6274403640645db64fe3ba15a37f8e0，实际大库未跑。
- ACTIVE_OBJECT：E:/www/tmall-dashboard完整T01–T13。LAST_CONFIRMED_RESULT：新96表verified快照成功且生产主文件未变；contrast异常修复与注册已独审合入，实际109探针0错误。NEXT_EXECUTABLE_ACTION：safe真实M1-M4浏览器；runtime B1小SQLite与消费者实施；plan新snapshot身份派生诊断设计。root随后单独恢复演练/性能诊断；禁止把新快照冒充旧、禁止自动BI/生产清理。
- ACCEPTANCE_EVENT：全部T01–T13独审/合入/真实采集与备份恢复/性能/运营/最终门禁；尚未达到。仍active；原性能4FAIL、生产采集未恢复、release dirty_worktree等未被本轮覆盖。

### 实施增补 — 2026-10-17 23:58 备份实际恢复通过与真实验收修订
- 用户答复旧generation-01.db与daily160316备份均未移动或清理。记录该答复，不推断用户误删；实际缺失原因仍未知，原调查证据不覆盖、不改写。
- root使用专用Python3.14，对新backup recovery-20261017-233213/dashboard-verified.db执行现役production_preflight.py --recovery-source。2026-10-17 23:48:18~23:56:24，实际子命令exit0/stderr0；仅临时副本执行init_db，96张用户表迁移前后全值manifest相同，integrity_before/after均ok。数据库所有表计数98与排除sqlite_*的96为不同口径，不推断本次新增2表。源备份SHA前后均07d9f4c09f8e7323dcd955f95f5e90874c5faef39f59750c5f1dfbb719d60912，4060172288bytes，23:57仍在原新路径。自有临时目录和12884/35092/16368/35468进程均消失，未连接生产库/打开BI/改变任务。
- 恢复包装器run.py首次exit1真实保留：第29行因collect_api导入stdout前缀导致JSONDecodeError，而实际恢复子命令已经0。改用verify_existing_output.py严格匹配唯一实际前缀加完整JSON、拒绝尾随文本、核对子命令/内容/完整性/SHA/清理，执行exit0，不重跑8分钟恢复、不改原stdout。证据backup-restore-drill-20261017-234813/REPORT.md SHA6e876895ce01bec5254e0ce408e3954910595ac70f4dfa29bc92385d83c8ba61；verification-corrected.json SHAfb3a8d0fc9b9b8316368a49c9277918eb030dabf727577af26477e2554cb2155。新快照现在有真实迁移恢复证据；不冒充旧generation身份、不声称自动管理三代/异机备份已完成。
- T09原5eac四路径各实际运行一次均exit1，driver24232已terminal、所有自有端口/浏览器/ffmpeg释放。M1真实20轮日期/目标乱序通过、M4全部7业务步骤通过，但路径仍受native200及fixture白名单阻断；M1旧freshness锚点不存在但真实context区有最近导入信息，不应为旧探针增重复卡；M2标题截断/M3旧strip都需要现役UI契约修正。四份真实WebM均实际解码exit0。报告T09/browser-acceptance/readiness-20261017-2335/ACTUAL-REPORT.md SHA3debdc2d9daeab9e225761989d4e08e8893992146cc29b7f605c87a69d1abd46，未将任何路径改判PASS。
- root隔离原生缩放实测通过：固定Chromium1187自身browserCDPSession在自身临时default context打开chrome://settings/appearance，settingsPrivate.setDefaultZoom(2)。真实DPR1→2/innerWidth1024→512/outerWidth1024/CSSzoom1/visualScale1；恢复原值1后DPR1/width1024。原键盘Ctrl+=无效事实及首个incognito settings失败完整保留，无CSS/pinch代替，无外部CDP/用户浏览器，scope/launch/sandbox未放松，自有PID24908/28148及5379/5249已无。probe-default-context.cjs actual exit0，report review/T09-native-zoom/REPORT.md SHAe497be607b7f7d3523e00d7772da94f55959712112c63473bb602faa2e2bdb4a，仅证明机制而非四业务路径。
- safe T09修订冻结eccc56b580b63ed235a5c3ca36b252f51f198907，只有runner/fixture/test三文件；manifest ced95a117ae85ea5b76bf653a628a8b4d0b869bbaa24fa453e6f55354c782cea。Node原17组/20barriers、旧操作17组/20场景及四态1/0/1/0作者通过，尚未独审/实际四路径重跑。M1用真实可见日期Apply同值触发新guardedLoad，M2真实title与旧响应负控，M3显式9月/真实shell select，5GET精确schema不放开POST/外域；原生200回调期间验收、finally恢复。runtime已接独立Node审查，未授权浏览器重跑。
- AV2-B1作者冻结4783a87cec976c9d6dd0d3f32c4f15ac81cb07a2，6消费者+新test；manifest edb3d0f84aa91001429a91c12945e23ded8b617bb81b9a62e456b12c44c4b87b。作者94项严格定向test exit0含17新项；原像visitors100/ratio.02→新null/null known_sum100→实际回滚恢复旧值，四态1/0/1/0。旧test_category_mode资源警告仍非严格通过，没有移除或扩域修改。plan正在独立攻击detail派生别名/仅buyers坏证据/真实WAL一致性/过滤分母；仅静态身份已证，不提前判PASS或FAIL。生产采集任务仍未恢复，B2/C/AV3仍未完成。
- 新快照mirror作者3套原自测+24边界控制小SQLite exit0；root独立精确检查四原脚本只换允许常量、5候选SHA、原SPEC未变、constructor全部逻辑与Windows强锁finally identity重检。静态独审report SHA631081be4e6aed25f411411d793302c36d16232041696fa635e65b92e9233fb8。恢复后实际prepare_new_spec.py执行exit0，生成T08/bench/root-new-snapshot-20261017-2357/SPEC.json SHA7ef52fc7b39db7cee514d579af892588c3bd64a284907f3e8f98253e3399ba0e；实际4GB fullSHA/主文件侧车identity/Windows禁止写删锁/两个f65与ef28根完整源码SHA均通过。Node另证除snapshot外所有字段完全相同。RUN_BINDING仍写constructor本身不验证迁移，这是职责边界，不覆盖外部已通过恢复证据。没有运行新P1/H1H2或formal1280+80，不混旧性能4FAIL。
- ACTIVE_OBJECT：E:/www/tmall-dashboard完整T01–T13。LAST_CONFIRMED_RESULT：新备份96表实际恢复通过、源未变；真实新SPEC建立；原T09四条真实FAIL被准确归因且修订待独审；B1作者完成待独审。NEXT_EXECUTABLE_ACTION：plan小Python独审B1；runtime独立Node审T09；root新SPEC上的P1/H1H2只读诊断及后续真实四路径，按独占资源串行，未完项继续，不覆盖旧证据。ACCEPTANCE_EVENT完整T01–T13尚未达到，不标全部完成。
- 后续独审实际发现B1一个FAIL：仅buyers事实与lineage坏为999，detail同响应payment_buyers=null/payment_conversion_rate=null但raw payment_conversion=0.2；plan四fixture3PASS/1FAIL，候选4783保持冻结。原作者94PASS不能覆盖此缺陷；待独审封存后最小修订再验收。T09独立Node审查仍进行中。
- 本轮检查点首次git apply exit1 corrupt patch at line207，原因追加段缺末尾换行；失败角色已归档，主方案未改。修正为明确末尾换行并新输出目录重新构造/回滚验证，不隐藏首次错误。

### 实施增补 — 2026-10-18 00:22 独立复验与剩余实施
- 对象仍是 E:/www/tmall-dashboard 完整 T01–T13；用户确认未移动或清理旧备份，原因仍未知，不归因用户。00:21 实际 Get-Item 再确认 recovery-20261017-233213/dashboard-verified.db 存在，4060172288 bytes；本轮只查存在/大小，未冒称再次完成4GB哈希或恢复。上一轮实际96表恢复证据继续有效。仍无异机备份、未形成自动管理三代。
- root 对新冻结 SPEC 7ef52fc7...实际运行 P1 session86473 exit0、H1H2 session3676 exit0，两个控制/剖析输出除requestId外全等，源快照和侧车身份/哈希未变。promotion control197.1952ms/profile205.1177ms，5803741未压缩bytes/194306wire；context control1278.6838ms/profile1502.5489ms，8次totals是8个不同scope，不能虚构重复缓存收益。marketblock516.0297ms包含keyword149.1594ms/blue56.386ms；clean重复仅19.3835ms。报告 review/T08-real-diagnostics-20261018/REPORT.md SHA08f315476981a05383c0a3e9e703f55d52788ec9c4a159392ceaf81a47a7a9fb。这些不是正式并发P95，旧formal四FAIL仍保留。原1280+80协议已自带AB/BA，不把2560误作强制；TASKCARD追加更正，不删旧文。
- B1 7c62ebeae8aec58f5e3efacbf9eb5e74900f0155 最小修复 metrics_service.public_business_row 的 payment_conversion 别名，使其与经验证 payment_conversion_rate.value 一致。root原始4项独立probe真实 BASELINE1/MODIFIED0/ROLLBACK命令0且测试1/REAPPLIED0，原像hash恢复；MODIFIED实测buyers=null、两个conversion别名=null、visitors10。WAL同响应10/下请求40、filtered store隔离、NA/zero/CSV控制保留。报告 review/AV2-B1-revision-root/REPORT.md SHA820a467d939e0ba8247300f6eaac272b31b99ebaa7e926dc683c67e77df69679。首次driver误用manifest candidate_sha256而失败，改用实际after_sha256后成功，原错误保留。B1 P1缺陷已独立闭环，但未合入main，不代表B2/C/AV3完成。
- T09 0d9b91346099c34b083ae69834b796d6e9edafae 已经root原19项控制全通过（原oracle不改）。真实四浏览器路径00:10:47~00:12:51执行完成：M2/M4完整PASS；M1、M3各一FAIL。所有路径原生200%真实DPR1→2/width1024→512/CSSzoom1，暗色/键盘及4个WebM实际解码0。driver87115 terminal1，四runner均terminal；00:13:22自有进程和5397/27115/33582/55442端口清理，无生产库/用户BI操作。报告 readiness-0d9b913-20261018-run1/ACTUAL-REPORT.md SHA3c307978a7d7fff0def39d69611f45daafd3b03ffcb85157692a0c42bae4ad7c。
- T09失败精确定位：M1在422后等待不存在data-overview-period，trace已有真实data-overview-context calculation-failed；下一步隐藏demo-export尚未执行，不伪造第二个已观察失败。M3 held-A-save后8月URL、完成200 summary请求、scope pills和可编辑输入正确，save因A仍pending有意disabled，runner把渲染完成绑定可提交过强。主控批准仅runner/test修复真实锚点/可见矩阵导出；只在已确认held-save分支接受disabled，释放A后仍强制enabled和B草稿不变。保留422/500/offline/无旧下载/恢复CSV，未改业务页。safe正在实施，下一版尚未独审或浏览器复验，M1/M3仍不算PASS。
- H3 f65+已批准H0上的四文件候选 manifest SHA21d62d3933b60c56734c7aab1e73198e84a6c490269aa9b7d063434dc5041d19 已通过root独审。新增请求内_PreparedKeywords/window索引与可复用title覆盖缓存，status仅_market_block共享准备。root独立56组x5完整语义/异常比较通过，重复词根title扫描17→1；实际四态1/0/回滚1/再应用0，原2文件hash恢复且2新测试移除。补充直接使用DIFF content_utf8在新目录重构全部4文件、原像及候选hash匹配；独立真实SQLite调用_market_block五情景完整输出一致，populate/changed clean2→1，空/缺表保持0，DB序列化不变。报告 review/T08-H3-independent/REPORT.md SHA0bbaa603b3b0e61f3dde5b1fdd13885ffce4441f4efe830c66ffd53b71019ab7。仅语义/机制PASS，非正式性能或main合入；plan仅准备精确新诊断SPEC，不运行大库。
- B2a真实native临时SQLite负例已观察：publisher警告并持久ipv=NULL，A投影确认NA，但f65 period totals/breakdown/trend输出0；另加商品100后输出100及conversion.02，掩盖NA。原baseline exit1，非伪标签。TASK_CARD SHA455ee3ff039f810c40837f20d96250b42a765096fbc17deb14c9c8448f79cbfc，DEPENDENCIES SHA672891d2a7330faf6634472ddc2fe67390550d8999ccc7504b694304168f55ca。主控批准隔离f65+7c62精确只读闭包，五消费者metrics/ads/context/request/API加新测试，先同输入负控再实现。保持同BEGIN、NULL/0、monthly来源和金额广告独立契约。禁止覆盖main或H3 status；B2b质量/legacy及status产品/异常两个消费者仍明列待办，AV3生产采集未恢复。
- 本轮首条读状态误指implementation/STATUS.json，实际文件位于T13/STATUS.json；PowerShell产生找不到路径的非终止错误，命令进程exit0。已改路径读取真实旧状态，不声称该错误路径存在。GraphFlow当前只有gf_read等工具，没有context/plan/index；已实际gf_read，不声称索引刷新。
- ACTIVE_OBJECT保持完整项目；LAST_CONFIRMED_RESULT为B1独审闭环、H3独立语义/回滚通过、T09两条真实PASS/两条待修复、新快照只读诊断完成。NEXT_EXECUTABLE_ACTION：runtime实施B2a、safe最小修复验收脚本；冻结后独立复验再真实浏览器，最终组合后按原协议性能与全门禁。ACCEPTANCE_EVENT完整T01–T13仍未达到。没有root重置/提交或生产清理。

### 实施增补 — 2026-10-18 00:41 备份入口负例、H3真实诊断与T09复验
- 本轮为progress：root实际执行新增负例/独立修订回放/56样本只读诊断；没有以状态轮询替代验收。ACTIVE_OBJECT仍完整T01–T13，不缩目标。GraphFlow实际gf_read定位备份/导入入口，未声称不可用context/plan/index已调用。
- T03独立主目录复验新增真实FAIL：import_paimi_bi_daily.backup_database和import_paimi_bi_overview.backup_database仍直接SQLite backup后调用通用prune_backups。外部微型真实SQLite先建立3个完整验证副本，再执行实际入口：旧有效代3→2，新副本无manifest、旧manifest残留。probe-v3实际再次SHA+verify_manifest逐份计数，2 tests/0.114s/exit1。报告review/T03-import-retention/REPORT.md SHAc5ba0091aafa8dffb1ac1963b9f1dafe5f93e8a1dc1ef15d88dbbc4d5d65479c。首次probe未解析file URI而被隔离guard拒绝，非产品缺陷；v2末尾强求3旧份不轮换过强，v3改为所有真实验证新旧总代至少3，原失败均保留。不拿此风险归因此前大备份消失；verified子目录原因仍未知。
- T03任务卡f1fe8414bbbe9bdb726cc82f9e07d7263854391413fcc7a7e78aabfaa1862095及main原像manifest9cef591a9aa228811ad119773eb6b90db304113c2663ea17c6c46907fbb6b1d4已冻结。主控批准三import脚本+cleanup_backups+新test五文件外部修复：复用已验证备份服务、CLI备份前置failclosed、cleanup只轮换同源已验证至少3代、不删未知/异源/.bak、不改低层C1–C6。canonical adapter本批不新增强制备份，不能冒称所有canonical导入已覆盖。作者初微型测试通过但尚未完整冻结/独审，正在T09实跑期间暂放，不计完成。
- 只读计划任务复查：DailyBackup Ready、LastTaskResult1仍对应10-17 17:19失败、下一次10-18 03:00；DevServer Running；7个采集/巡检/补数/浏览器任务仍Disabled。tasks-readonly.json保存精简真实action。没有改任务、权限或启动BI。当前三代正式有效备份未证明，异机备份不存在仍如实保留。
- H3原准备SPEC4448de04…由Node JSON数字往返导致10个大整数舍入，root Python实际比较发现mtime/ctime/device损坏并拒绝。未刷新快照身份迎合候选，原7ef52 SPEC保持。root检查脚本首次GBK解码exit1保留，改显式UTF8后真实列出10差异exit1。作者另建exact-v2 SPEC SHA8a8f8d43a304069ab1188fddd4573412de18fcac15c0c9228be67accc11b91a9，root独立任意精度/type比较确认仅candidate commit/root/files变化，1198个reference+candidate源码hash全匹配，DIFF解码原字节一致，四角色已重开。旧H1/H2固定pin仍拒绝composite，未绕过。
- root独占原56样本smoke实际session61802 terminal0，全部56发出/完成/HTTP200、全部worker0，输入guard和4GB主文件/sidecars的完整SHA与身份前后相同；完成后才释放agent测试。RESULT SHA681dc98e712ddacdeb312f93456e2ee102c95e3d73e69422467f9acb35c905e4。复盘冷/暖单样本1496.8368/1360.7007ms，对照1943.9477/1550.0385ms；5并发小样本候选5624.1209ms/对照8079.6364ms；推广候选1218.3409ms/对照1186.6223ms。formal=false，12gates按设计均false，不冒正式P95通过，原1280+80仍待最终组合。
- root完整检查smoke数据hash：overview/matrix相同，promotion和context不同，context同variant也有多个hash。原measure哈希整个payload.data且没存完整body，不能假定动态差异也不能直接判业务bug；原数据全部保留。report review/T08-H3-spec-identity/REPORT.md SHAafe4baa301b59d3e5d9ad458ce95e4182860d3564f4a40eb0db3a06ea77cc453。plan正准备原readonly/锁/worker/来源guards不变的被动完整响应capture，仅小fixture自测，4GB执行待root审核；默认零排除，不把observed-unstable自动排除。
- T09 b6修订独审原控通过但新增真实错配FAIL：两个真实pending A/C的hold.item和伪造seen promise可错配，不能正确限定保存所有权。报告review/T09-held-save-error-independent/REPORT.md SHA28cb1207579493c4313ccc9df37506f90e438a0703b09996358b0172bafd3309，原控制四态1/0/1/0不覆盖独立19控18过1失败。仅属验收谓词缺陷，不声称生产页面可制造router对象。
- T09新8fe9495f9cb0fd93b42c31a2fa3227a48a684fe3仅增加confirmedHeldSave的hold.seen===hold.item.seen.promise绑定及9行定向test，manifest b65133dde363ffbb335457e2af02e16f32f7732d42692864c928afcfd74dd971。root独立原probe逐字不改、直接DIFF原字节重构，真实session8573 terminal0：新增19情景BASELINE1→MODIFIED0→实际Bash回滚原两hash后1→重施0；原19scope控制四态均0。报告review/T09-promise-identity-root/REPORT.md SHA1f9d7a2a764aaf387f8008020a338b53e8220dd672bd8ddbd8b25b119616db39。仅关闭Node缺陷。
- 主控据此批准统一8fe实际M1–M4各一次，目录T09/browser-acceptance/actual-8fe9495-20261018-run1。前置固定browser/ffmpeg/guard/fixture/9业务SHA不变、物理余15.2GiB、提交余14.4GiB。唯一driver session98614 PID39084；00:40 root再次实际Get-Process确认live，actual-driver.json记录M1 exit0/PASS_M1_ONLY、M2 exit0、M3 PID35740 running；后续只观察同handle，未重启，完整报告/媒体/清理待终态。不操作用户Cloak/9223/BI。
- B2a首候选manifest8ff532…作者11新/111原T05T08/95原B1通过且原负例四态1/0/1/0，但独立6test的5过1失败：真实native current10/prev50/yoy40，删除临时mutation_generation后scope_generation=null，却仍mom=-80/yoy=-75/comparable=true，两优化分支同。合法generation正控通过。report review/AV2-B2a-independent/REPORT.md SHA146c066b056a78eebaee1e16c2b7c8257b9f8d97823cb49952ec3a161638752b。其余nativeNA/0/manual、跨店筛选/月表隔离、真实trend/fullquality/整响应WAL通过。原325闭包/6候选hash、DIFF/Bash回滚已核对，不将部分通过记总PASS。
- 主控批准B2a原域最小修订：缺generation跨期比较unknown且不可比/reason明确，可信绝对金额和访客不清空，保留有效generation正控/来源粒度；原独立probe整份不改、真实四态和原回归不减。作者修订中，旧包冻结，未部署。
- B2b卡88e2a7487901d41cc029b7ee89f8cdf25cec43e46a487d794307d85597b045a4/PREIMAGES afa70f51edf8d5271b71a9241a82c90075bad729a0f60cfbb8d9e5c4e29678fc范围已审：6消费者+2test，覆盖quality/source lanes、legacy排序分页/compare/trend/XLSX、H3状态原像仅products/anomalies两符号，保留_market_block。必须等B2a修订独审后启动，不以返回遮NULL代替全筛选/规则/排序。C/AV3尚未实施，最终app需合成T05 mutation_generation_handled与SR _native_bi_control_request两内部豁免并保留cache.clear/普通写bump，不能整旧app覆盖；此为单独未完验收。
- NEXT_EXECUTABLE_ACTION：观察同T09 session98614直到终态并查真实报告/媒体/清理；独审B2a最小修订、完成T03闭环，再B2b/C/AV3及最终组合门禁。H3完整响应差异诊断待审核执行。ACCEPTANCE_EVENT完整T01–T13仍未达到，无生产purge授权、没有root重置/stage/commit或覆盖用户WIP。

### 实施增补 — 2026-10-18 00:43 T09统一候选真实四路径终态
- 上一节00:40记录之后，同一个session98614/driver39084已正常终态exit0，未重试或重启。统一8fe候选真实M1 7/7、M2 7/7、M3 9/9、M4 9/9均PASS；M1完整422/500/offline后恢复CSV，M3 held-A保存/B编辑路径实际通过。四WebM实际解析解码0，原生200%四次DPR1→2/width1024→512并恢复1，暗色与键盘通过。报告actual-8fe9495-20261018-run1/ACTUAL-REPORT.md SHAa4f978ca615f04140debd81659b9ad11693f12e6fc3449443d4324496ce34aee；ACTUAL-AUDIT.json SHA09b98f6b8154845ffcc8e04e8bf5f7b983fd19739bccd14626f7b88dbbbdb250。22个自有PID均消失、4fixture端口无listener，未终止未知进程。
- root实际执行review/T09-promise-identity-root/verify-actual.cjs exit0，重新读取四原始RESULT、32步状态/截图SHA、4视频SHA/字节及解码记录、4trace SHA、15个业务/runner/fixture/浏览器等依赖SHA和原四角色SHA，全部匹配；资源终态记录无alive/listeners。完整结果ACTUAL-ROOT-REOPEN.json。此为受控fixture真实浏览器证据通过，不声称已手看全部视频帧或真实后端/生产集成/正式性能通过。
- T03作者已恢复已批准外部微型fixture工作；runtime继续B2a缺generation比较修复；plan继续被动完整响应capture工具小测准备。T09本轮不再占用窗口，禁止因旧STATUS中的running重启。B2b/C/AV3/最终合成/正式门禁仍未完成，目标active。

### 实施增补 — 2026-10-18 00:54 响应捕获实跑与 B2a 独审
- 用户明确没有移动/清理旧两份备份，原因保持未知，不归因用户或尚无运行证据的导入清理缺陷。当前内存提交63%、可用16182MiB；未改系统/关闭用户程序。
- 主控审核capture工具并独立8小测0后，固定exact-v2 SPEC执行一次8响应捕获，session57705 terminal0，4worker均0；8真实请求200/ok，候选context的两个semantic_contract_ok=true。原始wire/fullJSON哈希均重开匹配，4GB快照07d9f4...及sidefile完整身份前后相等，无guard失败。review/T08-response-capture-root/REPORT.md SHA5358171b128be88bfdd78ab4e8d8b1e6757980bd73a30a658480f8b346194d29。
- 完整差异零排除：同worker两次仅requestId变化；跨版本promotion每次8905路径差异（含216行product_id位置变化及board/scope新增），context21路径（含rising第7–9排名顺序变化及quality/scope新增）。不能凭200或两次稳定声明语义等价/正式性能PASS。safe01继续离线按契约核对，不重新请求大库或用户BI。原始结果T08/response-capture/runs/root-approved-capture-01；主控已重开8wire/JSON、4journal、input guards。
- B2a revision-v2独审REPORT SHA01bd49f7d14bb9d0fbf09ca0ec81ac358fc411953fda0e36dd051371c634cd79，本批PASS。原6控同输入BASELINE1/MODIFIED0/实际ROLLBACK1/REAPPLIED0，额外2控0；_comparison_scope_reason拒绝无效generation/token，保留可信绝对值、有效generation0、真0及合法月表。主控重开原execution和6份角色/原probe哈希，通过。先前错误尝试ROLE-HASHES.json不存在已纠正为报告指定integrity.json.roles，错误及整体命令exit0记录于ROOT-REOPEN.json。
- T03候选b9f6b89已冻结，runtime正独立执行微型导入/保留策略测试；保留init_db旧顺序，验收是备份失败不进入业务导入，不宣称初始化绝对零写。其独审完成后runtime获准按已冻B2b卡88e2a748...精确6消费者+2测试开工，须重绑B2a v2依赖并保持H3 market。B2b未完成，前端C/AV3/最终合成/T11/正式性能/全门禁仍未完成，采集任务未恢复。

### 实施增补 — 2026-10-18 T03精确主区合入与响应差异定性
- T03独审报告review/T03-import-retention-independent/REPORT.md SHA789bff61620a5bc18b30daf74b77564df8f2d903ca3204e23ea29938faf908cc，原2控+独立6控同输入四态1/0/1/0，最低3代/异源未知bak保护/dryrun不删/备份失败阻止业务导入均通过；仍保留init_db前置边界，不扩canonical adapter或低层C1–C6。
- 主控将该精确5文件nativepatch合入当前main，4个原生前像SHA及新test不存在均预检，保留其他WIP和5只读依赖。main实跑原2控+独立6控BASELINE1/1、MODIFIED0/0。初次session16714 exit1来自外部rollback-copy漏config.yaml，未归为产品错误、未接受该回滚结果；随后补原SHA只读config，session29967 terminal0，外部完整四态1/1→0/0→真实Bash回滚1/1→重施0/0，四原像SHA恢复/精确新test移除，最后main再验0/0。原错误和stderr全部保留。已重开5个main候选hash、原4roles和literal日志。T03/main-integration-20261018/REPORT.md SHA162e4f9b3e1ca27a2c8780f75e832125e132a8ee7d79ba3ad5e8c9b95148e0bc，RESULT.json记录精确路径。
- 修改位点：daily/monthly/import_data.backup_database接verified服务；import_single_file及private legacy入口备份前置业务导入；cleanup_backups.main只轮换已验证同源且至少3代。没有执行生产清理/大库备份/任务启停/用户浏览器。旧备份消失原因未知。
- T08离线独审报告review/T08-response-diff-independent/REPORT.md SHA40265d20ebb419781f40dc4b430136118bbd7d92534d4c85bf93faf32d9b483e。1198冻结源码匹配。promotion817个唯一商品逐ID全行含数字字面量相等，216移位全是同spend，符合已批完整group-key次序；8新增契约字段有依据。context21差异=11新增+9同growth排行路径+1requestId，未解释路径0，但不等于字节等价/正式性能PASS。
- 三seed实际冻结函数微型反证证明旧/新共同set遍历+仅growth排序导致rising同分乱序，>10并列时Top10成员亦变；非并列稳定，H3 optimized开关同seed等价。批准H4只改keyword_insights rising.sort一行为growth降序+keyword升序，cooling/蓝海/阈值/H3准备不改，外部候选与新增测试正在制作/微型验证，独审前不合入。原捕获不改、不重新跑8请求。
- runtime已建立B2b独立闭包并绑B2a v2/H3，按精确6消费者+2test实施；safe01占H4小测后释放给runtime。plan准备下一批精确集成清单，T03标已合入，不覆盖main现有app/T09/未知shell。C/AV3/T11/最终合成/正式性能/全门禁仍未完成，整体active。GraphFlow仅gf_read可用，本次发现无index工具，不声称索引刷新。

### 后续交接 — T12外部合成已执行、H4冻结待独审
- final-integration/TASK_CARD.md SHA c38c1ba515cf1b2af96f4d96b6bf72c3ebdf4970275630a7d29d435ea525023e、MERGE_PLAN.json SHA c4e8586335abce9f10d9f6d3373c72f84df93b0b5b5ea5cd959e4a0ebed5bc8c已冻结。主控实际执行prepare-t12 t12-composition-01：外部14候选成功，tests/test_collector_run_service.py一个三方冲突，prepare子命令exit2（PowerShell包装exit1）；没有main写，deployable=false。plan继续解单冲突/冻结合成；safe01独审十五项含shared现役native边界，未经完整闭包fixture验证不部署。原冲突与ROOT-PREPARE日志保留。
- 当前只读shell.css实际SHA f8688c5b80c89707c3305969d637d141b9f5506b7e1f23c0282ac330a8a0b10b，与历史d7不同但来源未确认，保持当前字节不回退。main T03五文件仍匹配已接受RESULT。
- H4一行排序修订候选已冻结，HANDOFF SHA eadb8ac88cedb369f9019a0b5d188c54b9c5841fabd1f99bccf87fed2f031896。作者3seed真实四态1/0/1/0、H3原56组/23test/五市场场景通过；pristine overlay错误及更正证据保留。已交plan在T12合成冻结后做独审，尚未接受H4主区合入/正式性能。
- B2b真实native NA旧反例已执行exit1：trend visitors误100、compare period_b误100、product NA误0，3个endpoint语义均失败，runtime开始精确六消费者修复。不触main/生产。三个子体分别B2b实现、T12合成后H4独审、T12独审，整体目标active。
