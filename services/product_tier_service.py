"""商品分层六档计算（XMind「推广策略-动作分析-商品分层」口径）。

口径来源
--------
用户 2026-10-28 定案的推广复盘 XMind（`E:\\桌面\\1008\\推广复盘.xmind`）：

    引流款  日均净销 > 900 且 30天连带率 > 25% 且 30天复购率 5%~10%
    潜力款  飞书「26年秋冬天猫产品梳理」在册款，扣除已判引流款的
    利润款  日均成交额 >= 150
    动销款  30 天有动销（兜底）
    滞销款  30 天无动销，季节款除外
    季节待发 30 天无动销的季节款

三条硬约束（都是踩过坑之后订正的，改之前先读）：

1. **费比不参与分档**。XMind 里的 30-40% / 10-20% / 5% 是分档**之后**的投放
   目标（`TIER_TARGET`），拿它当初筛会把「不推广的盈利款」全推成利润款，
   正是 2026-10 复盘页那张畸形分布卡的成因（利润款 63%、其他 36%）。
2. **两个日均口径不能混**。XMind 原文引流款写的是「日均净销」（扣退款），
   利润款写的是「日均 150 元+」（运营后台看的是成交额）。净销口径下动销款
   日均 ≥150 的恒为 0 个，用户会直接质疑「很多动销款日均都超 150」。
3. **潜力款只认飞书名单**。不做环比推断、不做任何自动补位——名单是运营定的
   （`data/product_tier_feishu.csv`），算法只负责扣掉已判引流款的。

数据来源
--------
- 30 天窗口事实：`daily_data`（net_sales / payment_amount）
- 连带率 / 复购率 / 连带子类目数：`dmp_shop_item_indicators`（滚动快照，
  必须与窗口天数对齐，见 `services/dmp_item_metrics.py`）
- 飞书在册名单 + 月目标：`data/product_tier_feishu.csv`（本地运营数据）

全部只读。任一数据源缺失时对应档位降级判定并在 `limitations` 里如实披露，
绝不拿默认值冒充。
"""

from __future__ import annotations

import csv
import logging
from datetime import date, datetime, timedelta
from pathlib import Path

from services.dmp_item_metrics import resolve_dmp_snapshot
from services.tier_source import ALGORITHM_TIER_SOURCES, TIER_SOURCE_XMIND, is_tier_locked

_log = logging.getLogger(__name__)

DATA_DIR = Path(__file__).resolve().parents[1] / 'data'
FEISHU_PLAN_PATH = DATA_DIR / 'product_tier_feishu.csv'

TIER_WINDOW_DAYS = 30

# 六档顺序即看板展示顺序（金额降序之外稳定的业务次序）。
TIER_ORDER = ('引流款', '潜力款', '利润款', '动销款', '滞销款', '季节待发')

# 分档之后的投放目标（费比上限 %）。只用于提示，不参与判定。
TIER_TARGET = {
    '引流款': 40,
    '潜力款': 40,
    '利润款': 20,
    '动销款': 5,
    '滞销款': 0,
    '季节待发': 0,
}

# XMind 硬阈值。
YL_DAILY_NET = 900.0        # 引流款：日均净销（元）
YL_CROSS_RATE = 25.0        # 引流款：30 天连带率（%）
YL_REBUY_LOW = 5.0          # 引流款：30 天复购率下界（%）
YL_REBUY_HIGH = 10.0        # 引流款：30 天复购率上界（%）
LR_DAILY_AMOUNT = 150.0     # 利润款：日均成交额（元）

# 季节款词表：命中即视为季节备货款，无动销时不进滞销款。
SEASON_KEYWORDS = ('秋冬', '冬', '羊毛', '羊绒', '加厚', '保暖', '毛圈', '绒', '雪地')

UNCLASSIFIED = '未分层'


def is_season(title):
    """标题命中季节词即算季节款（产品档案里没有季节字段，只能从标题取）。"""
    text = title or ''
    return any(keyword in text for keyword in SEASON_KEYWORDS)


def _parse_day(value):
    if not value:
        return None
    try:
        return datetime.strptime(str(value)[:10], '%Y-%m-%d').date()
    except (TypeError, ValueError):
        return None


def window_for(end_date):
    """返回分层窗口 [start, end]：末日起算倒推 30 天（含末日）。"""
    end = _parse_day(end_date)
    if end is None:
        return None
    start = end - timedelta(days=TIER_WINDOW_DAYS - 1)
    return {'start': start.isoformat(), 'end': end.isoformat(), 'days': TIER_WINDOW_DAYS}


def latest_data_date(conn, shop_id=None):
    """daily_data 里最近一天有采集的日期。

    周期末日经常跑在采集之前（W5 末日 2026-10-31，库里最新只到 10-27），
    直接用周期末日当窗口末日会把 30 天窗口整体推到未来，把还在卖的商品
    判成「30 天无动销」。窗口末日必须夹到真实数据日。
    """
    shop_sql = ''
    params = []
    if shop_id:
        shop_sql = ' WHERE shop_id = ?'
        params.append(str(shop_id))
    row = conn.execute(f'SELECT MAX(date) AS latest FROM daily_data{shop_sql}', params).fetchone()
    return str(row['latest']) if row and row['latest'] else None


def resolve_window_end(conn, end_date, shop_id=None):
    """把请求的分层末日夹到「周期末日」与「库里最新数据日」的较小值。"""
    requested = _parse_day(end_date)
    if requested is None:
        return None
    latest = _parse_day(latest_data_date(conn, shop_id))
    if latest is not None and latest < requested:
        return latest.isoformat()
    return requested.isoformat()


def load_feishu_plan(path=None):
    """读取飞书在册名单（商品ID → 角色 / 定级 / 月目标）。

    文件缺失返回空字典——此时潜力款档位恒为 0 款，由 `limitations` 说明。
    """
    target = Path(path) if path else FEISHU_PLAN_PATH
    plan = {}
    try:
        with open(target, encoding='utf-8-sig', newline='') as handle:
            for row in csv.DictReader(handle):
                product_id = str(row.get('product_id') or '').strip()
                if not product_id:
                    continue
                plan[product_id] = {
                    'role': (row.get('role') or '').strip(),
                    'grade': (row.get('grade') or '').strip(),
                    'target': _to_float(row.get('target_gsv')),
                    'sheet': (row.get('sheet') or '').strip(),
                }
    except OSError:
        return {}
    except (csv.Error, UnicodeDecodeError):
        _log.warning('feishu tier plan unreadable: %s', target, exc_info=True)
        return {}
    return plan


def _to_float(value):
    try:
        if value is None or value == '':
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _window_facts(conn, window, product_ids=None, shop_id=None):
    """30 天窗口的商品级事实（净销 / 成交额 / 花费）。

    `product_ids` 限定范围（复盘页只算当前品类/当前页商品，避免每次请求
    都全店透视 3 万行）。传 None 表示全店。
    `shop_id` 是 daily_data 的店铺条件——这张表是多店表，缺了会把别店
    的经营事实算进本期（跨店泄漏）。
    """
    params = [window['start'], window['end']]
    shop_sql = ''
    if shop_id:
        shop_sql = ' AND shop_id = ?'
        params.append(str(shop_id))
    if product_ids is not None:
        ids = list(product_ids)
        if not ids:
            return {}
        chunk = 900  # SQLite 变量上限 999，留出余量。
        facts = {}
        for offset in range(0, len(ids), chunk):
            batch = ids[offset:offset + chunk]
            placeholders = ','.join('?' for _ in batch)
            rows = conn.execute(
                f'''SELECT product_id,
                           SUM(net_sales) AS net_sales,
                           SUM(payment_amount) AS payment_amount,
                           SUM(ad_spend) AS ad_spend
                    FROM daily_data
                    WHERE date BETWEEN ? AND ?{shop_sql} AND product_id IN ({placeholders})
                    GROUP BY product_id''',
                (*params, *batch),
            ).fetchall()
            for row in rows:
                record = dict(row)
                facts[str(record['product_id'])] = {
                    'net_sales': float(record.get('net_sales') or 0),
                    'payment_amount': float(record.get('payment_amount') or 0),
                    'ad_spend': float(record.get('ad_spend') or 0),
                }
        return facts
    rows = conn.execute(
        f'''SELECT product_id,
                  SUM(net_sales) AS net_sales,
                  SUM(payment_amount) AS payment_amount,
                  SUM(ad_spend) AS ad_spend
           FROM daily_data
           WHERE date BETWEEN ? AND ?{shop_sql}
           GROUP BY product_id''',
        params,
    ).fetchall()
    facts = {}
    for row in rows:
        record = dict(row)
        facts[str(record['product_id'])] = {
            'net_sales': float(record.get('net_sales') or 0),
            'payment_amount': float(record.get('payment_amount') or 0),
            'ad_spend': float(record.get('ad_spend') or 0),
        }
    return facts


def _dmp_facts(conn, window, product_ids=None):
    """连带率 / 复购率 / 连带子类目数。窗口天数对不上时返回 ({}, None)。"""
    snapshot = resolve_dmp_snapshot(conn, window['start'], window['end'])
    if not snapshot:
        return {}, None
    try:
        rows = conn.execute(
            f"SELECT item_id, cross_sell_rate, repurchase_rate, category_width "
            f"FROM {snapshot['sql']}"
        ).fetchall()
    except Exception:
        _log.warning('dmp tier facts query failed', exc_info=True)
        return {}, snapshot
    wanted = None if product_ids is None else {str(pid) for pid in product_ids}
    facts = {}
    for row in rows:
        record = dict(row)
        item_id = str(record['item_id'])
        if wanted is not None and item_id not in wanted:
            continue
        facts[item_id] = {
            'cross_sell_rate': _to_float(record.get('cross_sell_rate')),
            'repurchase_rate': _to_float(record.get('repurchase_rate')),
            'category_width': _to_float(record.get('category_width')),
        }
    return facts, snapshot


def _product_titles(conn, product_ids):
    if not product_ids:
        return {}
    ids = list(product_ids)
    titles = {}
    chunk = 900  # SQLite 变量上限 999，留出余量。
    for offset in range(0, len(ids), chunk):
        batch = ids[offset:offset + chunk]
        placeholders = ','.join('?' for _ in batch)
        rows = conn.execute(
            f'SELECT product_id, title FROM products WHERE product_id IN ({placeholders})',
            batch,
        ).fetchall()
        for row in rows:
            record = dict(row)
            titles[str(record['product_id'])] = record.get('title') or ''
    return titles


def classify(facts, in_feishu=False):
    """按 XMind 六档判档。`facts` 为单商品窗口事实。

    返回 `(tier, reason)`；`reason` 只描述命中的那一条，供页面 hover 说明。
    """
    amount = facts.get('payment_amount') or 0
    if amount <= 0:
        if facts.get('season'):
            return '季节待发', '30 天无动销的季节款'
        return '滞销款', '30 天无动销'
    if facts.get('daily_net') is not None and facts['daily_net'] > YL_DAILY_NET:
        if (facts.get('cross_sell_rate') is not None
                and facts['cross_sell_rate'] > YL_CROSS_RATE
                and facts.get('repurchase_rate') is not None
                and YL_REBUY_LOW <= facts['repurchase_rate'] <= YL_REBUY_HIGH):
            return '引流款', '日均净销>900 且 连带率>25% 且 复购率 5-10%'
    if in_feishu:
        return '潜力款', '飞书在册（扣除已判引流款）'
    if facts.get('daily_amount') is not None and facts['daily_amount'] >= LR_DAILY_AMOUNT:
        return '利润款', '日均成交额≥150'
    return '动销款', '30 天有动销'


def build(conn, end_date, feishu_plan=None, product_ids=None, shop_id=None):
    """构建分层结果。

    `product_ids` 限定分层范围（复盘页只算当前品类/当前页商品）；
    传 None 表示全店。范围外商品不会出现在 `tiers` 里。
    `shop_id` 传 daily_data 的店铺条件（多店表，缺了会跨店污染）。

    返回 dict：
        window       分层窗口 {start, end, days}
        tiers        {product_id: {tier, reason, daily_net, daily_amount, ...}}
        counts       各档款数
        dmp          快照披露 {run_id, period, end_date, aligned_days, exact}
        feishu_count 飞书在册款数
        limitations  口径限制说明（list[str]）
    """
    window = window_for(end_date)
    if window is None:
        return {
            'window': None, 'tiers': {}, 'counts': {}, 'dmp': None,
            'feishu_count': 0, 'limitations': ['分层窗口无法解析（周期末日缺失）'],
        }

    plan = feishu_plan if feishu_plan is not None else load_feishu_plan()
    limitations = []

    window_facts = _window_facts(conn, window, product_ids=product_ids, shop_id=shop_id)
    dmp_facts, snapshot = _dmp_facts(conn, window, product_ids=product_ids)
    if not dmp_facts:
        limitations.append(
            f'达摩盘快照未覆盖 {TIER_WINDOW_DAYS} 天窗口，连带率/复购率缺失：'
            '引流款只能按日均判定，实际 0 款'
        )
    elif snapshot and not snapshot.get('exact'):
        limitations.append(
            f'达摩率口径快照末日 {snapshot.get("end_date")} 与分层窗口末日 '
            f'{window["end"]} 错位 {snapshot.get("aligned_days")} 天'
        )
    if not plan:
        limitations.append(
            f'飞书在册名单缺失（{FEISHU_PLAN_PATH.name}），潜力款档位为空'
        )

    titles = _product_titles(conn, window_facts.keys())
    tiers = {}
    counts = {}
    for product_id, fact in window_facts.items():
        extra = dmp_facts.get(product_id, {})
        item = {
            'net_sales': fact['net_sales'],
            'payment_amount': fact['payment_amount'],
            'ad_spend': fact['ad_spend'],
            'daily_net': fact['net_sales'] / TIER_WINDOW_DAYS,
            'daily_amount': fact['payment_amount'] / TIER_WINDOW_DAYS,
            'cross_sell_rate': (extra['cross_sell_rate'] * 100
                                if extra.get('cross_sell_rate') is not None else None),
            'repurchase_rate': (extra['repurchase_rate'] * 100
                               if extra.get('repurchase_rate') is not None else None),
            'category_width': extra.get('category_width'),
            'season': is_season(titles.get(product_id, '')),
            'title': titles.get(product_id, ''),
        }
        tier, reason = classify(item, in_feishu=product_id in plan)
        item['tier'] = tier
        item['reason'] = reason
        entry = plan.get(product_id)
        if entry:
            item['feishu_role'] = entry.get('role') or ''
            item['feishu_grade'] = entry.get('grade') or ''
            item['feishu_target'] = entry.get('target')
        tiers[product_id] = item
        counts[tier] = counts.get(tier, 0) + 1

    return {
        'window': window,
        'tiers': tiers,
        'counts': counts,
        'dmp': ({
            'run_id': snapshot.get('run_id'),
            'period': snapshot.get('period'),
            'end_date': snapshot.get('end_date'),
            'aligned_days': snapshot.get('aligned_days'),
            'exact': snapshot.get('exact'),
        } if snapshot else None),
        'feishu_count': len(plan),
        'limitations': limitations,
    }


def apply_tier_writeback(conn, end_date=None, feishu_plan=None, shop_id=None,
                         product_ids=None, operator=TIER_SOURCE_XMIND,
                         override_manual=False):
    """把 XMind 六档口径写回 products.tier / tier_source。

    覆盖规则沿用 ``services.tier_source.is_tier_locked``：档位非空且来源不是
    算法标记的行视为人工/外来赋值，一律跳过（``skipped_locked``）。空档位无论
    来源如何都可写，否则新商品永远进不了分层。

    ``override_manual=True`` 时才连 ``manual`` 行一起改——用于人工档位与新
    口径冲突、且用户明确要求按新口径统一的一次性对齐。日常调用保持默认。

    写入标记是 ``xmind-auto``。它同时被收进 ``ALGORITHM_TIER_SOURCES``，
    所以下一次跑还能覆盖自己上一次的产物，且不会被旧算法（matrix-auto /
    five-dim-auto）留下的值挡住。

    `product_ids` 限定写回范围（矩阵页按品类筛时传该品类商品），None = 全店。

    返回 dict：
        window  实际使用的分层窗口
        updated 实际写入行数
        unchanged 已是目标档位的行数
        skipped_locked 被人工锁定跳过的行数
        counts  写入后的档位分布
        rows    [(product_id, before, after)] 的明细，用于审计
    """
    cols = {row[1] for row in conn.execute('PRAGMA table_info(products)').fetchall()}
    if 'tier_source' not in cols:
        conn.execute("ALTER TABLE products ADD COLUMN tier_source TEXT NOT NULL DEFAULT ''")

    end = resolve_window_end(conn, end_date, shop_id=shop_id) if end_date else resolve_window_end(
        conn, latest_data_date(conn, shop_id), shop_id=shop_id)
    if not end:
        return {'window': None, 'updated': 0, 'unchanged': 0, 'skipped_locked': 0,
                'counts': {}, 'rows': []}

    result = build(conn, end, feishu_plan=feishu_plan,
                   product_ids=product_ids, shop_id=shop_id)
    tiers = result['tiers']

    existing = {}
    for row in conn.execute('SELECT product_id, tier, tier_source FROM products').fetchall():
        record = dict(row)
        existing[str(record['product_id'])] = (
            record.get('tier') or '', record.get('tier_source') or '')

    updated = 0
    unchanged = 0
    skipped_locked = 0
    counts = {}
    detail = []
    for product_id, item in tiers.items():
        label = item['tier']
        current_tier, current_source = existing.get(product_id, ('', ''))
        counts[label] = counts.get(label, 0) + 1
        if product_id not in existing:
            continue
        if is_tier_locked(current_tier, current_source) and not override_manual:
            skipped_locked += 1
            continue
        if current_tier == label and current_source == operator:
            unchanged += 1
            continue
        detail.append((product_id, current_tier, label))
        updated += 1

    # 30 天窗口里一条 daily_data 都没有的商品不在 `tiers` 里，但按口径它们就是
    # 「30 天无动销」。只清理**旧算法写过档位**的那批（tier 非空且来源是算法标记），
    # 否则商品页会留着 matrix-auto / five-dim-auto 的陈旧档位，看起来像分层没生效。
    # 从未分层的空档位不动——那是「还没分层」，不是「滞销」。
    if product_ids is None:
        for row in conn.execute(
                'SELECT product_id, title, tier, tier_source FROM products').fetchall():
            record = dict(row)
            product_id = str(record['product_id'])
            if product_id in tiers:
                continue
            current_tier = record.get('tier') or ''
            current_source = record.get('tier_source') or ''
            if not current_tier or current_source not in ALGORITHM_TIER_SOURCES:
                continue
            label = '季节待发' if is_season(record.get('title') or '') else '滞销款'
            counts[label] = counts.get(label, 0) + 1
            if current_tier == label and current_source == operator:
                unchanged += 1
                continue
            detail.append((product_id, current_tier, label))
            updated += 1

    for product_id, _before, label in detail:
        conn.execute(
            'UPDATE products SET tier = ?, tier_source = ?, updated_at = CURRENT_TIMESTAMP '
            'WHERE product_id = ?',
            (label, operator, product_id),
        )

    return {
        'window': result['window'],
        'updated': updated,
        'unchanged': unchanged,
        'skipped_locked': skipped_locked,
        'counts': counts,
        'rows': detail,
    }


def segment_rows(tiers, sales_by_product):
    """把分层结果折成看板卡片行：档位 × 本期销售额 × 占比。

    只统计传入的商品——卡片标题是「产品分层（本期）」，
    分母是本期销售额，混进全店滞销款会让占比失真。
    """
    totals = {}
    for product_id, sales in sales_by_product.items():
        item = tiers.get(product_id)
        tier = item['tier'] if item else UNCLASSIFIED
        entry = totals.setdefault(tier, {'count': 0, 'gsv': 0.0})
        entry['count'] += 1
        entry['gsv'] += float(sales or 0)
    total_gsv = sum(entry['gsv'] for entry in totals.values())
    rows = []
    for tier, entry in totals.items():
        rows.append({
            'segment': tier,
            'count': entry['count'],
            'gsv': round(entry['gsv'], 2),
            'gsv_share': (round(entry['gsv'] / total_gsv, 6) if total_gsv else None),
            'target_cap': TIER_TARGET.get(tier),
        })
    order = {tier: index for index, tier in enumerate(TIER_ORDER)}
    rows.sort(key=lambda row: (-row['gsv'], order.get(row['segment'], 99)))
    return rows


def segment_stats_for_period(conn, period, sales_by_product, feishu_plan=None, shop_id=None):
    """复盘页「产品分层（本期）」卡片数据：给定周期，算六档行。

    与 `build()` 的差别只有两处，但都很关键：

    1. 窗口末日夹到「周期末日」与「库里最新数据日」的较小值。周期末日经常
       跑在采集之前（W5 末日 10-31，库里最新只到 10-27），不夹的话 30 天窗口
       整体推到未来，还在卖的商品会被判成「30 天无动销」。
    2. 本期有销售但落在 30 天窗口里却是 0 的商品，回落到动销款——周期比
       30 天窗口更长时（month 31 天）周期头部会比窗口更早。
    """
    sales = {str(pid): float(value or 0) for pid, value in (sales_by_product or {}).items()}
    if not sales or not period or not period.get('end'):
        return []
    end = resolve_window_end(conn, period['end'], shop_id=shop_id)
    result = build(conn, end, feishu_plan=feishu_plan,
                   product_ids=sales.keys(), shop_id=shop_id)
    tiers = result['tiers']
    for product_id, item in tiers.items():
        if item['tier'] in ('滞销款', '季节待发') and sales.get(product_id, 0) > 0:
            item['tier'] = '动销款'
            item['reason'] = '本期有动销（30 天窗口外）'
    return segment_rows(tiers, sales)
