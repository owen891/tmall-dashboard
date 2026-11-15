"""核心款追踪：按天还原《童袜核心款数据追踪》表，并补充推广效率指标。

口径说明（与飞书原表逐列对齐）：

基础盘（`daily_data`）
- 搜索 = `search_visitors`；访客 = `ipv`；加购 = `cart_users`；单量 = `buyers`；
- 成交金额（业内旧称「坑产」）= `payment_amount`；退款 = `refund_amount`；利润 = `operating_profit`；
- 转化率 = 单量 / 访客；搜索转化率 = `search_conversion`；
- 客单价 = 成交金额 / 单量；毛利率 = `gross_profit` / 成交金额。

流量来源（`sycm_item_flow_source_daily`，生意参谋「流量来源」渠道树）
- 手淘推荐访客 = 顶层渠道 `手淘推荐` 的 uv；
- 直通车访客 = `效果广告 > 关键词推广` 的 uv；
- 引力魔方访客 = `效果广告 > 人群推广` 的 uv。

  这三列在飞书原表里都是**访客数**（不是花费）。注意流量来源是多触点口径，
  同一访客可计入多个渠道，所以「搜索 + 手淘推荐 + 直通车 + 引力魔方」之和
  可以大于「访客」，这与生意参谋页面上的表现一致，不是数据错误。

推广盘（`promotion_daily_facts`）
- 总花费优先取 `channel='全部'` 的 `ad_spend`（与飞书「总金额」一致），
  缺该行时回退 `daily_data.ad_spend`；
- 总投产 = 归因成交金额 / 总花费；直接投产 = 直接成交金额 / 总花费；
- 推广加购率 = 推广加购数 / 点击量；加购成本 = 总花费 / 推广加购数；
- 拉新成本 = 总花费 / 推广新客数。
"""
from datetime import date as _date

from db import get_shop_id

CORE_TAG = '核心款'
DEFAULT_DAYS = 30
DEFAULT_LIMIT = 8
DEFAULT_LIMIT_PICKER = 60
TOTAL_CHANNEL = '全部'
KEYWORD_CHANNEL = '关键词推广'
CROWD_CHANNEL = '人群推广'

# 流量来源渠道名（生意参谋口径）
FLOW_RECOMMEND = '手淘推荐'
FLOW_KEYWORD = '关键词推广'   # 直通车
FLOW_CROWD = '人群推广'       # 引力魔方
FLOW_BELONG = 'farthest'
TREND_DAYS = 7


def _num(value):
    return None if value is None else float(value)


def _ratio(numerator, denominator):
    """除法口径统一走这里：分母缺失或为 0 返回 None，绝不返回 0 冒充有效值。"""
    try:
        numerator = float(numerator)
        denominator = float(denominator)
    except (TypeError, ValueError):
        return None
    if denominator == 0:
        return None
    return numerator / denominator


def _round(value, digits=4):
    return None if value is None else round(value, digits)


def resolve_range(conn, start=None, end=None, shop_id=None):
    """缺省取 `daily_data` 最近一天往前 30 天，保证首屏永远有数可看。"""
    shop_id = str(shop_id or get_shop_id())
    if not end:
        row = conn.execute(
            'SELECT MAX(date) AS latest FROM daily_data WHERE shop_id = ?', (shop_id,)
        ).fetchone()
        end = str(row['latest'])[:10] if row and row['latest'] else None
    if not end:
        return None, None
    if not start:
        start = conn.execute('SELECT date(?, ?) AS s', (end, f'-{DEFAULT_DAYS - 1} days')).fetchone()['s']
    return str(start)[:10], str(end)[:10]


def _tagged_product_ids(conn, shop_id):
    try:
        rows = conn.execute(
            '''SELECT DISTINCT t.product_id
                 FROM product_tags t
                 JOIN products p ON p.product_id = t.product_id
                WHERE t.tag = ?''',
            (CORE_TAG,),
        ).fetchall()
    except Exception:
        return []
    return [str(row['product_id']) for row in rows]


def _promotion_totals(conn, shop_id, start, end, product_ids=None):
    """按商品聚合推广总盘。

    口径必须与 `product_daily` 的逐日算法完全一致，否则清单卡与明细表尾会
    对不上：逐日的规则是「有万相台 channel=全部 行就用它，没有才回退商品日报
    花费」，所以这里用 LEFT JOIN 按天 COALESCE，而不是先 SUM 万相台再回退。
    """
    sql = '''SELECT d.product_id,
                    SUM(COALESCE(f.ad_spend, d.ad_spend)) AS ad_spend,
                    SUM(f.attributed_payment_amount) AS attributed,
                    SUM(f.direct_payment_amount) AS direct,
                    SUM(f.cart_adds) AS cart_adds,
                    SUM(f.new_buyers) AS new_buyers,
                    SUM(f.clicks) AS clicks
               FROM daily_data d
               LEFT JOIN (
                    SELECT product_id, date,
                           SUM(ad_spend) AS ad_spend,
                           SUM(attributed_payment_amount) AS attributed_payment_amount,
                           SUM(direct_payment_amount) AS direct_payment_amount,
                           SUM(cart_adds) AS cart_adds,
                           SUM(new_buyers) AS new_buyers,
                           SUM(clicks) AS clicks
                      FROM promotion_daily_facts
                     WHERE shop_id = ? AND channel = ? AND date BETWEEN ? AND ?
                     GROUP BY product_id, date
               ) f ON f.product_id = d.product_id AND f.date = d.date
              WHERE d.shop_id = ? AND d.date BETWEEN ? AND ?'''
    params = [shop_id, TOTAL_CHANNEL, start, end, shop_id, start, end]
    if product_ids:
        sql += f" AND d.product_id IN ({','.join('?' * len(product_ids))})"
        params.extend(product_ids)
    sql += ' GROUP BY d.product_id'
    return {str(row['product_id']): row for row in conn.execute(sql, params).fetchall()}


def _base_totals(conn, shop_id, start, end, product_ids=None, keep_zero=False):
    """区间内按商品聚合基础盘。

    `keep_zero=True` 时保留区间内零成交/无日报的商品（核心款必须始终出现在
    清单里，否则用户打了标签却看不到它，连取消星标的入口都没有）。默认关闭，
    避免「成交金额 Top N 兜底」模式把全店零成交商品都算进清单。
    """
    # keep_zero 时从 products 出发 LEFT JOIN，才能把「区间内一条日报都没有」的
    # 核心款也带出来（此时 gsv 等聚合为 NULL，下游 _num 会归一成 0）。
    if keep_zero and product_ids:
        sql = '''SELECT p.product_id,
                        MAX(p.title) AS title,
                        MAX(p.list_date) AS list_date,
                        MAX(p.image_url) AS image_url,
                        SUM(d.payment_amount) AS gsv,
                        SUM(d.refund_amount) AS refund_amount,
                        SUM(d.operating_profit) AS operating_profit,
                        SUM(d.gross_profit) AS gross_profit,
                        SUM(d.ipv) AS visitors,
                        SUM(d.search_visitors) AS search_visitors,
                        SUM(d.cart_users) AS cart_users,
                        SUM(d.cart_qty) AS cart_qty,
                        SUM(d.fav_users) AS fav_users,
                        SUM(d.buyers) AS buyers,
                        SUM(d.new_payment_buyers) AS new_buyers,
                        SUM(d.ad_spend) AS daily_ad_spend
                   FROM products p
                   LEFT JOIN daily_data d
                     ON d.product_id = p.product_id AND d.shop_id = ? AND d.date BETWEEN ? AND ?
                  WHERE p.product_id IN ({placeholders})
                  GROUP BY p.product_id'''
        params = [shop_id, start, end, *product_ids]
        return conn.execute(
            sql.format(placeholders=','.join('?' * len(product_ids))), params
        ).fetchall()

    sql = '''SELECT d.product_id,
                    MAX(p.title) AS title,
                    MAX(p.list_date) AS list_date,
                    MAX(p.image_url) AS image_url,
                    SUM(d.payment_amount) AS gsv,
                    SUM(d.refund_amount) AS refund_amount,
                    SUM(d.operating_profit) AS operating_profit,
                    SUM(d.gross_profit) AS gross_profit,
                    SUM(d.ipv) AS visitors,
                    SUM(d.search_visitors) AS search_visitors,
                    SUM(d.cart_users) AS cart_users,
                    SUM(d.cart_qty) AS cart_qty,
                    SUM(d.fav_users) AS fav_users,
                    SUM(d.buyers) AS buyers,
                    SUM(d.new_payment_buyers) AS new_buyers,
                    SUM(d.ad_spend) AS daily_ad_spend
               FROM daily_data d
               JOIN products p ON p.product_id = d.product_id
              WHERE d.shop_id = ? AND d.date BETWEEN ? AND ?'''
    params = [shop_id, start, end]
    if product_ids:
        sql += f" AND d.product_id IN ({','.join('?' * len(product_ids))})"
        params.extend(product_ids)
    sql += ' GROUP BY d.product_id HAVING SUM(d.payment_amount) > 0'
    return conn.execute(sql, params).fetchall()


def _flow_totals(conn, start, end, product_ids=None):
    """按商品聚合流量来源访客（手淘推荐 / 直通车 / 引力魔方）。"""
    sql = '''SELECT item_id,
                    SUM(CASE WHEN channel_name = ? AND IFNULL(parent_channel, '') = '' THEN uv ELSE 0 END) AS recommend,
                    SUM(CASE WHEN channel_name = ? THEN uv ELSE 0 END) AS keyword,
                    SUM(CASE WHEN channel_name = ? THEN uv ELSE 0 END) AS crowd
               FROM sycm_item_flow_source_daily
              WHERE stat_date BETWEEN ? AND ? AND belong = ?'''
    params = [FLOW_RECOMMEND, FLOW_KEYWORD, FLOW_CROWD, start, end, FLOW_BELONG]
    if product_ids:
        sql += f" AND item_id IN ({','.join('?' * len(product_ids))})"
        params.extend(product_ids)
    sql += ' GROUP BY item_id'
    try:
        return {str(row['item_id']): row for row in conn.execute(sql, params).fetchall()}
    except Exception:
        return {}


def _flow_by_date(conn, product_id, start, end):
    """单款逐日的流量来源访客；缺数据的日期不出现在结果里。"""
    try:
        rows = conn.execute(
            '''SELECT stat_date,
                      SUM(CASE WHEN channel_name = ? AND IFNULL(parent_channel, '') = '' THEN uv ELSE 0 END) AS recommend,
                      SUM(CASE WHEN channel_name = ? THEN uv ELSE 0 END) AS keyword,
                      SUM(CASE WHEN channel_name = ? THEN uv ELSE 0 END) AS crowd
                 FROM sycm_item_flow_source_daily
                WHERE item_id = ? AND stat_date BETWEEN ? AND ? AND belong = ?
                GROUP BY stat_date''',
            (FLOW_RECOMMEND, FLOW_KEYWORD, FLOW_CROWD, str(product_id), start, end, FLOW_BELONG),
        ).fetchall()
    except Exception:
        return {}
    return {str(row['stat_date'])[:10]: row for row in rows}


def _trend(conn, shop_id, product_id, end, days=TREND_DAYS):
    """近 N 天成交金额序列，供清单页画迷你趋势。"""
    rows = conn.execute(
        '''SELECT date, payment_amount FROM daily_data
            WHERE shop_id = ? AND product_id = ? AND date <= ?
            ORDER BY date DESC LIMIT ?''',
        (shop_id, str(product_id), end, days),
    ).fetchall()
    series = [round(float(row['payment_amount'] or 0), 2) for row in reversed(rows)]
    return series


def _summarize_row(base, promo, flow):
    gsv = _num(base['gsv']) or 0.0
    refund = _num(base['refund_amount']) or 0.0
    promo_spend = _num(promo['ad_spend']) if promo else None
    spend = promo_spend if promo_spend is not None else (_num(base['daily_ad_spend']) or 0.0)
    recommend = int(flow['recommend']) if flow else None
    keyword = int(flow['keyword']) if flow else None
    crowd = int(flow['crowd']) if flow else None
    return {
        'product_id': str(base['product_id']),
        'title': base['title'] or str(base['product_id']),
        'image_url': base['image_url'],
        'list_date': base['list_date'],
        'gsv': round(gsv, 2),
        'refund_amount': round(refund, 2),
        'net_gsv': round(gsv - refund, 2),
        'operating_profit': _round(_num(base['operating_profit']), 2),
        'profit_rate': _round(_ratio(base['operating_profit'], gsv), 4),
        'visitors': int(base['visitors'] or 0),
        'search_visitors': int(base['search_visitors'] or 0),
        'recommend_visitors': recommend,
        'keyword_visitors': keyword,
        'crowd_visitors': crowd,
        'cart_users': int(base['cart_users'] or 0),
        'cart_qty': int(base['cart_qty'] or 0),
        'fav_users': int(base['fav_users'] or 0),
        'buyers': int(base['buyers'] or 0),
        'new_buyers': int(base['new_buyers'] or 0),
        'conversion_rate': _round(_ratio(base['buyers'], base['visitors']), 4),
        'cart_rate': _round(_ratio(base['cart_users'], base['visitors']), 4),
        'average_order_value': _round(_ratio(gsv, base['buyers']), 2),
        'uv_value': _round(_ratio(gsv, base['visitors']), 2),
        'ad_spend': round(spend, 2),
        'expense_ratio': _round(_ratio(spend, gsv - refund), 4),
        'ad_roi': _round(_ratio(promo['attributed'] if promo else None, spend), 2),
        'direct_roi': _round(_ratio(promo['direct'] if promo else None, spend), 2),
        'cart_cost': _round(_ratio(spend, promo['cart_adds'] if promo else None), 2),
        'new_buyer_cost': _round(_ratio(spend, promo['new_buyers'] if promo else None), 2),
        'ad_cart_rate': _round(_ratio(promo['cart_adds'] if promo else None, promo['clicks'] if promo else None), 4),
    }


def list_core_products(conn, start=None, end=None, shop_id=None, limit=DEFAULT_LIMIT):
    """核心款清单：优先取打了 `核心款` 标签的商品，没有标签时按近 N 天成交金额 Top N 兜底。"""
    shop_id = str(shop_id or get_shop_id())
    start, end = resolve_range(conn, start, end, shop_id)
    if not start:
        return {'available': False, 'mode': None, 'items': [], 'start': None, 'end': None,
                'missing_inputs': ['daily_data']}

    tagged = _tagged_product_ids(conn, shop_id)
    mode = 'tag' if tagged else 'auto'
    if mode == 'tag':
        # 打了标签的核心款必须全部出现，哪怕区间内零成交（否则用户看不到它、
        # 也点不到星标取消，弹窗还会把「已标记」误判成「未标记」）。
        bases = _base_totals(conn, shop_id, start, end, tagged, keep_zero=True)
    else:
        bases = _base_totals(conn, shop_id, start, end)
    product_ids = [str(b['product_id']) for b in bases]
    promos = _promotion_totals(conn, shop_id, start, end, product_ids or None)
    flows = _flow_totals(conn, start, end, product_ids or None)

    items = []
    for base in bases:
        pid = str(base['product_id'])
        item = _summarize_row(base, promos.get(pid), flows.get(pid))
        item['trend'] = _trend(conn, shop_id, pid, end)
        items.append(item)
    items.sort(key=lambda item: item['gsv'], reverse=True)
    total_count = len(items)
    items = items[: max(1, int(limit or DEFAULT_LIMIT))]

    total_gsv = sum(item['gsv'] for item in items)
    total_net_gsv = sum(item['net_gsv'] for item in items)
    total_spend = sum(item['ad_spend'] for item in items)
    total_profit = sum(item['operating_profit'] or 0 for item in items)
    total_visitors = sum(item['visitors'] for item in items)
    total_cart = sum(item['cart_users'] for item in items)
    total_new = sum(item['new_buyers'] for item in items)
    # 汇总的推广效率指标必须与单款行同口径：分母取万相台推广盘的加购数/新客数，
    # 而不是基础盘的加购人数/支付新客数，否则汇总值会比任何一款都低。
    # 分子分母都限定在**截断后**的清单内，避免投产比被清单外的推广数据虚高。
    scoped_promos = [promos[str(item['product_id'])] for item in items
                     if str(item['product_id']) in promos]
    promo_attributed = sum(float(p['attributed'] or 0) for p in scoped_promos)
    promo_direct = sum(float(p['direct'] or 0) for p in scoped_promos)
    promo_cart_adds = sum(float(p['cart_adds'] or 0) for p in scoped_promos)
    promo_new_buyers = sum(float(p['new_buyers'] or 0) for p in scoped_promos)
    promo_clicks = sum(float(p['clicks'] or 0) for p in scoped_promos)
    return {
        'available': bool(items),
        'mode': mode,
        'start': start,
        'end': end,
        'items': items,
        'total_count': total_count,
        'truncated': total_count > len(items),
        'summary': {
            'count': len(items),
            'gsv': round(total_gsv, 2),
            'net_gsv': round(total_net_gsv, 2),
            'ad_spend': round(total_spend, 2),
            'operating_profit': round(total_profit, 2),
            'visitors': total_visitors,
            'cart_users': total_cart,
            # 与单款/逐日一致：投入占比 = 花费 / (成交金额 - 退款)，即净成交口径。
            'expense_ratio': _round(_ratio(total_spend, total_net_gsv), 4),
            'profit_rate': _round(_ratio(total_profit, total_gsv), 4),
            'total_roi': _round(_ratio(promo_attributed, total_spend), 2),
            'direct_roi': _round(_ratio(promo_direct, total_spend), 2),
            'cart_cost': _round(_ratio(total_spend, promo_cart_adds), 2),
            'new_buyer_cost': _round(_ratio(total_spend, promo_new_buyers), 2),
            'ad_cart_rate': _round(_ratio(promo_cart_adds, promo_clicks), 4),
        },
        'missing_inputs': [],
    }


def list_products(conn, start=None, end=None, shop_id=None, query='', limit=DEFAULT_LIMIT_PICKER):
    """选款用的全店候选：带主图与区间成交金额/访客，并标出是否已打「核心款」标签。

    与 `list_core_products` 的区别是这里不按标签收窄 —— 核心款追踪页允许直接
    挑店里任意一个商品看逐日，标签只用来决定默认清单里有谁。
    """
    shop_id = str(shop_id or get_shop_id())
    start, end = resolve_range(conn, start, end, shop_id)
    if not start:
        return {'available': False, 'items': [], 'start': None, 'end': None,
                'missing_inputs': ['daily_data']}

    keyword = (query or '').strip()
    sql = '''SELECT p.product_id,
                    MAX(p.title) AS title,
                    MAX(p.image_url) AS image_url,
                    MAX(p.list_date) AS list_date,
                    SUM(COALESCE(d.payment_amount, 0)) AS gsv,
                    SUM(COALESCE(d.ipv, 0)) AS visitors
               FROM products p
               JOIN daily_data d ON d.product_id = p.product_id
              WHERE d.shop_id = ? AND d.date BETWEEN ? AND ?'''
    params = [shop_id, start, end]
    if keyword:
        sql += ' AND (p.title LIKE ? OR p.product_id LIKE ?)'
        like = f'%{keyword}%'
        params.extend([like, like])
    sql += ' GROUP BY p.product_id ORDER BY gsv DESC LIMIT ?'
    params.append(max(1, int(limit or DEFAULT_LIMIT_PICKER)))
    try:
        rows = conn.execute(sql, params).fetchall()
    except Exception:
        return {'available': False, 'items': [], 'start': start, 'end': end,
                'missing_inputs': ['products', 'daily_data']}

    tagged = set(_tagged_product_ids(conn, shop_id))

    # 已打「核心款」的商品必须始终出现在候选里，否则小成交金额的核心款会掉出
    # Top N 列表，用户在弹窗里既看不到它、也无法点星标取消。
    # 只在没有搜索词时补，避免搜索结果被无关核心款污染。
    if tagged and not keyword:
        seen = {str(row['product_id']) for row in rows}
        missing_ids = sorted(tagged - seen)
        if missing_ids:
            placeholders = ','.join('?' for _ in missing_ids)
            extra = conn.execute(
                f'''SELECT p.product_id,
                           MAX(p.title) AS title,
                           MAX(p.image_url) AS image_url,
                           MAX(p.list_date) AS list_date,
                           SUM(COALESCE(d.payment_amount, 0)) AS gsv,
                           SUM(COALESCE(d.ipv, 0)) AS visitors
                      FROM products p
                      JOIN daily_data d ON d.product_id = p.product_id
                     WHERE d.shop_id = ? AND d.date BETWEEN ? AND ?
                       AND p.product_id IN ({placeholders})
                     GROUP BY p.product_id''',
                [shop_id, start, end, *missing_ids],
            ).fetchall()
            rows = list(rows) + list(extra)

    items = []
    for row in rows:
        pid = str(row['product_id'])
        items.append({
            'product_id': pid,
            'title': row['title'] or pid,
            'image_url': row['image_url'],
            'list_date': row['list_date'],
            'gsv': round(float(row['gsv'] or 0), 2),
            'visitors': int(row['visitors'] or 0),
            'is_core': pid in tagged,
        })
    # 核心款置顶：它们通常是用户最常切换的款，沉在 120 条末尾等于找不到。
    # sort 是稳定排序，核心款内部仍按成交金额降序。
    items.sort(key=lambda item: (not item['is_core'], -item['gsv']))
    return {
        'available': bool(items),
        'items': items,
        'start': start,
        'end': end,
        'query': keyword,
        'missing_inputs': [],
    }


def _daily_rows(conn, shop_id, product_id, start, end):
    return conn.execute(
        '''SELECT date, ipv, search_visitors, recommend_ipv, payment_amount, refund_amount,
                  gross_profit, operating_profit, buyers, cart_users, cart_qty, fav_users,
                  ad_spend, payment_conversion, search_conversion, new_payment_buyers
             FROM daily_data
            WHERE shop_id = ? AND product_id = ? AND date BETWEEN ? AND ?
            ORDER BY date''',
        (shop_id, product_id, start, end),
    ).fetchall()


def _promo_by_date(conn, shop_id, product_id, start, end):
    """返回 {date: {'total': row}}；分渠道花费不在本页展示（原表只看总花费）。"""
    rows = conn.execute(
        '''SELECT date, channel, SUM(ad_spend) AS ad_spend,
                  SUM(attributed_payment_amount) AS attributed,
                  SUM(direct_payment_amount) AS direct,
                  SUM(cart_adds) AS cart_adds,
                  SUM(new_buyers) AS new_buyers,
                  SUM(clicks) AS clicks
             FROM promotion_daily_facts
            WHERE shop_id = ? AND product_id = ? AND date BETWEEN ? AND ?
            GROUP BY date, channel''',
        (shop_id, product_id, start, end),
    ).fetchall()
    bucket = {}
    for row in rows:
        entry = bucket.setdefault(str(row['date'])[:10], {'total': None})
        if row['channel'] == TOTAL_CHANNEL:
            entry['total'] = row
    return bucket


def product_daily(conn, product_id, start=None, end=None, shop_id=None):
    """单款逐日明细 + 合计；飞书原表每一行对应这里的一条 day 记录。"""
    shop_id = str(shop_id or get_shop_id())
    start, end = resolve_range(conn, start, end, shop_id)
    if not start:
        return {'available': False, 'rows': [], 'missing_inputs': ['daily_data']}

    product = conn.execute(
        'SELECT product_id, title, image_url, list_date, tier FROM products WHERE product_id = ?',
        (str(product_id),),
    ).fetchone()
    if not product:
        return {'available': False, 'rows': [], 'missing_inputs': ['products']}

    bases = _daily_rows(conn, shop_id, product_id, start, end)
    promos = _promo_by_date(conn, shop_id, product_id, start, end)
    flows = _flow_by_date(conn, product_id, start, end)
    list_date = product['list_date']

    rows = []
    flow_days = 0
    for base in bases:
        day = str(base['date'])[:10]
        promo = promos.get(day, {})
        total = promo.get('total')
        promo_spend = _num(total['ad_spend']) if total else None
        spend = promo_spend if promo_spend is not None else (_num(base['ad_spend']) or 0.0)
        gsv = _num(base['payment_amount']) or 0.0
        refund = _num(base['refund_amount']) or 0.0
        buyers = base['buyers']
        visitors = base['ipv']
        cart_adds = _num(total['cart_adds']) if total else None
        clicks = _num(total['clicks']) if total else None
        new_buyers = _num(total['new_buyers']) if total else None
        flow = flows.get(day)
        if flow:
            flow_days += 1

        day_index = None
        if list_date and day >= str(list_date)[:10]:
            # 纯日期差，不必逐行回数据库问一次 julianday（30 行就是 30 次多余查询）。
            day_index = (_date.fromisoformat(day) - _date.fromisoformat(str(list_date)[:10])).days + 1

        rows.append({
            'date': day,
            'day_index': day_index,
            'search_visitors': int(base['search_visitors'] or 0),
            'visitors': int(visitors or 0),
            'recommend_visitors': int(flow['recommend'] or 0) if flow else None,
            'keyword_visitors': int(flow['keyword'] or 0) if flow else None,
            'crowd_visitors': int(flow['crowd'] or 0) if flow else None,
            'conversion_rate': _round(_ratio(buyers, visitors), 4),
            'search_conversion_rate': _round(base['search_conversion'], 4),
            'cart_users': int(base['cart_users'] or 0),
            'cart_qty': int(base['cart_qty'] or 0),
            'fav_users': int(base['fav_users'] or 0),
            'cart_rate': _round(_ratio(base['cart_users'], visitors), 4),
            'orders': int(buyers or 0),
            'average_order_value': _round(_ratio(gsv, buyers), 2),
            'uv_value': _round(_ratio(gsv, visitors), 2),
            'gsv': round(gsv, 2),
            'operating_profit': _round(_num(base['operating_profit']), 2),
            'gross_margin': _round(_ratio(base['gross_profit'], gsv), 4),
            'ad_spend': round(spend, 2),
            'refund_amount': round(refund, 2),
            'expense_ratio': _round(_ratio(spend, gsv - refund), 4),
            'total_roi': _round(_ratio(total['attributed'] if total else None, spend), 2),
            'direct_roi': _round(_ratio(total['direct'] if total else None, spend), 2),
            'ad_cart_rate': _round(_ratio(cart_adds, clicks), 4),
            'cart_cost': _round(_ratio(spend, cart_adds), 2),
            'new_buyer_cost': _round(_ratio(spend, new_buyers), 2),
        })

    totals = {
        'days': len(rows),
        'gsv': round(sum(row['gsv'] for row in rows), 2),
        'ad_spend': round(sum(row['ad_spend'] for row in rows), 2),
        'refund_amount': round(sum(row['refund_amount'] for row in rows), 2),
        'operating_profit': round(sum(row['operating_profit'] or 0 for row in rows), 2),
        'visitors': sum(row['visitors'] for row in rows),
        'search_visitors': sum(row['search_visitors'] for row in rows),
        'buyers': sum(row['orders'] for row in rows),
        'cart_users': sum(row['cart_users'] for row in rows),
        'cart_qty': sum(row['cart_qty'] for row in rows),
        'fav_users': sum(row['fav_users'] for row in rows),
    }
    for key in ('recommend_visitors', 'keyword_visitors', 'crowd_visitors'):
        if any(row[key] is not None for row in rows):
            totals[key] = sum(row[key] or 0 for row in rows)
        else:
            totals[key] = None
    totals['conversion_rate'] = _round(_ratio(totals['buyers'], totals['visitors']), 4)
    totals['cart_rate'] = _round(_ratio(totals['cart_users'], totals['visitors']), 4)
    totals['average_order_value'] = _round(_ratio(totals['gsv'], totals['buyers']), 2)
    totals['uv_value'] = _round(_ratio(totals['gsv'], totals['visitors']), 2)
    totals['expense_ratio'] = _round(_ratio(totals['ad_spend'], totals['gsv'] - totals['refund_amount']), 4)
    totals['profit_rate'] = _round(_ratio(totals['operating_profit'], totals['gsv']), 4)
    promo_spend_total = sum(row['ad_spend'] for row in rows)
    totals['total_roi'] = _round(_ratio(sum(float(p['total']['attributed'] or 0) for p in promos.values() if p.get('total')),
                                          promo_spend_total), 2)
    totals['direct_roi'] = _round(_ratio(sum(float(p['total']['direct'] or 0) for p in promos.values() if p.get('total')),
                                          promo_spend_total), 2)
    cart_adds_total = sum(float(p['total']['cart_adds'] or 0) for p in promos.values() if p.get('total'))
    new_buyers_total = sum(float(p['total']['new_buyers'] or 0) for p in promos.values() if p.get('total'))
    clicks_total = sum(float(p['total']['clicks'] or 0) for p in promos.values() if p.get('total'))
    totals['cart_cost'] = _round(_ratio(promo_spend_total, cart_adds_total), 2)
    totals['new_buyer_cost'] = _round(_ratio(promo_spend_total, new_buyers_total), 2)
    # 表尾这两列原来恒为 `--`：推广加购率可直接用同源的 clicks 加权，
    # 毛利率用 Σ毛利 / Σ成交金额（与逐日行同公式），不必留空。
    totals['ad_cart_rate'] = _round(_ratio(cart_adds_total, clicks_total), 4)
    gross_profit_total = sum(_num(base['gross_profit']) or 0.0 for base in bases)
    totals['gross_margin'] = _round(_ratio(gross_profit_total, totals['gsv']), 4)

    missing_fields = []
    if flow_days < len(rows):
        missing_fields.append('flow_source')
    # 毛利率缺口：上游 `gross_profit` 未采集的日期，页面要能提示而不是只显示 `--`。
    gross_days = sum(1 for base in bases if _num(base['gross_profit']) is not None)
    if gross_days < len(bases):
        missing_fields.append('gross_profit')

    return {
        'available': bool(rows),
        'product': {
            'product_id': str(product['product_id']),
            'title': product['title'] or str(product['product_id']),
            'image_url': product['image_url'],
            'list_date': product['list_date'],
            'tier': product['tier'],
        },
        'start': start,
        'end': end,
        'rows': rows,
        'totals': totals,
        'missing_fields': missing_fields,
        'sources': ['daily_data', 'promotion_daily_facts', 'sycm_item_flow_source_daily'],
    }
