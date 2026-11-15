"""Presence, rather than truthiness, selects WXT impression fields."""
import unittest
from services.wanxiangtai_service import WanxiangtaiService


class WanxiangtaiImpressionsPresenceTests(unittest.TestCase):
    def test_zero_missing_and_fallback_are_distinct(self):
        cases = [
            ({'adPv': 0}, 0),
            ({'adPv': 0, 'impressions': 9}, 0),
            ({'adPv': 7, 'impressions': 9}, 7),
            ({'impressions': 9}, 9),
            ({'adPv': None, 'impressions': 9}, 9),
            ({}, None),
            ({'adPv': None}, None),
            ({'adPv': None, 'impressions': 0}, 0),
            ({'adPv': '0', 'impressions': 9}, 0),
        ]
        for fields, expected in cases:
            with self.subTest(fields=fields):
                row = {'promotionId': 'fixture', 'charge': 1, **fields}
                parsed = WanxiangtaiService.parse_report_payload(
                    {'data': {'list': [row]}}, 'item_promotion', 'day',
                    '2026-10-16', '2026-10-16',
                )
                self.assertEqual(len(parsed['facts']), 1)
                self.assertEqual(parsed['facts'][0]['impressions'], expected)


if __name__ == '__main__':
    unittest.main()
