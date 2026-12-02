# 商品详情数据缺口清单：流量来源 + SKU / 地域 / 小时

日期：2026-11-18
对象：商品 `1093575667319`（派米袜子女秋冬新款纯色保暖腿套…）
页面：`/products/1093575667319` → 流量来源 / SKU / 地域 / 小时
目标：说清楚每张表缺什么、从哪个可见页面补、补完后页面哪个位置会自动亮起来。

---

## 0. 结论先行

| 模块 | 现状 | 缺口类型 | 补完后页面效果 |
|---|---|---|---|
| 流量来源 | `sycm_item_flow_source_daily` 有 76,611 行，但该商品 **0 行** | 覆盖缺口：现有采集器只采「标品袜子」UV 前 50 | 流量来源页从「暂无流量来源数据」变成渠道 KPI + 渠道表 |
| SKU | `product_sku_daily` **表不存在** | 表/采集链路都没有 | 「商品 SKU」卡从「来源不可用」变成可用，出现「查看下钻」 |
| 地域 | `product_region_daily` **表不存在** | 表/采集链路都没有 | 「地域」卡变成可用，出现省份排名/转化 |
| 小时 | `product_hourly` **表不存在**（注意不是 `product_hourly_daily`） | 表/采集链路都没有 | 「商品小时」卡变成可用，出现小时趋势/高峰时段 |
| 搜索点击率 | `daily_data.search_click_rate` 20 天全空 | 字段缺口 | 搜索分析从「部分可用」变成完整可用（当前已正确显示「缺少：搜索点击率」） |

---

## 1. 现状证据

### 1.1 商品与日度事实

```text
product_id = 1093575667319
shop_label = 标品袜子
daily_data: 2026-10-28 ~ 2026-11-16，20 天
支付金额 = ¥2,670.27
净销售额 = ¥2,125.93
商品访客 = 1,228
支付买家 = 71
```

在「标品袜子」内按支付金额排第 **120 / 1073**，按访客数排第 **101 / 1073**；全店商品按支付金额排第 **475 / 5180**。

### 1.2 流量来源表

```text
sycm_item_flow_source_daily
总行数 = 76,611
商品数 = 449
日期范围 = 2026-09-01 ~ 2026-11-17
belong = farthest 63,897 行 / all 12,714 行
该商品行数 = 0
```

页面「流量来源」目前显示：

> 商品访客数 1,228 / 商品支付金额 ¥2,670 / 支付买家数 71 / 渠道数 0
> 暂无流量来源数据

这不是页面坏了，是这张表没有这个商品的行。

### 1.3 三张粒度表

```text
product_sku_daily       不存在
product_region_daily    不存在
product_hourly          不存在
```

页面「SKU / 地域 / 小时」目前三张卡都是：

> 来源不可用
> 当前商品暂无可用事实行
> 接入条件：product_sku_daily / product_region_daily / product_hourly

---

## 2. 流量来源：覆盖缺口

### 2.1 缺什么

表结构已经存在，字段也够页面用：

```text
stat_date, item_id, channel_name, parent_channel, level, channel_type,
uv, pv, pay_amount, pay_buyer_count, pay_item_count, pay_rate,
cart_buyer_count, collect_item_count, deal_buyer_count, new_uv,
belong, ...
```

缺的是**这个商品没有被采集**。

现有采集器：

```text
collectors/collect_sycm_item_flow_v6.py
- 店铺级商品列表：按 uv 倒序
- 单品级渠道明细：过滤「标品袜子」后取前 MAX_ITEMS 个
- 默认 MAX_ITEMS=50
```

该商品 UV 排名 101，落在 50 之外，所以 0 行。

### 2.2 从哪个页面补

按你的可见采集约束，走生意参谋前台页面，不走接口：

```text
生意参谋 → 商品 → 商品360 → 单品 → 数据详情 → 流量来源
BI tab = spyy_ll
口径 = 第一次访问来源（对应 belong=farthest）
```

页面里能看到：

- 8 个一级渠道卡（手淘搜索 / 淘宝客 / 关键词推广 / 智能场景 / 精准人群 / 手淘推荐 / 全站推广 / 其他）
- 每个渠道的访客数、占比
- 展开后可见二级渠道
- 宽表可切换指标、导出

### 2.3 怎么补

推荐按优先级做，不建议直接把全店 1000+ 商品都扩到单品级：

1. **当前商品按需补**：商品详情页打开时，若 `belong=farthest` 近 30 天 0 行，排队补这一个商品；1 天 1 次请求，30 天约 30 次。
2. **核心款/正在看的商品优先**：用 `product_tags` 里的「核心款」或新增 `collect_priority` 表；先补这些，再补 UV 前 N。
3. **把默认 TOP50 提到 TOP150**：该商品 UV 排名 101，150 能覆盖；代价是单品级请求从 50 增到 150，必须串行 + 随机延迟 + 断点续跑。
4. **不建议全店全量单品级**：1000+ 商品 × 30 天，请求量和风控都不可接受。

### 2.4 验收

```sql
-- 覆盖天数
SELECT COUNT(DISTINCT stat_date)
FROM sycm_item_flow_source_daily
WHERE item_id='1093575667319' AND belong='farthest';

-- 渠道数
SELECT COUNT(DISTINCT channel_name)
FROM sycm_item_flow_source_daily
WHERE item_id='1093575667319' AND belong='farthest'
  AND stat_date BETWEEN '2026-10-28' AND '2026-11-16';
```

通过标准：

- 覆盖天数 ≥ 20（与 `daily_data` 对齐）
- 一级渠道数 ≥ 5
- 页面「流量来源」KPI 和渠道表出现数据
- `uv` 汇总与 `daily_data.ipv` 同量级（允许口径差异，需在页面标注「第一次访问来源」）

### 2.5 补完后页面效果

`流量来源` tab：

- 商品访客数 / 支付金额 / 支付买家数 / 渠道数 从 `0` 变成真实值
- 渠道表出现渠道名、访客数、访客占比、支付金额、支付买家、转化率、UV 价值、加购/收藏/新访客
- 不再显示「暂无流量来源数据」

---

## 3. SKU 日事实：`product_sku_daily`

### 3.1 缺什么

表不存在，采集链路也不存在。

页面/API 需要的字段：

| 字段 | 必要性 | 说明 |
|---|---|---|
| `product_id` | 必需 | 商品 ID |
| `sku_id` | 必需 | SKU ID 或稳定货号 |
| `date` | 必需 | 日粒度 |
| `sku_name` | 展示 | SKU 名称 |
| `sku_properties` | 展示 | 颜色/尺码等属性原文 |
| `payment_amount` | 排名必需 | 支付金额 |
| `payment_quantity` | 排名必需 | 销售件数 |
| `buyers` | 可选 | 支付买家；缺失时不计算转化 |
| `refund_amount` | 可选 | 退款金额 |

页面能力判断：

- `sku_ranking` / `sku_contribution` 需要 `payment_amount + payment_quantity`
- `export` 只需要 `product_id + sku_id + date`

### 3.2 从哪个页面补

```text
生意参谋 → 商品 → 商品360 → 单品 → 数据详情 → SKU分析
BI tab = spyy_sku
```

BI 这一页的 11 列结构：

```text
支付金额 / 净销售额 / 销售件数 / 退款金额 / 普通单退款率 /
货品成本 / 推广花费 / 平台花费 / 利润 / 利润率
SKU 页另加：SKU / 货品编码 / 走势 / 件单价
```

### 3.3 关键缺口：日粒度

BI 的 SKU 表通常是**所选日期区间的聚合**，不是逐日明细。
本地表的 grain 是 `product_id × sku_id × date`。不能把 30 天聚合写成某一天的日事实。

两种做法：

1. **按天采集（推荐，口径正确）**：BI 日期选单日，采完换下一天；30 天 × 1 次 ≈ 30 次请求。适合当前商品按需回补。
2. **改成期间聚合表（需要改代码）**：新增 `period_start/period_end`，API/页面标注「所选区间」。适合只关心区间排名、不想按天采的场景。

在未改表结构前，必须选 1；不要把区间聚合硬塞进 `date`。

### 3.4 建议 DDL

```sql
CREATE TABLE IF NOT EXISTS product_sku_daily (
  shop_id TEXT NOT NULL DEFAULT 'default',
  product_id TEXT NOT NULL,
  sku_id TEXT NOT NULL,
  date TEXT NOT NULL,
  sku_name TEXT,
  sku_properties TEXT,
  payment_amount REAL,
  payment_quantity INTEGER,
  buyers INTEGER,
  refund_amount REAL,
  source_batch_id TEXT,
  imported_at TEXT DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT,
  PRIMARY KEY (shop_id, product_id, sku_id, date)
);
CREATE INDEX IF NOT EXISTS idx_product_sku_daily_lookup
  ON product_sku_daily(product_id, date);
```

说明：

- `sku_id` 优先取页面「货品编码 / SKU ID」；如果页面只给 SKU 名称 + 属性，用规范化后的 `名称|属性` 作为稳定键，并在 `sku_properties` 保留原文。不要伪造平台 SKU ID。
- `buyers` 页面没有就留 `NULL`；不要用支付件数代替支付人数。
- 退款金额页面有就写；没有就留 `NULL`。

### 3.5 验收

```sql
SELECT COUNT(DISTINCT date), COUNT(DISTINCT sku_id),
       SUM(payment_amount), SUM(payment_quantity)
FROM product_sku_daily
WHERE product_id='1093575667319'
  AND date BETWEEN '2026-10-28' AND '2026-11-16';
```

通过标准：

- 覆盖天数 ≥ 20
- SKU 数 ≥ 页面实际 SKU 数（至少 ≥ 2）
- 每日 SKU 支付金额合计与 `daily_data.payment_amount` 差异 ≤ 1%（或 ≤ ¥1）
- `GET /api/products/1093575667319/granular-capabilities?theme=sku&start=2026-10-28&end=2026-11-16` 返回 `availability=available/partial`，`capabilities` 含 `sku_ranking`、`sku_contribution`、`export`

### 3.6 补完后页面效果

`SKU / 地域 / 小时` tab → **商品 SKU** 卡：

- 从「来源不可用」变成「数据可用 / 部分可用」
- 显示覆盖范围、SKU 数、最新更新时间
- 出现「查看下钻」按钮
- 下钻表出现 SKU 排名、支付金额、销售件数、退款金额

---

## 4. 地域日事实：`product_region_daily`

### 4.1 缺什么

表不存在。

| 字段 | 必要性 | 说明 |
|---|---|---|
| `product_id` | 必需 | 商品 ID |
| `region_code` | 必需 | 稳定省份代码，如 `CN-ZJ` |
| `date` | 必需 | 日粒度 |
| `region_name` | 展示 | 省份名 |
| `visitors` | 排名/转化必需 | 访客数 |
| `buyers` | 转化必需 | 支付买家数 |
| `payment_amount` | 排名必需 | 支付金额 |
| `payment_conversion` | 可选 | 可由 visitors/buyers 派生 |

页面能力判断：

- `region_ranking` 需要 `payment_amount + visitors`
- `region_conversion` 需要 `visitors + buyers`
- `export` 只需要 `product_id + region_code + date`

### 4.2 从哪个页面补

```text
生意参谋 → 商品 → 商品360 → 单品 → 数据详情 → 地域分析
BI tab = spyy_area
```

页面实测结构：

- 27 个省份
- 15 条/页
- 与 SKU/时段共用 11 列：支付金额 / 净销售额 / 销售件数 / 退款金额 / 退款率 / 货品成本 / 推广花费 / 平台花费 / 利润 / 利润率

### 4.3 关键缺口：访客/买家 + 日粒度

两个问题必须先确认：

1. **BI 这 11 列是否包含访客数 / 支付买家数？**
   如果只包含支付/退款/成本/利润，没有 visitors/buyers，则：
   - `region_ranking` 也依赖 visitors，会判不可用
   - `region_conversion` 无法计算
   - 只能先做「支付金额排名」，并改 capability requirements
2. **BI 表是区间聚合还是逐日？**
   与 SKU 一样，默认按区间聚合。日粒度要按天选日期采集，或改期间聚合表。

建议：先在 BI 地域页确认是否有「访客数 / 支付买家数」两列。
如果没有，去生意参谋「地域分析」找带 UV/支付买家数的视图；仍然没有，就把地域能力降级为「支付金额排名」，不要用 0 或估值补 visitors。

### 4.4 建议 DDL

```sql
CREATE TABLE IF NOT EXISTS product_region_daily (
  shop_id TEXT NOT NULL DEFAULT 'default',
  product_id TEXT NOT NULL,
  region_code TEXT NOT NULL,
  region_name TEXT,
  date TEXT NOT NULL,
  visitors INTEGER,
  buyers INTEGER,
  payment_amount REAL,
  payment_conversion REAL,
  source_batch_id TEXT,
  imported_at TEXT DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT,
  PRIMARY KEY (shop_id, product_id, region_code, date)
);
CREATE INDEX IF NOT EXISTS idx_product_region_daily_lookup
  ON product_region_daily(product_id, date);
```

省份代码建议用 `CN-BJ` / `CN-ZJ` 这类稳定码；没有码表时先用省份名做 `region_name`，`region_code` 用规范化省份名，后续再补码表。

### 4.5 验收

```sql
SELECT COUNT(DISTINCT date), COUNT(DISTINCT region_code),
       SUM(payment_amount), SUM(visitors), SUM(buyers)
FROM product_region_daily
WHERE product_id='1093575667319'
  AND date BETWEEN '2026-10-28' AND '2026-11-16';
```

通过标准：

- 覆盖天数 ≥ 20
- 省份数 ≥ 20（页面实测 27）
- 每日支付金额合计与 `daily_data.payment_amount` 差异 ≤ 1%
- `visitors` / `buyers` 非空率 ≥ 90% 才允许显示转化率；否则只显示支付排名
- `granular-capabilities?theme=region` 返回 `region_ranking`；访客/买家齐全时再返回 `region_conversion`

### 4.6 补完后页面效果

`地域` 卡：

- 从「来源不可用」变成可用
- 出现「查看下钻」
- 下钻表出现省份、支付金额、访客、买家、转化率

---

## 5. 小时事实：`product_hourly`

### 5.1 缺什么

表不存在（注意代码里的表名是 `product_hourly`，不是 `product_hourly_daily`）。

| 字段 | 必要性 | 说明 |
|---|---|---|
| `product_id` | 必需 | 商品 ID |
| `date` | 必需 | 日粒度 |
| `hour` | 必需 | 0–23 整数 |
| `visitors` | 趋势/高峰必需 | 访客数 |
| `buyers` | 转化可选 | 支付买家数 |
| `payment_amount` | 趋势/高峰必需 | 支付金额 |
| `ad_spend` | 可选 | 推广花费 |
| `payment_conversion` | 可选 | 派生 |

页面能力判断：

- `hourly_trend` / `peak_periods` 需要 `payment_amount + visitors`
- `export` 只需要 `product_id + date + hour`

### 5.2 从哪个页面补

```text
生意参谋 → 商品 → 商品360 → 单品 → 数据详情 → 时段分析
BI tab = spyy_hour
```

页面实测结构：

- 24 行（小时）
- 23:00 → 00:00 倒序
- 与 SKU/地域共用 11 列

### 5.3 关键缺口：访客 + 日粒度 + 小时映射

1. **是否有 visitors/buyers？**
   与地域一样，如果 11 列没有访客数，`hourly_trend` / `peak_periods` 都不能算；只能先做「支付金额小时分布」，并改 capability requirements。
2. **日粒度**：BI 时段页默认是区间聚合；要按天选日期采集，或改期间聚合表。
3. **小时映射**：`23:00 → 23`，`00:00 → 0`；不要用字符串排序（否则 00 会排到最后）。

### 5.4 建议 DDL

```sql
CREATE TABLE IF NOT EXISTS product_hourly (
  shop_id TEXT NOT NULL DEFAULT 'default',
  product_id TEXT NOT NULL,
  date TEXT NOT NULL,
  hour INTEGER NOT NULL CHECK (hour BETWEEN 0 AND 23),
  visitors INTEGER,
  buyers INTEGER,
  payment_amount REAL,
  ad_spend REAL,
  payment_conversion REAL,
  source_batch_id TEXT,
  imported_at TEXT DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT,
  PRIMARY KEY (shop_id, product_id, date, hour)
);
CREATE INDEX IF NOT EXISTS idx_product_hourly_lookup
  ON product_hourly(product_id, date);
```

### 5.5 验收

```sql
SELECT COUNT(DISTINCT date), COUNT(DISTINCT hour),
       SUM(payment_amount), SUM(visitors), SUM(ad_spend)
FROM product_hourly
WHERE product_id='1093575667319'
  AND date BETWEEN '2026-10-28' AND '2026-11-16';
```

通过标准：

- 覆盖天数 ≥ 20
- 每天小时数 = 24（或页面实际有数据的小时数）
- 每日支付金额合计与 `daily_data.payment_amount` 差异 ≤ 1%
- `visitors` 非空率 ≥ 90% 才允许显示小时趋势/高峰；否则只显示支付金额分布
- `granular-capabilities?theme=hour` 返回 `hourly_trend`、`peak_periods`、`export`

### 5.6 补完后页面效果

`商品小时` 卡：

- 从「来源不可用」变成可用
- 出现「查看下钻」
- 下钻表/图出现 0–23 点趋势、高峰时段、支付金额、访客、推广花费

---

## 6. 建议执行顺序

### Phase 1：先让流量来源亮起来（成本最低）

1. 当前商品按需补 `sycm_item_flow_source_daily` 近 30 天。
2. 或把 `MAX_ITEMS` 从 50 提到 150（该商品 UV 排名 101）。
3. 验收：覆盖 ≥ 20 天、渠道数 ≥ 5。

### Phase 2：SKU（页面价值最高）

1. 确认 BI SKU 页是否支持单日筛选。
2. 建 `product_sku_daily` 表。
3. 当前商品按天回补 30 天（约 30 次请求）。
4. 验收：SKU 支付金额合计与 `daily_data` 对齐。

### Phase 3：地域（先确认访客字段）

1. 确认 BI 地域页是否有访客/买家。
2. 有：建表并按天回补；无：只做支付金额排名，改 capability requirements，不造假转化率。
3. 验收：省份数、支付金额合计。

### Phase 4：小时（先确认访客字段）

1. 确认 BI 时段页是否有访客/买家。
2. 有：建表并按天回补；无：只做支付金额小时分布。
3. 验收：24 小时、支付金额合计。

---

## 7. 落库后的自动联动

页面不需要为新表写新的展示逻辑，现有链路已经按表/字段自动判断：

```text
GET /api/products/:id/granular-capabilities
→ _granular_theme_status()
  - 表不存在 → source-unavailable
  - 表存在但缺必需列 → missing-fields
  - 表存在、有行、字段齐 → available
  - 字段部分缺失 → partial
→ 前端根据 capabilities 决定是否显示「查看下钻」
```

所以只要：

1. 表名正确：`product_sku_daily` / `product_region_daily` / `product_hourly`
2. 必需列齐全
3. 有当前商品、当前日期范围的行
4. 分析所需 measure 列有值

页面就会自动从「来源不可用」变成「数据可用/部分可用」。

流量来源则走：

```text
GET /api/sycm/item-flow/summary?item_id=...&belong=farthest&start=...&end=...
→ sycm_item_flow_source_daily
```

有行就亮，没行就「暂无流量来源数据」。

---

## 8. 需要先确认的 4 个决策

1. **日粒度还是期间聚合？**
   推荐日粒度（与现有表/接口一致）；如果按天采集成本不可接受，再改期间聚合表，但不要混写。
2. **地域/小时是否有访客数？**
   没有就只能做支付金额排名/分布，不能算转化率和高峰访客；需要改 capability requirements。
3. **采集范围？**
   推荐「当前商品按需 + 核心款优先 + TOP150 兜底」，不做全店全量单品级。
4. **采集方式？**
   按你的约束走可见页面 + UIA/导出；不要把现有 API 采集器直接扩量。现有 `collect_sycm_item_flow_v6.py` 是 API 链路，只能作为历史数据来源，不应作为新方案的默认扩展。

---

## 9. 最小验收清单

- [ ] 流量来源：该商品 `belong=farthest` 覆盖 ≥ 20 天，渠道数 ≥ 5
- [ ] SKU：`product_sku_daily` 存在，当前商品 ≥ 20 天，支付金额合计对齐
- [ ] 地域：`product_region_daily` 存在，当前商品 ≥ 20 天，省份数 ≥ 20
- [ ] 小时：`product_hourly` 存在，当前商品 ≥ 20 天，每天 24 小时
- [ ] `granular-capabilities` 三个 theme 的 `availability` 不再是 `source-unavailable`
- [ ] 页面三张卡出现「查看下钻」，下钻表有真实行
- [ ] 所有合计与 `daily_data` 对齐；不对齐时页面标「部分可用」，不标 full
