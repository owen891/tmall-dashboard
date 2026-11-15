"""CACHE-01：独立进程写入后，Web 进程的缓存必须失效。

背景：`utils/cache.py` 是进程内 TTL cache，`app.py` 只在成功 HTTP mutation 后
清当前进程缓存。而 `scripts/run_import_scanner.py` 是独立进程，它直接调
`ImportService.confirm()` 写库，永远不会触发 Web 进程的 `cache.clear()`，
于是首页可能继续返回 30~60 秒旧数据。

修法：库内维护单调递增的 mutation generation，任何进程写入后自增；缓存键里
带上它，generation 一变旧键自然失效。下面的测试用「另开连接写库 + 自增
generation」模拟扫描进程，断言 Web 侧下一次请求就拿到新数据。
"""
import os
import sys
import tempfile
import unittest


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


class MutationGenerationCacheTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='tmall-cache-generation-')
        self.path = os.path.join(self.temp.name, 'dashboard.db')
        from app import create_app

        self.app = create_app({'TESTING': True, 'DATABASE_PATH': self.path})
        self.client = self.app.test_client()

    def tearDown(self):
        self.temp.cleanup()

    def test_generation_survives_a_fresh_connection(self):
        """模拟独立进程：一个连接自增，另一个连接必须读到新值。"""
        from db import get_db
        from utils.cache import bump_mutation_generation, read_mutation_generation

        with self.app.app_context():
            before = read_mutation_generation()
            self.assertIsNotNone(before)
            with get_db(self.path) as connection:
                bump_mutation_generation(connection)
                connection.commit()
            self.assertEqual(read_mutation_generation(), before + 1)

    def test_generation_bump_invalidates_cached_legacy_route(self):
        """端到端：扫描进程写库后，/api/periods 不能继续返回旧缓存。"""
        from db import get_db
        from utils.cache import bump_mutation_generation, cache

        with self.app.app_context():
            cache.clear()
            first = self.client.get('/api/periods?dim=monthly')
            self.assertEqual(first.status_code, 200)
            periods = [row['period'] for row in first.get_json()]
            self.assertNotIn('2099-12', periods)

            # 模拟 scripts/run_import_scanner.py：另开连接写入事实表，
            # 完全不经过 Web 进程的 HTTP mutation 钩子。
            with get_db(self.path) as connection:
                connection.execute(
                    "INSERT INTO monthly_data (product_id, month) VALUES ('cache-probe', '2099-12')"
                )
                bump_mutation_generation(connection)
                connection.commit()

            second = self.client.get('/api/periods?dim=monthly')
            self.assertEqual(second.status_code, 200)
            refreshed = [row['period'] for row in second.get_json()]
            self.assertIn('2099-12', refreshed)

    def test_cache_key_carries_the_generation(self):
        """缓存键必须真的包含 generation，否则前一个测试可能只是碰巧。"""
        from utils.cache import read_mutation_generation
        from api.data_api import _request_cache_key

        with self.app.app_context():
            with self.app.test_request_context('/api/periods?dim=monthly'):
                generation = read_mutation_generation()
                key = _request_cache_key('get_periods')
        self.assertTrue(key.endswith(f':g{generation}'), key)

    def test_read_failure_degrades_without_breaking_the_request(self):
        """generation 读不到时返回 None，调用方退回不缓存而不是抛 500。"""
        from unittest.mock import patch
        from utils.cache import read_mutation_generation

        with self.app.app_context():
            with patch('db.get_db', side_effect=RuntimeError('db unavailable')):
                self.assertIsNone(read_mutation_generation())


if __name__ == '__main__':
    unittest.main(verbosity=2)
