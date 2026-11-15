# -*- coding: utf-8 -*-
"""商品属性打标的归一化规则。

产品矩阵表与主题投放清单对同一维度的用词不一致：

* 矩阵表的「筒长」用 ``中筒`` / ``短筒`` / ``隐形船袜`` / ``连裤打底``；
  主题清单的「品类」用 ``中筒袜`` / ``短袜`` / ``船袜`` / ``连裤袜/打底袜``。
* 矩阵表的「季节」用 ``冬季`` / ``夏季`` / ``四季``；
  主题清单用 ``秋冬`` / ``春夏`` / ``四季``。
* 矩阵表的「性别」用 ``情侣``，主题清单用 ``情侣/通用``。
* 材质在主题清单里可能是复合值（``羊毛,羊绒``、``桑蚕丝,冰丝/凉感``）。

原值照存（``product_attributes.category`` 等），这里只定义归一词表，
导入器据此写 ``category_norm`` / ``gender_norm`` / ``season_group`` /
``material_primary``。查询侧同样引用这份定义，避免两处漂移。

放在 services 而不是 scripts：Web 进程要按品类族筛选，不能反向依赖
导入脚本（脚本目录不属于运行时可导入面）。
"""
from __future__ import annotations

# 原始品类 -> canonical 品类
CATEGORY_NORM = {
    '中筒': '中筒袜', '中筒袜': '中筒袜',
    '小腿袜': '小腿袜',
    '长筒袜': '长筒袜',
    '过膝袜': '过膝袜',
    '短筒': '短袜', '短袜': '短袜',
    '隐形船袜': '船袜', '船袜': '船袜',
    '袜套腿套': '袜套/腿套', '袜套': '袜套/腿套', '腿套': '袜套/腿套',
    '连裤打底': '连裤袜/打底袜', '连裤袜/打底袜': '连裤袜/打底袜',
    '月子袜': '月子袜',
    '分趾袜': '分趾袜',
    '压力袜': '压力袜',
    '其他': '其他',
}

# canonical 品类 -> 族。业务上「长筒」是最常见的跨档需求：
# 小腿袜、长筒袜、过膝袜在标题里经常互相替代。
CATEGORY_FAMILY = {
    '中筒袜': '中筒',
    '短袜': '短筒',
    '船袜': '短筒',
    '月子袜': '中筒',
    '分趾袜': '其他',
    '压力袜': '其他',
    '小腿袜': '长筒',
    '长筒袜': '长筒',
    '过膝袜': '长筒',
    '袜套/腿套': '腿套',
    '连裤袜/打底袜': '连裤',
    '其他': '其他',
}

# 族 -> canonical 品类列表（由 CATEGORY_FAMILY 反推，保持单一事实源）
FAMILY_VALUES: dict[str, list[str]] = {}
for _category, _family in CATEGORY_FAMILY.items():
    FAMILY_VALUES.setdefault(_family, []).append(_category)
for _values in FAMILY_VALUES.values():
    _values.sort()

GENDER_NORM = {
    '女': '女', '女款': '女', '女性': '女',
    '男': '男', '男款': '男', '男性': '男',
    '情侣': '情侣通用', '情侣/通用': '情侣通用', '情侣款': '情侣通用', '通用': '情侣通用',
    '儿童': '儿童', '女童': '儿童', '男童': '儿童', '童': '儿童',
}

# 粗分季节：与生意参谋的三分口径（春夏/秋冬/四季）对齐
SEASON_GROUP = {
    '春夏': '春夏', '夏季': '春夏', '春': '春夏', '夏': '春夏',
    '秋冬': '秋冬', '冬季': '秋冬', '秋': '秋冬', '冬': '秋冬',
    '四季': '四季',
}

MATERIAL_NORM = {
    '棉': '棉', '棉毛圈': '棉', '百棉(≥95%)': '棉',
    '羊毛': '羊毛', '羊绒': '羊毛', '美利奴': '羊毛',
    '桑蚕丝': '桑蚕丝', '蚕丝': '桑蚕丝',
    '冰丝': '冰丝/凉感', '冰丝/凉感': '冰丝/凉感', '凉感': '冰丝/凉感',
    '腈纶': '腈纶',
    '化纤': '化纤', '聚酯/化纤': '化纤',
    '丝袜': '丝袜',
    '其他/未标注': '其他', '未标注': '其他', '其他': '其他',
}

# 新老品：BI 打标表写「新/老」，其它来源写「新品/老品」，还有少量
# 「在途放入仓库」这类流程状态混进来。
NEW_OLD_NORM = {
    '新': '新品', '新品': '新品', '新款': '新品', '新老品': '新品',
    '老': '老品', '老品': '老品', '老款': '老品',
    '在途放入仓库': '在途',
}


def _text(value) -> str:
    return str(value or '').strip()


def normalize_category(value) -> str:
    value = _text(value)
    return CATEGORY_NORM.get(value, value)


def normalize_gender(value) -> str:
    value = _text(value)
    return GENDER_NORM.get(value, value)


def season_group(value) -> str:
    value = _text(value)
    return SEASON_GROUP.get(value, value)


def material_primary(value) -> str:
    """复合材质取首个主料：``羊毛,羊绒`` -> ``羊毛``；``桑蚕丝/冰丝`` -> ``桑蚕丝``。"""
    value = _text(value)
    if not value:
        return ''
    head = value.replace('/', ',').split(',')[0].strip()
    return MATERIAL_NORM.get(head, head)


def normalize_new_old(value) -> str:
    value = _text(value)
    return NEW_OLD_NORM.get(value, value)


def categories_for_family(families) -> list[str]:
    """把族名展开成 canonical 品类列表；不认识的值原样保留。"""
    out: list[str] = []
    for family in families:
        family = _text(family)
        if not family:
            continue
        out.extend(FAMILY_VALUES.get(family, [family]))
    return sorted(set(out))
