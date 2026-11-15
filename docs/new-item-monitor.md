# 竞店新品监控（new_item_*）

市场分析下的**新品维度**：33 家竞店各自最近上了什么。

## 和相邻两张表的分工（最要紧的一条）

| 表 | 排序口径 | 回答的问题 |
|---|---|---|
| `sycm_market_item_rank` | `rankType=gmv` 类目商品榜 | **谁卖得好** |
| `market_snapshot_rival_*` | 浏览器插件导出周期榜 | 竞店在类目里的位置 |
| **`new_item_*`** | `orderType=first_new` 店铺新品 | **谁最近上了什么** |

**为什么必须单独建表，不能并进 `sycm_market_item_rank`：**
两者排序口径根本不同。商品榜是「卖得好才上榜」，新品榜是「按上架时间倒序」。
混在一张表里，任何按 `rank` 聚合的查询都会把「新品第 1」误当成「类目第 1」。

反过来也一样：**新品通常还没销量，进不了类目榜**，所以新品监控只能补充、不能替代。

## 数据从哪来

由**外部多竞店采集流水线**产出（不在本项目里）：

```
E:\fatiaocheng\CloakBrowser-Free-146\output\tmall-newest\apple-site\data\monitor.sqlite
```

那套采集走淘宝店铺页的 `h5/mtop.taobao.shop.simple.item.fetch`（`orderType=first_new`），
已有串行锁、失败重试、身份校验、防覆盖规则，稳定每日运行。
本项目**只读**它，不重造采集。

## 用法

```bash
# 导入竞品采集库 → dashboard.db 的 new_item_*
py collectors/collect_new_item_monitor.py

# 只看不写
py collectors/collect_new_item_monitor.py --dry-run

# 指向别的采集库
py collectors/collect_new_item_monitor.py --monitor-db <path>
```

环境变量：`NEW_ITEM_MONITOR_DB`、`NEW_ITEM_SOURCE_PATH`（后者优先级更高）。

## API

| 端点 | 作用 |
|---|---|
| `GET /api/new-item/status` | 最新批次覆盖多少店、库内共多少店、口径说明 |
| `GET /api/new-item/stores` | 竞店清单（含快照行数、最后采集时间） |
| `GET /api/new-item/items` | 某批新品明细，`?store_id=` `?captured_at=` `?limit=` |
| `GET /api/new-item/item/<id>/appearances` | 单商品跨店出现时间线 |

## 两个必须知道的口径

### 1. `rank_in_store` 不是类目排名

它是**店内按上新时间倒序的名次**（1 = 该店最新上的）。
所有响应都带 `rank_semantics: "store_newest_order"` 和说明文案，就是防止被误读。

### 2. 一批 ≠ 全部竞店

采集是**串行逐店**跑的，每家店一个时间戳。实测 33 家店分 3 批、跨 30 小时：

| 批次 | 时间 | 店数 |
|---|---|---|
| 第 1 批 | 11-01 12:00–12:26 | 13 家 |
| 第 2 批 | 10-31 05:40–05:45 | 7 家 |
| 第 3 批 | 10-31 02:06–03:04 | 13 家 |

所以「最新一批 13 家」**不代表只有 13 家竞店**，也不代表其余 20 家没数据。
`/status` 会同时给出 `batch.stores`（本批）和 `total_stores_known`（库内全部）。

查单店时锚点会**跟着这家店走** —— 用该店自己的最新采集时间，
否则「某店上次采得早」会被全局最新窗口挡在外面，表现为「这家店没数据」。

## 实现要点（踩过的坑）

**批次窗口必须用与库内同格式的时间字符串。**
采集端写的是 `...Z` 结尾，如果窗口起点回写成 `+00:00`，SQLite 的字符串比较会跨格式失配，
窗口静默失效。实测表现：明明有 13 家店，只查回 1 家 —— 这种错最隐蔽，
因为**看起来是有数据的**，只是被截成了一家。`test_窗口起点与库内时间格式一致` 锁住这条。

**空价格是 None 不是 0。**
`float('')` 会抛错，但 `''.strip() or 0` 之类的写法会把「没有价格」变成「卖 0 元」，
直接带偏价格带分位数。

## 表结构

```sql
new_item_store     (store_id PK, store_name, source_host, item_count, last_success, ...)
new_item_snapshot  (store_id, item_id, captured_at, rank_in_store, title, price,
                    price_note, sales_text, sales_value, activity, activity_tags,
                    pic_url, item_url, sort_mode, list_api,
                    PRIMARY KEY (store_id, item_id, captured_at))
new_item_run       (id, started_at, finished_at, status, store_count, row_count, source_path, message)
```

幂等键 `(store_id, item_id, captured_at)`：同一采集时间重跑是覆盖，不同时间是**新增一版快照**。
刻意不做「按店整删」—— 历史快照要留着算「这个新品进来了多久、还在不在前 100」。

## 在采集中心里的位置

登记为 `source_key=new_item`，`publish_mode=batch_import`，`enabled=False`（不排进日常链）。

`enabled=False` 是有意的：数据由外部产线产出，本项目只做导入。
按 `scripts/collect_batches.py --validate` 的约束，**未排程的源必须显式 `enabled=False`**，
否则会被判成「注册了但从来不运行」的漂移（`test_disabled_sources_are_exactly_the_unscheduled_ones` 守这条）。

## 文件

```
repos/new_item_repo.py                     表结构 + 归一 + 入库 + 查询
collectors/collect_new_item_monitor.py     导入器
api/new_item_api.py                        API 蓝图
tests/test_new_item_monitor.py             20 个用例
```
