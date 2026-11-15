# -*- coding: utf-8 -*-
"""入池以来增长的判定（纯计算，不碰数据库）。

口径严格对齐 fatiaocheng 的 evaluatePotential —— 这套规则是那份系统的核心资产，
照抄规则、不照抄代码结构（Python 版便于单测与 API 复用）。

规则要点：
    入池日      该商品的**第一个快照日**。分母固定在这一天，缺采不漂移。
    每日取值    取当日**最后一次**快照（同一天可能采多次）。
    累计回退    任一日的值比前一日小 → 判「数据不足」（口径变了或数据脏）。
    模糊值      任一端是分档值（100+人付款）→ 判「数据不足」，不硬算。
    基数 0      不算百分比，标「从零起量」，只给净增量。
    小基数      <10 提示「结合净增量看」，不单独当增长信号。
    qualified   观察天数 > 1 **且** 增长率 > 0。
    当天未结束  标「暂估」（provisional）。

为什么这么严：
    新品榜里的「N人付款」是累计展示值，平台会给分档（100+、4万+）。
    把分档当地精确值算百分比，或者拿缺采日当 0，都会造出假增长。
    宁可判「数据不足」，也不给错误的增长结论 —— 这正是 fatiaocheng 的做法
    （实测其页面 3300 个商品里有 2481 个被标为「数据不足」）。
"""

from datetime import date, datetime, timedelta
import re

# 严格精确销量格式：千分位数字 + 人付款/人已付款/件。
# `100+人付款`、`4万+人付款` 都不匹配 —— 它们是分档下界，不能参与增长计算。
_EXACT_SALES_RE = re.compile(r'^((?:\d{1,3}(?:,\d{3})+)|\d+)\s*(?:人付款|人已付款|件)$')

# 小基数阈值：低于这个值的增长率噪声极大
SMALL_BASE_WARNING = 10
# 北京时间偏移（采集时间戳是 UTC，业务按北京时间算「日」）
CST_OFFSET_HOURS = 8
MODEL_VERSION = 'new-item-potential-v1'
# 认可的累计口径。不在其中的（含缺失）= 未确认，不能算增长率。
KNOWN_BASES = ('cumulative_buyers', 'cumulative_units')

STATUS_QUALIFIED = 'qualified'
STATUS_WATCH = 'watch'
STATUS_INSUFFICIENT = 'insufficient'


def _parse_ts(value):
    """ISO 时间戳 → datetime（带时区）。解析失败返回 None。"""
    text = str(value or '').strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace('Z', '+00:00'))
    except ValueError:
        return None


def business_day(value):
    """UTC 时间戳 → 北京时间自然日（date）。这是「入池日/观察天数」的单位。"""
    dt = _parse_ts(value)
    if dt is None:
        if isinstance(value, date):
            return value
        return None
    if dt.tzinfo is not None:
        dt = dt.replace(tzinfo=None) + timedelta(hours=CST_OFFSET_HOURS)
    return dt.date()


def _exact_count(point):
    """取该快照的精确累计值；不是**严格**精确格式就返回 None。

    严格口径（对齐 fatiaocheng 的 exactPotentialCount）：
      文本必须完全匹配 `数字 + (件|人付款|人已付款)`，允许千分位，
      且数值要与展示值一致。`100+人付款`、`4万+人付款`、`1.2万+人付款`
      这类分档/量级一律不算 —— 它们是**下界**，拿去做百分比会系统性偏低。

    为什么不用「包含 + 就排除」这种宽松判断：
      `1,695人付款` 是精确的，`100+人付款` 不是，两者的差别只在 `+`；
      但还有 `4万+人付款` 这种带量级单位又带 + 的，宽松规则容易漏。
    """
    if point is None:
        return None
    text = str(point.get('sales_text') or '').strip()
    matched = _EXACT_SALES_RE.match(text)
    if not matched:
        return None
    digits = matched.group(1).replace(',', '')
    try:
        value = int(digits)
    except ValueError:
        return None
    if value < 0:
        return None
    # 展示值与解析值必须一致，否则说明我们理解错了这一列的格式
    shown = point.get('sales_value')
    if shown in (None, ''):
        return None
    try:
        if float(shown) != float(value):
            return None
    except (TypeError, ValueError):
        return None
    return float(value)


def _empty_result(reason):
    return {
        'model_version': MODEL_VERSION,
        'status': STATUS_INSUFFICIENT,
        'reason': reason,
        'baseline': None,
        'current': None,
        'net_increase': None,
        'growth_rate': None,
        'ratio': None,
        'observation_days': 0,
        'entry_day': None,
        'target_day': None,
        'entry_label': '',
        'target_label': '',
        'zero_start': False,
        'small_base': False,
        'provisional': False,
        'stale': False,
        'daily': [],
        'unit': '人',
    }


def evaluate_potential(points, end_day=None, now=None, basis=None):
    """评估单个商品的入池以来增长。

    @param points  [{captured_at, sales_value, sales_exact, sales_text, rank_value, price_value}]
    @param end_day 统计截止日（date）；不给就用该商品最后一个快照日
    @param now     当前时间（datetime；用于判定「当天未结束」）
    @param basis   累计口径（'cumulative_buyers' / 'cumulative_units'）。
                   **未确认就判「数据不足」**——不知道这一列是「累计付款人数」
                   还是「累计售出件数」，算出来的增长率没有意义。
                   实测 33 家店里 10 家没有这个字段，它们的所有商品都该判数据不足；
                   不检查这一点会把 1081 个口径未确认的商品误判成潜力品。
    @returns dict  见 _empty_result 的字段
    """
    if not points:
        return _empty_result('没有有效日期快照')

    parsed = []
    for point in points:
        parsed.append({**point, '_dt': _parse_ts(point.get('captured_at')), '_day': business_day(point.get('captured_at'))})
    parsed = [p for p in parsed if p['_dt'] is not None and p['_day'] is not None]
    if not parsed:
        return _empty_result('没有有效日期快照')
    parsed.sort(key=lambda p: p['_dt'])

    today = (now or datetime.now()).date()
    # ⚠ end_day 是**统计截止日**，不是该商品最后一个快照日。
    # 两者不同会有实质影响：某商品 10/31 之后再没被采到，截止日仍是 11/01，
    # 观察天数应按 10/17→11/01 算 16 天（并标「当天缺采」），
    # 而不是按 10/17→10/31 算 15 天。fatiaocheng 页面显示的「观察 15 天」
    # 正是 10/18→11/01，口径一致。
    if end_day is None:
        end_day = parsed[-1]['_day']
    end_day = min(end_day, today)

    points_in_range = [p for p in parsed if p['_day'] <= end_day]
    if not points_in_range:
        return _empty_result('截止日内没有快照')

    entry_day = points_in_range[0]['_day']
    # target 取该商品**自己的最后一个快照日**（对齐 fatiaocheng: target = points.at(-1)）。
    # 商品掉出榜单后就不再被采到；若用全局截止日当 target，大量商品会因
    # 「截止日当天没快照」被判数据不足（实测 3586/4701 全中招，与它完全对不上）。
    # 观察天数因此是「该商品自己的观察窗口」，跨商品比较要按天数分组。
    target_day = points_in_range[-1]['_day']

    # 同一天可能采多次：只保留当日最后一次（fatiaocheng 的口径）
    by_day = {}
    conflicts = set()
    for point in points_in_range:
        day = point['_day']
        prev = by_day.get(day)
        if prev is None or point['_dt'] > prev['_dt']:
            by_day[day] = point
        elif point['_dt'] == prev['_dt'] and point.get('sales_value') != prev.get('sales_value'):
            conflicts.add(day)

    observation_days = (target_day - entry_day).days + 1
    result = _empty_result('')
    result.update({
        'observation_days': observation_days,
        'entry_day': entry_day.isoformat(),
        'target_day': target_day.isoformat(),
        'entry_label': _day_label(entry_day),
        'target_label': _day_label(target_day),
        # 统计截止日当天还没走完 → 暂估
        'provisional': target_day == today,
        'stale': target_day < end_day,
    })

    # 逐日序列（缺采日 value=None，明确标注，不补 0）
    daily = []
    cursor = entry_day
    while cursor <= target_day:
        point = by_day.get(cursor)
        daily.append({
            'date': cursor.isoformat(),
            'label': _day_label(cursor),
            'captured_at': point.get('captured_at') if point else None,
            'value': _exact_count(point),
            'text': (point.get('sales_text') if point else '') or '',
            'missing': point is None,
        })
        cursor += timedelta(days=1)
    result['daily'] = daily

    # 口径未确认：观察天数/趋势线照常给出（那些是客观事实），
    # 但不给增长率 —— 不知道这一列是「付款人数」还是「售出件数」，
    # 百分比没有意义。放在这里而不是函数开头，是为了让页面仍能显示观察窗口。
    if basis not in KNOWN_BASES:
        return {**result, 'reason': '累计口径未确认，不能计算入池增长率'}

    if conflicts:
        return {**result, 'reason': '同时间快照冲突，等待核查'}

    first = by_day.get(entry_day)
    if first is None:
        return {**result, 'reason': '入池日没有有效快照，不能把后续日期当作入池基准'}
    last = by_day.get(target_day)
    if last is None:
        return {**result, 'reason': '截止日当天没有采集快照，不能用更早的数据代替'}

    baseline = _exact_count(first)
    current = _exact_count(last)
    if baseline is None or current is None:
        return {**result, 'reason': '入池日或最近有效日为模糊值、缺失值或单位不符'}

    # 累计值不该回退；回退说明口径变了或数据脏，不硬算
    exact_values = [p['value'] for p in daily if p['value'] is not None]
    for index in range(1, len(exact_values)):
        if exact_values[index] < exact_values[index - 1]:
            return {**result, 'baseline': baseline, 'current': current,
                    'reason': '累计数量发生回退，需核实口径'}

    net_increase = current - baseline
    small_base = 0 < baseline < SMALL_BASE_WARNING
    notes = []
    if result['provisional']:
        notes.append('当天未结束，暂估')
    if result['stale']:
        notes.append('当天缺采，显示最近观察日')
    if any(p['value'] is None and not p['missing'] for p in daily):
        notes.append('中间趋势有模糊值')
    if any(p['missing'] for p in daily):
        notes.append('中间有缺采日')
    if small_base:
        notes.append(f'小基数（<{SMALL_BASE_WARNING}），请结合净增量')

    base = {
        **result,
        'baseline': baseline,
        'current': current,
        'net_increase': net_increase,
        'small_base': small_base,
    }

    # 入池基数为 0：不算百分比，只报净增
    if baseline == 0:
        zero_start = current > 0
        reason = ('从零起量' if zero_start else '入池基数为 0') + f'，不计算百分比；净增 {_fmt_num(net_increase)} 人'
        if notes:
            reason += '；' + '；'.join(notes)
        return {**base, 'status': STATUS_WATCH, 'zero_start': zero_start, 'reason': reason}

    ratio = current / baseline
    growth_rate = (ratio - 1) * 100
    # 观察 >1 天且增长 → qualified；否则 watch（观察 1 天谈不上「增长」）
    status = STATUS_QUALIFIED if observation_days > 1 and growth_rate > 0 else STATUS_WATCH
    reason = (f'入池{result["entry_label"]}起 {observation_days} 天：'
              f'{_fmt_num(baseline)}→{_fmt_num(current)} 人，{growth_rate:.1f}%，'
              f'净增 {_fmt_num(net_increase)} 人')
    if notes:
        reason += '；' + '；'.join(notes)
    return {**base, 'ratio': ratio, 'growth_rate': growth_rate, 'status': status, 'reason': reason}


def _day_label(day):
    return f'{day.month}/{day.day}'


def _fmt_num(value):
    if value is None:
        return '—'
    if float(value).is_integer():
        return str(int(value))
    return f'{value:.1f}'


def evaluate_many(items, end_day=None, now=None):
    """批量评估，统一用**同一个统计截止日**。

    截止日必须全局统一：各商品的「观察天数」要能在同一把尺子上比较，
    按商品各自的最后快照日算会让观察期长度各不相同，排名就没意义了。

    @param items [(store_id, item_id, points)] 或 [{'store_id','item_id','points'}]
    @returns list[dict] 每项在 evaluate_potential 结果上附带 store_id / item_id
    """
    if end_day is None:
        days = []
        for item in items:
            points = item['points'] if isinstance(item, dict) else item[2]
            for point in points:
                day = business_day(point.get('captured_at'))
                if day is not None:
                    days.append(day)
        end_day = max(days) if days else (now or datetime.now()).date()

    results = []
    for item in items:
        if isinstance(item, dict):
            store_id = item.get('store_id')
            item_id = item.get('item_id')
            points = item.get('points') or []
            basis = item.get('basis')
        else:
            store_id, item_id, points = item[0], item[1], item[2]
            basis = item[3] if len(item) > 3 else None
        result = evaluate_potential(points, end_day=end_day, now=now, basis=basis)
        results.append({
            **result,
            'store_id': _text_or_empty(store_id),
            'item_id': _text_or_empty(item_id),
        })
    return results, end_day


def _text_or_empty(value):
    return '' if value is None else str(value).strip()
