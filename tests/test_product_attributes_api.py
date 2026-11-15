import os
import sqlite3
import sys
import tempfile
import unittest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)


class ProductAttributesApiTests(unittest.TestCase):
    """商品属性打标表 / 主题选品表的读写口径与查询接口。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='tmall-dashboard-attr-tests-')
        from app import create_app
        self.path = os.path.join(self.temp.name, 'dashboard.db')
        self.app = create_app({'TESTING': True, 'DATABASE_PATH': self.path})
        self.client = self.app.test_client()
        self._seed()

    def tearDown(self):
        self.temp.cleanup()

    def _seed(self):
        from db import get_db, get_shop_id
        # 店铺号走 get_shop_id()（测试环境下 conftest 清空了部署私有 env，
        # 取到的是 'default'）。硬编码真实店铺号会让销量子查询匹配不到，
        # 排序悄悄退化成按 ID 字典序。
        self.shop_id = get_shop_id()
        with get_db(self.path) as conn:
            products = [
                ('p-wool', '羊毛中筒袜 女 秋冬加厚', '标品袜子'),
                ('p-cotton', '纯棉短袜 女 春夏薄款', '标品袜子'),
                ('p-tights', '连裤袜 女 秋冬加厚', '标品袜子'),
                ('p-unknown', '未打标商品', '标品袜子'),
            ]
            for product_id, title, label in products:
                conn.execute(
                    'INSERT INTO products (product_id, title, shop_label) VALUES (?, ?, ?)',
                    (product_id, title, label),
                )
            rows = [
                # product_id, line, material_group, material_tier, category, gender,
                # season, thickness, category_norm, gender_norm, season_group, material_primary
                ('p-wool', '女款·羊毛', '羊毛', '低羊毛', '中筒', '女', '冬季', '加厚',
                 '中筒袜', '女', '秋冬', '羊毛'),
                ('p-cotton', '女款·棉', '棉', '百棉(≥95%)', '短筒', '女', '夏季', '薄款',
                 '短袜', '女', '春夏', '棉'),
                ('p-tights', '女款·羊毛', '羊毛', '50%+羊毛', '连裤打底', '女', '冬季', '加厚',
                 '连裤袜/打底袜', '女', '秋冬', '羊毛'),
            ]
            for row in rows:
                conn.execute(
                    '''INSERT INTO product_attributes
                       (product_id, line, material_group, material_tier, category, gender,
                        season, thickness, category_norm, gender_norm, season_group,
                        material_primary, source_file, source_sheet, source_kind)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'm.xlsx', '商品明细', 'matrix')''',
                    row,
                )
            for product_id, qty, amount, buyers in (
                ('p-wool', 300, 9000.0, 150),
                ('p-cotton', 100, 2000.0, 60),
                ('p-tights', 200, 15000.0, 90),
            ):
                conn.execute(
                    '''INSERT INTO daily_data
                       (shop_id, product_id, date, payment_qty, payment_amount, buyers)
                       VALUES (?, ?, '2026-10-01', ?, ?, ?)''',
                    (self.shop_id, product_id, qty, amount, buyers),
                )
            conn.execute(
                '''INSERT INTO product_themes
                   (theme, product_id, rank, link_grade, sales_qty, selection_score, source_file)
                   VALUES ('中筒袜女', 'p-wool', 1, 'S级-大爆款(盈利)', 300, 98.5, 't.xlsx')'''
            )
            # get_db 不自动提交（只保证关闭连接），种子必须显式 commit，
            # 否则下一个连接看不到这些行。
            conn.commit()

    def test_facets_expose_normalized_dimensions(self):
        payload = self.client.get('/api/product-attributes/facets').get_json()
        self.assertTrue(payload['ok'])
        facets = payload['data']['facets']
        self.assertEqual(payload['data']['total'], 3)
        categories = {item['value'] for item in facets['category']}
        self.assertEqual(categories, {'中筒袜', '短袜', '连裤袜/打底袜'})
        # 矩阵的「中筒」与主题清单的「中筒袜」必须收敛成同一个值
        self.assertEqual({item['value'] for item in facets['material']}, {'羊毛', '棉'})
        families = {item['value']: item['categories'] for item in facets['category_family']}
        self.assertIn('中筒袜', families['中筒'])

    def test_filter_by_material_and_sort_by_sales(self):
        payload = self.client.get(
            '/api/product-attributes',
            query_string={'material': '羊毛', 'start': '2026-10-01', 'end': '2026-10-01',
                          'sort': 'sales_qty'},
        ).get_json()
        self.assertTrue(payload['ok'])
        self.assertEqual(payload['availability'], 'available')
        ids = [row['product_id'] for row in payload['data']['rows']]
        # 默认降序：p-wool 300 件 > p-tights 200 件
        self.assertEqual(ids, ['p-wool', 'p-tights'])
        self.assertEqual(payload['data']['rows'][0]['sales_qty'], 300)
        self.assertEqual(payload['data']['total'], 2)

    def test_order_asc_reverses_sales_sort(self):
        payload = self.client.get(
            '/api/product-attributes',
            query_string={'material': '羊毛', 'start': '2026-10-01', 'end': '2026-10-01',
                          'sort': 'sales_qty', 'order': 'asc'},
        ).get_json()
        ids = [row['product_id'] for row in payload['data']['rows']]
        self.assertEqual(ids, ['p-tights', 'p-wool'])

    def test_category_family_expands_to_member_categories(self):
        payload = self.client.get(
            '/api/product-attributes',
            query_string={'category_family': '长筒'},
        ).get_json()
        # 种子里没有长筒族商品，应返回 no-data 而不是报错
        self.assertEqual(payload['availability'], 'no-data')
        self.assertEqual(payload['data']['total'], 0)

    def test_season_group_merges_winter_into_autumn_winter(self):
        payload = self.client.get(
            '/api/product-attributes',
            query_string={'season': '秋冬'},
        ).get_json()
        ids = {row['product_id'] for row in payload['data']['rows']}
        self.assertEqual(ids, {'p-wool', 'p-tights'})

    def test_untagged_products_are_excluded(self):
        payload = self.client.get('/api/product-attributes').get_json()
        ids = {row['product_id'] for row in payload['data']['rows']}
        self.assertNotIn('p-unknown', ids)

    def test_composition_filters_by_ingredient_not_primary(self):
        """min_composition_pct 要按「某成分的含量」筛，不是按主料含量。

        反例：棉 66% + 羊毛 3.5% 的商品，primary_material_pct=66 会通过
        min_material_pct=30，但它并不是羊毛≥30% 的商品。
        """
        import json
        from db import get_db
        with get_db(self.path) as conn:
            # 列表接口 JOIN products，这些测试商品必须先注册到主档。
            for product_id, title in (('p-wool-pure', '纯羊毛袜'),
                                      ('p-mostly-cotton', '混纺袜')):
                conn.execute(
                    'INSERT INTO products (product_id, title, shop_label) VALUES (?, ?, ?)',
                    (product_id, title, '标品袜子'),
                )
            conn.execute(
                """INSERT INTO product_attributes
                   (product_id, title, material_primary, composition_json,
                    composition_text, primary_material_pct,
                    source_file, source_sheet, source_kind)
                   VALUES ('p-wool-pure', '纯羊毛袜', '羊毛', ?, '绵羊毛98.5% / 氨纶1.5%', 98.5,
                           'm.json', '', 'usp_materials')""",
                (json.dumps([{'name': '绵羊毛', 'pct': 98.5},
                             {'name': '聚氨酯弹性纤维(氨纶)', 'pct': 1.5}],
                            ensure_ascii=False),),
            )
            conn.execute(
                """INSERT INTO product_attributes
                   (product_id, title, material_primary, composition_json,
                    composition_text, primary_material_pct,
                    source_file, source_sheet, source_kind)
                   VALUES ('p-mostly-cotton', '混纺袜', '棉', ?, '棉65.9% / 绵羊毛3.5% / 氨纶30.6%', 65.9,
                           'm.json', '', 'usp_materials')""",
                (json.dumps([{'name': '棉', 'pct': 65.9}, {'name': '聚氨酯弹性纤维(氨纶)', 'pct': 30.6},
                             {'name': '绵羊毛', 'pct': 3.5}], ensure_ascii=False),),
            )
            conn.commit()

        payload = self.client.get(
            '/api/product-attributes',
            query_string={'composition_contains': '羊毛', 'min_composition_pct': 30},
        ).get_json()
        ids = {row['product_id'] for row in payload['data']['rows']}
        # 只有真正羊毛≥30% 的进来；主料是棉的那个必须被排除
        self.assertEqual(ids, {'p-wool-pure'})

        # 对照：按主料百分比筛时，棉主导的那个会通过（这正是两个参数的区别）
        payload = self.client.get(
            '/api/product-attributes',
            query_string={'min_material_pct': 30},
        ).get_json()
        ids = {row['product_id'] for row in payload['data']['rows']}
        self.assertIn('p-mostly-cotton', ids)

    def test_theme_score_does_not_duplicate_rows(self):
        """一个商品进多个主题时，列表里只能出现一行（取最高选品分）。"""
        from db import get_db
        with get_db(self.path) as conn:
            conn.execute(
                '''INSERT INTO product_themes
                   (theme, product_id, rank, sales_qty, selection_score, source_file)
                   VALUES ('保暖长筒袜', 'p-wool', 3, 290, 80.0, 't.xlsx')'''
            )
            conn.commit()
        payload = self.client.get(
            '/api/product-attributes',
            query_string={'material': '羊毛', 'sort': 'selection_score'},
        ).get_json()
        ids = [row['product_id'] for row in payload['data']['rows']]
        self.assertEqual(ids.count('p-wool'), 1)
        self.assertEqual(payload['data']['rows'][0]['selection_score'], 98.5)

    def test_theme_listing_returns_ranked_rows(self):
        payload = self.client.get(
            '/api/product-themes', query_string={'theme': '中筒袜女'},
        ).get_json()
        self.assertEqual(payload['availability'], 'available')
        row = payload['data']['rows'][0]
        self.assertEqual(row['product_id'], 'p-wool')
        self.assertEqual(row['rank'], 1)
        self.assertEqual(row['link_grade'], 'S级-大爆款(盈利)')

    def test_invalid_sort_is_rejected(self):
        response = self.client.get('/api/product-attributes?sort=drop_table')
        self.assertEqual(response.status_code, 422)
        self.assertFalse(response.get_json()['ok'])

    def test_theme_route_requires_a_filter(self):
        response = self.client.get('/api/product-themes')
        self.assertEqual(response.status_code, 422)


class ProductAttributeImportTests(unittest.TestCase):
    """导入器的归一化逻辑（不依赖 Excel 文件）。"""

    def test_normalizers_collapse_both_source_vocabularies(self):
        from services.product_attribute_vocab import (
            normalize_category, normalize_gender, season_group, material_primary,
        )
        self.assertEqual(normalize_category('中筒'), normalize_category('中筒袜'))
        self.assertEqual(normalize_category('短筒'), normalize_category('短袜'))
        self.assertEqual(normalize_category('连裤打底'), normalize_category('连裤袜/打底袜'))
        self.assertEqual(normalize_gender('情侣'), normalize_gender('情侣/通用'))
        self.assertEqual(season_group('冬季'), season_group('秋冬'))
        self.assertEqual(season_group('夏季'), season_group('春夏'))
        self.assertEqual(material_primary('羊毛,羊绒'), '羊毛')
        self.assertEqual(material_primary('桑蚕丝,冰丝/凉感'), '桑蚕丝')
        self.assertEqual(material_primary('棉毛圈'), '棉')

    def test_new_old_collapses_across_sources(self):
        """BI 打标表写「新/老」，其余来源写「新品/老品」。"""
        from services.product_attribute_vocab import normalize_new_old
        self.assertEqual(normalize_new_old('新'), normalize_new_old('新品'))
        self.assertEqual(normalize_new_old('老'), normalize_new_old('老品'))
        self.assertEqual(normalize_new_old('在途放入仓库'), '在途')
        self.assertEqual(normalize_new_old(''), '')

    def test_merge_prefers_matrix_over_theme_listing(self):
        from scripts.import_product_attributes import merge_attributes
        matrix = [{'product_id': 'p1', 'category': '中筒', 'gender': '女',
                   'season': '冬季', 'material_group': '羊毛', 'title': '矩阵标题'}]
        themes = [{'product_id': 'p1', 'theme': 'T', 'title': '主题标题',
                   'attr_category': '长筒袜', 'attr_gender': '女',
                   'attr_season': '秋冬', 'attr_material_group': '棉',
                   'attr_feature': '保暖'}]
        merged = merge_attributes(matrix, themes)
        self.assertEqual(len(merged), 1)
        record = merged[0]
        # 矩阵是主档，不能被主题清单覆盖
        self.assertEqual(record['category'], '中筒')
        self.assertEqual(record['material_group'], '羊毛')
        # 矩阵缺的字段才由主题清单补
        self.assertEqual(record['feature'], '保暖')
        self.assertEqual(record['category_norm'], '中筒袜')
        self.assertEqual(record['season_group'], '秋冬')

    def test_theme_text_columns_are_not_coerced_to_numbers(self):
        from scripts.import_product_attributes import (
            THEME_COLUMNS, TEXT_THEME_FIELDS, INTEGER_THEME_FIELDS,
        )
        self.assertIn('link_grade', TEXT_THEME_FIELDS)
        self.assertIn('diagnosis', TEXT_THEME_FIELDS)
        # 文本列与整数列必须覆盖 THEME_COLUMNS 里的对应字段
        for field in ('rank', 'visitors', 'sales_qty'):
            self.assertIn(field, INTEGER_THEME_FIELDS)
            self.assertNotIn(field, TEXT_THEME_FIELDS)
        for field in TEXT_THEME_FIELDS:
            self.assertIn(field, THEME_COLUMNS)
            self.assertNotIn(field, INTEGER_THEME_FIELDS)

    def test_extra_sources_only_fill_blanks(self):
        """BI 打标表 / step5 / keyword 表是补位来源，不能覆盖矩阵已有值。"""
        from scripts.import_product_attributes import merge_attributes
        matrix = [{'product_id': 'p1', 'category': '中筒', 'gender': '女',
                   'material_group': '羊毛', 'title': '矩阵标题'}]
        # 补位来源给出冲突值，且带矩阵没有的货号/风格
        extra = [{'product_id': 'p1', 'category': '长筒袜', 'gender': '男',
                  'style': '复古', 'item_code': 'AF56064H', 'owner': '朱亮亮标品',
                  'source_kind': 'bi_tagging'}]
        merged = merge_attributes(matrix, [], extra)
        record = merged[0]
        self.assertEqual(record['category'], '中筒')
        self.assertEqual(record['gender'], '女')
        # 空缺字段被补齐
        self.assertEqual(record['style'], '复古')
        self.assertEqual(record['item_code'], 'AF56064H')
        self.assertEqual(record['owner'], '朱亮亮标品')

    def test_extra_source_can_introduce_new_products(self):
        """补位来源独有的商品要能进表，否则覆盖率提不上去。"""
        from scripts.import_product_attributes import merge_attributes
        extra = [{'product_id': 'p-new', 'category': '中筒袜', 'gender': '女',
                  'season': '秋冬', 'material_group': '棉', 'thickness': '加厚',
                  'title': '新商品', 'source_kind': 'keyword_promotion'}]
        merged = merge_attributes([], [], extra)
        self.assertEqual(len(merged), 1)
        record = merged[0]
        self.assertEqual(record['product_id'], 'p-new')
        self.assertEqual(record['category_norm'], '中筒袜')
        self.assertEqual(record['season_group'], '秋冬')
        self.assertEqual(record['material_primary'], '棉')


if __name__ == '__main__':
    unittest.main()
