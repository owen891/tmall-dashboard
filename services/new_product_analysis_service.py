# -*- coding: utf-8 -*-
"""新品潜力分析：最近 N 天上架商品的潜力评分、分层与推广标准。

数据口径
--------
- 上架时间取 ``on_sale_rows.up_shelf_date``（千牛在售商品快照里的上架时间），
  使用不晚于上架窗口截止日的最近一次快照；没有快照时回退 ``products.list_date``。
- 经营事实取 ``daily_data`` 中「上架日 ~ 数据截止日」与窗口的交集，
  所以刚上架的商品只会计入它真实存在的天数，不会用零把日均摊薄。
- 上架窗口默认取最新在售快照与经营日期中的较新者；经营截止日独立取实际日数据，
  新上架但尚无经营数据的商品展示为待数据，不补零、不评分、不推荐预算。

分层口径
--------
潜力分 = 增长动能 30 + 转化效率 20 + 加购意愿 15 + 投放效率 15
        + 成交规模 10 + 流量获取 10（满分 100）。

锚点（达到即满分，超出不额外加分）：
    净销售环比 +100%（0% 得 50 分、-100% 得 0 分）/ 转化率 5% / 加购率 20%
    / 日均访客 100 / 投放 ROI 5 / 费比 15%
「潜力」的核心是增长：增长动能占 30%，成交规模只占 10%；
上架不足 14 天用「上架以来前后半段日均」，不足 6 天按数据不足处理。
未投放的商品，投放效率按 50 分中性处理——不因为没开广告被扣分；
但「有花费、没成交」会在投放效率里拿低分。

分层规则见 ``TIER_DEFINITIONS``：
- 上架不足 7 天或有效数据不足 5 天 → 强制 B（观察），避免用 1~3 天数据下结论。
- 退款率 > 35% → 最高只能到 B，不允许进入放量层。
- S/A 还必须同时满足净销售与转化率的硬门槛。
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from statistics import median

WINDOW_DAYS = 30
MIN_WINDOW_DAYS = 7
MAX_WINDOW_DAYS = 90
MIN_OBSERVATION_DAYS = 7
MIN_DATA_DAYS = 5
REFUND_CAP = 0.35

# 业务上「非标袜子」和「直播」单独成线，不能混进标品新品的推广判断。
NON_STANDARD_SOCK_LABELS = ('非标袜子女', '非标袜子男', '直播')

# 评分锚点：写成常量而不是散落在公式里，前端「评分口径」直接读这份定义。
SCORE_ANCHORS = {
    'net_sales': 2000.0,
    'conversion_rate': 0.05,
    'cart_rate': 0.20,
    'uv_per_day': 100.0,
    'roi': 5.0,
    'expense_ratio': 0.15,
    # 增长锚点：+100% = 满分，0% = 50 分，-100% = 0 分。
    'growth_rate': 1.0,
}
SCORE_WEIGHTS = {
    'scale': 0.10,
    'conversion': 0.20,
    'cart': 0.15,
    'traffic': 0.10,
    'growth': 0.30,
    'efficiency': 0.15,
}

TIER_DEFINITIONS = (
    {
        'key': 'S', 'label': 'S 潜力爆款', 'short': 'S 放量',
        'rule': '潜力分 ≥ 75，净销售 ≥ 1500 元，转化率 ≥ 3.5%，增长 ≥ 15%，退款率 ≤ 35%',
        'action': '按标准放量，7 天一个考核窗口',
    },
    {
        'key': 'A', 'label': 'A 重点培育', 'short': 'A 培育',
        'rule': '潜力分 ≥ 60，净销售 ≥ 300 元，转化率 ≥ 2%，增长不为负，退款率 ≤ 35%',
        'action': '稳投测试，14 天内补齐短板后升级',
    },
    {
        'key': 'B', 'label': 'B 观察中', 'short': 'B 观察',
        'rule': '潜力分 40~59，或上架不足 7 天、有效数据不足 5 天，或增长为负',
        'action': '小额测试或补数据，先验证承接再谈放量',
    },
    {
        'key': 'C', 'label': 'C 暂缓', 'short': 'C 暂缓',
        'rule': '潜力分 < 40（低转化、纯花费无成交、或高退款拖累）',
        'action': '停投或只留自然流量，先修主图/价格/评价',
    },
)

# 推广标准：预算是「日均净销 × 比例」再夹到区间，ROI 目标是盈亏平衡 ROI 的倍数。
# 这样标准随商品自身规模走，不会给一个日销 30 元的款配 500 元预算。
TIER_STANDARDS = {
    'S': {
        'budget_ratio': 0.25, 'budget_floor': 10, 'budget_cap': 600,
        'roi_multiple': 1.5, 'expense_ratio_cap': 0.25, 'review_days': 7,
        'channel': '万相台货品加速 + 直通车核心词，预算优先给搜索成交词',
        'raise_rule': '连续 7 天 ROI ≥ 目标且退款率 ≤ 20%：日预算上调 20%，单次不超过上限的 2 倍',
        'lower_rule': '连续 3 天 ROI < 目标 × 0.7 或退款率 > 35%：降为 A，预算砍半',
    },
    'A': {
        'budget_ratio': 0.15, 'budget_floor': 10, 'budget_cap': 300,
        'roi_multiple': 1.3, 'expense_ratio_cap': 0.30, 'review_days': 14,
        'channel': '直通车精准词 + 万相台拉新，先测词包与两张主图',
        'raise_rule': '14 天内 ROI ≥ 目标且日均成交 ≥ 5 单：升级 S，预算按 S 标准重算',
        'lower_rule': '14 天 ROI < 目标 × 0.7 或转化率 < 1.5%：降为 B，预算降到观察档',
    },
    'B': {
        'budget_ratio': 0.08, 'budget_floor': 10, 'budget_cap': 100,
        'roi_multiple': 1.1, 'expense_ratio_cap': 0.35, 'review_days': 7,
        'channel': '只开小预算精准词，先修主图、价格带与评价，不碰大词',
        'raise_rule': '7 天内加购率 ≥ 10% 且转化率 ≥ 2%：升 A，预算按 A 标准重算',
        'lower_rule': '7 天无加购或花费 > 净销售 35%：降 C，停投',
    },
    'C': {
        'budget_ratio': 0.0, 'budget_floor': 0, 'budget_cap': 0,
        'roi_multiple': None, 'expense_ratio_cap': None, 'review_days': 14,
        'channel': '不投付费，保留自然流量；先处理退货原因与详情页预期差',
        'raise_rule': '转化率 ≥ 2%、加购率 ≥ 10%、退款率 ≤ 30% 后，再给 7 天小额测试预算',
        'lower_rule': '维持零投放；连续两个考核周期无改善则考虑下架或换款',
    },
}

ACTION_LABELS = {
    'scale': '放量',
    'cultivate': '稳投培育',
    'optimize': '优化承接',
    'watch': '观察/补数据',
    'fix_refund': '先治退货',
    'stop': '停投止损',
    'fix': '先修内功',
}


def _clamp(value, low=0.0, high=100.0):
    return max(low, min(high, value))


def _ratio(numerator, denominator):
    if numerator is None or not denominator:
        return None
    return float(numerator) / float(denominator)


def _round(value, digits=4):
    return None if value is None else round(value, digits)


def _chunks(values, size=400):
    for index in range(0, len(values), size):
        yield values[index:index + size]


def _parse_date(value):
    if not value:
        return None
    if isinstance(value, date):
        return value
    text = str(value).strip()[:10]
    try:
        return datetime.strptime(text, '%Y-%m-%d').date()
    except ValueError:
        return None


def _max_date(conn, table, column, upper=None):
    sql = f'SELECT MAX({column}) AS value FROM {table}'
    params = ()
    if upper is not None:
        sql += f' WHERE {column} <= ?'
        params = (upper.isoformat(),)
    row = conn.execute(sql, params).fetchone()
    return _parse_date(row['value'] if row else None)


def score_product(metrics):
    """把单个商品的指标折成 0~100 的潜力分，并返回可解释的分项。"""
    scale = _clamp(float(metrics.get('net_sales') or 0) / SCORE_ANCHORS['net_sales'] * 100)
    conversion = _clamp(float(metrics.get('conversion_rate') or 0) / SCORE_ANCHORS['conversion_rate'] * 100)
    cart = _clamp(float(metrics.get('cart_rate') or 0) / SCORE_ANCHORS['cart_rate'] * 100)
    traffic = _clamp(float(metrics.get('uv_per_day') or 0) / SCORE_ANCHORS['uv_per_day'] * 100)

    growth_rate = metrics.get('growth_rate', metrics.get('wow_growth'))
    if growth_rate is None:
        growth = 50.0
    else:
        capped = max(-1.0, min(3.0, float(growth_rate)))
        growth = _clamp(50.0 + 50.0 * capped)

    spend = float(metrics.get('ad_spend') or 0)
    roi = metrics.get('roi')
    expense_ratio = metrics.get('expense_ratio')
    if spend > 0 and roi is not None:
        roi_score = _clamp(float(roi) / SCORE_ANCHORS['roi'] * 100)
        if expense_ratio is None:
            fee_score = 50.0
        elif expense_ratio <= SCORE_ANCHORS['expense_ratio']:
            fee_score = 100.0
        elif expense_ratio >= 0.55:
            fee_score = 0.0
        else:
            fee_score = _clamp((0.55 - float(expense_ratio)) / 0.40 * 100)
        efficiency = 0.6 * roi_score + 0.4 * fee_score
    else:
        # 未投放：中性 50 分。既不能因为「没开广告」被判低潜力，
        # 也不能因为「自然卖得好」白拿投放分。
        efficiency = 50.0

    parts = {
        'scale': round(scale, 1),
        'conversion': round(conversion, 1),
        'cart': round(cart, 1),
        'traffic': round(traffic, 1),
        'growth': round(growth, 1),
        'efficiency': round(efficiency, 1),
    }
    total = sum(parts[key] * SCORE_WEIGHTS[key] for key in SCORE_WEIGHTS)
    return round(total, 1), parts


def classify(metrics, score):
    """按硬门槛 + 潜力分给出分层与下一步动作。"""
    reasons = []
    days_online = int(metrics.get('days_online') or 0)
    data_days = int(metrics.get('data_days') or 0)
    conversion = metrics.get('conversion_rate') or 0
    refund_rate = metrics.get('refund_rate')
    net_sales = float(metrics.get('net_sales') or 0)
    spend = float(metrics.get('ad_spend') or 0)
    growth_rate = metrics.get('growth_rate', metrics.get('wow_growth'))
    growth_basis = metrics.get('growth_basis') or 'insufficient'

    sufficient = days_online >= MIN_OBSERVATION_DAYS and data_days >= MIN_DATA_DAYS
    refund_bad = refund_rate is not None and refund_rate > REFUND_CAP

    if not sufficient:
        tier = 'B'
        action = 'watch'
        reasons.append(f'上架 {days_online} 天、有效数据 {data_days} 天，样本不足 7 天先观察')
    elif refund_bad:
        tier = 'B' if score >= 60 else 'C'
        action = 'fix_refund'
        reasons.append(f'退款率 {refund_rate:.1%} 超过 35%，先治退货再谈放量')
    elif (score >= 75 and net_sales >= 1500 and conversion >= 0.035
          and growth_rate is not None and growth_rate >= 0.15):
        tier = 'S'
        action = 'scale'
        reasons.append('成交规模、转化率与增长同时过线，具备放量条件')
    elif (score >= 60 and net_sales >= 300 and conversion >= 0.02
          and growth_rate is not None and growth_rate >= 0):
        tier = 'A'
        action = 'cultivate'
        reasons.append('已跑出稳定转化且增长不为负，差一项就能进放量层')
    elif score >= 40:
        tier = 'B'
        action = 'optimize' if (metrics.get('uv_per_day') or 0) >= 30 and conversion < 0.02 else 'watch'
        if growth_rate is not None and growth_rate < 0:
            reasons.append(f'增长转负（{growth_rate:+.0%}），先观察或优化承接，不放大')
        elif action == 'optimize':
            reasons.append('有流量但转化低于 2%，先改主图/价格/详情承接')
        else:
            reasons.append('有起量迹象但样本或效率一般，小额测试')
    else:
        tier = 'C'
        action = 'stop' if spend > 0 and net_sales < 200 else 'fix'
        reasons.append('低转化或纯花费无成交，暂缓付费')
        if growth_rate is not None and growth_rate < 0:
            reasons.append(f'增长为负（{growth_rate:+.0%}）')
        if spend > 0 and net_sales < 200:
            reasons.append(f'已花费 {spend:.0f} 元、净销售 {net_sales:.0f} 元，投入产出不成立')

    if growth_rate is not None and action in {'scale', 'cultivate'}:
        label = {'wow_7d': '近7日', 'half_window': '上架以来', 'from_zero': '从0起量'}.get(growth_basis, '增长')
        reasons.insert(0, f'{label}净销售 {growth_rate:+.0%}')
    if refund_rate is not None and refund_rate > 0.25 and action != 'fix_refund':
        reasons.append(f'退款率 {refund_rate:.1%} 偏高，放量前需先压到 20% 以下')
    return tier, action, reasons


def promotion_plan(tier, metrics, store_margin):
    """按分层给出预算、ROI 目标、费比上限与考核周期。

    盈亏平衡 ROI = 1 / 毛利率；目标 ROI = 平衡点 × 分层倍数。
    毛利率优先用商品自己的毛利，缺失时用窗口内店铺新品中位毛利率（页面会标注）。
    """
    standard = TIER_STANDARDS[tier]
    daily_net = float(metrics.get('net_per_day') or 0)
    margin = metrics.get('gross_margin')
    margin_source = 'product'
    if not margin or margin <= 0 or margin >= 1:
        margin = store_margin
        margin_source = 'store_median'
    break_even_roi = round(1.0 / margin, 2) if margin else None

    budget = 0
    if standard['budget_ratio'] and daily_net > 0:
        raw = daily_net * standard['budget_ratio']
        clamped = min(max(raw, standard['budget_floor']), standard['budget_cap'])
        budget = int(round(clamped / 5.0) * 5)
    target_roi = None
    if break_even_roi and standard['roi_multiple']:
        target_roi = round(break_even_roi * standard['roi_multiple'], 1)

    note = '不投付费，保留自然流量'
    if budget:
        note = (f'日均净销 ¥{daily_net:.0f} × {standard["budget_ratio"]:.0%}，'
                f'不低于 ¥{standard["budget_floor"]}、不高于 ¥{standard["budget_cap"]}（按 5 元取整）')

    return {
        'daily_budget': budget,
        'budget_note': note,
        'target_roi': target_roi,
        'break_even_roi': break_even_roi,
        'expense_ratio_cap': standard['expense_ratio_cap'],
        'review_days': standard['review_days'],
        'channel': standard['channel'],
        'raise_rule': standard['raise_rule'],
        'lower_rule': standard['lower_rule'],
        'margin': round(margin, 4) if margin else None,
        'margin_source': margin_source,
    }


def _load_items(conn, start, end, snapshot):
    """窗口内上架商品。

    上架时间**只认千牛在售快照的 ``up_shelf_date``**：实测 ``products.list_date``
    会被商品档案的建/改时间污染（例：某爆款 list_date=2026-10-24，但千牛上架时间
    是 2026-09-22），直接拿来当「最近 30 天上架」会把老品算成新品，销售额被放大一个量级。
    只有在完全没有快照的库上才回退到商品档案日期，并在 limitations 里标注。
    """
    items = {}
    if snapshot:
        rows = conn.execute(
            '''SELECT o.product_id AS product_id,
                      COALESCE(NULLIF(o.title, ''), NULLIF(p.title, ''), '') AS title,
                      substr(o.up_shelf_date, 1, 10) AS list_date,
                      p.image_url AS image_url,
                      p.category AS category,
                      p.shop_label AS shop_label,
                      p.status AS status
                 FROM on_sale_rows o
                 LEFT JOIN products p ON p.product_id = o.product_id
                WHERE o.snapshot_date = ?
                  AND substr(o.up_shelf_date, 1, 10) BETWEEN ? AND ?''',
            (snapshot, start.isoformat(), end.isoformat()),
        ).fetchall()
        for row in rows:
            record = dict(row)
            record['list_source'] = 'on_sale_snapshot'
            items.setdefault(record['product_id'], record)
        return list(items.values())

    rows = conn.execute(
        '''SELECT product_id,
                  COALESCE(NULLIF(title, ''), '') AS title,
                  substr(list_date, 1, 10) AS list_date,
                  image_url, category, shop_label, status
             FROM products
            WHERE substr(list_date, 1, 10) BETWEEN ? AND ?''',
        (start.isoformat(), end.isoformat()),
    ).fetchall()
    for row in rows:
        record = dict(row)
        record['list_source'] = 'product_master_fallback'
        items.setdefault(record['product_id'], record)
    return list(items.values())


def _in_scope(item, scope):
    """按当前品类标签过滤新品。

    默认 all 不过滤；sock / 具体标签都按 ``shop_label`` 的 token 精确匹配，
    与商品运营页保持同一口径。sock 模式额外要求类目含「袜」，用于挡住
    「围巾被标成儿童袜」这类标签噪声；直播、非标、儿童袜、专业运动等
    其它标签不会进入标品袜子。
    """
    if not scope or scope.get('mode') in (None, 'all'):
        return True
    label = (scope.get('label') or '').strip()
    if not label:
        return True
    shop_label = (item.get('shop_label') or '').strip()
    labels = {part.strip() for part in shop_label.split(',') if part.strip()}
    if label not in labels:
        return False
    if scope.get('mode') == 'sock':
        category = item.get('category') or ''
        return ('袜' in category) or (not category)
    return True


def _scope_payload(scope):
    if not scope or scope.get('mode') in (None, 'all'):
        return {'mode': 'all', 'label': None, 'rule': '全部品类'}
    if scope.get('mode') == 'sock':
        return {
            'mode': 'sock',
            'label': scope.get('label'),
            'rule': '商品标签 = 标品袜子，且类目为袜子（非标、直播、儿童袜、专业运动等不混入）',
        }
    return {
        'mode': 'label',
        'label': scope.get('label'),
        'rule': f'商品标签 = {scope.get("label")}',
    }


def _load_facts(conn, items, end):
    """按每个商品自己的上架日起算事实，避免把上架前的空白天数算进均值。"""
    facts = {}
    for chunk in _chunks(items):
        values = ','.join('(?,?)' for _ in chunk)
        params = []
        for item in chunk:
            params.extend([item['product_id'], item['list_date']])
        params.append(end.isoformat())
        rows = conn.execute(
            f'''WITH listed(product_id, list_date) AS (VALUES {values})
                SELECT d.product_id,
                       COUNT(*) AS data_days,
                       SUM(COALESCE(d.net_sales, 0)) AS net_sales,
                       SUM(COALESCE(d.payment_amount, 0)) AS payment_amount,
                       SUM(COALESCE(d.refund_amount, 0)) AS refund_amount,
                       SUM(COALESCE(d.payment_qty, 0)) AS payment_qty,
                       SUM(COALESCE(d.ipv, 0)) AS ipv,
                       SUM(COALESCE(d.cart_users, 0)) AS cart_users,
                       SUM(COALESCE(d.fav_users, 0)) AS fav_users,
                       SUM(COALESCE(d.ad_spend, 0)) AS ad_spend,
                       SUM(COALESCE(d.gross_profit, 0)) AS gross_profit,
                       SUM(COALESCE(d.buyers, 0)) AS buyers
                  FROM daily_data d
                  JOIN listed l ON l.product_id = d.product_id
                 WHERE d.date >= l.list_date AND d.date <= ?
              GROUP BY d.product_id''',
            params,
        ).fetchall()
        for row in rows:
            facts[row['product_id']] = dict(row)
    return facts


def _load_growth(conn, product_ids, recent_start, prior_start, end):
    growth = {}
    for chunk in _chunks(product_ids):
        placeholders = ','.join('?' for _ in chunk)
        rows = conn.execute(
            f'''SELECT product_id,
                       SUM(CASE WHEN date >= ? THEN COALESCE(net_sales, 0) ELSE 0 END) AS net_recent,
                       SUM(CASE WHEN date < ? THEN COALESCE(net_sales, 0) ELSE 0 END) AS net_prior
                  FROM daily_data
                 WHERE date BETWEEN ? AND ? AND product_id IN ({placeholders})
              GROUP BY product_id''',
            (recent_start.isoformat(), recent_start.isoformat(), prior_start.isoformat(),
             end.isoformat(), *chunk),
        ).fetchall()
        for row in rows:
            growth[row['product_id']] = dict(row)
    return growth


def _load_series(conn, items, end):
    """每个商品上架以来的逐日净销售，用于算增长趋势。"""
    series = {}
    for chunk in _chunks(items):
        values = ','.join('(?,?)' for _ in chunk)
        params = []
        for item in chunk:
            params.extend([item['product_id'], item['list_date']])
        params.append(end.isoformat())
        rows = conn.execute(
            f'''WITH listed(product_id, list_date) AS (VALUES {values})
                SELECT d.product_id, d.date,
                       COALESCE(d.net_sales, 0) AS net_sales,
                       COALESCE(d.payment_qty, 0) AS payment_qty,
                       COALESCE(d.ipv, 0) AS ipv,
                       COALESCE(d.cart_users, 0) AS cart_users,
                       COALESCE(d.ad_spend, 0) AS ad_spend,
                       COALESCE(d.payment_amount, 0) AS payment_amount,
                       COALESCE(d.refund_amount, 0) AS refund_amount
                  FROM daily_data d
                  JOIN listed l ON l.product_id = d.product_id
                 WHERE d.date >= l.list_date AND d.date <= ?
              ORDER BY d.product_id, d.date''',
            params,
        ).fetchall()
        for row in rows:
            series.setdefault(row['product_id'], []).append(dict(row))
    return series


def _observation_bucket(days):
    if days <= 7:
        return '0-7'
    if days <= 14:
        return '8-14'
    if days <= 30:
        return '15-30'
    return '30+'


def _compact_trend(rows, listed, end, points=14):
    """给表格迷你曲线用的最近 N 天净销售 + 件数。"""
    start = max(end - timedelta(days=points - 1), listed)
    by_date = {_parse_date(row.get('date')): row for row in rows}
    dates, net_sales, payment_qty = [], [], []
    cursor = start
    while cursor <= end:
        row = by_date.get(cursor)
        dates.append(cursor.strftime('%m-%d'))
        # 缺采日给 null，不补 0：前端画线时断开，避免把「没采到」伪装成「当天没卖」。
        net_sales.append(None if row is None else round(float(row.get('net_sales') or 0), 2))
        payment_qty.append(None if row is None else int(row.get('payment_qty') or 0))
        cursor += timedelta(days=1)
    return {'dates': dates, 'net_sales': net_sales, 'payment_qty': payment_qty}


def _half_window_growth(rows, listed, end):
    """上架以来前半段 vs 后半段日均净销售，用于「入池增长」第二口径。"""
    if not rows or not listed:
        return {'rate': None, 'basis': 'no_data', 'recent': 0.0, 'prior': 0.0}
    total_days = max(1, (end - listed).days + 1)
    if total_days < 6:
        return {'rate': None, 'basis': 'insufficient', 'recent': 0.0, 'prior': 0.0}

    def total(start, finish):
        return sum(
            float(row.get('net_sales') or 0)
            for row in rows
            if start <= _parse_date(row.get('date')) <= finish
        )

    half = total_days // 2
    first_end = listed + timedelta(days=half - 1)
    second_start = first_end + timedelta(days=1)
    first_days = max(1, (first_end - listed).days + 1)
    second_days = max(1, (end - second_start).days + 1)
    first_avg = total(listed, first_end) / first_days
    second_avg = total(second_start, end) / second_days
    if first_avg > 0:
        return {'rate': (second_avg - first_avg) / first_avg, 'basis': 'half_window', 'recent': second_avg, 'prior': first_avg}
    if second_avg > 0:
        return {'rate': 1.0, 'basis': 'from_zero', 'recent': second_avg, 'prior': 0.0}
    return {'rate': None, 'basis': 'insufficient', 'recent': 0.0, 'prior': 0.0}


def _growth_metrics(rows, listed, end):
    """算增长趋势：优先近 7 日 vs 前 7 日；样本不足 14 天则用上架以来前后半段。

    返回 rate（未做封顶，展示用）、basis（口径）、recent/prior（展示用）。
    上架不足 6 天返回 None，交给分层强制观察。
    """
    if not rows or not listed:
        return {'rate': None, 'basis': 'no_data', 'recent': 0.0, 'prior': 0.0}

    def total(start, finish):
        return sum(
            float(row.get('net_sales') or 0)
            for row in rows
            if start <= _parse_date(row.get('date')) <= finish
        )

    recent_start = end - timedelta(days=6)
    prior_end = recent_start - timedelta(days=1)
    prior_start = prior_end - timedelta(days=6)
    prior = total(prior_start, prior_end)
    recent = total(recent_start, end)
    total_days = max(1, (end - listed).days + 1)
    prior_days = sum(
        1 for row in rows
        if prior_start <= _parse_date(row.get('date')) <= prior_end
    )
    # 上架不足 14 天时，「前 7 日」只有 1~3 天，用它做基数会把首发日放大成暴涨
    # （实测某 8 天款 +349%，但上架以来后半段其实是 -30%）。所以：
    # 只有上架 ≥14 天、且前 7 日至少有 5 天数据时，才用近7日环比；
    # 否则统一用上架以来前后半段，保证同一观察期可比。
    if prior > 0 and total_days >= 14 and prior_days >= 5:
        return {'rate': (recent - prior) / prior, 'basis': 'wow_7d', 'recent': recent, 'prior': prior}

    return _half_window_growth(rows, listed, end)


def _store_margin(conn, start, end):
    """窗口内单品的毛利率中位数；样本不足时回退到 38% 并标注来源。"""
    rows = conn.execute(
        '''SELECT product_id,
                  SUM(COALESCE(net_sales, 0)) AS net_sales,
                  SUM(COALESCE(gross_profit, 0)) AS gross_profit
             FROM daily_data
            WHERE date BETWEEN ? AND ?
         GROUP BY product_id
           HAVING net_sales > 0 AND gross_profit <> 0''',
        (start.isoformat(), end.isoformat()),
    ).fetchall()
    margins = [
        row['gross_profit'] / row['net_sales']
        for row in rows
        if (row['net_sales'] or 0) > 0 and 0 < (row['gross_profit'] or 0) / row['net_sales'] < 1
    ]
    if len(margins) < 10:
        return 0.38, 'fallback'
    return round(median(margins), 4), 'store_median'


def analyze_product_trend(conn, product_id, end_date=None, days=30):
    """单个新品逐日曲线：净销售、件数、访客、转化、加购、花费、ROI、退款率。"""
    days = max(MIN_WINDOW_DAYS, min(int(days or 30), MAX_WINDOW_DAYS))
    available_ends = [d for d in (_max_date(conn, 'daily_data', 'date'),
                                   _max_date(conn, 'on_sale_rows', 'snapshot_date')) if d]
    end = _parse_date(end_date) or (max(available_ends) if available_ends else None)
    empty = {
        'product_id': str(product_id),
        'title': '',
        'image_url': '',
        'list_date': None,
        'window': {'start': None, 'end': None, 'days': days},
        'series': [],
        'limitations': [],
    }
    if end is None:
        empty['limitations'] = ['daily_data 没有可用日期']
        return empty
    start = end - timedelta(days=days - 1)

    product = conn.execute(
        '''SELECT p.product_id, p.title, p.image_url, p.category, p.shop_label,
                  (SELECT substr(o.up_shelf_date, 1, 10)
                     FROM on_sale_rows o
                    WHERE o.product_id = p.product_id
                 ORDER BY o.snapshot_date DESC LIMIT 1) AS up_shelf_date
             FROM products p WHERE p.product_id = ?''',
        (str(product_id),),
    ).fetchone()
    if not product:
        product = conn.execute(
            '''SELECT product_id, title, '' AS image_url, '' AS category, '' AS shop_label,
                      substr(up_shelf_date, 1, 10) AS up_shelf_date
                 FROM on_sale_rows WHERE product_id = ?
              ORDER BY snapshot_date DESC LIMIT 1''',
            (str(product_id),),
        ).fetchone()
    if not product:
        empty['limitations'] = [f'商品 {product_id} 不存在']
        return empty

    listed = _parse_date(product['up_shelf_date']) or start
    series_start = max(start, listed)
    rows = conn.execute(
        '''SELECT date,
                  COALESCE(net_sales, 0) AS net_sales,
                  COALESCE(payment_qty, 0) AS payment_qty,
                  COALESCE(ipv, 0) AS ipv,
                  COALESCE(cart_users, 0) AS cart_users,
                  COALESCE(ad_spend, 0) AS ad_spend,
                  COALESCE(payment_amount, 0) AS payment_amount,
                  COALESCE(refund_amount, 0) AS refund_amount
             FROM daily_data
            WHERE product_id = ? AND date BETWEEN ? AND ?
         ORDER BY date''',
        (str(product_id), series_start.isoformat(), end.isoformat()),
    ).fetchall()

    by_date = {str(row['date'])[:10]: row for row in rows}
    series = []
    missing_days = 0
    data_days = 0
    cursor = series_start
    while cursor <= end:
        key = cursor.isoformat()
        row = by_date.get(key)
        if row is None:
            missing_days += 1
            series.append({
                'date': key,
                'missing': True,
                'net_sales': None,
                'payment_qty': None,
                'ipv': None,
                'cart_users': None,
                'ad_spend': None,
                'payment_amount': None,
                'refund_amount': None,
                'roi': None,
                'conversion_rate': None,
                'cart_rate': None,
                'refund_rate': None,
            })
        else:
            data_days += 1
            ipv = float(row['ipv'] or 0)
            pay = float(row['payment_amount'] or 0)
            qty = float(row['payment_qty'] or 0)
            carts = float(row['cart_users'] or 0)
            spend = float(row['ad_spend'] or 0)
            refund = float(row['refund_amount'] or 0)
            series.append({
                'date': key,
                'missing': False,
                'net_sales': round(float(row['net_sales'] or 0), 2),
                'payment_qty': int(qty),
                'ipv': int(ipv),
                'cart_users': int(carts),
                'ad_spend': round(spend, 2),
                'payment_amount': round(pay, 2),
                'refund_amount': round(refund, 2),
                'roi': round(pay / spend, 2) if spend > 0 else None,
                'conversion_rate': _round(qty / ipv) if ipv > 0 else None,
                'cart_rate': _round(carts / ipv) if ipv > 0 else None,
                'refund_rate': _round(refund / pay) if pay > 0 else None,
            })
        cursor += timedelta(days=1)

    limitations = []
    if data_days == 0:
        limitations.append('该商品在窗口内没有 daily_data 记录')
    elif missing_days:
        limitations.append(f'有 {missing_days} 天缺采，曲线在缺采日断开')

    return {
        'product_id': str(product['product_id']),
        'title': product['title'] or '',
        'image_url': product['image_url'] or '',
        'list_date': listed.isoformat(),
        'category': product['category'] or '',
        'shop_label': product['shop_label'] or '',
        'window': {'start': series_start.isoformat(), 'end': end.isoformat(), 'days': days},
        'data_days': data_days,
        'missing_days': missing_days,
        'series': series,
        'limitations': limitations,
    }


def analyze_new_products(conn, end_date=None, window_days=WINDOW_DAYS, scope=None):
    window_days = max(MIN_WINDOW_DAYS, min(int(window_days or WINDOW_DAYS), MAX_WINDOW_DAYS))
    latest_daily = _max_date(conn, 'daily_data', 'date')
    latest_snapshot = _max_date(conn, 'on_sale_rows', 'snapshot_date')
    available_ends = [d for d in (latest_daily, latest_snapshot) if d is not None]
    end = _parse_date(end_date) or (max(available_ends) if available_ends else None)
    daily_end = _max_date(conn, 'daily_data', 'date', upper=end) if end else None
    empty = {
        'window': {'start': None, 'end': None, 'days': window_days},
        'source': {'snapshot_date': None, 'daily_end': None},
        'summary': {'new_count': 0, 'potential_count': 0, 'active_count': 0},
        'tiers': [dict(item, count=0) for item in TIER_DEFINITIONS],
        'score_model': {'weights': SCORE_WEIGHTS, 'anchors': SCORE_ANCHORS},
        'scope': _scope_payload(scope),
        'items': [],
        'limitations': ['daily_data 没有可用日期，无法计算新品窗口'],
    }
    if end is None:
        return empty

    start = end - timedelta(days=window_days - 1)
    snapshot_row = conn.execute(
        'SELECT MAX(snapshot_date) AS value FROM on_sale_rows WHERE snapshot_date <= ?',
        (end.isoformat(),),
    ).fetchone()
    snapshot = snapshot_row['value'] if snapshot_row else None
    snapshot = str(snapshot)[:10] if snapshot else None

    items = [item for item in _load_items(conn, start, end, snapshot) if _in_scope(item, scope)]
    if not items:
        empty['window'] = {'start': start.isoformat(), 'end': end.isoformat(), 'days': window_days}
        empty['source'] = {'snapshot_date': snapshot, 'daily_end': daily_end.isoformat() if daily_end else None}
        empty['limitations'] = ['窗口内没有上架商品记录（on_sale_rows 与 products.list_date 都没有命中）']
        return empty

    product_ids = [item['product_id'] for item in items]
    fact_end = daily_end or end
    facts = _load_facts(conn, items, fact_end) if daily_end else {}

    series = _load_series(conn, items, fact_end) if daily_end else {}
    store_margin, margin_source = _store_margin(conn, start, fact_end)

    # 窗口内店铺净销售，用于说明新品贡献占比；缺失时返回 None 而不是 0。
    store_net_row = conn.execute(
        'SELECT SUM(COALESCE(net_sales, 0)) AS value FROM daily_data WHERE date BETWEEN ? AND ?',
        (start.isoformat(), end.isoformat()),
    ).fetchone()
    store_net_sales = float(store_net_row['value'] or 0) if store_net_row else None

    rows = []
    for item in items:
        listed = _parse_date(item.get('list_date'))
        if not listed:
            continue
        days_online = max(1, (end - listed).days + 1)
        fact_start = max(start, listed)
        # 事实只取上架之后的天数：否则上架前的 0 会把日均和转化一起拉低。
        fact = facts.get(item['product_id']) or {}
        data_days = int(fact.get('data_days') or 0)

        net_sales = float(fact.get('net_sales') or 0)
        payment_amount = float(fact.get('payment_amount') or 0)
        refund_amount = float(fact.get('refund_amount') or 0)
        payment_qty = float(fact.get('payment_qty') or 0)
        ipv = float(fact.get('ipv') or 0)
        cart_users = float(fact.get('cart_users') or 0)
        fav_users = float(fact.get('fav_users') or 0)
        ad_spend = float(fact.get('ad_spend') or 0)
        gross_profit = float(fact.get('gross_profit') or 0)
        buyers = float(fact.get('buyers') or 0)

        conversion_rate = _ratio(payment_qty, ipv)
        cart_rate = _ratio(cart_users, ipv)
        fav_rate = _ratio(fav_users, ipv)
        metric_days = max(0, (fact_end - listed).days + 1) if daily_end else 0
        uv_per_day = ipv / metric_days if metric_days else None
        roi = _ratio(payment_amount, ad_spend)
        expense_ratio = _ratio(ad_spend, net_sales)
        refund_rate = _ratio(refund_amount, payment_amount)
        gross_margin = _ratio(gross_profit, net_sales)
        net_per_day = net_sales / metric_days if metric_days else 0.0

        item_series = series.get(item['product_id']) or []
        growth_info = _growth_metrics(item_series, listed, fact_end)
        growth_rate = growth_info.get('rate')
        growth_basis = growth_info.get('basis') or 'insufficient'
        entry_growth = _half_window_growth(item_series, listed, fact_end)

        metrics = {
            'days_online': days_online,
            'data_days': data_days,
            'net_sales': net_sales,
            'payment_amount': payment_amount,
            'payment_qty': payment_qty,
            'ipv': ipv,
            'uv_per_day': uv_per_day,
            'conversion_rate': conversion_rate,
            'cart_rate': cart_rate,
            'fav_rate': fav_rate,
            'ad_spend': ad_spend,
            'roi': roi,
            'expense_ratio': expense_ratio,
            'refund_rate': refund_rate,
            'gross_margin': gross_margin,
            'net_per_day': net_per_day,
            'growth_rate': growth_rate,
            'growth_basis': growth_basis,
            'wow_growth': growth_rate,
        }
        score, parts = score_product(metrics)
        tier, action, reasons = classify(metrics, score)
        plan = promotion_plan(tier, metrics, store_margin)

        rows.append({
            'product_id': item['product_id'],
            'title': item.get('title') or '',
            'image_url': item.get('image_url') or '',
            'list_date': listed.isoformat(),
            'list_source': item.get('list_source') or 'on_sale_snapshot',
            'status': item.get('status') or '',
            'days_online': days_online,
            'data_days': data_days,
            'fact_start': fact_start.isoformat(),
            'net_sales': round(net_sales, 2),
            'payment_amount': round(payment_amount, 2),
            'payment_qty': int(payment_qty),
            'buyers': int(buyers),
            'ipv': int(ipv),
            'uv_per_day': round(uv_per_day, 1) if uv_per_day is not None else None,
            'conversion_rate': _round(conversion_rate),
            'cart_rate': _round(cart_rate),
            'fav_rate': _round(fav_rate),
            'ad_spend': round(ad_spend, 2),
            'roi': _round(roi, 2),
            'expense_ratio': _round(expense_ratio),
            'refund_amount': round(refund_amount, 2),
            'refund_rate': _round(refund_rate),
            'gross_margin': _round(gross_margin),
            'net_per_day': round(net_per_day, 2),
            'growth_rate': _round(growth_rate, 3),
            'growth_basis': growth_basis,
            'growth_recent': _round(growth_info.get('recent'), 2),
            'growth_prior': _round(growth_info.get('prior'), 2),
            'entry_growth_rate': _round(entry_growth.get('rate'), 3),
            'entry_growth_basis': entry_growth.get('basis') or 'insufficient',
            'entry_growth_recent': _round(entry_growth.get('recent'), 2),
            'entry_growth_prior': _round(entry_growth.get('prior'), 2),
            'observation_bucket': _observation_bucket(days_online),
            'wow_growth': _round(growth_rate, 3),
            'trend': _compact_trend(series.get(item['product_id']) or [], listed, end),
            'score': score,
            'score_parts': parts,
            'tier': tier,
            'tier_label': next(item['label'] for item in TIER_DEFINITIONS if item['key'] == tier),
            'action': action,
            'action_label': ACTION_LABELS.get(action, action),
            'reasons': reasons,
            'promotion': plan,
            'data_sufficient': days_online >= MIN_OBSERVATION_DAYS and data_days >= MIN_DATA_DAYS,
            'product_url': f'/products/{item["product_id"]}',
        })

    # No fact rows means unknown, not zero sales or a weak product.
    unknown_fields = ('net_sales', 'payment_amount', 'payment_qty', 'buyers', 'ipv',
                      'uv_per_day', 'ad_spend', 'refund_amount', 'net_per_day', 'score')
    for row in rows:
        row['metrics_end'] = daily_end.isoformat() if daily_end else None
        row['data_status'] = 'available' if row['data_days'] else 'pending'
        if not row['data_days']:
            for key in unknown_fields:
                row[key] = None
            row['score_parts'] = {}
            row['tier'], row['tier_label'] = 'B', 'B 观察中'
            row['action'], row['action_label'] = 'watch', '待经营数据'
            row['reasons'] = ['尚无上架后的经营记录，暂不评分、不作投放判断']
            row['promotion'] = {**row['promotion'], 'daily_budget': 0,
                                'target_roi': None, 'break_even_roi': None,
                                'budget_note': '经营数据尚未覆盖，暂不建议预算'}
    rows.sort(key=lambda row: (row['score'] is None, -(row['score'] or 0),
                              -(row['net_sales'] or 0), row['product_id']))

    tier_counts = {item['key']: 0 for item in TIER_DEFINITIONS}
    for row in rows:
        tier_counts[row['tier']] += 1

    total_net = sum(row['net_sales'] or 0 for row in rows)
    total_spend = sum(row['ad_spend'] or 0 for row in rows)
    total_pay = sum(row['payment_amount'] or 0 for row in rows)
    conversion_rates = [row['conversion_rate'] for row in rows if row['conversion_rate'] is not None and (row['ipv'] or 0) > 0]
    cart_rates = [row['cart_rate'] for row in rows if row['cart_rate'] is not None and (row['ipv'] or 0) > 0]

    summary = {
        'new_count': len(rows),
        'active_count': sum(1 for row in rows if (row['net_sales'] or 0) > 0),
        'potential_count': tier_counts['S'] + tier_counts['A'],
        'net_sales': round(total_net, 2),
        'ad_spend': round(total_spend, 2),
        'payment_amount': round(total_pay, 2),
        'roi': round(total_pay / total_spend, 2) if total_spend > 0 else None,
        'expense_ratio': round(total_spend / total_net, 4) if total_net > 0 else None,
        'median_conversion_rate': round(median(conversion_rates), 4) if conversion_rates else None,
        'median_cart_rate': round(median(cart_rates), 4) if cart_rates else None,
        'store_net_sales': round(store_net_sales, 2) if store_net_sales is not None else None,
        'net_share': round(total_net / store_net_sales, 4) if store_net_sales else None,
        'store_margin': store_margin,
        'store_margin_source': margin_source,
        'break_even_roi': round(1.0 / store_margin, 2) if store_margin else None,
        'spend_coverage': sum(1 for row in rows if (row['ad_spend'] or 0) > 0),
    }

    tiers = []
    for definition in TIER_DEFINITIONS:
        key = definition['key']
        tier_rows = [row for row in rows if row['tier'] == key]
        standard = TIER_STANDARDS[key]
        tiers.append({
            **definition,
            'count': tier_counts[key],
            'net_sales': round(sum(row['net_sales'] or 0 for row in tier_rows), 2),
            'ad_spend': round(sum(row['ad_spend'] or 0 for row in tier_rows), 2),
            'share': round(len(tier_rows) / len(rows), 4) if rows else 0,
            'standard': {
                'budget_ratio': standard['budget_ratio'],
                'budget_floor': standard['budget_floor'],
                'budget_cap': standard['budget_cap'],
                'roi_multiple': standard['roi_multiple'],
                'expense_ratio_cap': standard['expense_ratio_cap'],
                'review_days': standard['review_days'],
                'channel': standard['channel'],
                'raise_rule': standard['raise_rule'],
                'lower_rule': standard['lower_rule'],
            },
        })

    return {
        'window': {'start': start.isoformat(), 'end': end.isoformat(), 'days': window_days},
        'source': {'snapshot_date': snapshot, 'daily_end': daily_end.isoformat() if daily_end else None},
        'summary': summary,
        'tiers': tiers,
        'scope': _scope_payload(scope),
        'score_model': {
            'weights': SCORE_WEIGHTS,
            'anchors': SCORE_ANCHORS,
            'refund_cap': REFUND_CAP,
            'min_observation_days': MIN_OBSERVATION_DAYS,
            'min_data_days': MIN_DATA_DAYS,
            'note': ('增长动能占 30%：近7日净销售环比 +100% 得满分、0% 得 50 分、-100% 得 0 分；'
                     '上架不足 14 天用「上架以来前后半段」日均，上架不足 6 天按数据不足处理。'
                     '成交规模只占 10%，避免大爆款压住真正起量的新品；'
                     '退款率超过 35% 不允许进入 S/A；未投放商品的投放效率按 50 分中性处理。'),
        },
        'items': rows,
        'limitations': ([
            f'新品名单截至 {end.isoformat()}；经营数据截至 {daily_end.isoformat() if daily_end else "未采集"}，未覆盖日期不补零；无经营记录的商品暂不评分'
        ] if daily_end is None or daily_end < end else []) + (
            ['没有可用的在售快照，上架日期回退为商品档案 list_date，可能与千牛上架时间不一致']
            if any(item.get('list_source') == 'product_master_fallback' for item in items) else []
        ),
    }