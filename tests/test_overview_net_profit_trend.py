from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
PAGE = PROJECT_ROOT / 'frontend' / 'ui_demo' / 'pages' / 'overview.html'
SCRIPT = PROJECT_ROOT / 'frontend' / 'ui_demo' / 'assets' / 'overview-live.js'


def _read(path):
    return path.read_text(encoding='utf-8')


def test_net_profit_cards_can_drive_the_trend_chart():
    """净利润额/净利润率必须和其它 KPI 一样可点击下钻趋势，不能做成静态文本。"""
    html = _read(PAGE)

    assert 'data-overview-kpi-select="profit"' in html
    assert 'data-overview-kpi-select="profit_rate"' in html
    assert 'overview-decision__secondary-item--static' not in html


def test_net_profit_is_selectable_in_the_trend_picker():
    html = _read(PAGE)

    assert 'value="profit" data-overview-trend-mode' in html
    assert 'value="profit_rate" data-overview-trend-mode' in html


def test_trend_renderer_maps_profit_series_from_api_rows():
    """趋势图取值必须来自接口行的 profit/profit_rate，而不是本地重算或占位 0。"""
    script = _read(SCRIPT)

    assert "profit: '净利润额'" in script
    assert "profit_rate: '净利润率'" in script
    assert 'profit: row.profit' in script
    assert 'profit_rate: row.profit_rate' in script
