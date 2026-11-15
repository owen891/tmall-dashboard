# 核心款追踪页（core-tracking）实现与口径说明

> 建立日期：2026-10-26
> 分支：`codex/nui-ui-optimization`
> 本文补的是**此前缺失的文档**：本文件建立前，`docs/*.md` 中 grep「核心款」「core-tracking」无任何命中，该页面只有代码没有文档。
> 所有事实来自实际读取代码，行号对应当前工作区（未提交状态）。

## 1. 页面定位

| 项 | 值 | 来源 |
|---|---|---|
| 页面 key | `core-tracking` | `services/page_capability_service.py:138` |
| 路由 | `/core-tracking` | 同上 |
| 导航分组 | `商品` | 同上 |
| 图标 | `target` | 同上 |
| 核心问题 | 核心款每天的流量、转化、利润和推广效率是否达标 | `services/page_capability_service.py:140` |
| 数据域 | `product_daily` / `promotion_daily` / `product_master` | `services/page_capability_service.py:141` |
| 页类型 | `primary` | `services/page_capability_service.py:138` |

## 2. 文件清单（行数为实测）

| 文件 | 行数 | 职责 |
|---|---|---|
| `api/core_tracking_api.py` | 164 | 三个 GET 路由、参数校验、响应契约组装 |
| `services/core_tracking_service.py` | 617 | 取数与口径计算，模块 docstring 记录逐列对齐说明 |
| `frontend/ui_demo/pages/core-tracking.html` | 21 | 仅壳：引 CSS/JS，`data-ct-page` 容器 |
| `frontend/ui_demo/assets/core-tracking-live.js` | 991 | 页面结构由 `TmallUI` 工厂在 JS 内生成 |
| `frontend/ui_demo/assets/core-tracking.css` | 270 | 页面样式 |
| `tests/test_core_tracking_api.py` | 389 | 接口契约与口径测试 |

`core-tracking.html:13` 有明确注释：结构由组件工厂在 JS 里生成，避免与组件工厂漂移。所以 HTML 只有 21 行是设计选择，不是未完成的骨架。

## 3. 挂载点（四处，均已生效）

| 位置 | 内容 |
|---|---|
| `app.py:39` | `from api.core_tracking_api import core_tracking_bp` |
| `app.py:206` | `app.register_blueprint(core_tracking_bp)` |
| `services/application_pages.py:35` | 加入可路由页面集合 |
| `frontend/ui_demo/assets/shell.js:172` | 侧栏条目 `['core-tracking', '核心款追踪', 'target', 'core-tracking']` |
| `frontend/ui_demo/assets/shell.js:205` | 页面标题与副标题 |

## 4. 三个 API 端点

全部为 `GET`，全部只读。

### 4.1 `GET /api/core-tracking/products`

核心款清单（`api/core_tracking_api.py:59`）。

参数：

| 参数 | 必填 | 校验 | 默认 |
|---|---|---|---|
| `start` | 否 | `YYYY-MM-DD`，非法返回 422 | 未指定（由 `resolve_range` 解析，取库内最新日期往前 `DEFAULT_DAYS=30`） |
| `end` | 否 | 同上；`start > end` 返回 422 | 未指定 |
| `limit` | 否 | 整数，越界夹取到 `[1, 30]` | `DEFAULT_LIMIT=8` |

`start`/`end` 区间倒置**必须报错**，不能静默返回空列表——否则用户把日期填反，页面会显示「该区间没有可追踪的核心款」，把填错误报成没数据。见 `api/core_tracking_api.py:36-46` 的注释。

### 4.2 `GET /api/core-tracking/candidates`

选款器候选（`api/core_tracking_api.py:92`）。全店商品，**不受「核心款」标签收窄**，供「设为核心款」弹窗选款。

| 参数 | 必填 | 校验 | 默认 |
|---|---|---|---|
| `start` / `end` | 否 | `YYYY-MM-DD`，非法 422 | 未指定 |
| `limit` | 否 | 整数，夹取到 `[1, 200]` | `DEFAULT_LIMIT_PICKER=60` |
| `q` | 否 | 截断到 60 字符，匹配标题或商品 ID | 空串 |

### 4.3 `GET /api/core-tracking/daily`

单款逐日明细，对应飞书原表「一行一天」（`api/core_tracking_api.py:129`）。

| 参数 | 必填 | 校验 |
|---|---|---|
| `product_id` | **是** | 缺失返回 422 `缺少 product_id` |
| `start` / `end` | 否 | `YYYY-MM-DD`，非法 422 |

流量来源未采集时，`missing_fields` 含 `flow_source`，响应 `limitations` 追加说明：那些天的手淘推荐/直通车/引力魔方显示为空而**不是 0**。

### 4.4 响应契约

三个端点统一走 `api/api_response.py` 的 `success()`，带 `availability`、`filters`、`missing_inputs`、`limitations`、`evidence`、`assumptions`。`evidence` 里逐源列出 `row_count`（如 `daily_data`、`promotion_daily_facts`、`sycm_item_flow_source_daily`）。

## 5. 口径（列 → 字段 → 公式）

基础盘全部来自 `daily_data`（真实表，非视图，建表见 `db_migrations.py:84`）。

| 业务列 | 字段 | 公式 |
|---|---|---|
| 搜索 | `search_visitors` | `SUM(d.search_visitors)` |
| 访客 | `visitors` | `SUM(d.ipv)` |
| 加购 | `cart_users` | `SUM(d.cart_users)` |
| 单量 | `buyers` | `SUM(d.buyers)` |
| 坑产 | `gsv` | `SUM(d.payment_amount)` |
| 退款 | `refund_amount` | `SUM(d.refund_amount)` |
| 净坑产 | `net_gsv` | `gsv - refund_amount` |
| 利润 | `operating_profit` | `SUM(d.operating_profit)` |
| 毛利率 | `profit_rate` | `operating_profit / gsv` |
| 转化率 | `conversion_rate` | `buyers / visitors` |
| 加购率 | `cart_rate` | `cart_users / visitors` |
| 客单价 | `average_order_value` | `gsv / buyers` |
| UV 价值 | `uv_value` | `gsv / visitors` |

来源：`services/core_tracking_service.py:242-283`（`_summarize_row`）、`services/core_tracking_service.py:163-190`（`_base_totals` 的 SQL 别名）。

推广盘来自 `promotion_daily_facts`：

| 字段 | 公式 | 说明 |
|---|---|---|
| `ad_spend` | `COALESCE(万相台 channel='全部' 当日花费, 商品日报 ad_spend)` | 按天 COALESCE，不是先 SUM 再回退 |
| `expense_ratio` | `ad_spend / (gsv - refund_amount)` | **净坑产**口径 |
| `ad_roi`（总投产） | `归因成交金额 / ad_spend` | `promotion_daily_facts.attributed_payment_amount` |
| `direct_roi`（直接投产） | `直接成交金额 / ad_spend` | `promotion_daily_facts.direct_payment_amount` |
| `cart_cost`（加购成本） | `ad_spend / 推广加购数` | 分母是推广盘 `cart_adds`，不是基础盘 `cart_users` |
| `new_buyer_cost`（拉新成本） | `ad_spend / 推广新客数` | 分母是推广盘 `new_buyers` |
| `ad_cart_rate`（推广加购率） | `推广加购数 / 点击量` | 分母 `clicks` |

关键约束：汇总卡的推广效率指标，分子分母都限定在**截断后的清单内**，避免投产比被清单外的推广数据拉高；且分母取推广盘加购数/新客数，不取基础盘加购人数/支付新客数，否则汇总值会比任何单款都低。见 `services/core_tracking_service.py:331-337` 的注释。

流量来源来自 `sycm_item_flow_source_daily`：

| 字段 | 渠道 | 匹配条件 |
|---|---|---|
| `recommend_visitors` | `手淘推荐` | `channel_name='手淘推荐' AND IFNULL(parent_channel,'')=''`（只取顶层渠道） |
| `keyword_visitors` | `关键词推广`（直通车） | `channel_name='关键词推广'`（不限层级） |
| `crowd_visitors` | `人群推广`（引力魔方） | `channel_name='人群推广'`（不限层级） |

三列都是**访客数**，不是花费。流量来源是多触点口径，同一访客可计入多个渠道，所以「搜索 + 手淘推荐 + 直通车 + 引力魔方」之和可以大于「访客」，这与生意参谋页面表现一致，不是数据错误。见 `services/core_tracking_service.py:14-19`。

所有过滤都带 `belong = 'farthest'`（`FLOW_BELONG`，`services/core_tracking_service.py:40`）。

## 6. 选款规则（tag / auto 两模式）

`services/core_tracking_service.py:284-359`（`list_core_products`）：

1. 查 `product_tags` 是否有 `tag='核心款'`（`CORE_TAG`）的商品。
2. 有标签 → `mode='tag'`，从 `products` 出发 `LEFT JOIN daily_data`，`keep_zero=True`：**打了标签的核心款必须全部出现，哪怕区间内零成交**。理由写在 `services/core_tracking_service.py:296-298`——否则用户看不到它、点不到星标取消，弹窗还会把「已标记」误判成「未标记」。
3. 无标签 → `mode='auto'`，按区间坑产排序兜底，SQL 带 `HAVING SUM(d.payment_amount) > 0`，零成交商品不进清单（`services/core_tracking_service.py:189`）。此时响应 `limitations` 追加提示：还没有商品打「核心款」标签，当前按区间坑产 Top N 兜底排序。
4. 按 `gsv` 倒序，截断到 `limit`，`truncated` 标记是否被截断，`total_count` 是截断前数量。
5. 每款附 `trend`：近 7 天（`TREND_DAYS`）坑产序列，供清单画迷你趋势（`services/core_tracking_service.py:230-241`）。

`_tagged_product_ids` 查库异常时 `return []`（`services/core_tracking_service.py:80-92`），即标签表不可用会静默退化为 auto 模式，不报错。

## 7. 缺失数据的行为

| 情形 | 行为 |
|---|---|
| `daily_data` 完全无数据 | `available=False`、`mode=None`、`missing_inputs=['daily_data']`，不抛异常 |
| 流量来源表缺失/查询失败 | `_flow_totals` / `_flow_by_date` 捕获异常返回 `{}`，三个流量列为 `null`（不是 0） |
| 推广表无 `channel='全部'` 行 | 回退 `daily_data.ad_spend` |
| 分母为 0 或缺失 | `_ratio` 返回 `None`，绝不返回 0 冒充有效值（`services/core_tracking_service.py:49-58`） |

## 8. 能力声明（页面能力表）

`services/page_capability_service.py:226-228` 三条：

| key | label | mode | support_level | api_endpoints |
|---|---|---|---|---|
| `core-tracking.view` | 查看核心款清单 | observe | supported | `GET /api/core-tracking/products` |
| `core-tracking.daily` | 查看核心款逐日明细 | analyze | conditional | `GET /api/core-tracking/daily` |
| `core-tracking.mark` | 标记核心款 | mutate | conditional | `GET /api/core-tracking/candidates`、`POST /api/products/batch-tags`、`DELETE /api/products/batch-tags` |

`core-tracking.mark` 的 `GET /api/core-tracking/candidates` 是本次（2026-10-26）补上的：该端点此前已在 `frontend/ui_demo/assets/core-tracking-live.js:599` 被调用、在 `tests/test_core_tracking_api.py:326` 被测试，但页面能力表没有声明，属于真实在用却漏登记。选款器是「标记核心款」这个操作的读取半边，所以登记在 `mark` 而非新增一条 capability，避免虚增能力条目。

`validate_registry()` 只校验「声明的端点必须真实存在于 Flask url_map」（`services/page_capability_service.py:410-420`），**不校验反方向**（真实路由是否都被声明），所以漏声明不会让门禁失败——这也解释了它为什么能一直漏着。

## 9. 验证

```powershell
cd E:\www\tmall-dashboard
py -3 -m unittest tests.test_core_tracking_api -v
py -3 -m unittest tests.test_page_capability_service -v
```

`tests/test_page_capability_service.py:97`（`test_registry_endpoints_match_real_flask_routes`）会跑 `validate_registry(self.app)` 并要求 `errors == []`、`endpoint_missing == []`，是本次改动的直接门禁。

## 10. 已知边界（未覆盖，不要当成已实现）

1. 页面没有导出能力：三条 capability 里没有 `export` 模式条目，`/api/core-tracking/*` 也没有导出端点。
2. 没有分页：`products` 靠 `limit` 夹取上限 30，超出部分用 `truncated` + `total_count` 告知，不能翻页取完。
3. `candidates` 只列出**该区间内有商品日报**的商品（响应 `assumptions` 已声明），区间内完全无日报的商品选不到。
4. `belong = 'farthest'` 是硬编码过滤，页面不提供切换归属口径的入口。
5. `_tagged_product_ids` 与两个 flow 函数吞异常（`except Exception: return []` / `{}`），标签表或流量来源表结构变更会静默降级为「无标签」或「流量列为空」，不会报错——排查这类问题时先看这两处。

## 11. 文档状态

本文件建立前，`docs/` 下 31 个 markdown 无一提及核心款追踪（`Select-String -Path docs\*.md -Pattern "核心款|core-tracking"` 无输出）。`docs/BI_REPLICATION_BACKLOG_20261024.md` 只覆盖到第五批视窗体系，未收录本页。是否需要把本页挂进 backlog 由 Chief 决定。
