(function () {
  'use strict';
  const $ = (selector, root = document) => root.querySelector(selector);
  const T = window.TmallUI;
  const refs = {
    kpis: {}, kpiNotes: {}, filters: {},
  };
  const state = {
    data: null,
    rows: [],
    filters: { tier: '', action: '', search: '', observation: '' },
    fields: [],
  };

  const money = (value, digits = 0) => {
    if (value == null) return '--';
    const num = Number(value);
    if (!Number.isFinite(num)) return '--';
    return `¥${num.toLocaleString('zh-CN', { minimumFractionDigits: digits, maximumFractionDigits: digits })}`;
  };
  const percent = (value, digits = 1) => {
    if (value == null) return '--';
    const num = Number(value);
    return Number.isFinite(num) ? `${(num * 100).toFixed(digits)}%` : '--';
  };
  const number = (value, digits = 1) => {
    if (value == null) return '--';
    const num = Number(value);
    return Number.isFinite(num) ? num.toLocaleString('zh-CN', { maximumFractionDigits: digits }) : '--';
  };
  const roiText = (value) => {
    if (value == null) return '--';
    const num = Number(value);
    if (!Number.isFinite(num)) return '--';
    return num >= 100 ? '100+' : num.toFixed(2);
  };
  const TIER_TONE = { S: 'success', A: 'brand', B: 'warning', C: 'danger' };

  const FIELD_STORAGE_KEY = 'tmall.new-product-analysis.columns.v3';
  const COLUMN_DEFS = [
    { key: 'title', label: '商品', width: 320 },
    { key: 'days_online', label: '在线天数', width: 110, numeric: true, render: (value, row) => `${value} 天${row.data_sufficient ? '' : '（样本不足）'}` },
    { key: 'net_sales', label: '净销售', width: 120, numeric: true, render: (value) => money(value, 2) },
    { key: 'net_per_day', label: '日均净销', width: 110, numeric: true, render: (value) => money(value) },
    { key: 'growth_rate', label: '增长趋势', width: 120, numeric: true, render: (value, row) => growthCell(value, row) },
    { key: 'entry_growth_rate', label: '入池增长', width: 110, numeric: true, render: (value, row) => entryGrowthCell(value, row) },
    { key: 'trend', label: '趋势曲线', width: 150, render: (_value, row) => trendCell(row) },
    { key: 'uv_per_day', label: '访客/日', width: 100, numeric: true, render: (value) => number(value) },
    { key: 'conversion_rate', label: '转化率', width: 100, numeric: true, render: (value) => percent(value, 2) },
    { key: 'cart_rate', label: '加购率', width: 100, numeric: true, render: (value) => percent(value) },
    { key: 'ad_spend', label: '推广花费', width: 110, numeric: true, render: (value) => money(value) },
    { key: 'roi', label: 'ROI', width: 90, numeric: true, render: roiText },
    { key: 'expense_ratio', label: '费比', width: 90, numeric: true, render: (value) => percent(value) },
    { key: 'refund_rate', label: '退款率', width: 100, numeric: true, render: (value) => percent(value) },
    { key: 'score', label: '潜力分', width: 100, numeric: true, render: (value) => number(value, 1) },
    { key: 'tier', label: '分层', width: 90, render: (value) => T.badge(value, TIER_TONE[value] || 'info') },
    { key: 'action_label', label: '推广动作', width: 120 },
    { key: 'promotion_budget', label: '建议日预算', width: 130, numeric: true, render: (_value, row) => (row.data_status === 'pending' ? '待数据' : (row.promotion?.daily_budget ? money(row.promotion.daily_budget) : '不投')) },
    { key: 'promotion_target', label: '目标 ROI', width: 110, numeric: true, render: (_value, row) => roiText(row.promotion?.target_roi) },
  ];
  const OPTION_FIELDS = [{ key: 'thumbnail', label: '主图' }];
  const FIELD_LABELS = Object.fromEntries([...COLUMN_DEFS, ...OPTION_FIELDS].map((field) => [field.key, field.label]));
  const DEFAULT_FIELDS = ['title', 'thumbnail', ...COLUMN_DEFS.filter((field) => field.key !== 'title').map((field) => field.key)];
  const TREND_STORAGE_KEY = 'tmall.new-product-analysis.trend-fields.v1';
  const TREND_MODE_KEY = 'tmall.new-product-analysis.trend-mode.v1';
  const CHART_MODE_KEY = 'tmall.new-product-analysis.chart-mode.v1';
  const SORT_MODE_KEY = 'tmall.new-product-analysis.sort-mode.v1';
  const DEFAULT_TREND_FIELDS = ['net_sales', 'payment_qty'];
  const TREND_FIELDS = [
    { key: 'net_sales', label: '净销售', axis: 0, format: 'money' },
    { key: 'payment_qty', label: '件数', axis: 1, format: 'int' },
    { key: 'ipv', label: '访客数', axis: 1, format: 'int' },
    { key: 'ad_spend', label: '推广花费', axis: 0, format: 'money' },
    { key: 'conversion_rate', label: '转化率', axis: 2, format: 'percent' },
    { key: 'cart_rate', label: '加购率', axis: 2, format: 'percent' },
    { key: 'refund_rate', label: '退款率', axis: 2, format: 'percent' },
    { key: 'roi', label: 'ROI', axis: 1, format: 'ratio' },
  ];

  const FIELD_GROUPS = [
    { label: '基础信息', keys: ['title', 'thumbnail', 'days_online'] },
    { label: '成交与增长', keys: ['net_sales', 'net_per_day', 'growth_rate', 'entry_growth_rate', 'trend', 'uv_per_day', 'conversion_rate', 'cart_rate'] },
    { label: '投放与风险', keys: ['ad_spend', 'roi', 'expense_ratio', 'refund_rate'] },
    { label: '分层与推广', keys: ['score', 'tier', 'action_label', 'promotion_budget', 'promotion_target'] },
  ];

  function normalizeFields(value) {
    const valid = new Set(['title', 'thumbnail', ...COLUMN_DEFS.map((field) => field.key)]);
    const list = Array.isArray(value) ? value : [];
    const rest = [];
    list.forEach((key) => {
      if (key !== 'title' && valid.has(key) && !rest.includes(key)) rest.push(key);
    });
    return ['title', ...rest];
  }

  function readFields() {
    try {
      const saved = localStorage.getItem(FIELD_STORAGE_KEY);
      return saved === null ? [...DEFAULT_FIELDS] : normalizeFields(JSON.parse(saved));
    } catch (_) {
      return [...DEFAULT_FIELDS];
    }
  }

  state.fields = readFields();
  state.trendMode = readTrendMode();
  state.sortMode = readSortMode();

  function setStatus(message) {
    if (refs.status) refs.status.textContent = message;
  }

  function linkButton(href, label, iconName) {
    const link = T.create('a', 'ui-button');
    link.href = href;
    link.append(T.icon(iconName), document.createTextNode(label));
    return link;
  }

  function option(value, label) {
    const node = T.create('option', '', label);
    node.value = value;
    return node;
  }

  function buildShell() {
    const headerActions = T.create('div', 'demo-page__actions');
    const scoreButton = T.button({ label: '评分口径', icon: 'circle-help', variant: 'primary' });
    headerActions.append(linkButton('/products', '商品运营', 'package'), linkButton('/new-products', '新品推广', 'sparkles'), scoreButton);
    const header = T.pageHeader({
      title: '新品分析',
      description: '最近 30 天上架的商品：先判断值不值得投，再按分层给预算和考核线。',
      actions: headerActions,
    });
    $('[data-npa-header]')?.replaceWith(header);

    const refreshTop = T.button({ label: '刷新', icon: 'refresh-cw', variant: 'ghost' });
    const context = T.contextBar({
      label: '当前口径',
      value: '正在读取最近 30 天上架商品…',
      meta: '上架时间取千牛在售快照；经营事实按每个商品自己的上架日起算。',
      actions: refreshTop,
    });
    refs.scope = context.querySelector('.ui-context-bar__value');
    refs.note = context.querySelector('.ui-context-bar__meta');
    $('[data-npa-context]')?.replaceWith(context);

    const kpiDefs = [
      ['最近 30 天上架', 'new_count', '个在售新品', 'package-plus'],
      ['潜力款（S + A）', 'potential_count', '占新品 --', 'target'],
      ['新品净销售', 'net_sales', '占全店 --', 'trending-up'],
      ['新品推广花费', 'ad_spend', 'ROI -- · 费比 --', 'wallet-cards'],
      ['中位转化率', 'median_conversion_rate', '中位加购率 --', 'mouse-pointer-click'],
      ['退货风险款', 'refund_risk', '退款率 > 35%，禁止放量', 'rotate-ccw'],
    ];
    const cards = kpiDefs.map(([label, key, meta, iconName]) => {
      const card = T.metricCard({ label, value: '--', meta, icon: iconName });
      const valueNode = card.querySelector('.ui-metric-card__value');
      if (valueNode) valueNode.dataset.npaKpi = key;
      const metaNode = card.querySelector('.ui-metric-card__meta');
      if (metaNode) metaNode.dataset.npaKpiNote = key;
      refs.kpis[key] = valueNode;
      refs.kpiNotes[key] = metaNode;
      return card;
    });
    $('[data-npa-kpis]')?.replaceWith(T.metricGrid(cards));

    const tierTotal = T.badge('--', 'info');
    refs.tierTotal = tierTotal;
    const tierPanel = T.panel({ title: '分层结果', hint: '按潜力分与硬门槛分层；上架不足 7 天会强制进入 B 观察。', tools: tierTotal });
    refs.tierHint = tierPanel.querySelector('.ui-panel__hint');
    const tierGrid = T.create('div', 'ui-metric-grid');
    tierPanel.querySelector('.ui-panel__body').append(tierGrid);
    refs.tierCards = tierGrid;
    $('[data-npa-tier-panel]')?.replaceWith(tierPanel);

    const listCount = T.badge('--', 'info');
    refs.listCount = listCount;
    const columnsButton = T.button({ label: '列设置', icon: 'settings-2', variant: 'ghost' });
    const listTools = T.create('div');
    listTools.style.display = 'flex';
    listTools.style.gap = 'var(--space-2)';
    listTools.append(listCount, columnsButton);
    const listPanel = T.panel({
      title: '新品潜力榜',
      hint: '按潜力分排序；「增长趋势」看近期，「入池增长」看上架以来前后半段；观察天数可筛选。「趋势曲线」默认累计，蓝线=净销售、棕线=件数，可切日度/累计，点击看大图。',
      tools: listTools,
    });
    const listBody = listPanel.querySelector('.ui-panel__body');
    const filterMain = T.create('div', 'ui-filter-toolbar__main');
    const search = T.create('input', 'input');
    search.type = 'search';
    search.placeholder = '搜索商品 ID / 标题';
    search.setAttribute('aria-label', '搜索新品');
    search.autocomplete = 'off';
    const tierSelect = T.create('select', 'select');
    tierSelect.setAttribute('aria-label', '筛选分层');
    tierSelect.append(option('', '全部分层'), option('S', 'S 潜力爆款'), option('A', 'A 重点培育'), option('B', 'B 观察中'), option('C', 'C 暂缓'));
    const observationSelect = T.create('select', 'select');
    observationSelect.setAttribute('aria-label', '筛选观察天数');
    [['', '全部观察天数'], ['0-7', '0-7 天'], ['8-14', '8-14 天'], ['15-30', '15-30 天'], ['30+', '30 天+']]
      .forEach(([value, label]) => observationSelect.append(option(value, label)));
    observationSelect.addEventListener('change', (event) => {
      state.filters.observation = event.target.value || '';
      renderTable();
    });
    const sortSelect = T.create('select', 'select');
    sortSelect.setAttribute('aria-label', '排序方式');
    [['observation', '排序：观察天数'], ['score', '排序：潜力分']]
      .forEach(([value, label]) => sortSelect.append(option(value, label)));
    sortSelect.value = state.sortMode;
    sortSelect.addEventListener('change', (event) => {
      state.sortMode = event.target.value === 'score' ? 'score' : 'observation';
      try { localStorage.setItem(SORT_MODE_KEY, state.sortMode); } catch (_) { /* ignore */ }
      renderTable();
    });
    const actionSelect = T.create('select', 'select');
    actionSelect.setAttribute('aria-label', '筛选推广动作');
    [['', '全部动作'], ['scale', '放量'], ['cultivate', '稳投培育'], ['optimize', '优化承接'],
      ['watch', '观察/补数据'], ['fix_refund', '先治退货'], ['stop', '停投止损'], ['fix', '先修内功']]
      .forEach(([value, label]) => actionSelect.append(option(value, label)));
    const resetButton = T.button({ label: '重置', icon: 'rotate-ccw', variant: 'ghost' });
    filterMain.append(search, observationSelect, sortSelect, tierSelect, actionSelect, resetButton);
    const modeWrap = T.create('div');
    modeWrap.style.display = 'flex';
    modeWrap.style.alignItems = 'center';
    modeWrap.style.gap = '6px';
    const modeLabel = T.create('span', 'panel__hint', '曲线');
    const dailyMode = T.button({ label: '日度', variant: 'ghost' });
    const cumulativeMode = T.button({ label: '累计', variant: 'ghost' });
    modeWrap.append(modeLabel, dailyMode, cumulativeMode);
    const syncModeButtons = () => {
      [[dailyMode, 'daily'], [cumulativeMode, 'cumulative']].forEach(([button, mode]) => {
        const active = state.trendMode === mode;
        button.classList.toggle('ui-button--primary', active);
        button.classList.toggle('ui-button--ghost', !active);
        button.setAttribute('aria-pressed', String(active));
      });
    };
    const setMode = (mode) => {
      state.trendMode = mode;
      try { localStorage.setItem(TREND_MODE_KEY, mode); } catch (_) { /* ignore */ }
      syncModeButtons();
      renderTable();
    };
    dailyMode.addEventListener('click', () => setMode('daily'));
    cumulativeMode.addEventListener('click', () => setMode('cumulative'));
    syncModeButtons();
    const tableHost = T.create('div');
    const groupSummary = T.create('p', 'ui-panel__hint');
    groupSummary.hidden = true;
    listBody.append(T.filterToolbar(filterMain, modeWrap), groupSummary, tableHost);
    refs.groupSummary = groupSummary;
    refs.search = search; refs.observationSelect = observationSelect; refs.sortSelect = sortSelect; refs.tierSelect = tierSelect; refs.actionSelect = actionSelect;
    refs.reset = resetButton; refs.tableHost = tableHost;
    tableHost.addEventListener('click', (event) => {
      const canvas = event.target.closest('canvas[data-npa-trend]');
      if (canvas) openTrend(canvas.dataset.npaTrend);
    });
    tableHost.addEventListener('keydown', (event) => {
      if ((event.key === 'Enter' || event.key === ' ') && event.target.matches('canvas[data-npa-trend]')) {
        event.preventDefault();
        openTrend(event.target.dataset.npaTrend);
      }
    });
    refs.columnsButton = columnsButton;
    $('[data-npa-list-panel]')?.replaceWith(listPanel);
    bindFieldSettings(columnsButton);

    const standardPanel = T.panel({
      title: '分层推广标准',
      hint: '预算是日均净销的比例（不是拍脑袋定额）；ROI 目标是盈亏平衡 ROI 的倍数，随商品毛利率浮动。',
    });
    const standardHost = T.create('div');
    standardPanel.querySelector('.ui-panel__body').append(standardHost);
    refs.standardHost = standardHost;
    $('[data-npa-standard-panel]')?.replaceWith(standardPanel);

    const scorePanel = T.panel({
      title: '潜力分怎么算',
      hint: '六项加权到 100 分；锚点是「达到即满分」，超出不额外加分，避免大爆款把榜单拉爆。',
    });
    const scoreHost = T.create('div');
    scorePanel.querySelector('.ui-panel__body').append(scoreHost);
    scorePanel.dataset.npaScoreSection = '';
    refs.scoreHost = scoreHost;
    $('[data-npa-score-panel]')?.replaceWith(scorePanel);

    const status = T.create('span', '', '正在加载新品分析…');
    status.setAttribute('role', 'status');
    status.setAttribute('aria-live', 'polite');
    refs.status = status;
    const refreshBottom = T.button({ label: '刷新', icon: 'refresh-cw', variant: 'ghost' });
    const exportButton = T.button({ label: '导出当前筛选', icon: 'download', variant: 'primary' });
    const actions = T.create('div', 'ui-sticky-action-bar__actions');
    actions.append(refreshBottom, exportButton);
    $('[data-npa-sticky]')?.replaceWith(T.stickyActionBar({ content: status, actions }));

    refs.refreshButtons = [refreshTop, refreshBottom];
    refs.exportButton = exportButton;
    refs.scoreButton = scoreButton;

    refs.refreshButtons.forEach((button) => button.addEventListener('click', load));
    exportButton.addEventListener('click', exportCsv);
    search.addEventListener('input', (event) => {
      state.filters.search = String(event.target.value || '').trim().toLowerCase();
      renderTable();
    });
    tierSelect.addEventListener('change', (event) => {
      state.filters.tier = event.target.value || '';
      renderTable();
    });
    actionSelect.addEventListener('change', (event) => {
      state.filters.action = event.target.value || '';
      renderTable();
    });
    resetButton.addEventListener('click', () => {
      state.filters = { tier: '', action: '', search: '', observation: '' };
      search.value = '';
      observationSelect.value = '';
      tierSelect.value = '';
      actionSelect.value = '';
      renderTable();
    });
    scoreButton.addEventListener('click', () => {
      $('[data-npa-score-section]')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    });
  }

  async function load() {
    setStatus('正在加载新品分析…');
    if (refs.tableHost) refs.tableHost.replaceChildren(T.create('p', 'ui-panel__hint', '加载中…'));
    try {
      const response = await window.DemoApi.domainRequest('/api/products/new-analysis?' + new URLSearchParams({ days: '30', limit: '500' }));
      state.data = response.data || null;
      state.rows = Array.isArray(state.data?.items) ? state.data.items : [];
      renderAll();
      const summary = state.data?.summary || {};
      setStatus(`已加载 ${summary.new_count ?? 0} 个新品，其中潜力款 ${summary.potential_count ?? 0} 个。`);
    } catch (error) {
      setStatus(`新品分析加载失败：${error.message || '未知错误'}`);
      if (refs.tableHost) refs.tableHost.replaceChildren(T.create('p', 'ui-panel__hint', `加载失败：${error.message || '未知错误'}`));
    }
    window.lucide?.createIcons?.();
  }

  function renderAll() {
    renderScope();
    renderKpis();
    renderTiers();
    renderTable();
    renderStandards();
    renderScoreModel();
  }

  function renderScope() {
    const data = state.data || {};
    const windowInfo = data.window || {};
    if (refs.scope) {
      refs.scope.textContent = `最近 ${windowInfo.days || 30} 天：${windowInfo.start || '--'} ~ ${windowInfo.end || '--'}（上架日期）；经营数据截至 ${data.source?.daily_end || '未采集'}`;
    }
    if (refs.note) {
      const summary = data.summary || {};
      const scopeInfo = data.scope || {};
      const parts = [
        `品类：${scopeInfo.label || '标品袜子'} · ${scopeInfo.rule || '袜子类目'}。`,
        `上架时间取千牛在售快照 ${data.source?.snapshot_date || '--'}；经营数据截至 ${data.source?.daily_end || '--'}。`,
        `共 ${summary.new_count ?? 0} 个在售新品，${summary.spend_coverage ?? 0} 个已有推广花费；未投放商品按中性 50 分处理。`,
      ];
      if (Array.isArray(data.limitations) && data.limitations.length) parts.push(data.limitations.join('；'));
      refs.note.textContent = parts.join(' ');
    }
  }

  function renderKpis() {
    const summary = state.data?.summary || {};
    const refundRisk = state.rows.filter((row) => row.refund_rate != null && row.refund_rate > 0.35).length;
    const values = {
      new_count: number(summary.new_count, 0),
      potential_count: number(summary.potential_count, 0),
      net_sales: money(summary.net_sales),
      ad_spend: money(summary.ad_spend),
      median_conversion_rate: percent(summary.median_conversion_rate, 2),
      refund_risk: number(refundRisk, 0),
    };
    Object.entries(values).forEach(([key, value]) => {
      if (refs.kpis[key]) refs.kpis[key].textContent = value;
    });
    const notes = {
      new_count: `${number(summary.active_count, 0)} 个已出单`,
      potential_count: `占新品 ${summary.new_count ? percent(summary.potential_count / summary.new_count) : '--'}`,
      net_sales: summary.net_share != null ? `占全店 ${percent(summary.net_share)}` : '全店净销售缺失',
      ad_spend: `ROI ${roiText(summary.roi)} · 费比 ${percent(summary.expense_ratio)}`,
      median_conversion_rate: `中位加购率 ${percent(summary.median_cart_rate)}`,
      refund_risk: '退款率 > 35%，禁止放量',
    };
    Object.entries(notes).forEach(([key, value]) => {
      if (refs.kpiNotes[key]) refs.kpiNotes[key].textContent = value;
    });
  }

  function renderTiers() {
    if (!refs.tierCards) return;
    refs.tierCards.replaceChildren();
    const tiers = state.data?.tiers || [];
    const model = state.data?.score_model || {};
    if (refs.tierTotal) refs.tierTotal.textContent = `${state.data?.summary?.new_count ?? 0} 个新品`;
    if (refs.tierHint) {
      const weights = model.weights || {};
      refs.tierHint.textContent = `潜力分 = 增长动能 ${percent(weights.growth, 0)} + 转化效率 ${percent(weights.conversion, 0)} + 加购意愿 ${percent(weights.cart, 0)} + 投放效率 ${percent(weights.efficiency, 0)} + 成交规模 ${percent(weights.scale, 0)} + 流量获取 ${percent(weights.traffic, 0)}；S 要求增长 ≥ 15%，A 要求增长不为负；上架不足 ${model.min_observation_days || 7} 天强制进入 B 观察，退款率 > ${percent(model.refund_cap ?? 0.35, 0)} 不允许进入 S/A。`;
    }
    tiers.forEach((tier) => {
      const card = T.metricCard({
        label: String(tier.label || tier.key).replace(/^[SABC]\s*/, ''),
        value: number(tier.count, 0),
        meta: `净销售 ${money(tier.net_sales)} · 占 ${percent(tier.share)}`,
      });
      const labelNode = card.querySelector('.ui-metric-card__label');
      if (labelNode) labelNode.prepend(T.badge(tier.key, TIER_TONE[tier.key] || 'info'));
      const standard = tier.standard || {};
      const detail = T.create('p', 'ui-panel__hint', standard.budget_ratio
        ? `日预算 = 日均净销 × ${percent(standard.budget_ratio, 0)}（${money(standard.budget_floor)} ~ ${money(standard.budget_cap)}）· 目标 ROI = 平衡点 × ${standard.roi_multiple}`
        : '不投付费，先修内功');
      card.append(T.create('p', 'ui-panel__hint', tier.rule), detail);
      refs.tierCards.append(card);
    });
  }


  function renderTableInto(host, options, widths = null) {
    if (!host) return null;
    const wrap = T.table({ ...options, tableClass: widths ? 'npa-table' : '' });
    const table = wrap.querySelector('table');
    if (table && Array.isArray(widths) && widths.length) {
      const total = widths.reduce((sum, width) => sum + Number(width || 0), 0);
      table.style.width = `${total}px`;
      const colgroup = document.createElement('colgroup');
      widths.forEach((width) => {
        const col = document.createElement('col');
        col.style.width = `${Number(width || 0)}px`;
        colgroup.append(col);
      });
      table.prepend(colgroup);
      table.querySelectorAll('thead th').forEach((cell, index) => {
        if (widths[index]) cell.style.width = `${widths[index]}px`;
      });
    }
    host.replaceChildren(wrap);
    return wrap;
  }

  function growthCell(value, row) {
    const basis = row.growth_basis;
    const label = basis === 'wow_7d' ? '近7日净销售环比'
      : basis === 'half_window' ? '上架以来前后半段日均净销售'
        : basis === 'from_zero' ? '从0起量'
          : '增长数据不足';
    const span = T.create('span', '', value == null ? '--' : `${value >= 0 ? '+' : ''}${(value * 100).toFixed(0)}%`);
    const recent = Number(row.growth_recent);
    const prior = Number(row.growth_prior);
    let detail = label;
    if (Number.isFinite(recent)) {
      if (basis === 'wow_7d') detail += `：近7日 ${money(recent)} vs 前7日 ${money(prior)}`;
      else if (basis === 'half_window') detail += `：前半段日均 ${money(prior)} → 后半段日均 ${money(recent)}`;
      else if (basis === 'from_zero') detail += `：后半段日均 ${money(recent)}（前半段为 0）`;
    }
    span.title = detail;
    span.dataset.tone = value == null ? 'muted' : value >= 0.15 ? 'success' : value >= 0 ? 'warning' : 'danger';
    return span;
  }

  function readTrendMode() {
    try {
      const saved = localStorage.getItem(TREND_MODE_KEY);
      return saved === 'daily' ? 'daily' : 'cumulative';
    } catch (_) {
      return 'cumulative';
    }
  }

  function readSortMode() {
    try {
      return localStorage.getItem(SORT_MODE_KEY) === 'score' ? 'score' : 'observation';
    } catch (_) {
      return 'observation';
    }
  }

  function readChartMode() {
    try {
      const saved = localStorage.getItem(CHART_MODE_KEY);
      return saved === 'daily' ? 'daily' : 'cumulative';
    } catch (_) {
      return 'cumulative';
    }
  }

  function cumulativeValues(values) {
    let total = 0;
    return values.map((value) => {
      if (value == null) return null;
      total += Number(value) || 0;
      return Math.round(total * 100) / 100;
    });
  }

  function readTrendFields() {
    try {
      const saved = localStorage.getItem(TREND_STORAGE_KEY);
      const list = saved === null ? DEFAULT_TREND_FIELDS : JSON.parse(saved);
      const valid = new Set(TREND_FIELDS.map((field) => field.key));
      const result = (Array.isArray(list) ? list : []).filter((key) => valid.has(key));
      return result.length ? result : [...DEFAULT_TREND_FIELDS];
    } catch (_) {
      return [...DEFAULT_TREND_FIELDS];
    }
  }

  function formatTrendValue(field, value) {
    if (value == null) return '--';
    const num = Number(value);
    if (!Number.isFinite(num)) return '--';
    if (field.format === 'money') return `¥${num.toLocaleString('zh-CN', { maximumFractionDigits: 0 })}`;
    if (field.format === 'percent') return `${(num * 100).toFixed(2)}%`;
    if (field.format === 'ratio') return num.toFixed(2);
    return num.toLocaleString('zh-CN');
  }

  function drawTrendSpark(canvas, net, qty) {
    const width = 132;
    const height = 36;
    const dpr = window.devicePixelRatio || 1;
    canvas.width = width * dpr;
    canvas.height = height * dpr;
    canvas.style.width = `${width}px`;
    canvas.style.height = `${height}px`;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    ctx.scale(dpr, dpr);
    ctx.clearRect(0, 0, width, height);
    const token = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
    const draw = (values, color) => {
      const numeric = values.filter((value) => value != null).map((value) => Number(value) || 0);
      if (!numeric.length) return;
      const max = Math.max(...numeric, 1);
      const padX = 3;
      const padY = 4;
      ctx.beginPath();
      let started = false;
      values.forEach((value, index) => {
        // 缺采日为 null：断开路径，不把缺测连成一条线。
        if (value == null) {
          started = false;
          return;
        }
        const x = padX + (index * (width - padX * 2)) / Math.max(1, values.length - 1);
        const y = height - padY - ((Number(value) || 0) / max) * (height - padY * 2);
        if (!started) { ctx.moveTo(x, y); started = true; } else { ctx.lineTo(x, y); }
      });
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.6;
      ctx.lineJoin = 'round';
      ctx.stroke();
    };
    draw(net, token('--brand'));
    draw(qty, token('--warning-text'));
  }

  function entryGrowthCell(value, row) {
    const basis = row.entry_growth_basis;
    const label = basis === 'half_window' ? '上架以来前后半段日均净销售'
      : basis === 'from_zero' ? '上架以来从0起量'
        : '上架以来数据不足';
    const span = T.create('span', '', value == null ? '--' : `${value >= 0 ? '+' : ''}${(value * 100).toFixed(0)}%`);
    const recent = Number(row.entry_growth_recent);
    const prior = Number(row.entry_growth_prior);
    let detail = label;
    if (basis === 'half_window' && Number.isFinite(recent) && Number.isFinite(prior)) {
      detail += `：前半段日均 ${money(prior)} → 后半段日均 ${money(recent)}`;
    } else if (basis === 'from_zero' && Number.isFinite(recent)) {
      detail += `：后半段日均 ${money(recent)}（前半段为 0）`;
    }
    span.title = detail;
    span.dataset.tone = value == null ? 'muted' : value >= 0.15 ? 'success' : value >= 0 ? 'warning' : 'danger';
    return span;
  }

  function trendCell(row) {
    const trend = row.trend || {};
    const net = Array.isArray(trend.net_sales) ? trend.net_sales : [];
    const qty = Array.isArray(trend.payment_qty) ? trend.payment_qty : [];
    if (!net.some((value) => value != null) && !qty.some((value) => value != null)) return '--';
    const cumulative = state.trendMode === 'cumulative';
    const netValues = cumulative ? cumulativeValues(net) : net;
    const qtyValues = cumulative ? cumulativeValues(qty) : qty;
    const sum = (values) => values.reduce((total, value) => total + (value == null ? 0 : Number(value) || 0), 0);
    const last = (values) => {
      for (let index = values.length - 1; index >= 0; index -= 1) {
        if (values[index] != null) return Number(values[index]) || 0;
      }
      return 0;
    };
    const totalNet = cumulative ? last(netValues) : sum(net);
    const totalQty = cumulative ? last(qtyValues) : sum(qty);
    const modeLabel = cumulative ? '累计' : '日度';
    const canvas = T.create('canvas', 'npa-trend');
    canvas.dataset.npaTrend = row.product_id;
    canvas.tabIndex = 0;
    canvas.setAttribute('role', 'button');
    canvas.setAttribute('aria-label', `${row.title || row.product_id} 最近14天${modeLabel}净销售 ¥${Math.round(totalNet)}、件数 ${totalQty}，点击查看大图`);
    canvas.title = `${modeLabel}净销售 ¥${Math.round(totalNet)} · ${modeLabel}件数 ${totalQty}（点击看大图）`;
    requestAnimationFrame(() => drawTrendSpark(canvas, netValues, qtyValues));
    return canvas;
  }

  function ensureTrendModal() {
    if (refs.trendModal) return refs.trendModal;
    const body = T.create('div');
    const meta = T.create('p', 'ui-panel__hint', '正在加载…');
    const modeHost = T.create('div');
    modeHost.style.display = 'flex';
    modeHost.style.alignItems = 'center';
    modeHost.style.gap = '6px';
    modeHost.style.margin = 'var(--space-3) 0 0';
    const modeLabel = T.create('span', 'panel__hint', '口径');
    const dailyMode = T.button({ label: '日度', variant: 'ghost' });
    const cumulativeMode = T.button({ label: '累计', variant: 'ghost' });
    modeHost.append(modeLabel, dailyMode, cumulativeMode);
    const note = T.create('p', 'ui-panel__hint', '');
    const fieldsHost = T.create('div');
    fieldsHost.style.display = 'flex';
    fieldsHost.style.flexWrap = 'wrap';
    fieldsHost.style.gap = 'var(--space-3)';
    fieldsHost.style.margin = 'var(--space-2) 0 var(--space-3)';
    const chartHost = T.create('div');
    chartHost.style.width = '100%';
    chartHost.style.height = '360px';
    chartHost.dataset.npaTrendChart = '';
    body.append(meta, modeHost, note, fieldsHost, chartHost);
    const close = T.button({ label: '关闭', variant: 'secondary' });
    const modal = T.modal({
      title: '商品趋势',
      description: '左轴金额 / 右轴件数、访客与 ROI / 次右轴比率；勾选字段可自定义曲线。',
      body,
      footer: [close],
      size: 'lg',
      onClose: () => {
        if (refs.trendChart) {
          refs.trendChart.dispose();
          refs.trendChart = null;
        }
      },
    });
    modal.node.dataset.modalKind = 'new-product-analysis-trend';
    close.addEventListener('click', () => modal.close());
    const setChartMode = (mode) => {
      refs.trendMode = mode;
      try { localStorage.setItem(CHART_MODE_KEY, mode); } catch (_) { /* ignore */ }
      syncChartModeButtons();
      renderTrendChart(refs.trendData);
    };
    dailyMode.addEventListener('click', () => setChartMode('daily'));
    cumulativeMode.addEventListener('click', () => setChartMode('cumulative'));
    refs.trendModal = modal;
    refs.trendMeta = meta;
    refs.trendNote = note;
    refs.trendFieldsHost = fieldsHost;
    refs.trendChartHost = chartHost;
    refs.trendModeButtons = { daily: dailyMode, cumulative: cumulativeMode };
    return modal;
  }

  function syncChartModeButtons() {
    const buttons = refs.trendModeButtons;
    if (!buttons) return;
    const mode = refs.trendMode || 'cumulative';
    [[buttons.daily, 'daily'], [buttons.cumulative, 'cumulative']].forEach(([button, value]) => {
      const active = mode === value;
      button.classList.toggle('ui-button--primary', active);
      button.classList.toggle('ui-button--ghost', !active);
      button.setAttribute('aria-pressed', String(active));
    });
    if (refs.trendNote) {
      const missing = refs.trendData?.missing_days || 0;
      const gap = missing ? `；缺采 ${missing} 天，曲线在该日断开` : '';
      refs.trendNote.textContent = (mode === 'cumulative'
        ? '累计口径：金额 / 件数 / 访客累加；转化率、加购率、退款率按累计分子分母重算；ROI = 累计成交 ÷ 累计花费。虚线 = 日均净销售。'
        : '日度口径：按自然日展示，波峰波谷更敏感；判断起量建议切「累计」。') + gap;
    }
  }

  function trendFieldValues(rows, field, mode) {
    if (mode !== 'cumulative') {
      return rows.map((row) => (row.missing ? null : row[field.key]));
    }
    const sums = {};
    ['net_sales', 'payment_qty', 'ipv', 'cart_users', 'ad_spend', 'payment_amount', 'refund_amount'].forEach((key) => {
      let total = 0;
      sums[key] = rows.map((row) => {
        if (row.missing) return null;
        total += Number(row[key]) || 0;
        return total;
      });
    });
    const known = (index) => !rows[index]?.missing;
    switch (field.key) {
      case 'net_sales': return sums.net_sales;
      case 'payment_qty': return sums.payment_qty;
      case 'ipv': return sums.ipv;
      case 'ad_spend': return sums.ad_spend;
      case 'conversion_rate': return sums.payment_qty.map((value, index) => (known(index) && sums.ipv[index] > 0 ? value / sums.ipv[index] : null));
      case 'cart_rate': return sums.cart_users.map((value, index) => (known(index) && sums.ipv[index] > 0 ? value / sums.ipv[index] : null));
      case 'refund_rate': return sums.refund_amount.map((value, index) => (known(index) && sums.payment_amount[index] > 0 ? value / sums.payment_amount[index] : null));
      case 'roi': return sums.payment_amount.map((value, index) => (known(index) && sums.ad_spend[index] > 0 ? value / sums.ad_spend[index] : null));
      default: return rows.map((row) => (row.missing ? null : row[field.key]));
    }
  }

  function renderTrendFields() {
    if (!refs.trendFieldsHost) return;
    refs.trendFieldsHost.replaceChildren();
    const selected = readTrendFields();
    TREND_FIELDS.forEach((field) => {
      const label = T.create('label');
      label.style.display = 'inline-flex';
      label.style.alignItems = 'center';
      label.style.gap = '4px';
      const input = T.create('input');
      input.type = 'checkbox';
      input.dataset.npaTrendField = field.key;
      input.checked = selected.includes(field.key);
      input.addEventListener('change', () => {
        const checked = Array.from(refs.trendFieldsHost.querySelectorAll('input[data-npa-trend-field]:checked'))
          .map((node) => node.dataset.npaTrendField);
        if (!checked.length) {
          input.checked = true;
          return;
        }
        try { localStorage.setItem(TREND_STORAGE_KEY, JSON.stringify(checked)); } catch (_) { /* ignore */ }
        renderTrendChart(refs.trendData);
      });
      label.append(input, document.createTextNode(field.label));
      refs.trendFieldsHost.append(label);
    });
  }

  function renderTrendChart(data) {
    if (!data || !Array.isArray(data.series) || !data.series.length) {
      if (refs.trendMeta) refs.trendMeta.textContent = '窗口内没有逐日数据';
      return;
    }
    if (!window.echarts || !refs.trendChartHost) {
      if (refs.trendMeta) refs.trendMeta.textContent = '图表库未加载，无法绘制曲线';
      return;
    }
    const selected = readTrendFields();
    const fields = TREND_FIELDS.filter((field) => selected.includes(field.key));
    if (!fields.length) return;
    const mode = refs.trendMode || 'cumulative';
    if (!refs.trendChart) refs.trendChart = window.echarts.init(refs.trendChartHost);
    const token = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim() || undefined;
    const usedAxes = new Set(fields.map((field) => field.axis));
    const palette = [token('--brand'), token('--warning-text'), token('--danger-text'), token('--success-text'), token('--text-secondary')];
    const dates = data.series.map((row) => String(row.date).slice(5));
    const series = fields.map((field) => ({
      name: field.label,
      type: 'line',
      smooth: true,
      showSymbol: false,
      connectNulls: false,
      yAxisIndex: field.axis,
      data: trendFieldValues(data.series, field, mode),
      lineStyle: { width: 2 },
      tooltip: { valueFormatter: (value) => formatTrendValue(field, value) },
    }));
    let color = fields.map((_field, index) => palette[index % palette.length]);
    if (mode === 'cumulative' && fields.some((field) => field.key === 'net_sales')) {
      const netField = { key: 'net_sales', label: '净销售', axis: 0, format: 'money' };
      const netCumulative = trendFieldValues(data.series, netField, 'cumulative');
      series.push({
        name: '日均净销售',
        type: 'line',
        smooth: false,
        showSymbol: false,
        connectNulls: false,
        yAxisIndex: 0,
        data: netCumulative.map((value, index) => value / (index + 1)),
        lineStyle: { width: 1.5, type: 'dashed' },
        itemStyle: { opacity: 0.7 },
        tooltip: { valueFormatter: (value) => formatTrendValue(netField, value) },
      });
      color = [...color, token('--text-secondary')];
      usedAxes.add(0);
    }
    const option = {
      color,
      tooltip: { trigger: 'axis', axisPointer: { type: 'cross' } },
      legend: { top: 0, type: 'scroll' },
      grid: { left: 60, right: usedAxes.has(2) ? 76 : 60, top: 48, bottom: 28 },
      xAxis: { type: 'category', data: dates, boundaryGap: false, axisLabel: { hideOverlap: true } },
      yAxis: [
        { type: 'value', name: '金额', show: usedAxes.has(0), axisLabel: { formatter: (value) => `¥${value}` } },
        { type: 'value', name: '件数/访客/ROI', show: usedAxes.has(1), axisLabel: { formatter: (value) => value } },
        {
          type: 'value', name: '比率', show: usedAxes.has(2), position: 'right',
          offset: usedAxes.has(1) ? 48 : 0,
          axisLabel: { formatter: (value) => `${(Number(value) * 100).toFixed(0)}%` },
          splitLine: { show: false },
        },
      ],
      series,
    };
    refs.trendChart.setOption(option, true);
    requestAnimationFrame(() => refs.trendChart?.resize());
  }

  async function openTrend(productId) {
    const modal = ensureTrendModal();
    refs.trendData = null;
    refs.trendMode = readChartMode();
    syncChartModeButtons();
    if (refs.trendMeta) refs.trendMeta.textContent = '正在加载…';
    if (refs.trendFieldsHost) refs.trendFieldsHost.replaceChildren();
    const titleNode = modal.node.querySelector('h3');
    if (titleNode) titleNode.textContent = '商品趋势';
    modal.open();
    try {
      const response = await window.DemoApi.domainRequest(`/api/products/new-analysis/${encodeURIComponent(productId)}/trend?days=30`);
      refs.trendData = response.data;
      if (titleNode) titleNode.textContent = response.data.title || `商品 ${productId}`;
      if (refs.trendMeta) {
        const missing = response.data.missing_days ? ` · 缺采 ${response.data.missing_days} 天` : '';
        refs.trendMeta.textContent = `上架 ${response.data.list_date || '--'} · ${response.data.window.start} ~ ${response.data.window.end} · ${response.data.data_days} 天有数据${missing}`;
      }
      syncChartModeButtons();
      renderTrendFields();
      renderTrendChart(response.data);
    } catch (error) {
      if (refs.trendMeta) refs.trendMeta.textContent = `趋势加载失败：${error.message}`;
    }
  }

  function titleCell(row, showThumbnail) {
    const wrap = T.create('div', 'product-identity ui-product-identity npa-product-cell');
    if (showThumbnail) {
      let thumb;
      if (row.image_url) {
        thumb = T.create('img', 'product-thumb ui-product-identity__image');
        thumb.src = row.image_url;
        thumb.alt = '';
        thumb.loading = 'lazy';
        thumb.referrerPolicy = 'no-referrer';
        thumb.addEventListener('error', () => {
          const placeholder = T.create('span', 'product-thumb product-thumb--placeholder ui-product-identity__image');
          placeholder.textContent = Array.from(row.title || '商')[0] || '商';
          thumb.replaceWith(placeholder);
        }, { once: true });
      } else {
        thumb = T.create('span', 'product-thumb product-thumb--placeholder ui-product-identity__image');
        thumb.textContent = Array.from(row.title || '商')[0] || '商';
      }
      wrap.append(thumb);
    }
    const copy = T.create('div', 'product-title ui-product-identity__copy');
    const link = T.create('a', 'product-title__link npa-title', row.title || row.product_id);
    link.href = row.product_url || `/products/${row.product_id}`;
    link.title = row.title || '';
    const meta = T.create('div', 'product-title__meta ui-product-identity__meta');
    meta.append(
      T.create('span', 'product-title__id ui-product-identity__id', row.product_id),
      T.create('span', 'ui-product-identity__extra', `上架 ${row.list_date}`),
    );
    copy.append(link, meta);
    wrap.append(copy);
    return wrap;
  }

  function bindFieldSettings(trigger) {
    if (!trigger || !T?.fieldSelector) return;
    const selectorRoot = T.create('div');
    const groups = FIELD_GROUPS.map((group) => ({
      label: group.label,
      fields: group.keys.map((key) => ({ key, label: FIELD_LABELS[key], required: key === 'title' })),
    }));
    let draft = [...state.fields];
    const selector = T.fieldSelector({
      root: selectorRoot,
      groups,
      selected: draft,
      optionDataAttribute: 'data-npa-field-key',
      previewDataAttribute: 'data-npa-field-preview',
      onChange: (next) => { draft = normalizeFields(next); },
    });
    const reset = T.button({ label: '恢复默认', variant: 'ghost' });
    const cancel = T.button({ label: '取消', variant: 'secondary' });
    const apply = T.button({ label: '应用', variant: 'primary' });
    const modal = T.modal({
      title: '新品分析字段设置',
      description: '勾选字段并拖动或上移、下移调整顺序；商品固定在首列，「主图」可单独关闭。设置保存在当前浏览器。',
      body: selectorRoot,
      footer: [reset, cancel, apply],
      size: 'lg',
    });
    modal.node.dataset.modalKind = 'new-product-analysis-fields';
    trigger.setAttribute('aria-haspopup', 'dialog');
    trigger.addEventListener('click', () => {
      draft = [...state.fields];
      selector.setSelected(draft);
      modal.open();
    });
    reset.addEventListener('click', () => {
      draft = [...DEFAULT_FIELDS];
      selector.setSelected(draft);
    });
    cancel.addEventListener('click', () => modal.close());
    apply.addEventListener('click', () => {
      state.fields = normalizeFields(draft);
      let saved = true;
      try { localStorage.setItem(FIELD_STORAGE_KEY, JSON.stringify(state.fields)); } catch (_) { saved = false; }
      renderTable();
      modal.close();
      setStatus(saved ? '字段设置已保存。' : '字段设置已应用；浏览器存储不可用，刷新后恢复默认。');
    });
  }

  function filteredRows() {
    const { tier, action, search, observation } = state.filters;
    return state.rows.filter((row) => {
      if (tier && row.tier !== tier) return false;
      if (action && row.action !== action) return false;
      if (observation && row.observation_bucket !== observation) return false;
      if (search) {
        const haystack = `${row.product_id || ''} ${row.title || ''}`.toLowerCase();
        if (!haystack.includes(search)) return false;
      }
      return true;
    });
  }

  function renderTable() {
    if (!refs.tableHost) return;
    const rows = [...filteredRows()];
    const bucketOrder = { '15-30': 0, '8-14': 1, '0-7': 2, '30+': 3 };
    if (state.sortMode === 'observation') {
      rows.sort((left, right) => (
        (bucketOrder[left.observation_bucket] ?? 9) - (bucketOrder[right.observation_bucket] ?? 9)
        || (Number(right.score) || 0) - (Number(left.score) || 0)
        || String(left.product_id).localeCompare(String(right.product_id))
      ));
    } else {
      rows.sort((left, right) => (
        (Number(right.score) || 0) - (Number(left.score) || 0)
        || String(left.product_id).localeCompare(String(right.product_id))
      ));
    }
    if (refs.listCount) refs.listCount.textContent = `${rows.length} / ${state.rows.length} 个`;
    if (refs.groupSummary) {
      if (state.sortMode === 'observation') {
        const counts = {};
        rows.forEach((row) => { counts[row.observation_bucket] = (counts[row.observation_bucket] || 0) + 1; });
        refs.groupSummary.hidden = false;
        refs.groupSummary.textContent = `按观察天数分组（成熟优先）：${['15-30', '8-14', '0-7', '30+'].map((bucket) => `${bucket} 天 ${counts[bucket] || 0} 个`).join(' · ')}；组内按潜力分降序。`;
      } else {
        refs.groupSummary.hidden = true;
      }
    }
    let lastBucket = null;
    const rowClassName = (row) => {
      if (state.sortMode !== 'observation') return '';
      const className = row.observation_bucket !== lastBucket ? 'npa-bucket-start' : '';
      lastBucket = row.observation_bucket;
      return className;
    };
    const showThumbnail = state.fields.includes('thumbnail');
    const selected = new Set(state.fields);
    const defs = COLUMN_DEFS.filter((column) => column.key === 'title' || selected.has(column.key));
    const columns = defs.map((column) => ({
      key: column.key,
      label: column.label,
      numeric: column.numeric,
      render: column.key === 'title'
        ? (_value, row) => titleCell(row, showThumbnail)
        : column.render,
    }));
    const widths = defs.map((column) => (column.key === 'title' && !showThumbnail ? 240 : column.width));
    renderTableInto(refs.tableHost, {
      caption: '新品潜力榜',
      columns,
      rows,
      rowClassName,
      emptyMessage: '当前筛选没有新品；可放宽分层或清空搜索。',
    }, widths);
  }

  function renderStandards() {
    if (!refs.standardHost) return;
    const tiers = state.data?.tiers || [];
    const summary = state.data?.summary || {};
    const breakEven = summary.break_even_roi;
    const rows = tiers.map((tier) => {
      const standard = tier.standard || {};
      return {
        label: tier.label,
        rule: tier.rule,
        budget: standard.budget_ratio
          ? `日均净销 × ${percent(standard.budget_ratio, 0)}，${money(standard.budget_floor)} ~ ${money(standard.budget_cap)}`
          : '0（停投）',
        roi: standard.roi_multiple
          ? (breakEven ? `≥ ${(breakEven * standard.roi_multiple).toFixed(1)}（平衡点 × ${standard.roi_multiple}）` : `平衡点 × ${standard.roi_multiple}`)
          : '--',
        fee: standard.expense_ratio_cap != null ? percent(standard.expense_ratio_cap, 0) : '--',
        review: `${standard.review_days || '--'} 天`,
        channel: standard.channel || '--',
        rules: `升级：${standard.raise_rule || '--'}；降级：${standard.lower_rule || '--'}`,
      };
    });
    renderTableInto(refs.standardHost, {
      caption: '分层推广标准',
      columns: [
        { key: 'label', label: '分层' },
        { key: 'rule', label: '判定条件' },
        { key: 'budget', label: '建议日预算' },
        { key: 'roi', label: '目标 ROI' },
        { key: 'fee', label: '费比上限', numeric: true },
        { key: 'review', label: '考核周期' },
        { key: 'channel', label: '投放方式' },
        { key: 'rules', label: '升降级规则' },
      ],
      rows,
      emptyMessage: '暂无分层标准',
    });
    if (summary.break_even_roi != null) {
      refs.standardHost.append(T.create('p', 'ui-panel__hint',
        `当前盈亏平衡 ROI = 1 / 店铺新品中位毛利率 ${percent(summary.store_margin)} = ${roiText(summary.break_even_roi)}；单品的毛利率优先取自身，缺失或异常时回退到店铺中位。`));
    }
  }

  function renderScoreModel() {
    if (!refs.scoreHost) return;
    const model = state.data?.score_model || {};
    const weights = model.weights || {};
    const anchors = model.anchors || {};
    const rows = [
      { item: '增长动能', weight: weights.growth, anchor: '近7日净销售环比：+100% 满分、0% 得 50 分、-100% 得 0 分；不足 14 天用上架以来前后半段' },
      { item: '转化效率', weight: weights.conversion, anchor: `支付转化率 ${percent(anchors.conversion_rate, 0)}` },
      { item: '加购意愿', weight: weights.cart, anchor: `加购率 ${percent(anchors.cart_rate, 0)}` },
      { item: '投放效率', weight: weights.efficiency, anchor: `ROI ${number(anchors.roi, 0)} / 费比 ${percent(anchors.expense_ratio, 0)}（未投放按 50 分中性）` },
      { item: '成交规模', weight: weights.scale, anchor: `净销售 ${money(anchors.net_sales)}` },
      { item: '流量获取', weight: weights.traffic, anchor: `访客/日 ${number(anchors.uv_per_day, 0)}` },
    ].map((row) => ({ ...row, weight: percent(row.weight, 0) }));
    renderTableInto(refs.scoreHost, {
      caption: '潜力分权重与锚点',
      columns: [
        { key: 'item', label: '评分项' },
        { key: 'weight', label: '权重', numeric: true },
        { key: 'anchor', label: '满分锚点' },
      ],
      rows,
      emptyMessage: '暂无评分口径',
    });
    refs.scoreHost.append(T.create('p', 'ui-panel__hint', model.note || '上架不足 7 天或有效数据不足 5 天进入 B 观察。'));
  }

  function exportCsv() {
    const rows = filteredRows();
    if (!rows.length) {
      setStatus('当前筛选没有可导出的新品。');
      return;
    }
    const headers = ['商品ID', '标题', '上架日期', '在线天数', '净销售', '日均净销', '日均访客', '转化率', '加购率', '推广花费', 'ROI', '费比', '退款率', '潜力分', '分层', '推广动作', '建议日预算', '目标ROI', '盈亏平衡ROI', '上架日期来源'];
    const lines = rows.map((row) => [
      row.product_id, row.title, row.list_date, row.days_online, row.net_sales, row.net_per_day,
      row.uv_per_day, row.conversion_rate, row.cart_rate, row.ad_spend, row.roi, row.expense_ratio,
      row.refund_rate, row.score, row.tier_label, row.action_label, row.promotion?.daily_budget,
      row.promotion?.target_roi, row.promotion?.break_even_roi, row.list_source,
    ]);
    const cell = (value) => {
      const text = value == null ? '' : String(value);
      return /[",\n\r]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
    };
    const csv = `\ufeff${[headers, ...lines].map((line) => line.map(cell).join(',')).join('\r\n')}`;
    const link = document.createElement('a');
    link.href = URL.createObjectURL(new Blob([csv], { type: 'text/csv;charset=utf-8' }));
    link.download = `新品分析_${state.data?.window?.start || ''}_${state.data?.window?.end || ''}.csv`;
    link.click();
    URL.revokeObjectURL(link.href);
    setStatus(`已导出 ${rows.length} 个新品。`);
  }

  buildShell();
  load();
})();