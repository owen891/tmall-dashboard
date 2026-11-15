# -*- coding: utf-8 -*-
"""入池以来增长判定的测试。

这套规则已与 fatiaocheng 的 evaluatePotential 逐条对拍（4701 商品 0 差异），
测试用来防止有人「顺手放宽」——每一条放宽都会造出假增长。

覆盖：
    - 口径未确认 → 数据不足（33 店里 10 家没登记，影响 1362 个商品）
    - 精确销量严格正则：100+/4万+ 不算
    - 入池日固定、每日取末次快照
    - target 取商品自己的末次快照（不是全局截止日）
    - 累计回退 → 数据不足
    - 基数 0 → 不算百分比只报净增
    - 观察 ≤1 天不算增长
"""
import os
import sys
import unittest
from datetime import date

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from repos.new_item_potential import (  # noqa: E402
    STATUS_INSUFFICIENT,
    STATUS_QUALIFIED,
    STATUS_WATCH,
    business_day,
    evaluate_potential,
)

BUYERS = 'cumulative_buyers'


def point(day, sales, text=None, ts=None):
    """造一个快照点。day 形如 '2026-10-17'。"""
    stamp = ts or f'{day}T04:00:00.000Z'
    return {
        'captured_at': stamp,
        'sales_text': text if text is not None else f'{sales}人付款',
        'sales_value': sales,
        'sales_exact': True,
    }


class BasisTests(unittest.TestCase):
    def test_口径未确认直接判数据不足(self):
        points = [point('2026-10-17', 1), point('2026-10-18', 5)]
        result = evaluate_potential(points, basis=None)
        self.assertEqual(result['status'], STATUS_INSUFFICIENT)
        self.assertIn('口径未确认', result['reason'])
        self.assertIsNone(result['growth_rate'])

    def test_口径未确认时仍给出观察天数(self):
        """观察天数是客观事实，不该因为口径没确认就不显示。"""
        points = [point('2026-10-17', 1), point('2026-10-19', 5)]
        result = evaluate_potential(points, basis=None)
        self.assertEqual(result['observation_days'], 3)
        self.assertEqual(result['entry_label'], '10/17')

    def test_已确认口径能算增长率(self):
        points = [point('2026-10-17', 10), point('2026-10-20', 15)]
        result = evaluate_potential(points, basis=BUYERS)
        self.assertEqual(result['status'], STATUS_QUALIFIED)
        self.assertAlmostEqual(result['growth_rate'], 50.0)


class ExactSalesTests(unittest.TestCase):
    def test_分档销量不算精确值(self):
        """100+人付款 是下界，拿去算百分比会系统性偏低。"""
        points = [point('2026-10-17', 100, '100+人付款'), point('2026-10-18', 200, '200+人付款')]
        result = evaluate_potential(points, basis=BUYERS)
        self.assertEqual(result['status'], STATUS_INSUFFICIENT)
        self.assertIn('模糊值', result['reason'])

    def test_带万量级不算精确值(self):
        points = [point('2026-10-17', 40000, '4万+人付款'), point('2026-10-18', 50000, '5万+人付款')]
        result = evaluate_potential(points, basis=BUYERS)
        self.assertEqual(result['status'], STATUS_INSUFFICIENT)

    def test_千分位精确值算有效(self):
        points = [point('2026-10-17', 1000, '1,000人付款'), point('2026-10-18', 1500, '1,500人付款')]
        result = evaluate_potential(points, basis=BUYERS)
        self.assertEqual(result['status'], STATUS_QUALIFIED)
        self.assertEqual(result['baseline'], 1000)
        self.assertEqual(result['current'], 1500)

    def test_仅一端模糊也判不足(self):
        points = [point('2026-10-17', 1000, '1,000人付款'), point('2026-10-18', 2000, '2000+人付款')]
        result = evaluate_potential(points, basis=BUYERS)
        self.assertEqual(result['status'], STATUS_INSUFFICIENT)


class WindowTests(unittest.TestCase):
    def test_入池日是首个快照日且分母固定(self):
        """中间缺采日不改变入池日——否则分母漂移就没法比。"""
        points = [
            point('2026-10-17', 10),
            point('2026-10-20', 12),   # 中间 18、19 缺采
            point('2026-10-22', 20),
        ]
        result = evaluate_potential(points, basis=BUYERS)
        self.assertEqual(result['entry_label'], '10/17')
        self.assertEqual(result['baseline'], 10)
        self.assertEqual(result['observation_days'], 6)

    def test_同日多采只取最后一次(self):
        points = [
            point('2026-10-17', 5, ts='2026-10-17T02:00:00.000Z'),
            point('2026-10-17', 7, ts='2026-10-17T09:00:00.000Z'),   # 当日后一次
            point('2026-10-18', 9),
        ]
        result = evaluate_potential(points, basis=BUYERS)
        self.assertEqual(result['baseline'], 7, '同日应取最后一次快照')

    def test_target取商品自己的末次快照(self):
        """用全局截止日会让掉榜商品全被判「当天没快照」。"""
        points = [point('2026-10-17', 10), point('2026-10-20', 15)]
        # 全局截止日推后到 11/01，但这商品最后快照是 10/20
        result = evaluate_potential(points, end_day=date(2026, 11, 1), basis=BUYERS)
        self.assertEqual(result['status'], STATUS_QUALIFIED)
        self.assertEqual(result['target_label'], '10/20')
        self.assertTrue(result['stale'], '落后于全局截止日应标 stale')

    def test_观察一天不算增长(self):
        points = [point('2026-10-17', 10)]
        result = evaluate_potential(points, basis=BUYERS)
        self.assertEqual(result['status'], STATUS_WATCH)
        self.assertEqual(result['observation_days'], 1)


class RollbackTests(unittest.TestCase):
    def test_累计回退判不足(self):
        points = [point('2026-10-17', 10), point('2026-10-18', 12), point('2026-10-19', 11)]
        result = evaluate_potential(points, basis=BUYERS)
        self.assertEqual(result['status'], STATUS_INSUFFICIENT)
        self.assertIn('回退', result['reason'])

    def test_缺采日不当作回退(self):
        points = [point('2026-10-17', 10), point('2026-10-20', 12)]
        result = evaluate_potential(points, basis=BUYERS)
        self.assertEqual(result['status'], STATUS_QUALIFIED)


class ZeroBaseTests(unittest.TestCase):
    def test_基数为零不算百分比只报净增(self):
        points = [point('2026-10-17', 0), point('2026-10-20', 8)]
        result = evaluate_potential(points, basis=BUYERS)
        self.assertEqual(result['status'], STATUS_WATCH)
        self.assertTrue(result['zero_start'])
        self.assertIsNone(result['growth_rate'], '基数为 0 不能算百分比')
        self.assertEqual(result['net_increase'], 8)
        self.assertIn('从零起量', result['reason'])

    def test_基数零且当前仍零不算起量(self):
        points = [point('2026-10-17', 0), point('2026-10-20', 0)]
        result = evaluate_potential(points, basis=BUYERS)
        self.assertFalse(result['zero_start'])


class DayMappingTests(unittest.TestCase):
    def test_UTC时间戳按北京时间归日(self):
        """UTC 16:00 已经是北京时间次日 00:00 —— 采集时间戳是 UTC，日界要按北京。"""
        self.assertEqual(business_day('2026-10-17T15:59:00.000Z'), date(2026, 10, 17))
        self.assertEqual(business_day('2026-10-17T16:30:00.000Z'), date(2026, 10, 18))


if __name__ == '__main__':
    unittest.main()
