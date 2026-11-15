# -*- coding: utf-8 -*-
"""竞店新品监控（new_item_*）的数据访问与入库。

定位（与相邻两张表的分工）：
    sycm_market_item_rank    类目商品榜 —— 「这个类目谁卖得好」按成交/GMV 排名
    market_snapshot_rival_*  竞店竞品周期榜 —— 浏览器插件导出的周期榜单
    new_item_*（本模块）      竞店**新品** —— 「这个竞店最近上了什么」

为什么单独建表而不是塞进 sycm_market_item_rank：
    两者的**排序口径根本不同**。商品榜是 rankType=gmv（卖得好才上榜），
    新品监控是 orderType=first_new（按上架时间倒序，几乎不含销量门槛）。
    混在一张表里，任何按 rank 聚合的查询都会把「新品第 1」误当成「类目第 1」。
    新产品也不在类目榜里出现（新品没销量），所以它只能补充、不能替代。

数据来源：E:\\fatiaocheng\\CloakBrowser-Free-146 那套多竞店采集的 monitor.sqlite
（`stores.dataset_json` 每次采集的完整数据集 + `product_snapshots` 历史快照）。
本模块**只读**那个库，写入本库的 new_item_*。

设计约束（与 sycm_repo 一致）：
- 缺失显式返回 None / 空列表 / coverage 字段，不把缺失当零值。
- 表名/列名硬编码白名单，值一律参数化。
- 同一 (店, 商品, 采集时间) 幂等；**较旧的采集时间不能覆盖较新的**。
"""

import json
from datetime import date, datetime, timedelta, timezone

from db import get_connection

# 新品监控的工作集：这些表由 collectors/collect_new_item_monitor.py 建立。
NEW_ITEM_TABLES = ('new_item_store', 'new_item_snapshot', 'new_item_run')

NEW_ITEM_SCHEMA = '''
CREATE TABLE IF NOT EXISTS new_item_store (
    store_id     TEXT PRIMARY KEY,
    store_name   TEXT NOT NULL,
    source_host  TEXT,
    item_count   INTEGER DEFAULT 0,
    last_success TEXT,
    sales_basis  TEXT,
    created_at   TEXT DEFAULT CURRENT_TIMESTAMP,
    updated_at   TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS new_item_snapshot (
    store_id     TEXT NOT NULL,
    item_id      TEXT NOT NULL,
    captured_at  TEXT NOT NULL,
    rank_in_store INTEGER,
    title        TEXT,
    price        REAL,
    price_note   TEXT,
    sales_text   TEXT,
    sales_value  REAL,
    sales_exact  INTEGER DEFAULT 1,
    activity     TEXT,
    activity_tags TEXT,
    pic_url      TEXT,
    item_url     TEXT,
    sort_mode    TEXT DEFAULT 'first_new',
    list_api     TEXT,
    PRIMARY KEY (store_id, item_id, captured_at)
);

CREATE INDEX IF NOT EXISTS idx_new_item_snapshot_captured
    ON new_item_snapshot (captured_at);
CREATE INDEX IF NOT EXISTS idx_new_item_snapshot_item
    ON new_item_snapshot (item_id);

CREATE TABLE IF NOT EXISTS new_item_run (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    status      TEXT NOT NULL,
    store_count INTEGER DEFAULT 0,
    row_count   INTEGER DEFAULT 0,
    source_path TEXT,
    message     TEXT
);

'''


# 后加的列：新建表已含，老库靠 ALTER 补齐。
# `CREATE TABLE IF NOT EXISTS` 不会给**已存在**的表补列，漏了这段老库会缺列，
# 表现为「字段全 None」而不是报错，极难排查。
ADDED_COLUMNS = (
    ('new_item_snapshot', 'sales_exact', 'sales_exact INTEGER DEFAULT 1'),
    ('new_item_store', 'sales_basis', 'sales_basis TEXT'),
)


def ensure_new_item_schema(conn):
    """幂等建表 + 老库补列。收集器与测试共用，避免两边表结构漂移。"""
    conn.executescript(NEW_ITEM_SCHEMA)
    for table, column, ddl in ADDED_COLUMNS:
        columns = {row[1] for row in conn.execute(f'PRAGMA table_info({table})').fetchall()}
        if column not in columns:
            conn.execute(f'ALTER TABLE {table} ADD COLUMN {ddl}')
    return True


def _text(value):
    if value is None:
        return ''
    return str(value).strip()


def _number(value):
    """数字解析。空串/纯文字返回 None —— 不能让「没有价格」被算成 0 元。"""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    raw = _text(value)
    if not raw:
        return None
    cleaned = ''.join(ch for ch in raw if ch.isdigit() or ch in '.-')
    if not cleaned or cleaned in ('-', '.'):
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def _integer(value):
    number = _number(value)
    if number is None:
        return None
    return int(round(number))


def _sales_value(sales_text):
    """「23人付款」→ 23。

    分档值单独标记：页面写 `100+人付款`、`4万+人付款` 时那是**下界**，
    不是精确值。把它当精确数字参与排名/增长计算会系统性偏低，
    下游必须能用 `sales_exact` 区分开。
    """
    return _number(sales_text)


def _sales_exact(sales_text):
    """销量是否为精确值。带 `+` 或「万」的都是分档/量级，返回 False。"""
    text = _text(sales_text)
    if not text:
        return False
    if '+' in text or '＋' in text:
        return False
    if '万' in text or '亿' in text:
        return False
    return _sales_value(text) is not None


def normalize_item(raw, store_id, store_name):
    """把采集端的原始 item（中文键）归一成稳定结构；无 ID 无标题的丢弃。"""
    if not isinstance(raw, dict):
        return None
    item_id = _text(raw.get('商品ID'))
    title = _text(raw.get('商品标题'))
    if not item_id and not title:
        return None
    tags = _text(raw.get('活动原始标签'))
    sales_text = _text(raw.get('销量'))
    return {
        'store_id': _text(store_id),
        'store_name': _text(store_name),
        'item_id': item_id,
        'rank_in_store': _integer(raw.get('排名')),
        'title': title,
        'price': _number(raw.get('当前价')),
        'price_note': _text(raw.get('价格说明')),
        'sales_text': sales_text,
        'sales_value': _sales_value(sales_text),
        'sales_exact': _sales_exact(sales_text),
        'activity': _text(raw.get('报名活动_展示')),
        'activity_tags': ','.join(tag.strip() for tag in tags.split(',') if tag.strip()),
        'pic_url': _text(raw.get('商品图片')),
        'item_url': _text(raw.get('商品链接')),
        'sort_mode': _text(raw.get('排序参数')) or 'first_new',
        'list_api': _text(raw.get('列表接口')),
        'captured_at': _text(raw.get('抓取时间')) or None,
    }


def load_monitor_db(monitor_db_path):
    """只读打开竞品采集库，返回 [{store_id, store_name, host, captured_at, items[]}]。

    单店 dataset_json 坏掉只跳过该店，不影响其它店 —— 采集库是外部产物，
    不能让它的一条脏数据阻断整批导入。
    """
    conn = get_connection(monitor_db_path)
    try:
        rows = conn.execute(
            'SELECT id, name, dataset_json, updated_at FROM stores ORDER BY updated_at DESC'
        ).fetchall()
    finally:
        conn.close()

    stores = []
    for row in rows:
        payload = row['dataset_json'] if isinstance(row, dict) else row[2]
        if not payload:
            continue
        try:
            dataset = json.loads(payload)
        except (TypeError, ValueError):
            continue
        metadata = dataset.get('metadata') or {}
        items = dataset.get('items') or []
        if not items:
            continue
        store_id = _text(row['id'] if isinstance(row, dict) else row[0])
        store_name = _text(row['name'] if isinstance(row, dict) else row[1])
        stores.append({
            'store_id': store_id,
            'store_name': store_name,
            'host': _text(metadata.get('host')),
            'captured_at': _text(metadata.get('capturedAt'))
                           or _text(row['updated_at'] if isinstance(row, dict) else row[3]),
            'items': items,
        })
    return stores


def load_monitor_history(monitor_db_path):
    """读竞品采集库的**历史快照**（product_snapshots），并按店取回累计口径。

    ⚠ 这张表才是算「入池以来增长」的依据。
    `stores.dataset_json` 只是每店最新一份横截面（33 店 × 100 件），**没有历史**；
    早先只读 dataset_json 时得出「每个商品只被采到一次、算不了增长」是错的 ——
    product_snapshots 里有 352 个采集时点、单商品最多 18 次记录。

    同时带回每店的 `potential_sales_basis`（累计口径）：口径未确认的店
    不能算增长率，这个字段决定该店所有商品是否判「数据不足」。

    @returns {list[dict]}:
        {store_id, item_id, store_name, basis, points: [{captured_at, ...}]}
    """
    conn = get_connection(monitor_db_path)
    try:
        # 口径挂在 dataset_json.metadata.potentialSalesBasis 上
        store_rows = conn.execute('SELECT id, name, dataset_json FROM stores').fetchall()
        rows = conn.execute(
            '''SELECT store_id, item_id, captured_at, rank_value,
                      sales_text, sales_value, price_text
                 FROM product_snapshots
                ORDER BY store_id, item_id, captured_at'''
        ).fetchall()
    finally:
        conn.close()

    store_meta = {}
    for row in store_rows:
        get = (lambda key, idx: row[key] if isinstance(row, dict) else row[idx])
        store_id = _text(get('id', 0))
        store_meta[store_id] = {'store_name': _text(get('name', 1)), 'basis': None}

    # 累计口径不是从 dataset_json 读的，而是**人工核实的独立登记**：
    # collection_meta 表的 `salesBasis:<storeId>` 记录（操作人 + 依据 + 确认时间），
    # 采集流程永不改写它（见 fatiaocheng 的 sales-basis.mjs）。
    # 口径决定该店所有商品能否计算增长率 —— 未登记就是「待确认」，不能算。
    basis_rows = []
    try:
        meta_conn = get_connection(monitor_db_path)
        try:
            has_meta = meta_conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='collection_meta'"
            ).fetchone()
            if has_meta:
                basis_rows = meta_conn.execute(
                    "SELECT key, value FROM collection_meta WHERE key LIKE 'salesBasis:%'"
                ).fetchall()
        finally:
            meta_conn.close()
    except Exception:  # noqa: BLE001 - 口径表缺失时按「全部未确认」处理
        basis_rows = []

    for row in basis_rows:
        key = row['key'] if isinstance(row, dict) else row[0]
        value = row['value'] if isinstance(row, dict) else row[1]
        store_id = str(key).split('salesBasis:', 1)[-1]
        try:
            record = json.loads(value)
        except (TypeError, ValueError):
            continue
        if store_id in store_meta and isinstance(record, dict):
            store_meta[store_id]['basis'] = _text(record.get('basis')) or None

    grouped = {}
    for row in rows:
        get = (lambda key, idx: row[key] if isinstance(row, dict) else row[idx])
        store_id = _text(get('store_id', 0))
        item_id = _text(get('item_id', 1))
        captured_at = _text(get('captured_at', 2))
        if not store_id or not item_id or not captured_at:
            continue
        sales_text = _text(get('sales_text', 4))
        key = (store_id, item_id)
        entry = grouped.get(key)
        if entry is None:
            meta = store_meta.get(store_id, {})
            entry = {
                'store_id': store_id,
                'item_id': item_id,
                'store_name': meta.get('store_name', ''),
                'basis': meta.get('basis'),
                'points': [],
            }
            grouped[key] = entry
        entry['points'].append({
            'captured_at': captured_at,
            'rank_value': _integer(get('rank_value', 3)),
            'sales_text': sales_text,
            'sales_value': _number(get('sales_value', 5)) if get('sales_value', 5) is not None else _sales_value(sales_text),
            'sales_exact': _sales_exact(sales_text),
            'price_text': _text(get('price_text', 6)),
            'price_value': _number(get('price_text', 6)),
        })
    return list(grouped.values())


def save_new_item_batch(conn, stores, source_path=''):
    """把一个采集批次的全部店铺写入 new_item_*，返回统计。

    幂等键是 (store_id, item_id, captured_at)：
    同一采集时间重跑是覆盖（采集端重试），不同时间是**新增一版快照**。
    这里刻意不做「按店整删」—— 历史快照要留着算「进来了多久、还在不在前 100」。
    """
    ensure_new_item_schema(conn)
    started_at = datetime.now().isoformat(timespec='seconds')
    cursor = conn.cursor()
    cursor.execute(
        'INSERT INTO new_item_run (started_at, status, source_path) VALUES (?, ?, ?)',
        (started_at, 'running', _text(source_path)),
    )
    run_id = cursor.lastrowid

    total_rows = 0
    store_count = 0
    try:
        for store in stores:
            store_id = store.get('store_id')
            store_name = store.get('store_name')
            captured_at = store.get('captured_at')
            if not store_id or not captured_at:
                continue   # 没有采集时间就无法定位快照版本，宁可跳过
            normalized = []
            for raw in store.get('items') or []:
                item = normalize_item(raw, store_id, store_name)
                if item and item['item_id']:
                    normalized.append(item)
            if not normalized:
                continue

            cursor.execute(
                '''INSERT INTO new_item_store
                       (store_id, store_name, source_host, item_count, last_success, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT(store_id) DO UPDATE SET
                       store_name   = excluded.store_name,
                       source_host  = excluded.source_host,
                       item_count   = excluded.item_count,
                       last_success = excluded.last_success,
                       updated_at   = excluded.updated_at''',
                (store_id, store_name, store.get('host'), len(normalized),
                 captured_at, datetime.now().isoformat(timespec='seconds')),
            )

            for item in normalized:
                cursor.execute(
                    '''INSERT INTO new_item_snapshot
                           (store_id, item_id, captured_at, rank_in_store, title, price,
                            price_note, sales_text, sales_value, sales_exact,
                            activity, activity_tags, pic_url, item_url, sort_mode, list_api)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(store_id, item_id, captured_at) DO UPDATE SET
                           rank_in_store = excluded.rank_in_store,
                           title         = excluded.title,
                           price         = excluded.price,
                           price_note    = excluded.price_note,
                           sales_text    = excluded.sales_text,
                           sales_value   = excluded.sales_value,
                           sales_exact   = excluded.sales_exact,
                           activity      = excluded.activity,
                           activity_tags = excluded.activity_tags,
                           pic_url       = excluded.pic_url,
                           item_url      = excluded.item_url,
                           sort_mode     = excluded.sort_mode,
                           list_api      = excluded.list_api''',
                    (item['store_id'], item['item_id'], captured_at, item['rank_in_store'],
                     item['title'], item['price'], item['price_note'], item['sales_text'],
                     item['sales_value'], 1 if item['sales_exact'] else 0,
                     item['activity'], item['activity_tags'],
                     item['pic_url'], item['item_url'], item['sort_mode'], item['list_api']),
                )
            total_rows += len(normalized)
            store_count += 1

        cursor.execute(
            '''UPDATE new_item_run
                  SET finished_at = ?, status = ?, store_count = ?, row_count = ?
                WHERE id = ?''',
            (datetime.now().isoformat(timespec='seconds'), 'ok', store_count, total_rows, run_id),
        )
    except Exception as error:  # noqa: BLE001 - 失败要留痕，交给调用方决定退出码
        cursor.execute(
            'UPDATE new_item_run SET finished_at = ?, status = ?, message = ? WHERE id = ?',
            (datetime.now().isoformat(timespec='seconds'), 'failed', str(error)[:500], run_id),
        )
        raise
    return {'run_id': run_id, 'stores': store_count, 'rows': total_rows}


# ───────────────────────── 查询（API 用） ─────────────────────────

def new_item_schema_ready(conn=None):
    """表是否已建。没建时 API 返回 available=false 而不是 500。"""
    owned = conn is None
    if owned:
        conn = get_connection()
    try:
        row = conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name IN "
            "('new_item_store','new_item_snapshot')"
        ).fetchone()
        count = row[0] if row else 0
        return count == 2
    finally:
        if owned:
            conn.close()


def latest_capture(conn=None):
    """全库最新采集时间 + 有快照的店数。

    注意 stores 是「库内**曾经**采到过数据的店数」，不是「最新一批的店数」——
    各店采集节奏不同（实测分 3 批、跨 30 小时），要看最新一批覆盖多少店
    用 batch_summary()。
    """
    owned = conn is None
    if owned:
        conn = get_connection()
    try:
        row = conn.execute(
            'SELECT MAX(captured_at) AS latest, COUNT(DISTINCT store_id) AS stores '
            'FROM new_item_snapshot'
        ).fetchone()
        if not row or not row['latest']:
            return {'latest': None, 'stores': 0}
        return {'latest': row['latest'], 'stores': row['stores']}
    finally:
        if owned:
            conn.close()


def store_list(conn=None):
    """竞店清单，带「最近一次带了多少新品」。"""
    owned = conn is None
    if owned:
        conn = get_connection()
    try:
        rows = conn.execute(
            '''SELECT s.store_id, s.store_name, s.source_host, s.item_count,
                      s.last_success,
                      (SELECT COUNT(*) FROM new_item_snapshot n
                        WHERE n.store_id = s.store_id) AS snapshot_rows
                 FROM new_item_store s
                ORDER BY s.last_success DESC, s.store_name'''
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        if owned:
            conn.close()


def new_items_at(captured_at=None, store_id='', limit=500, conn=None):
    """取某一批采集的新品明细。

    ⚠ 为什么不是「按精确 captured_at 过滤」：
        采集是**串行逐店**跑的（实测 33 家店落在 33 个不同时间戳上，
        从 12:00 到 12:26 之间陆续完成）。按精确时间戳查只会命中 1 家店，
        看起来"有数据"其实是把 33 家店的数据截成 1 家，是最隐蔽的一种错。

        正确做法：把同一次运行的各店快照当作**一批**。
        批次边界按 max(captured_at) 往前推一个窗口（默认 2 小时，
        采集手册里单批硬超时是 10 分钟/店、33 店串行，2 小时足够覆盖）。

    @param captured_at 批次锚点（通常是某店时间戳）；不给就用该店/全库最新时间
    @param store_id    只取某一家店。**锚点会跟着这家店走** ——
                       只看一家店时用它自己的最新采集时间，否则「某店上次采得早」
                       会被全局最新窗口挡在外面，表现为"这家店没数据"。
    @param limit       返回上限
    """
    owned = conn is None
    if owned:
        conn = get_connection()
    try:
        anchor = captured_at or _anchor_for(conn, store_id)
        if not anchor:
            return {'captured_at': None, 'window': None, 'rows': []}
        window_start = _batch_window_start(anchor, conn)

        sql = (
            'SELECT n.store_id, s.store_name, n.item_id, n.captured_at, n.rank_in_store, '
            '       n.title, n.price, n.price_note, n.sales_text, n.sales_value, n.sales_exact, '
            '       n.activity, n.pic_url, n.item_url '
            '  FROM new_item_snapshot n '
            '  LEFT JOIN new_item_store s ON s.store_id = n.store_id '
            ' WHERE n.captured_at >= ? AND n.captured_at <= ?'
        )
        params = [window_start, anchor]
        if store_id:
            sql += ' AND n.store_id = ?'
            params.append(store_id)
        # 同一店同一商品在同一批里可能有多版（重采），只留最新那版
        sql += (
            '   AND n.captured_at = (SELECT MAX(m.captured_at) FROM new_item_snapshot m '
            '                        WHERE m.store_id = n.store_id AND m.item_id = n.item_id)'
            ' ORDER BY n.store_id, n.rank_in_store LIMIT ?'
        )
        params.append(int(limit))
        rows = conn.execute(sql, params).fetchall()
        return {'captured_at': anchor, 'window': window_start,
                'rows': [dict(row) for row in rows]}
    finally:
        if owned:
            conn.close()


def _anchor_for(conn, store_id=''):
    """批次锚点：指定店就用该店最新采集时间，否则用全库最新。"""
    if store_id:
        row = conn.execute(
            'SELECT MAX(captured_at) AS latest FROM new_item_snapshot WHERE store_id = ?',
            (store_id,),
        ).fetchone()
        if row and row['latest']:
            return row['latest']
        return None
    return latest_capture(conn).get('latest')


def _batch_window_start(anchor, conn, hours=2):
    """批次起点：锚点往前 hours 小时。

    ⚠ 必须返回与库里**同格式**的字符串（采集端写的是 `...Z` 结尾）。
    否则 SQLite 的字符串比较会跨格式失配：`2026-11-01T10:26:02+00:00`
    和 `2026-11-01T12:00:00.000Z` 无法正确比较，窗口会静默失效
    （实测表现：明明有 33 家店，却只查回 1 家）。
    """
    text = str(anchor)
    try:
        anchor_dt = datetime.fromisoformat(text.replace('Z', '+00:00'))
    except ValueError:
        return text
    start = anchor_dt - timedelta(hours=hours)
    if start.tzinfo is not None:
        start = start.astimezone(timezone.utc).replace(tzinfo=None)
    return start.isoformat() + 'Z'


def batch_summary(captured_at=None, conn=None):
    """批次概览：这次采集覆盖了多少店、多少商品、最早/最晚时间。

    用于前端在「新品监控」页显示"这是一批 33 家店的数据"，
    而不是让人对着一家店的数据以为那就是全量。
    """
    owned = conn is None
    if owned:
        conn = get_connection()
    try:
        anchor = captured_at or (latest_capture(conn).get('latest'))
        if not anchor:
            return {'captured_at': None, 'window_start': None, 'stores': 0, 'items': 0}
        window_start = _batch_window_start(anchor, conn)
        row = conn.execute(
            '''SELECT COUNT(DISTINCT store_id) AS stores,
                      COUNT(DISTINCT item_id)  AS items,
                      MIN(captured_at) AS window_start,
                      MAX(captured_at) AS window_end
                 FROM new_item_snapshot
                WHERE captured_at >= ? AND captured_at <= ?''',
            (window_start, anchor),
        ).fetchone()
        return {
            'captured_at': anchor,
            'window_start': row['window_start'] if row else None,
            'window_end': row['window_end'] if row else None,
            'stores': row['stores'] if row else 0,
            'items': row['items'] if row else 0,
        }
    finally:
        if owned:
            conn.close()


def new_item_appearances(item_id, conn=None):
    """单个商品在各店新品列表里出现的时间线（判断「这个新品铺了几个店」）。"""
    owned = conn is None
    if owned:
        conn = get_connection()
    try:
        rows = conn.execute(
            '''SELECT store_id, captured_at, rank_in_store, price, sales_value
                 FROM new_item_snapshot WHERE item_id = ? ORDER BY captured_at''',
            (_text(item_id),),
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        if owned:
            conn.close()


def expected_days(start_date, end_date):
    try:
        return max(1, (date.fromisoformat(end_date) - date.fromisoformat(start_date)).days + 1)
    except (TypeError, ValueError):
        return None


def save_history_points(conn, history, source_path=''):
    """把历史快照点写入 new_item_snapshot。

    `stores.dataset_json` 只有每店最新一份横截面；要算「入池以来增长」
    必须把 product_snapshots 的完整时间序列也落库，否则页面只有一个点，
    判定全是「没有历史」。

    与 save_new_item_batch 共用同一张表和同一个幂等键
    (store_id, item_id, captured_at)，互不冲突：
    批次写入的是最新一份，历史写入的是同商品更早的时间点。

    ⚠ 这里只补「已是该商品更早时间点」的记录，不会覆盖已有的最新快照
    （最新快照带标题/活动/主图，历史点没有那些字段）。
    """
    ensure_new_item_schema(conn)
    cursor = conn.cursor()
    written = 0
    for entry in history:
        store_id = entry.get('store_id')
        item_id = entry.get('item_id')
        if not store_id or not item_id:
            continue
        for point in entry.get('points') or []:
            captured_at = point.get('captured_at')
            if not captured_at:
                continue
            # 已存在就跳过：保证不覆盖带标题的批次行
            exists = cursor.execute(
                'SELECT 1 FROM new_item_snapshot WHERE store_id=? AND item_id=? AND captured_at=?',
                (store_id, item_id, captured_at),
            ).fetchone()
            if exists:
                continue
            cursor.execute(
                '''INSERT INTO new_item_snapshot
                       (store_id, item_id, captured_at, rank_in_store, title, price,
                        price_note, sales_text, sales_value, sales_exact,
                        activity, activity_tags, pic_url, item_url, sort_mode, list_api)
                   VALUES (?, ?, ?, ?, '', ?, '', ?, ?, ?, '', '', '', '', 'history', '')''',
                (store_id, item_id, captured_at, point.get('rank_value'),
                 point.get('price_value'), point.get('sales_text'),
                 point.get('sales_value'), 1 if point.get('sales_exact') else 0),
            )
            written += 1
    return written


def new_item_history(conn=None):
    """把库里的快照按商品归组成时间序列，附带该店已登记的累计口径。

    口径从 new_item_store.sales_basis 读 —— 未登记的店保持缺失，
    判定层会按「待确认」处理，不给增长率。
    """
    owned = conn is None
    if owned:
        conn = get_connection()
    try:
        basis = load_sales_basis(conn)
        names = {
            row['store_id']: row['store_name']
            for row in conn.execute('SELECT store_id, store_name FROM new_item_store').fetchall()
        }
        rows = conn.execute(
            '''SELECT store_id, item_id, captured_at, rank_in_store,
                      sales_text, sales_value, sales_exact, price
                 FROM new_item_snapshot
                ORDER BY store_id, item_id, captured_at'''
        ).fetchall()
    finally:
        if owned:
            conn.close()

    grouped = {}
    for row in rows:
        key = (row['store_id'], row['item_id'])
        entry = grouped.get(key)
        if entry is None:
            entry = {
                'store_id': row['store_id'],
                'item_id': row['item_id'],
                'store_name': names.get(row['store_id'], ''),
                'basis': basis.get(row['store_id']),
                'points': [],
            }
            grouped[key] = entry
        entry['points'].append({
            'captured_at': row['captured_at'],
            'rank_value': row['rank_in_store'],
            'sales_text': row['sales_text'] or '',
            'sales_value': row['sales_value'],
            'sales_exact': bool(row['sales_exact']),
            'price_value': row['price'],
        })
    return list(grouped.values())


def backfill_item_identity(conn, stores):
    """把「标题/图/活动/价格」从 dataset_json 补到该商品的所有历史行上。

    为什么需要：历史快照表（product_snapshots）只有数字化的销量/价格/排名，
    没有标题和图片；这些字段只存在于 dataset_json。
    而 dataset_json 每个店只含**当前最新 100 件**，很多商品的历史行因此没有标题，
    卡片上只剩一串 ID。

    做法：按 (store_id, item_id) 把 dataset_json 里的商品信息广播到该商品的
    全部快照行（历史行 + 最新行），只填**为空**的字段，不覆盖已有值。
    """
    fillable = ('title', 'pic_url', 'item_url', 'activity', 'activity_tags', 'price_note')
    updated = 0
    for store in stores:
        store_id = store.get('store_id')
        if not store_id:
            continue
        for raw in store.get('items') or []:
            item_id = _text(raw.get('商品ID'))
            if not item_id:
                continue
            values = {
                'title': _text(raw.get('商品标题')),
                'pic_url': _text(raw.get('商品图片')),
                'item_url': _text(raw.get('商品链接')),
                'activity': _text(raw.get('报名活动_展示')),
                'activity_tags': _text(raw.get('活动原始标签')),
                'price_note': _text(raw.get('价格说明')),
            }
            # 只补空字段：已有值（最新行本来就带）不动
            assignments = ', '.join(
                f"{column} = CASE WHEN COALESCE({column}, '') = '' THEN ? ELSE {column} END"
                for column in fillable
            )
            cursor = conn.execute(
                f'UPDATE new_item_snapshot SET {assignments} WHERE store_id = ? AND item_id = ?',
                (*[values[column] for column in fillable], store_id, item_id),
            )
            updated += cursor.rowcount or 0
    return updated
    """记住各店的累计口径（人工核实结果的本地快照）。

    口径本身是人工核实的，**不由采集自动判定**；这里只把采集库里
    `collection_meta` 的登记结果同步一份过来，供本地判定使用。
    未登记的店保持缺失 → 判定时按「待确认」处理，不算增长率。
    """
    ensure_new_item_schema(conn)
    saved = 0
    for store_id, basis in (basis_map or {}).items():
        if not store_id:
            continue
        if basis:
            conn.execute(
                'UPDATE new_item_store SET sales_basis = ? WHERE store_id = ?',
                (basis, store_id),
            )
            saved += 1
    return saved


def save_sales_basis(conn, basis_map):
    """记住各店的累计口径（人工核实结果的本地快照）。

    口径本身是人工核实的，**不由采集自动判定**；这里只把采集库里
    `collection_meta` 的登记结果同步一份过来，供本地判定使用。
    未登记的店保持缺失 → 判定时按「待确认」处理，不算增长率。
    """
    ensure_new_item_schema(conn)
    saved = 0
    for store_id, basis in (basis_map or {}).items():
        if not store_id or not basis:
            continue
        conn.execute(
            'UPDATE new_item_store SET sales_basis = ? WHERE store_id = ?',
            (basis, store_id),
        )
        saved += 1
    return saved


def load_sales_basis(conn=None):
    """读本地口径快照 → {store_id: basis}。没有登记的店不会出现在结果里。"""
    owned = conn is None
    if owned:
        conn = get_connection()
    try:
        rows = conn.execute(
            'SELECT store_id, sales_basis FROM new_item_store WHERE sales_basis IS NOT NULL'
        ).fetchall()
        return {row['store_id']: row['sales_basis'] for row in rows if row['sales_basis']}
    finally:
        if owned:
            conn.close()
