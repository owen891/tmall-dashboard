"""周期复盘：本期经营数据 × 当前生命周期，禁止混同历史阶段。"""
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch


class PeriodLifecycleTests(unittest.TestCase):
    def setUp(self):
        from app import create_app
        from db import get_db
        self.temp = tempfile.TemporaryDirectory(prefix='period-lifecycle-test-')
        self.addCleanup(self.temp.cleanup)
        self.app = create_app({'TESTING': True, 'DATABASE_PATH': str(Path(self.temp.name) / 'fixture.db')})
        self.context = self.app.app_context()
        self.context.push()
        self.addCleanup(self.context.pop)
        with get_db() as connection:
            for pid, label in [('life-a', '默认品类'), ('life-b', '默认品类'), ('other', '其他')]:
                connection.execute('INSERT INTO products(product_id,title,shop_label) VALUES(?,?,?)', (pid, pid, label))
            for offset in range(60):
                day = (date(2026, 1, 1) + timedelta(days=offset)).isoformat()
                connection.execute('''INSERT INTO daily_data
                    (product_id,date,payment_amount,net_sales,ipv,buyers,ad_spend,operating_profit)
                    VALUES('life-a',?,100,100,100,10,5,20)''', (day,))
            for pid, amount in [('life-b', 20), ('other', 999)]:
                connection.execute('''INSERT INTO daily_data
                    (product_id,date,payment_amount,net_sales,ipv,buyers,ad_spend,operating_profit)
                    VALUES(?,?,?,?,100,10,0,2)''', (pid, '2026-03-01', amount, amount))
            connection.commit()
        from services.lifecycle_service import lifecycle_service
        current = lifecycle_service.get('life-a')
        lifecycle_service.update('life-a', {
            'version': current['version'], 'manual_stage': 'growth', 'lock': True,
            'reason': 'test', 'operator': 'test',
        })

    def summary(self):
        from db import get_db
        from services.period_context_status import _products_block
        period = {'start': '2026-03-01', 'end': '2026-03-01',
                  'prev': {'start': '2026-02-28', 'end': '2026-02-28'}}
        with get_db() as connection:
            return _products_block(connection, period, '默认品类')['summary']

    def test_scoped_distribution_preserves_segments_and_manual_lock(self):
        summary = self.summary()
        result = summary['lifecycle_distribution']
        self.assertTrue(result['available'])
        self.assertEqual(result['basis'], 'current')
        self.assertIn('非历史快照', result['note'])
        rows = result['items']
        self.assertEqual({row['stage'] for row in rows}, {'growth', 'data_accumulating'})
        self.assertEqual(sum(row['count'] for row in rows), 2)
        self.assertEqual(sum(row['net_sales'] for row in rows), 120)
        self.assertAlmostEqual(sum(row['share'] for row in rows), 1)
        self.assertEqual(next(row for row in rows if row['stage'] == 'growth')['locked_count'], 1)
        self.assertEqual(sum(row['count'] for row in summary['segment_stats']), 2)
        from services.lifecycle_service import lifecycle_service
        current = {row['product_id']: row['stage'] for row in lifecycle_service.list()}
        for row in rows:
            for product in row['products']:
                self.assertEqual(current[product['product_id']], row['stage'])

    def test_filtered_repo_and_empty_scope(self):
        from repos.lifecycle_repo import LifecycleRepo
        self.assertEqual(LifecycleRepo.product_rows([]), [])
        self.assertEqual(LifecycleRepo.assessment_context([]), {'daily': {}, 'monthly': {}, 'profiles': {}, 'history': {}})
        self.assertEqual(set(LifecycleRepo.assessment_context(['life-b'])['daily']), {'life-b'})
        self.assertEqual([row['product_id'] for row in LifecycleRepo.product_rows(['life-b'] * 1200)], ['life-b'])

    def test_missing_is_unassessed_not_zero(self):
        from services.period_context_status import _lifecycle_distribution
        from services.lifecycle_service import lifecycle_service
        with patch.object(lifecycle_service, 'list_for_products', return_value=[]):
            row = _lifecycle_distribution({'missing': {'net_sales': None}})['items'][0]
        self.assertEqual(row['stage'], 'unassessed')
        self.assertIsNone(row['net_sales'])
        self.assertIsNone(row['share'])

    def test_empty_zero_negative_and_failure(self):
        from services.period_context_status import _lifecycle_distribution
        from services.lifecycle_service import lifecycle_service
        self.assertEqual(_lifecycle_distribution({})['items'], [])
        for value in (0, -20):
            self.assertIsNone(_lifecycle_distribution({'life-b': {'net_sales': value}})['items'][0]['share'])
        with patch.object(lifecycle_service, 'list_for_products', side_effect=RuntimeError('fixture')):
            with self.assertLogs('services.period_context_status', level='ERROR'):
                result = _lifecycle_distribution({'life-a': {'net_sales': 100}})
        self.assertFalse(result['available'])
        self.assertEqual(result['items'], [])

    def test_http_context_exposes_distribution_and_tracks_current_manual_stage(self):
        from services.lifecycle_service import lifecycle_service
        client = self.app.test_client()
        def get_distribution():
            with client.get('/api/period-reviews/day/2026-03-01/context?category_mode=sock') as response:
                self.assertEqual(response.status_code, 200)
                data = response.get_json()['data']
                return data.get('context', data)['products']['summary']['lifecycle_distribution']
        self.assertIn('growth', {row['stage'] for row in get_distribution()['items']})
        current = lifecycle_service.get('life-a')
        lifecycle_service.update('life-a', {'version': current['version'], 'manual_stage': 'decline',
                                          'lock': True, 'reason': 'current change', 'operator': 'test'})
        # Same historical business period, newly selected current stage: never claim historical stage.
        self.assertIn('decline', {row['stage'] for row in get_distribution()['items']})


if __name__ == '__main__':
    unittest.main()
