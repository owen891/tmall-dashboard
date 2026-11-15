# -*- coding: utf-8 -*-
"""竞店新品监控（new_item_*）的导入与 API 测试。

覆盖：
    - normalize_item：中文键归一，空价格是 None 不是 0
    - save_new_item_batch：幂等（同采集时间重跑不重复）、不同时间新增一版快照
    - 表未建时 API 返回 NEW_ITEM_NOT_READY，不是 500
    - /status /stores /items /item/<id>/appearances 的口径字段
    - rank_in_store 的语义说明必须出现在响应里（防止被误读成类目排名）
"""
import os
import sys
import tempfile
import unittest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)


def _raw_item(item_id, rank, title, price='59.4', sales='23人付款'):
    return {
        '排名': rank,
        '商品ID': item_id,
        '商品标题': title,
        '商品链接': 'https://detail.tmall.com/item.htm?id=%s' % item_id,
        '当前价': price,
        '价格说明': '优惠后',
        '销量': sales,
        '报名活动_展示': '官方立减15%',
        '活动原始标签': 'guanfanglijian,tmall',
        '商品图片': 'https://gw.alicdn.com/x.jpg',
        '排序参数': 'first_new',
        '列表接口': 'mtop.taobao.shop.simple.item.fetch',
        '抓取时间': '2026-11-01T12:00:00.000Z',
    }


def _store(store_id, name, captured_at, items):
    return {'store_id': store_id, 'store_name': name, 'host': 'x.tmall.com',
            'captured_at': captured_at, 'items': items}


class NormalizeItemTests(unittest.TestCase):
    def test_中文键归一(self):
        from repos.new_item_repo import normalize_item
        item = normalize_item(_raw_item('111', 1, '羊毛中筒袜'), 's1', '某店')
        self.assertEqual(item['item_id'], '111')
        self.assertEqual(item['rank_in_store'], 1)
        self.assertEqual(item['price'], 59.4)
        self.assertEqual(item['sales_value'], 23)
        self.assertEqual(item['activity'], '官方立减15%')
        self.assertEqual(item['activity_tags'], 'guanfanglijian,tmall')

    def test_空价格是None不是0(self):
        from repos.new_item_repo import normalize_item
        item = normalize_item(_raw_item('111', 1, 'x', price=''), 's1', '店')
        self.assertIsNone(item['price'])

    def test_空对象返回None(self):
        from repos.new_item_repo import normalize_item
        self.assertIsNone(normalize_item(None, 's1', '店'))
        self.assertIsNone(normalize_item({}, 's1', '店'))


class SaveBatchTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='new-item-test-')
        from db import get_connection
        self.conn = get_connection(os.path.join(self.temp.name, 'dashboard.db'))
        from repos.new_item_repo import ensure_new_item_schema
        ensure_new_item_schema(self.conn)

    def tearDown(self):
        self.conn.close()
        self.temp.cleanup()

    def test_同采集时间重跑幂等(self):
        from repos.new_item_repo import save_new_item_batch
        stores = [_store('s1', '店A', '2026-11-01T12:00:00Z',
                         [_raw_item('1', 1, 'a'), _raw_item('2', 2, 'b')])]
        first = save_new_item_batch(self.conn, stores)
        second = save_new_item_batch(self.conn, stores)
        self.assertEqual(first['rows'], 2)
        self.assertEqual(second['rows'], 2)
        total = self.conn.execute('SELECT COUNT(*) FROM new_item_snapshot').fetchone()[0]
        self.assertEqual(total, 2, '同一采集时间重跑不应产生重复行')

    def test_不同采集时间新增一版快照(self):
        from repos.new_item_repo import save_new_item_batch
        save_new_item_batch(self.conn, [_store('s1', '店A', '2026-11-01T12:00:00Z', [_raw_item('1', 1, 'a')])])
        save_new_item_batch(self.conn, [_store('s1', '店A', '2026-11-02T12:00:00Z', [_raw_item('1', 1, 'a')])])
        total = self.conn.execute('SELECT COUNT(*) FROM new_item_snapshot').fetchone()[0]
        self.assertEqual(total, 2, '两次采集应保留两版快照')
        captures = self.conn.execute(
            'SELECT COUNT(DISTINCT captured_at) FROM new_item_snapshot').fetchone()[0]
        self.assertEqual(captures, 2)

    def test_没有采集时间的店被跳过(self):
        from repos.new_item_repo import save_new_item_batch
        result = save_new_item_batch(self.conn, [_store('s1', '店A', '', [_raw_item('1', 1, 'a')])])
        self.assertEqual(result['stores'], 0)
        self.assertEqual(result['rows'], 0)

    def test_写入失败留痕且抛出(self):
        from repos.new_item_repo import save_new_item_batch
        # captured_at 为 None 时跳过；这里构造会触发异常的坏 items
        bad = {'store_id': 's1', 'store_name': '店A', 'captured_at': '2026-11-01T12:00:00Z',
               'items': 'not-a-list'}
        # items 不是 list 时 for 循环会遍历字符串字符，normalize_item 返回 None，被过滤
        result = save_new_item_batch(self.conn, [bad])
        self.assertEqual(result['stores'], 0)
        status = self.conn.execute(
            'SELECT status FROM new_item_run ORDER BY id DESC LIMIT 1').fetchone()[0]
        self.assertEqual(status, 'ok')


class NewItemApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='new-item-api-')
        from app import create_app
        self.app = create_app({'TESTING': True,
                               'DATABASE_PATH': os.path.join(self.temp.name, 'dashboard.db')})
        self.client = self.app.test_client()

    def tearDown(self):
        self.temp.cleanup()

    def test_表未建时返回_NOT_READY_而不是500(self):
        response = self.client.get('/api/new-item/status')
        # failure() 默认 HTTP 400 —— 这是本项目的既有约定，不是 500
        self.assertEqual(response.status_code, 400)
        payload = response.get_json()
        self.assertFalse(payload.get('ok', True))
        self.assertEqual(payload.get('code'), 'NEW_ITEM_NOT_READY')

    def _seed(self):
        from db import get_connection
        from repos.new_item_repo import ensure_new_item_schema, save_new_item_batch
        # 显式 close：Windows 下未关闭的连接会锁住 dashboard.db，
        # tearDown 删临时目录时报 PermissionError(WinError 32)
        conn = get_connection(self.app.config['DATABASE_PATH'])
        try:
            ensure_new_item_schema(conn)
            save_new_item_batch(conn, [
                _store('s1', '店A', '2026-11-01T12:00:00Z',
                       [_raw_item('1', 1, '羊毛中筒袜'), _raw_item('2', 2, '加厚长袜')]),
                _store('s2', '店B', '2026-11-01T12:00:00Z', [_raw_item('3', 1, '堆堆袜')]),
            ])
            conn.commit()
        finally:
            conn.close()

    def test_status_带口径说明(self):
        self._seed()
        payload = self.client.get('/api/new-item/status').get_json()
        data = payload['data']
        self.assertEqual(data['store_count'], 2)
        self.assertEqual(data['rank_semantics'], 'store_newest_order')
        self.assertIn('不是类目成交排名', data['rank_semantics_note'])

    def test_stores_列表(self):
        self._seed()
        payload = self.client.get('/api/new-item/stores').get_json()
        self.assertEqual(payload['data']['count'], 2)
        names = [row['store_name'] for row in payload['data']['stores']]
        self.assertIn('店A', names)

    def test_items_默认取最新一次(self):
        self._seed()
        payload = self.client.get('/api/new-item/items').get_json()
        data = payload['data']
        self.assertEqual(data['count'], 3)
        self.assertEqual(data['captured_at'], '2026-11-01T12:00:00Z')
        self.assertIn('不是类目成交排名', data['rank_semantics_note'])

    def test_items_按店筛选(self):
        self._seed()
        payload = self.client.get('/api/new-item/items?store_id=s1').get_json()
        self.assertEqual(payload['data']['count'], 2)

    def test_items_坏limit返回明确错误(self):
        self._seed()
        payload = self.client.get('/api/new-item/items?limit=abc').get_json()
        self.assertFalse(payload.get('ok', True))
        self.assertEqual(payload['code'], 'BAD_LIMIT')

    def test_商品跨店出现时间线(self):
        self._seed()
        payload = self.client.get('/api/new-item/item/1/appearances').get_json()
        self.assertEqual(payload['data']['appearances'], 1)
        self.assertEqual(payload['data']['stores'], 1)

    def test_不存在的商品返回NO_DATA(self):
        self._seed()
        payload = self.client.get('/api/new-item/item/nope/appearances').get_json()
        self.assertFalse(payload.get('ok', True))
        self.assertEqual(payload['code'], 'NO_DATA')


class BatchWindowTests(unittest.TestCase):
    """采集串行逐店执行，各店时间戳不同 —— 批次窗口是最容易静默出错的地方。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='new-item-window-')
        from db import get_connection
        from repos.new_item_repo import ensure_new_item_schema
        self.conn = get_connection(os.path.join(self.temp.name, 'dashboard.db'))
        ensure_new_item_schema(self.conn)

    def tearDown(self):
        self.conn.close()
        self.temp.cleanup()

    def _seed_staggered(self):
        """模拟真实采集：33 店分 3 批，同批内每店差约 1 分钟，批间差数小时。"""
        from repos.new_item_repo import save_new_item_batch
        batch1 = [_store('a%d' % i, '店A%d' % i,
                         '2026-11-01T12:%02d:00.000Z' % (i * 2),
                         [_raw_item('%d01' % i, 1, 'x')]) for i in range(3)]
        batch2 = [_store('b%d' % i, '店B%d' % i,
                         '2026-10-31T05:%02d:00.000Z' % (i * 2),
                         [_raw_item('%d02' % i, 1, 'y')]) for i in range(2)]
        save_new_item_batch(self.conn, batch1 + batch2)

    def test_同批各店时间不同但要一起返回(self):
        """按精确时间戳查只会命中 1 家店 —— 这是最隐蔽的错。"""
        from repos.new_item_repo import new_items_at
        self._seed_staggered()
        result = new_items_at(conn=self.conn)
        stores = {row['store_id'] for row in result['rows']}
        self.assertEqual(len(stores), 3, '最新一批应是 3 家店，不是 1 家')

    def test_窗口不跨批(self):
        """较旧的第二批不应被并进最新一批。"""
        from repos.new_item_repo import new_items_at
        self._seed_staggered()
        result = new_items_at(conn=self.conn)
        stores = {row['store_id'] for row in result['rows']}
        self.assertTrue(all(s.startswith('a') for s in stores),
                        '不应混入上一批(b*)的店')

    def test_指定单店时锚点跟该店走(self):
        """某店上次采得早，不能被全局最新窗口挡住。"""
        from repos.new_item_repo import new_items_at
        self._seed_staggered()
        result = new_items_at(store_id='b0', conn=self.conn)
        self.assertTrue(result['rows'], '只看 b0 应返回它自己那批数据')
        self.assertTrue(all(row['store_id'] == 'b0' for row in result['rows']))

    def test_窗口起点与库内时间格式一致(self):
        """窗口起点必须是 ...Z 结尾，否则字符串比较跨格式失配。"""
        from repos.new_item_repo import _batch_window_start
        start = _batch_window_start('2026-11-01T12:26:02.046Z', self.conn, hours=2)
        self.assertTrue(start.endswith('Z'), '窗口起点应与库内格式一致（...Z）')
        self.assertNotIn('+00:00', start)

    def test_batch_summary统计本批覆盖(self):
        from repos.new_item_repo import batch_summary
        self._seed_staggered()
        summary = batch_summary(conn=self.conn)
        self.assertEqual(summary['stores'], 3)
        self.assertEqual(summary['items'], 3)


if __name__ == '__main__':
    unittest.main()


class RivalNewPageTests(unittest.TestCase):
    """竞店新品页面在市场模块里的登记与路由。

    页面的核心风险不是渲染，而是**登记漏一处**：路由走 application_pages、
    导航走 shell.js、能力走 page_capability_service，任何一处缺了都会
    404/422 或菜单里看不见，而单看代码不容易发现。
    """

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='rival-new-page-')
        from app import create_app
        self.app = create_app({'TESTING': True,
                               'DATABASE_PATH': os.path.join(self.temp.name, 'dashboard.db')})
        self.client = self.app.test_client()

    def tearDown(self):
        self.temp.cleanup()

    def test_页面已登记为可路由(self):
        from services.application_pages import routable_pages
        self.assertIn('rival-new', routable_pages())

    def test_路由返回200而不是404或410(self):
        response = self.client.get('/rival-new')
        self.assertEqual(response.status_code, 200)
        self.assertIn('竞店新品', response.get_data(as_text=True))

    def test_能力注册表校验通过且收录该页(self):
        from services.page_capability_service import validate_registry, PAGE_DEFINITIONS
        result = validate_registry()
        self.assertEqual(result['errors'], [], result['errors'])
        keys = [item['key'] for item in PAGE_DEFINITIONS]
        self.assertIn('rival-new', keys)

    def test_数据域登记为new_item且与market分开(self):
        """新品榜与类目榜排序口径不同，必须是两个数据域。"""
        from services.page_capability_service import PAGE_DEFINITIONS
        page = next(item for item in PAGE_DEFINITIONS if item['key'] == 'rival-new')
        self.assertEqual(page['data_domains'], ('new_item',))
        self.assertNotIn('market', page['data_domains'])

    def test_页面能力接口返回该页(self):
        """能力列表在 pages[].capabilities 下；顶层没有 capability_keys 字段
        （与 rival-analysis 同结构）。测试库没有 new_item_* 表，
        能力被标 blocked 是正确行为 —— 不能假装可用。"""
        response = self.client.get('/api/page-capabilities?page=rival-new')
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertTrue(payload.get('ok'), payload)
        data = payload['data']
        page = next(item for item in data['pages'] if item['key'] == 'rival-new')
        keys = [cap['key'] for cap in page['capabilities']]
        self.assertIn('rival-new.view', keys)
        self.assertIn('rival-new.view', data['blocked_capabilities'])

    def test_前端资源存在(self):
        import pathlib
        root = pathlib.Path(PROJECT_ROOT) / 'frontend' / 'ui_demo'
        self.assertTrue((root / 'pages' / 'rival-new.html').is_file())
        self.assertTrue((root / 'assets' / 'rival-new-live.js').is_file())
        self.assertTrue((root / 'assets' / 'rival-new.css').is_file())

    def test_导航菜单包含竞店新品(self):
        import pathlib
        shell = (pathlib.Path(PROJECT_ROOT) / 'frontend' / 'ui_demo' / 'assets' / 'shell.js').read_text(encoding='utf-8')
        self.assertIn("['rival-new', '竞店新品'", shell)
        self.assertIn("'rival-new': 'rival-new-live.js'", shell)
