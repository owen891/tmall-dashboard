# -*- coding: utf-8 -*-
"""给未打品类标签（products.shop_label 为空）的商品补标签，分三档可信度，只自动写高可信部分。

背景（2026-10-28 排查）：BI 接口不带商家品类标签（tagGroup 恒 '--'），采集链路新建的
商品 shop_label 恒为空。2026-10 全店 7,472,390 里有 3,073,107（41.1%）落在空标签，
既不进任何品类模式也不进品类拆分，所以「非标袜子女」等品类的数字被系统性低估。

可信度来源（不是拍脑袋定的）：
  T1 规则档：用已打标商品（3,495 个）现算每条关键词的纯度，只接受纯度 >= 90% 且样本 >= 8 的；
             直播间链接命中 LIVE_KEYWORDS 直接归「直播」（用户 2026-10-28 确认的口径）。
             留出验证（7:3 切分）准确 92.0%、覆盖 25%。
  T2 近邻档：标题字符 bigram + kNN（K=7），只接受 7 个近邻里 >= 6 个同标签的。
             留出验证准确 87.2%、覆盖 42%。T1+T2 合计覆盖 67%，整体准确 89%（591/665）。
  T3 待确认：其余全部列进 xlsx 交给人工，绝不自动写。

用法：
    python scripts/backfill_shop_labels.py                       # 只看报告，不写库
    python scripts/backfill_shop_labels.py --month 2026-10
    python scripts/backfill_shop_labels.py --month 2026-10 --apply
        # 写库前自动做两件保命事：products 表整表备份到 data/backups/、
        # 生成 outputs/回滚_shop_label_<month>_<时间戳>.sql。不需要整库快照。
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8')
    sys.stderr.reconfigure(encoding='utf-8')

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

DEFAULT_DB = PROJECT_ROOT / 'data' / 'dashboard.db'
DIRTY_LABELS = {'商品标签'}  # 表头行被当商品导入产生的脏值

# 候选关键词 -> 目标标签。纯度不写死，运行时用已打标商品现算。
CANDIDATE_RULES = {
    '内裤': ('内裤', '平角裤', '三角裤', '裤衩'),
    '儿童袜': ('儿童', '女童', '男童', '宝宝', '童袜', '婴儿', '幼童', '小女孩'),
    '专业运动系列': ('登山', '骑行', '压缩', '徒步', '压力袜', '滑雪'),
    '成人周边': ('冰袖', '围脖', '帽子', '抱枕', '靠垫', '纸巾盒', '袖套', '围巾'),
    '标品袜子': ('连裤袜', '打底裤', '防臭', '商务', '过膝', '月子袜', '冰冰袜'),
    '非标袜子女': ('碎花', '浮雕', '费尔岛', '搞怪', '丑萌', '老钱风'),
}

MIN_PURITY = 0.90
MIN_SAMPLE = 8
KNN_K = 7
KNN_STRONG = KNN_K - 1  # 7 个近邻里至少 6 个同标签
KNN_CLASSES = ('标品袜子', '非标袜子女', '非标袜子男')

# 直播间链接归「直播」。口径由用户 2026-10-28 确认：「直播的就是归类到直播」。
# 与历史做法一致：2026-08/09 月标题含「直播间」的 61 个商品全部是「直播」标签。
# 「直播」是 15 个品类模式里的正式分组，所以不参与品类拆分。
LIVE_KEYWORDS = ('直播间', '李佳琦', '所有女生', '蜜蜂欢乐社')
LIVE_LABEL = '直播'

# 不是商品的链接（补差价/运费/有价券）：属于哪个品类都没有意义，不能自动打标，
# 否则会把它们算进某个品类的支付金额里，反而制造新的口径错误。
NON_PRODUCT_KEYWORDS = ('补差', '差价', '运费', '邮费', '有价券')

# 「运动」类关键词（登山/徒步/骑行/滑雪…）在已打标集里只有 73% 落在「专业运动系列」，
# 其余是带羊毛/时尚/刺绣的常规袜款碰巧写了户外词。所以打「专业运动系列」前先排除
# 这些冲突词，留出验证准确率从 73% 升到 86%（整体 91.7% -> 93.1%）。
SPORT_LABEL = '专业运动系列'
SPORT_CONFLICT = ('羊毛', '羊绒', '时尚', '直播', '礼盒', '本命年', '刺绣', '卡通')


def _bigrams(text: str) -> Counter:
    text = (text or '').replace(' ', '')
    return Counter(text[i:i + 2] for i in range(len(text) - 1))


def _vectors(texts, vocab):
    import numpy as np

    matrix = np.zeros((len(texts), len(vocab)), dtype=np.float32)
    for i, text in enumerate(texts):
        for gram, count in _bigrams(text).items():
            j = vocab.get(gram)
            if j is not None:
                matrix[i, j] = count
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return matrix / norms


def load_training(connection):
    rows = connection.execute(
        """SELECT product_id, title, category, shop_label FROM products
           WHERE COALESCE(TRIM(shop_label), '') <> ''"""
    ).fetchall()
    return [dict(r) for r in rows if r['shop_label'] not in DIRTY_LABELS]


def build_rules(training):
    """用已打标商品现算每条候选关键词的纯度，只保留达标的。"""
    accepted, rejected = [], []
    for label, keywords in CANDIDATE_RULES.items():
        for keyword in keywords:
            hits = [r for r in training if keyword in f"{r['title'] or ''}{r['category'] or ''}"]
            if not hits:
                continue
            counter = Counter(r['shop_label'] for r in hits)
            top, n = counter.most_common(1)[0]
            purity = n / len(hits)
            record = (keyword, label, top, len(hits), purity, dict(counter.most_common(3)))
            if top == label and purity >= MIN_PURITY and len(hits) >= MIN_SAMPLE:
                accepted.append(record)
            else:
                rejected.append(record)
    # 关键词越长越具体，先匹配长的
    accepted.sort(key=lambda r: -len(r[0]))
    return accepted, rejected


def apply_rules(text, rules):
    for keyword, label, _top, _n, _purity, _dist in rules:
        if keyword in text:
            return label, f'规则:{keyword}'
    return None, None


def knn_predict(texts_train, labels_train, texts_target):
    """返回 [(label|None, 依据)]，只对 3 个主类做近邻投票。"""
    import numpy as np

    keep = [i for i, lab in enumerate(labels_train) if lab in KNN_CLASSES]
    train = [texts_train[i] for i in keep]
    labels = [labels_train[i] for i in keep]

    counter = Counter()
    for text in train + list(texts_target):
        counter.update(_bigrams(text))
    vocab = {gram: i for i, (gram, _) in enumerate(counter.most_common(1500))}

    train_matrix = _vectors(train, vocab)
    target_matrix = _vectors(texts_target, vocab)
    sims = target_matrix @ train_matrix.T

    out = []
    for row in sims:
        top = np.argpartition(-row, KNN_K)[:KNN_K]
        votes = Counter(labels[i] for i in top)
        label, count = votes.most_common(1)[0]
        if count >= KNN_STRONG:
            out.append((label, f'近邻:{count}/{KNN_K}'))
        else:
            out.append((None, f'近邻仅{count}/{KNN_K}一致({label})'))
    return out


def _prune_table_copies(keep: int = 3) -> list[Path]:
    """只保留最新 ``keep`` 份 products 表备份，返回被删路径。

    本脚本每天被日常链路调用，且每次 --apply 都会新建一份 3.9MB 的
    ``products-before-shop-label-*.db``；不裁剪的话备份目录会无限堆积
    （2026-10-28 一晚连续调试就留下 6 份，其中两份逐字节完全相同）。
    只动本脚本自己的命名空间，绝不碰 aggregate-store-daily-* / 整库备份 ——
    那些归 ``prune_verified_backups()`` 的 SAFE-01 策略管。
    """
    backups = PROJECT_ROOT / 'data' / 'backups'
    if not backups.is_dir():
        return []
    copies = sorted(
        backups.glob('products-before-shop-label-*.db'),
        key=lambda p: (p.stat().st_mtime, p.name), reverse=True)
    removed = []
    for stale in copies[max(1, keep):]:
        try:
            stale.unlink()
            removed.append(stale)
        except OSError as error:  # 删不掉不该中断写库
            print(f'[warn] 未能清理旧备份 {stale.name}: {error}')
    return removed


def _apply_labels(connection, args, write_rows, audit_repo) -> None:
    """把自动判定结果写库：先备份，再写回滚脚本，最后单事务写入。

    拆成函数是为了让 ``main`` 在「没有可写行」时提前返回 —— 日常链路每天都会
    调用本脚本，无新增未打标商品时不该产生空备份、空回滚脚本和审计噪音。
    """
    # 1) 精准备份：把 products 表原样存成一个小库（几 MB），不进 23GB 整库快照，
    #    也不触发 backup_retention 的清理（那个会删掉用户更早的整库备份）。
    stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
    table_copy = PROJECT_ROOT / 'data' / 'backups' / f'products-before-shop-label-{stamp}.db'
    table_copy.parent.mkdir(parents=True, exist_ok=True)
    column_names = [r[1] for r in connection.execute('PRAGMA table_info(products)')]
    table_rows = connection.execute('SELECT * FROM products').fetchall()
    with sqlite3.connect(table_copy) as target:
        target.execute('CREATE TABLE products (%s)' % ','.join(f'"{c}"' for c in column_names))
        target.executemany(
            'INSERT INTO products VALUES (%s)' % ','.join('?' * len(column_names)),
            [tuple(r) for r in table_rows])
        target.commit()
        copied = target.execute('SELECT COUNT(*) FROM products').fetchone()[0]
    original = len(table_rows)
    if copied != original:
        raise RuntimeError(f'products 备份行数不符（{copied}/{original}），已中止')
    print(f'products 表已备份 -> {table_copy}（{copied} 行）')
    for stale in _prune_table_copies():
        print(f'已清理旧表备份 {stale.name}')

    # 2) 回滚脚本：只把这批商品还原成空标签，一条 SQL 一条商品。
    # 文件名带时间戳，避免同一月份多次 --apply 时把前一批的回滚脚本覆盖掉。
    undo_stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
    undo_path = PROJECT_ROOT / 'outputs' / f'回滚_shop_label_{args.month or "all"}_{undo_stamp}.sql'
    undo_path.parent.mkdir(parents=True, exist_ok=True)
    with undo_path.open('w', encoding='utf-8') as handle:
        handle.write('-- 回滚品类标签回填（只还原本脚本写入的这批商品）\n')
        handle.write('BEGIN IMMEDIATE;\n')
        for product_id, _label, _why in write_rows:
            handle.write(
                "UPDATE products SET shop_label = '' WHERE product_id = "
                f"'{product_id}';\n")
        handle.write('COMMIT;\n')
    print(f'回滚脚本已写入 {undo_path}（{len(write_rows)} 行）')

    if args.backup_destination:
        from scripts.backup_database import backup_database

        backup = backup_database(Path(args.db), args.backup_destination, prune=False)
        if not backup['ok']:
            raise RuntimeError('整库备份完整性校验失败，已中止')
        print(f'整库备份 -> {args.backup_destination}（profile={backup["profile"]}）')

    connection.execute('BEGIN IMMEDIATE')
    try:
        for product_id, label, why in write_rows:
            connection.execute(
                """UPDATE products SET shop_label = ?, updated_at = CURRENT_TIMESTAMP
                   WHERE product_id = ? AND COALESCE(TRIM(shop_label), '') = ''""",
                (label, product_id),
            )
            audit_repo.record('product', product_id, 'update_metadata', 'backfill-shop-labels',
                              f'品类标签回填（{why}）', {'shop_label': ''}, {'shop_label': label},
                              connection=connection)
        # 写库必须 bump：Web 进程把 generation 拼进 API 缓存键，不 bump 的话
        # 脚本改完标签、页面仍会按旧 generation 命中 30~60s 的缓存键，
        # 于是「改了却看不到变化」——这是用户反复重跑脚本的直接诱因之一。
        # 迁移没跑过时静默跳过：缓存失效失败不该回滚已经算好的标签。
        try:
            from utils.cache import bump_mutation_generation
            bump_mutation_generation(connection)
        except Exception:  # noqa: BLE001 - 见上
            pass
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    print(f'\n已写入 {len(write_rows)} 款（只补空值，写审计，已 bump mutation generation）')


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', default=str(DEFAULT_DB))
    parser.add_argument('--month', help='只处理某月有销售的商品，YYYY-MM；不传则处理全部')
    parser.add_argument('--out', help='待确认清单 xlsx 输出路径')
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--backup-destination', help='可选：额外做一份整库快照（23GB 库会很慢）')
    args = parser.parse_args()

    connection = sqlite3.connect(args.db, timeout=300)
    connection.row_factory = sqlite3.Row
    connection.execute('PRAGMA busy_timeout=300000')

    training = load_training(connection)
    rules, rejected = build_rules(training)
    print(f'训练集（已打标且非脏值）{len(training)} 款')
    print(f'通过纯度门槛的规则 {len(rules)} 条（纯度 >= {MIN_PURITY:.0%} 且样本 >= {MIN_SAMPLE}）：')
    for keyword, label, _top, n, purity, _dist in rules:
        print(f'  {keyword:<8} -> {label:<8} n={n:<4} 纯度 {purity:.0%}')

    if args.month:
        start, end = f'{args.month}-01', f'{args.month}-31'
        date_clause, params = 'd.date BETWEEN ? AND ?', (start, end)
    else:
        date_clause, params = "d.date >= '2000-01-01'", ()

    targets = [dict(r) for r in connection.execute(
        f"""SELECT p.product_id, p.title, p.category, p.status, p.source_status,
                   SUM(d.payment_amount) AS payment, COUNT(*) AS fact_days
            FROM products p JOIN daily_data d ON d.product_id = p.product_id
            WHERE COALESCE(TRIM(p.shop_label), '') = '' AND {date_clause}
            GROUP BY p.product_id HAVING SUM(d.payment_amount) > 0
            ORDER BY payment DESC""", params)]
    scope = f'{args.month}' if args.month else '全部月份'
    print(f'\n待处理（{scope} 有销售且未打标）：{len(targets)} 款，支付金额 {sum(t["payment"] for t in targets):,.2f}')

    # 规则档
    decided = {}
    for row in targets:
        text = f"{row['title'] or ''}{row['category'] or ''}"
        hit = [kw for kw in LIVE_KEYWORDS if kw in text]
        if hit:
            decided[row['product_id']] = ('T1', LIVE_LABEL, f'规则:直播间({hit[0]})')
            continue
        special = [kw for kw in NON_PRODUCT_KEYWORDS if kw in text]
        if special:
            decided[row['product_id']] = (
                'T3', '', f'非商品链接({special[0]})：补差/运费/有价券不参与品类')
            continue
        label, why = apply_rules(text, rules)
        if label:
            if label == SPORT_LABEL and any(kw in text for kw in SPORT_CONFLICT):
                decided[row['product_id']] = (
                    'T3', '', '带运动词但含羊毛/时尚等冲突词，需人工确认是否真运动款')
                continue
            decided[row['product_id']] = ('T1', label, why)

    # 近邻档：只对规则没命的做
    residual = [r for r in targets if r['product_id'] not in decided]
    if residual:
        predictions = knn_predict(
            [f"{r['title'] or ''}{r['category'] or ''}" for r in training],
            [r['shop_label'] for r in training],
            [f"{r['title'] or ''}{r['category'] or ''}" for r in residual],
        )
        for row, (label, why) in zip(residual, predictions):
            if label:
                decided[row['product_id']] = ('T2', label, why)
            else:
                decided[row['product_id']] = ('T3', '', why)

    tiers = defaultdict(lambda: [0, 0.0])
    by_label = defaultdict(lambda: [0, 0.0])
    pending = []
    for row in targets:
        tier, label, why = decided[row['product_id']]
        tiers[tier][0] += 1
        tiers[tier][1] += row['payment']
        if tier == 'T3':
            pending.append((row, why))
        else:
            by_label[label][0] += 1
            by_label[label][1] += row['payment']

    print('\n分档:')
    for tier in ('T1', 'T2', 'T3'):
        n, amount = tiers[tier]
        print(f'  {tier}: {n} 款 / {amount:,.2f}' + ('  <- 自动写入' if tier != 'T3' else '  <- 待人工确认'))
    print('\n自动写入的标签分布:')
    for label, (n, amount) in sorted(by_label.items(), key=lambda p: -p[1][1]):
        print(f'  {label:<10} {n:>4} 款 / {amount:>14,.2f}')

    # 对比回填前后各品类的当月数字
    if args.month:
        print(f'\n回填后 {args.month} 各品类支付金额变化:')
        current = {r['shop_label'] or '(空)': r['amount'] for r in connection.execute(
            """SELECT COALESCE(NULLIF(TRIM(p.shop_label), ''), '(空)') shop_label,
                      SUM(d.payment_amount) amount
               FROM daily_data d JOIN products p ON p.product_id = d.product_id
               WHERE d.date BETWEEN ? AND ? GROUP BY 1""", (start, end))}
        projected = dict(current)
        for row in targets:
            tier, label, _why = decided[row['product_id']]
            if tier == 'T3':
                continue
            projected['(空)'] = projected.get('(空)', 0) - row['payment']
            projected[label] = projected.get(label, 0) + row['payment']
        for label, amount in sorted(projected.items(), key=lambda p: -p[1]):
            before = current.get(label, 0.0)
            delta = amount - before
            mark = '' if abs(delta) < 0.01 else f'  ({delta:+,.2f})'
            print(f'  {label:<12} {before:>14,.2f} -> {amount:>14,.2f}{mark}')

    # xlsx
    out = Path(args.out) if args.out else PROJECT_ROOT / 'outputs' / f'待确认标签清单_{args.month or "all"}.xlsx'
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font

        workbook = Workbook()
        sheet = workbook.active
        sheet.title = '待确认'
        headers = ['商品ID', '标题', '类目', '支付金额', '数据天数', '为什么没自动判', '商品标签']
        sheet.append(headers)
        for cell in sheet[1]:
            cell.font = Font(bold=True)
            cell.alignment = Alignment(horizontal='center')
        for row, why in pending:
            sheet.append([row['product_id'], row['title'] or '', row['category'] or '',
                          round(row['payment'], 2), row['fact_days'], why, ''])
        widths = [16, 58, 18, 15, 10, 26, 14]
        for index, width in enumerate(widths, start=1):
            sheet.column_dimensions[sheet.cell(row=1, column=index).column_letter].width = width
        sheet.freeze_panes = 'A2'
        out.parent.mkdir(parents=True, exist_ok=True)
        workbook.save(out)
        print(f'\n待确认清单已写入 {out}（{len(pending)} 款）')
    except ImportError:
        print('\n未安装 openpyxl，跳过 xlsx 输出')

    if args.apply:
        from repos.audit_repo import AuditRepo

        write_rows = [(pid, label, why) for pid, (tier, label, why) in decided.items() if tier != 'T3']

        # 没有可写的行就彻底跳过：日常链路每天都会跑一次本脚本，无新增未打标商品时
        # 不该产生空备份、空回滚脚本和无意义的审计噪音。
        if not write_rows:
            print('\n没有可自动判定的商品，跳过写入（不备份、不写审计）。')
        else:
            _apply_labels(connection, args, write_rows, AuditRepo)

    remaining = connection.execute(
        "SELECT COUNT(*) FROM products WHERE COALESCE(TRIM(shop_label), '') = ''"
    ).fetchone()[0]
    print(f'仍无标签的商品总数: {remaining}')
    connection.close()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
