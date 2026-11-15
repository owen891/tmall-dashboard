# -*- coding: utf-8 -*-
"""把产品矩阵表与主题投放清单的属性打标导入数据库。

背景：品类/材质/性别/季节/厚度/筒长这些维度原先只存在于
``E:\\skill-dianshang\\产品矩阵地图\\`` 下的 Excel（派米系列矩阵_0928、
标品趋势明星_*主题投放清单），库内只有标题文本。任何「按属性选品」
的查询都只能对标题做关键词匹配，口径随标题写法漂移。

本导入器把两份来源写进两张表：

* ``product_attributes`` —— 每商品一行，矩阵口径的属性维（线/材质大类/
  材质档层/主料标记/筒长/季节/厚度/性别/角色/格子状态/真实成分）。
* ``product_themes`` —— 主题 × 商品的选品清单，带排序、分级与综合选品分。

两者都按商品 ID upsert，重复运行只更新，不产生重复行。

用法：
    # 只导矩阵打标
    python scripts/import_product_attributes.py --matrix 派米系列矩阵_0928.xlsx

    # 矩阵 + 主题清单（可传多个，越靠后越优先覆盖同主题旧行）
    python scripts/import_product_attributes.py \\
        --matrix 派米系列矩阵_0928.xlsx \\
        --themes 标品趋势明星_12主题投放清单.xlsx 标品趋势明星_3主题_羊毛羊绒_修正版.xlsx

    # 源文件默认在该目录里自动找最新的；也可以不传参数直接跑
    python scripts/import_product_attributes.py --dry-run
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

DEFAULT_DB = PROJECT_ROOT / 'data' / 'dashboard.db'
# 矩阵与主题清单目录属于本机资料，不进仓库；公开部署可只用 --matrix/--themes 显式指定。
DEFAULT_SOURCE_DIR = Path(r'E:\skill-dianshang\产品矩阵地图')

MATRIX_SHEET = '商品明细'

# 「链接上新总承【BI打标】」：按运营分工分页（朱亮亮标品 / 陈泽豪非标女…），
# 是唯一带「产品货号」和「运营负责人」的来源，也是风格的权威来源
# （矩阵表没有风格列）。每页表头略有差异：陈泽豪非标女 的「品类」列
# 没有表头，靠页签名兜底。
BI_TAGGING_FILE = '链接上新总承【BI打标】.xlsx'

BI_TAGGING_COLUMNS: dict[str, tuple[str, ...]] = {
    'item_code': ('产品货号',),
    'category': ('品类',),
    'gender': ('性别',),
    'style': ('风格',),
    'season': ('季节',),
    'material_group': ('材质',),
    'new_old': ('新老品',),
}

# 「商品ID」列在这些页里叫「链接ID」。
BI_TAGGING_ID_HEADERS = ('链接ID', '商品ID')

# step5 链接级行动清单：670 行完整链接清单，带行动标签/健康度评分/价格带。
# 这些是矩阵表没有的经营结论列。
STEP5_FILE = 'step5_链接级行动清单.csv'

# usp-batch-1031 的 materials-115.json：从天猫商品编辑页抓的真实面料成分，
# 精确到百分比（棉65%/聚酯纤维31.9%/氨纶3.1%）。matrix 的 material_tier
# 只是档层（「低羊毛」「百棉≥95%」），这个是原始成分，用于按含量筛选。
USP_MATERIALS = Path(r'E:\skill-dianshang\usp-batch-1031\data\materials-115.json')

STEP5_COLUMNS: dict[str, tuple[str, ...]] = {
    'category': ('品类',),
    'gender': ('性别',),
    'season': ('季节',),
    'material_group': ('材质',),
    'feature': ('功能卖点',),
    'action_tag': ('行动标签',),
    'health_score': ('健康度评分',),
    'price_band': ('价格带',),
    'specific_action': ('具体动作',),
    'grid_status': ('经营诊断',),
}

# 矩阵表列名 → product_attributes 字段。矩阵表本身会改列名（历史版本里
# 「筒长」曾叫「品类」、「材质档层」曾叫「成分档位」），所以每列给一组
# 候选名，按顺序取第一个存在的。
MATRIX_COLUMNS: dict[str, tuple[str, ...]] = {
    'title': ('款名', '商品标题', '商品名称'),
    'line': ('线',),
    'material_group': ('材质大类', '材质'),
    'material_tier': ('材质档层', '成分档位'),
    'material_role': ('主料标记',),
    'composition': ('真实成分',),
    'composition_ratio': ('成分占比',),
    'category': ('筒长', '品类'),
    'gender': ('性别',),
    'season': ('季节',),
    'thickness': ('厚度',),
    'role': ('角色',),
    'grid_status': ('格子状态',),
    'recommend_action': ('建议动作',),
}

THEME_COLUMNS: dict[str, tuple[str, ...]] = {
    'rank': ('排序',),
    'link_grade': ('链接分级',),
    'gsv': ('GSV_2026', 'GSV'),
    'gsv_prev': ('GSV_2025',),
    'net_profit': ('净利润_2026',),
    'profit_rate': ('利润率_2026',),
    'expense_ratio': ('费比_2026',),
    'refund_rate': ('退款率_2026',),
    'visitors': ('访客数_2026',),
    'conversion': ('转化率_2026',),
    'sales_qty': ('销售件数_2026',),
    'trend_score': ('趋势分',),
    'selection_score': ('综合选品分',),
    'diagnosis': ('经营诊断',),
}

# 主题清单里也带属性列，优先级低于矩阵表（矩阵是主档）。只在矩阵缺该
# 商品时才用来补位，避免同一商品两套口径互相打架。
THEME_ATTRIBUTE_COLUMNS: dict[str, tuple[str, ...]] = {
    'category': ('品类',),
    'gender': ('性别',),
    'season': ('季节',),
    'material_group': ('材质',),
    'feature': ('功能卖点',),
}

NOISE = {'', '--', '-', 'nan', 'none', 'null', '未标注', '—'}

# 归一化词表在 services/product_attribute_vocab.py（Web 进程也要用，
# 不能反向依赖 scripts）。这里只做转出，保持导入器与接口同一份定义。
from services.product_attribute_vocab import (  # noqa: E402
    normalize_category,
    normalize_gender,
    normalize_new_old,
    season_group,
    material_primary,
)


def clean(value) -> str:
    if value is None:
        return ''
    text = str(value).strip()
    return '' if text.lower() in NOISE else text


def number(value) -> float | None:
    text = clean(value).replace(',', '').replace('%', '')
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def integer(value) -> int | None:
    parsed = number(value)
    return int(parsed) if parsed is not None else None


def pick_header(sheet, max_scan: int = 6,
                id_headers: tuple[str, ...] = ('商品ID',)) -> tuple[int, dict[str, int], tuple]:
    """返回 (表头行号, {列名: 列序号}, 表头)。表头不一定在第 1 行。

    ``id_headers`` 允许调用方指定商品 ID 列的候选取名——「链接上新总承」
    那份用「链接ID」而不是「商品ID」。
    """
    for index, row in enumerate(sheet.iter_rows(min_row=1, max_row=max_scan, values_only=True)):
        cells = [str(cell).strip() if cell is not None else '' for cell in row]
        if any(name in cells for name in id_headers):
            return index + 1, {name: col for col, name in enumerate(cells) if name}, tuple(cells)
    raise ValueError(f'没找到商品 ID 列（候选：{"/".join(id_headers)}），确认导出的表头结构')


def value_of(row: tuple, header_map: dict[str, int], candidates: tuple[str, ...]):
    for name in candidates:
        index = header_map.get(name)
        if index is not None and index < len(row):
            return row[index]
    return None


def read_matrix(path: Path) -> list[dict]:
    from openpyxl import load_workbook

    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        sheet = workbook[MATRIX_SHEET] if MATRIX_SHEET in workbook.sheetnames else workbook[workbook.sheetnames[0]]
        header_row, header_map, _ = pick_header(sheet)
        id_col = header_map['商品ID']
        out = []
        for row in sheet.iter_rows(min_row=header_row + 1, values_only=True):
            if not row or len(row) <= id_col:
                continue
            product_id = clean(row[id_col]).split('.')[0]  # 有些表 ID 是浮点导出的
            if not product_id:
                continue
            record = {'product_id': product_id}
            for field, candidates in MATRIX_COLUMNS.items():
                record[field] = clean(value_of(row, header_map, candidates))
            record['source_kind'] = 'matrix'
            out.append(record)
        return out
    finally:
        workbook.close()


def read_theme_listing(path: Path) -> list[dict]:
    """读取主题投放清单：每个非汇总 sheet 是一个主题。"""
    from openpyxl import load_workbook

    workbook = load_workbook(path, read_only=True, data_only=True)
    rows: list[dict] = []
    try:
        for sheet_name in workbook.sheetnames:
            if '汇总' in sheet_name or '全部' in sheet_name:
                continue
            sheet = workbook[sheet_name]
            try:
                header_row, header_map, _ = pick_header(sheet)
            except ValueError:
                continue
            id_col = header_map['商品ID']
            theme_col = header_map.get('投放主题')
            for row in sheet.iter_rows(min_row=header_row + 1, values_only=True):
                if not row or len(row) <= id_col:
                    continue
                product_id = clean(row[id_col]).split('.')[0]
                if not product_id:
                    continue
                theme = clean(row[theme_col]) if theme_col is not None and theme_col < len(row) else ''
                record = {
                    'theme': theme or sheet_name,
                    'product_id': product_id,
                    'title': clean(row[header_map['商品标题']]) if '商品标题' in header_map else '',
                    'source_sheet': sheet_name,
                    # 每行带上自己的来源文件：同一主题可能出现在多份清单里
                    # （11 主题 ⊂ 12 主题），只在循环外记一个文件名的话，最后
                    # 一份会把前面所有行的溯源都覆盖掉。
                    'source_file': path.name,
                }
                for field, candidates in THEME_COLUMNS.items():
                    raw = value_of(row, header_map, candidates)
                    if field in TEXT_THEME_FIELDS:
                        # 分级/诊断是文本列，走 number() 会被转成 None
                        # （表现为 link_grade 全空）。
                        record[field] = clean(raw)
                    elif field in INTEGER_THEME_FIELDS:
                        record[field] = integer(raw)
                    else:
                        record[field] = number(raw)
                for field, candidates in THEME_ATTRIBUTE_COLUMNS.items():
                    record[f'attr_{field}'] = clean(value_of(row, header_map, candidates))
                rows.append(record)
    finally:
        workbook.close()
    return rows


def read_usp_materials(path: Path) -> list[dict]:
    """读 usp-batch-1031 的真实面料成分（materials-115.json）。

    每条 ``materials`` 是 ``[{'name': '棉', 'pct': 65}, …]`` 的列表（有时是
    字符串形式的列表，需要 ast.literal_eval 兜底）。主料取百分比最高的一项，
    ``primary_material_pct`` 供「羊毛含量≥30%」这类筛选使用。
    """
    import ast
    import json

    if not path.exists():
        return []
    try:
        payload = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(payload, list):
        return []

    out = []
    for entry in payload:
        product_id = clean(entry.get('itemId')).split('.')[0]
        if not product_id:
            continue
        raw = entry.get('materials')
        items = raw
        if isinstance(raw, str):
            try:
                items = ast.literal_eval(raw)
            except (ValueError, SyntaxError):
                items = []
        if not isinstance(items, list):
            items = []
        parsed = []
        for item in items:
            if not isinstance(item, dict):
                continue
            name = clean(item.get('name'))
            pct = number(item.get('pct'))
            if name and pct is not None:
                parsed.append({'name': name, 'pct': pct})
        if not parsed:
            continue
        parsed.sort(key=lambda item: -item['pct'])
        out.append({
            'product_id': product_id,
            'composition_json': json.dumps(parsed, ensure_ascii=False),
            'composition_text': ' / '.join(f"{item['name']}{item['pct']:g}%" for item in parsed),
            'primary_material_pct': parsed[0]['pct'],
            'source_kind': 'usp_materials',
        })
    return out



    """从库内 keyword_promotion_products 取属性（第五个来源）。

    这张表的 1100 行是万相台关键词推广选品，带 category/gender/season/
    material/thickness/style/feature/scene，来源是「矩阵表 → 标题规则」
    两级继承（见 scripts/import_keyword_promotion.py）。其中 551 个商品
    没有被矩阵/主题清单覆盖，是补齐覆盖率最省事的来源。
    """
    try:
        rows = conn.execute(
            '''SELECT product_id, title, category, gender, season, material,
                      thickness, style, feature, scene
                 FROM keyword_promotion_products'''
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    out = []
    if not rows:
        return out
    columns = rows[0].keys() if hasattr(rows[0], 'keys') else None
    for row in rows:
        # 直连 sqlite3 时没有 row_factory，按列名取不到就得自己映射。
        if columns is None:
            row = dict(zip(
                ('product_id', 'title', 'category', 'gender', 'season', 'material',
                 'thickness', 'style', 'feature', 'scene'), row))
        product_id = clean(row['product_id']).split('.')[0]
        if not product_id:
            continue
        out.append({
            'product_id': product_id,
            'title': clean(row['title']),
            'category': clean(row['category']),
            'gender': clean(row['gender']),
            'season': clean(row['season']),
            'material_group': clean(row['material']),
            'thickness': clean(row['thickness']),
            'style': clean(row['style']),
            'feature': clean(row['feature']),
            'scene': clean(row['scene']),
            'source_kind': 'keyword_promotion',
        })
    return out


def read_step5(path: Path) -> list[dict]:
    import csv

    rows: list[dict] = []
    handle = None
    for encoding in ('utf-8-sig', 'gbk', 'utf-8'):
        try:
            handle = open(path, encoding=encoding, newline='')
            reader = csv.DictReader(handle)
            records = list(reader)
            break
        except UnicodeDecodeError:
            if handle:
                handle.close()
            continue
    if handle is None:
        raise SystemExit(f'无法解码 {path}')
    try:
        header = {name.strip() for name in (records[0].keys() if records else []) if name}
        for raw in records:
            product_id = clean(raw.get('商品ID')).split('.')[0]
            if not product_id:
                continue
            record = {'product_id': product_id, 'source_kind': 'step5'}
            if raw.get('商品标题'):
                record['title'] = clean(raw['商品标题'])
            for field, candidates in STEP5_COLUMNS.items():
                value = next((raw.get(name) for name in candidates
                              if name in header and raw.get(name)), None)
                record[field] = number(value) if field == 'health_score' else clean(value)
            rows.append(record)
    finally:
        handle.close()
    return rows


def read_bi_tagging(path: Path) -> list[dict]:
    """读「链接上新总承【BI打标】」，每页是一个运营分工，负责人取页签名。"""
    from openpyxl import load_workbook

    workbook = load_workbook(path, read_only=True, data_only=True)
    rows: list[dict] = []
    try:
        for sheet_name in workbook.sheetnames:
            sheet = workbook[sheet_name]
            try:
                # 这些页的 ID 列叫「链接ID」，pick_header 只认「商品ID」。
                header_row, header_map, _ = pick_header(sheet, id_headers=BI_TAGGING_ID_HEADERS)
            except ValueError:
                continue
            id_name = next((name for name in BI_TAGGING_ID_HEADERS if name in header_map), None)
            if id_name is None:
                continue
            id_col = header_map[id_name]
            for row in sheet.iter_rows(min_row=header_row + 1, values_only=True):
                if not row or len(row) <= id_col:
                    continue
                product_id = clean(row[id_col]).split('.')[0]
                if not product_id or not product_id.isdigit():
                    continue
                record = {
                    'product_id': product_id,
                    'owner': sheet_name,
                    'source_kind': 'bi_tagging',
                }
                for field, candidates in BI_TAGGING_COLUMNS.items():
                    record[field] = clean(value_of(row, header_map, candidates))
                rows.append(record)
    finally:
        workbook.close()
    return rows


KEYWORD_PROMOTION_COLUMNS = (
    'product_id', 'title', 'category', 'gender', 'season', 'material',
    'thickness', 'style', 'feature', 'scene',
)


def read_keyword_promotion(conn: sqlite3.Connection) -> list[dict]:
    """从库内 keyword_promotion_products 取属性（第五个来源）。

    这张表的 1100 行是万相台关键词推广选品，带 category/gender/season/
    material/thickness/style/feature/scene，来源是「矩阵表 → 标题规则」
    两级继承（见 scripts/import_keyword_promotion.py）。其中 551 个商品
    没有被矩阵/主题清单覆盖，是补齐覆盖率最省事的来源。
    """
    try:
        rows = conn.execute(
            'SELECT product_id, title, category, gender, season, material, '
            '       thickness, style, feature, scene '
            '  FROM keyword_promotion_products'
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    out = []
    for row in rows:
        # 直连 sqlite3 时没有 row_factory，按列名取不到就按位置映射。
        if not hasattr(row, 'keys'):
            row = dict(zip(KEYWORD_PROMOTION_COLUMNS, row))
        product_id = clean(row['product_id']).split('.')[0]
        if not product_id:
            continue
        out.append({
            'product_id': product_id,
            'title': clean(row['title']),
            'category': clean(row['category']),
            'gender': clean(row['gender']),
            'season': clean(row['season']),
            'material_group': clean(row['material']),
            'thickness': clean(row['thickness']),
            'style': clean(row['style']),
            'feature': clean(row['feature']),
            'scene': clean(row['scene']),
            'source_kind': 'keyword_promotion',
        })
    return out


ATTR_FIELDS = (
    'title', 'line', 'material_group', 'material_tier', 'material_role',
    'composition', 'composition_ratio', 'category', 'gender', 'season',
    'thickness', 'feature', 'style', 'scene', 'role', 'grid_status',
    'recommend_action',
    # 第二批来源（BI 打标表 + step5 清单）的列
    'item_code', 'owner', 'new_old', 'action_tag', 'health_score',
    'price_band', 'specific_action',
    # 第三批来源（usp-batch-1031 真实面料成分）的列
    'composition_json', 'composition_text', 'primary_material_pct',
)

# 由上面的原值派生，写入时统一计算，不参与 merge 的字段优先级。
DERIVED_FIELDS = ('category_norm', 'gender_norm', 'season_group', 'material_primary')


def derive(record: dict) -> dict:
    """给一条属性记录补上归一化列。"""
    record['category_norm'] = normalize_category(record.get('category') or '')
    record['gender_norm'] = normalize_gender(record.get('gender') or '')
    record['season_group'] = season_group(record.get('season') or '')
    record['material_primary'] = material_primary(record.get('material_group') or '')
    # new_old 来源间写法不一（新/新品、老/老品），就地归一。
    record['new_old'] = normalize_new_old(record.get('new_old') or '')
    return record

THEME_FIELDS = (
    'rank', 'link_grade', 'gsv', 'gsv_prev', 'net_profit', 'profit_rate',
    'expense_ratio', 'refund_rate', 'visitors', 'conversion', 'sales_qty',
    'trend_score', 'selection_score', 'diagnosis',
)

# 主题清单里各列的类型：文本列不能走 number()，整数列不能存成浮点。
TEXT_THEME_FIELDS = {'link_grade', 'diagnosis'}
INTEGER_THEME_FIELDS = {'rank', 'visitors', 'sales_qty'}


def merge_attributes(matrix_rows: list[dict], theme_rows: list[dict],
                     extra_rows: list[dict] | None = None) -> list[dict]:
    """矩阵为主档，主题清单与其它来源只补空缺字段。

    优先级：矩阵 > 主题清单 > 其它来源（BI 打标表 / step5 清单）。
    后两者存在的意义是把矩阵没覆盖的商品补进来，以及提供矩阵没有的列
    （风格、货号、运营负责人、行动标签、健康度评分、价格带）。
    """
    by_product: dict[str, dict] = {}
    for record in matrix_rows:
        by_product[record['product_id']] = record

    for record in theme_rows:
        product_id = record['product_id']
        existing = by_product.get(product_id)
        if existing is None:
            # 主题清单里只有品类/性别/季节/材质/功能卖点，其余留空。
            existing = {'product_id': product_id, 'source_kind': 'theme_listing'}
            for field in ATTR_FIELDS:
                existing[field] = record.get(f'attr_{field}', '') or ''
            if record.get('title'):
                existing['title'] = record['title']
            by_product[product_id] = existing
        else:
            filled_from_theme = False
            for field in ('category', 'gender', 'season', 'material_group', 'feature'):
                if not existing.get(field):
                    value = record.get(f'attr_{field}', '')
                    if value:
                        existing[field] = value
                        filled_from_theme = True
            if filled_from_theme and not existing.get('title') and record.get('title'):
                existing['title'] = record['title']
            existing['source_kind'] = 'matrix+theme'

    for record in (extra_rows or []):
        product_id = record['product_id']
        existing = by_product.get(product_id)
        if existing is None:
            by_product[product_id] = {
                'product_id': product_id,
                **{field: record.get(field, '') or '' for field in ATTR_FIELDS},
                'source_kind': record.get('source_kind') or 'extra',
            }
            continue
        # 只补空：这些来源优先级最低，不能覆盖矩阵/主题清单已有的值。
        filled = False
        for field in ATTR_FIELDS:
            value = record.get(field)
            if value in (None, '') or existing.get(field) not in (None, ''):
                continue
            existing[field] = value
            filled = True
        if filled and not existing.get('title') and record.get('title'):
            existing['title'] = record['title']

    return [derive(record) for record in by_product.values()]


def upsert_attributes(conn: sqlite3.Connection, records: list[dict], source_file: str,
                      source_sheet: str) -> int:
    columns = ['product_id', *ATTR_FIELDS, *DERIVED_FIELDS,
               'source_file', 'source_sheet', 'source_kind', 'updated_at']
    placeholders = ', '.join('?' * len(columns))
    updates = ', '.join(f'{name} = excluded.{name}' for name in columns if name != 'product_id')
    stamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    payload = [
        [record['product_id'],
         *[record.get(field) or '' for field in ATTR_FIELDS],
         *[record.get(field) or '' for field in DERIVED_FIELDS],
         source_file, source_sheet, record.get('source_kind') or 'matrix', stamp]
        for record in records
    ]
    conn.executemany(
        f'INSERT INTO product_attributes ({", ".join(columns)}) VALUES ({placeholders}) '
        f'ON CONFLICT(product_id) DO UPDATE SET {updates}',
        payload,
    )
    return len(payload)


def upsert_themes(conn: sqlite3.Connection, records: list[dict], source_file: str) -> int:
    columns = ['theme', 'product_id', *THEME_FIELDS, 'source_file', 'updated_at']
    placeholders = ', '.join('?' * len(columns))
    updates = ', '.join(f'{name} = excluded.{name}' for name in columns if name not in {'theme', 'product_id'})
    stamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    payload = [
        [record['theme'], record['product_id'],
         *[record.get(field) for field in THEME_FIELDS],
         record.get('source_file') or source_file, stamp]
        for record in records
    ]
    conn.executemany(
        f'INSERT INTO product_themes ({", ".join(columns)}) VALUES ({placeholders}) '
        f'ON CONFLICT(theme, product_id) DO UPDATE SET {updates}',
        payload,
    )
    return len(payload)


def latest(directory: Path, pattern: str) -> Path | None:
    candidates = sorted(directory.glob(pattern), key=lambda p: p.stat().st_mtime, reverse=True)
    return candidates[0] if candidates else None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='导入商品属性打标与主题选品清单')
    parser.add_argument('--db', default=str(DEFAULT_DB))
    parser.add_argument('--source-dir', default=str(DEFAULT_SOURCE_DIR))
    parser.add_argument('--matrix', nargs='*', default=None, help='矩阵表 xlsx；默认取源目录最新一份')
    parser.add_argument('--themes', nargs='*', default=None, help='主题清单 xlsx，可多个')
    parser.add_argument('--extra', nargs='*', default=None,
                        help='补充来源：链接上新总承【BI打标】.xlsx / step5_链接级行动清单.csv')
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--no-keyword-promotion', action='store_true',
                        help='不把库内 keyword_promotion_products 的属性作为补充来源')
    parser.add_argument('--usp-materials', default=str(USP_MATERIALS),
                        help='真实面料成分 JSON（usp-batch-1031/data/materials-115.json）')
    args = parser.parse_args(argv)

    source_dir = Path(args.source_dir)
    matrix_paths = [Path(p) for p in args.matrix] if args.matrix else []
    theme_paths = [Path(p) for p in args.themes] if args.themes else []
    extra_paths = [Path(p) for p in args.extra] if args.extra else []

    if not args.matrix and not args.themes:
        found = latest(source_dir, '派米系列矩阵_*.xlsx')
        if found:
            matrix_paths = [found]
        # 主题清单是「每份文件一批主题」，不是覆盖关系：11 主题与 12 主题
        # 有重叠但也有独有主题，3 主题羊毛羊绒、连裤袜各自独立。所以全量
        # 导入，按修改时间从旧到新排序，让较新的文件在 upsert 时覆盖同主题
        # 同商品的旧值。
        theme_paths = sorted(
            {*source_dir.glob('标品趋势明星_*主题*.xlsx'),
             *source_dir.glob('标品趋势明星*投放清单*.xlsx'),
             *source_dir.glob('连裤袜*投放清单*.xlsx')},
            key=lambda p: p.stat().st_mtime,
        )
        # 补充来源：BI 打标表（带风格/货号/负责人）与 step5 链接级清单
        # （带行动标签/健康度/价格带）。两份都不在矩阵目录，路径单独给默认值。
        if not extra_paths:
            for candidate in (Path(r'C:\Users\Administrator\Documents') / BI_TAGGING_FILE,
                              source_dir / STEP5_FILE):
                if candidate.exists():
                    extra_paths.append(candidate)

    if not matrix_paths and not theme_paths and not extra_paths:
        raise SystemExit(
            f'没有可导入的文件：{source_dir} 下没找到矩阵表或主题清单。'
            '用 --matrix/--themes/--extra 显式指定路径。'
        )

    matrix_rows: list[dict] = []
    matrix_source = ''
    for path in matrix_paths:
        if not path.exists():
            raise SystemExit(f'文件不存在：{path}')
        rows = read_matrix(path)
        matrix_rows.extend(rows)
        matrix_source = path.name
        print(f'矩阵 {path.name}: {len(rows)} 个商品')

    theme_rows: list[dict] = []
    theme_source = ''
    for path in theme_paths:
        if not path.exists():
            raise SystemExit(f'文件不存在：{path}')
        rows = read_theme_listing(path)
        theme_rows.extend(rows)
        theme_source = path.name
        themes = sorted({row['theme'] for row in rows})
        print(f'主题 {path.name}: {len(rows)} 行 / {len(themes)} 个主题')

    extra_rows: list[dict] = []
    for path in extra_paths:
        if not path.exists():
            print(f'[skip] 文件不存在：{path}')
            continue
        if path.suffix.lower() == '.csv':
            rows = read_step5(path)
        else:
            rows = read_bi_tagging(path)
        extra_rows.extend(rows)
        print(f'补充 {path.name}: {len(rows)} 行')

    if not args.no_keyword_promotion:
        db_conn = sqlite3.connect(args.db)
        try:
            keyword_rows = read_keyword_promotion(db_conn)
        finally:
            db_conn.close()
        if keyword_rows:
            extra_rows.extend(keyword_rows)
            print(f'补充 keyword_promotion_products: {len(keyword_rows)} 行')

    usp_rows = read_usp_materials(Path(args.usp_materials))
    if usp_rows:
        extra_rows.extend(usp_rows)
        print(f'补充 真实面料成分 {Path(args.usp_materials).name}: {len(usp_rows)} 行')

    attributes = merge_attributes(matrix_rows, theme_rows, extra_rows)
    print(f'\n合并后属性打标 {len(attributes)} 个商品，主题清单 {len(theme_rows)} 行')

    if args.dry_run:
        for record in attributes[:5]:
            print('  ', {k: record.get(k) for k in ('product_id', 'line', 'material_group',
                                                    'category', 'gender', 'season', 'thickness',
                                                    'style', 'item_code', 'owner')})
        print('dry-run：未写库')
        return 0

    conn = sqlite3.connect(args.db)
    try:
        conn.execute('PRAGMA foreign_keys = ON')
        written_attrs = upsert_attributes(
            conn, attributes,
            source_file=matrix_source or theme_source, source_sheet=MATRIX_SHEET,
        )
        written_themes = upsert_themes(conn, theme_rows, source_file=theme_source) if theme_rows else 0
        conn.commit()
    finally:
        conn.close()

    print(f'已写入 product_attributes {written_attrs} 行、product_themes {written_themes} 行 -> {args.db}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
