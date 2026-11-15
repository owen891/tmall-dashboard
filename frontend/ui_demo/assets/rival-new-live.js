/**
 * rival-new-live.js — 竞店新品「潜力品监控」页面。
 *
 * 布局与判定逻辑对齐 fatiaocheng 的 potential.html：
 *   页头(状态点) → 指标卡 → 信号条 → 工作台(左筛选 / 右卡片流)
 *   卡片：左(图+标题+活动+销量+价格+入池日) 中(操作) 右(入池增长+观察天数+迷你趋势)
 *
 * ── 判定口径（与 fatiaocheng 逐条对拍 4701 商品 0 差异）────────
 *   qualified    观察 >1 天且增长率 >0
 *   watch        观察中 / 从零起量 / 持平或下降
 *   insufficient 数据不足：口径未确认、模糊销量、累计回退、无历史
 * 「数据不足」占比很高是正常的（实测 2205/4701）——
 *   33 家店有 10 家没登记累计口径，它们全部商品都无法计算增长率。
 *   这是口径严格的结果，不是缺陷；页面必须把它摆出来。
 */
(async function () {
  'use strict';

  const escapeHtml = window.DemoFormat?.escapeHtml
    ? window.DemoFormat.escapeHtml
    : (v) => String(v ?? '').replace(/[&<>"']/g, (c) => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[c]));

  const API_BASE = '/api/new-item';

  const DEFAULT_FILTERS = {
    // 默认「仍在榜」：只出现在历史快照里的商品源库没有标题/图片，
    // 首屏全是 ID 会让人以为页面坏了。想看的可以在左侧切到其它状态。
    quick: 'qualified',   // qualified | watch | insufficient | zero | onlist | all
    store: '',
    query: '',
    cohort: 'all',        // 观察天数分组
  };

  const state = {
    meta: null,           // /potential 的汇总
    trends: [],           // 判定结果
    stores: [],
    storeNames: new Map(),
    filters: { ...DEFAULT_FILTERS },
    visible: 15,
    loading: false,
  };

  const $ = (sel) => document.querySelector(sel);
  const $$ = (sel) => Array.from(document.querySelectorAll(sel));

  /* ───────────────────────── 工具 ───────────────────────── */

  const fmtMoney = (v) => (v == null || Number.isNaN(Number(v)) ? '--' : '¥' + Number(v).toFixed(2));
  const fmtInt = (v) => (v == null || Number.isNaN(Number(v)) ? '--' : Number(v).toLocaleString('zh-CN'));

  function safeHttpUrl(value) {
    let url = String(value || '').trim();
    if (!url) return '';
    if (url.startsWith('//')) url = 'https:' + url;
    return /^https?:\/\//i.test(url) ? url : '';
  }

  function fmtTime(value) {
    const text = String(value || '');
    if (!text) return '--';
    const date = new Date(text);
    if (Number.isNaN(date.getTime())) return text.slice(0, 19).replace('T', ' ');
    const pad = (n) => String(n).padStart(2, '0');
    return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`
      + ` ${pad(date.getHours())}:${pad(date.getMinutes())}`;
  }

  /** 「官方立减15%」→「官方立减」（不同幅度是同一个活动）。 */
  function normalizeActivity(text) {
    const raw = String(text || '').trim();
    if (!raw) return '';
    return raw.split(/[；;]/)[0].trim().replace(/\d+(\.\d+)?\s*(%|元)/g, '').trim();
  }

  async function apiGet(path) {
    const response = await fetch(API_BASE + path, { headers: { Accept: 'application/json' } });
    const payload = await response.json().catch(() => ({}));
    return { ok: response.ok && payload.ok === true, payload };
  }

  /* ───────────────────────── 数据 ───────────────────────── */

  async function loadAll() {
    // potential 端点已经把商品快照（标题/图/活动/价格）合并进来了，
    // 不再单独拉 /items —— 那个端点只返回最新一批，覆盖不到全历史商品。
    const [potential, stores] = await Promise.all([
      apiGet('/potential?limit=2000'),
      apiGet('/stores'),
    ]);
    if (!potential.ok) throw new Error(potential.payload.message || '入池增长数据加载失败');
    state.meta = potential.payload.data;
    state.trends = potential.payload.data.items || [];

    if (stores.ok) {
      state.stores = stores.payload.data.stores || [];
      state.storeNames = new Map(state.stores.map((s) => [s.store_id, s.store_name]));
    }
    // 商品字段直接挂在 trend 上（后端已合并），这里补一个 storeName 兜底
    for (const trend of state.trends) {
      trend.store_name = trend.store_name || state.storeNames.get(trend.store_id) || trend.store_id;
    }
  }

  /* ───────────────────────── 筛选 ───────────────────────── */

  function cohortDays() {
    const days = new Set();
    for (const item of state.trends) {
      if (item.observation_days > 0) days.add(item.observation_days);
    }
    return [...days].sort((a, b) => a - b);
  }

  const QUICK = [
    ['qualified', '潜力产品'],
    ['watch', '继续观察'],
    ['insufficient', '数据不足'],
    ['zero', '从零起量'],
    ['onlist', '仍在榜'],
    ['all', '全部'],
  ];

  function applyFilters() {
    const f = state.filters;
    const query = f.query.trim().toLowerCase();
    return state.trends.filter((item) => {
      // 从零起量是 watch 的子集，单独筛时优先它的判断
      if (f.quick === 'qualified' && item.status !== 'qualified') return false;
      if (f.quick === 'watch' && item.status !== 'watch') return false;
      if (f.quick === 'insufficient' && item.status !== 'insufficient') return false;
      if (f.quick === 'zero' && !item.zero_start) return false;
      // 仍在榜 = 该店当前新品前 100 里还能看到（有标题/图）。
      // 筛掉已掉榜的，避免卡片全是一串 ID。
      if (f.quick === 'onlist' && item.identity_missing) return false;
      if (f.store && item.store_id !== f.store) return false;
      if (f.cohort !== 'all' && item.observation_days !== Number(f.cohort)) return false;
      if (query) {
        const hay = `${item.title || ''} ${item.item_id} ${item.store_name || ''}`.toLowerCase();
        if (!hay.includes(query)) return false;
      }
      return true;
    });
  }

  /* ───────────────────────── 渲染：页头 ───────────────────────── */

  function renderHeader() {
    const T = window.TmallUI;
    const host = $('[data-rival-new-header]');
    const captured = state.meta?.end_day || '';

    // 页头走 TmallUI.pageHeader 工厂（设计系统门禁要求复合组件不得手写）
    if (host && !host.firstChild && T) {
      const freshness = T.create('span', 'rival-new-freshness');
      const dot = T.create('span', 'rival-new-live-dot');
      const strong = T.create('strong', '', '读取店铺中');
      strong.setAttribute('data-rival-new-health', '');
      const small = T.create('small', '', '读取快照中');
      small.setAttribute('data-rival-new-captured', '');
      freshness.append(dot, strong, small);

      host.append(T.pageHeader({
        title: '竞店新品',
        description: '发现值得跟进的商品 · 按入池以来增长判断谁在起量',
        scope: '正在读取采集批次…',
        actions: freshness,
      }));
      // 工厂输出的 scope 段落打上标记，供下面更新文案
      host.querySelector('.ui-page-header__scope')?.setAttribute('data-rival-new-context', '');
    }

    const context = $('[data-rival-new-context]');
    if (context) {
      context.textContent = captured
        ? `统计截止 ${captured} · 监控 ${state.stores.length} 家竞店 · 数据来自竞品采集库的完整快照历史`
        : '正在读取采集批次…';
    }
    const health = $('[data-rival-new-health]');
    const when = $('[data-rival-new-captured]');
    if (health) health.textContent = state.meta ? `${state.stores.length} 家竞店已接入` : '读取店铺中';
    if (when) when.textContent = captured ? `截至 ${captured}` : '读取快照中';
  }

  /* ───────────────────────── 渲染：指标卡 ───────────────────────── */

  function renderMetrics() {
    const T = window.TmallUI;
    const host = $('[data-rival-new-metrics]');
    if (!host || !state.meta) return;
    const counts = state.meta.counts || {};
    const total = state.meta.total || 0;
    const insufficient = counts.insufficient || 0;

    const cards = [
      {
        label: '潜力产品',
        value: fmtInt(counts.qualified || 0),
        meta: `观察 >1 天且增长 · 截至 ${state.meta.end_day}`,
      },
      {
        label: '监控商品',
        value: fmtInt(total),
        meta: `${state.stores.length} 家竞店 · 全部商品，不随筛选变化`,
      },
      {
        label: '继续观察',
        value: fmtInt(counts.watch || 0),
        meta: '观察中 / 从零起量 / 持平',
      },
      {
        label: '数据不足',
        value: fmtInt(insufficient),
        meta: total ? `占 ${((insufficient / total) * 100).toFixed(0)}% · 口径未确认或累计回退` : '',
      },
    ];

    if (T) host.replaceChildren(T.metricGrid(cards));
  }

  /* ───────────────────────── 渲染：信号条 ───────────────────────── */

  function renderSignals(rows) {
    const host = $('[data-rival-new-signals]');
    if (!host) return;
    host.replaceChildren();

    const zero = state.trends.filter((t) => t.zero_start).length;
    const counts = state.meta?.counts || {};
    const add = (label, value, accent = false) => {
      const span = document.createElement('span');
      span.append(document.createTextNode(label + ' '));
      const strong = document.createElement('strong');
      strong.textContent = value;
      if (accent) strong.classList.add('is-accent');
      span.append(strong);
      host.append(span);
    };
    add('潜力产品', fmtInt(counts.qualified || 0), true);
    add('继续观察', fmtInt(counts.watch || 0));
    add('从零起量', fmtInt(zero));
    add('数据不足', fmtInt(counts.insufficient || 0));
    add('当前筛选', fmtInt(rows.length));

    // 说清「潜力品里大部分已掉榜」：潜力品靠历史序列算出，
    // 其中很多早已不在该店当前「新品前 100」里，源库没有它们的标题与主图
    // （实测 1017 个潜力品只有 85 个能显示完整信息）。不说明会以为页面丢数据。
    const missing = rows.filter((item) => item.identity_missing).length;
    if (missing > 0) {
      const hint = document.createElement('span');
      hint.className = 'rival-new-signal-hint';
      hint.textContent = `其中 ${fmtInt(missing)} 件已不在该店新品前 100，无标题与主图`;
      host.append(hint);
    }

    const help = document.createElement('details');
    help.className = 'rival-new-signal-help';
    help.innerHTML = '<summary>口径说明</summary><p>'
      + '增长率 =（当前累计 − 入池累计）÷ 入池累计 × 100%。'
      + '<strong>入池日取该商品首个快照日，分母固定不变</strong>，中间缺采不会让基准漂移；'
      + '每日取当日最后一次快照。'
      + '<br>以下情况一律判「数据不足」、不计算增长率：'
      + '① 该店的<strong>累计口径未确认</strong>（不知道这一列是付款人数还是售出件数）；'
      + '② 入池值或当前值是<strong>分档模糊值</strong>（如「100+人付款」）；'
      + '③ 累计值出现<strong>回退</strong>；④ 观察不足 2 天。'
      + '<br>入池基数为 0 时不算百分比，只报净增量并标「从零起量」。'
      + '<br><strong>不同观察天数不可直接比名次</strong>，先按天数分组再看增长率。'
      + '</p>';
    host.append(help);
  }

  /* ───────────────────────── 渲染：筛选栏 ───────────────────────── */

  function renderFilters() {
    const host = $('[data-rival-new-filters]');
    if (!host) return;
    host.replaceChildren();

    const panel = document.createElement('div');
    panel.className = 'rival-new-filter-panel';

    const heading = document.createElement('div');
    heading.className = 'rival-new-filter-heading';
    heading.append(Object.assign(document.createElement('h2'), { textContent: '筛选条件' }));
    const reset = document.createElement('button');
    reset.type = 'button';
    reset.textContent = '重置';
    reset.addEventListener('click', () => {
      state.filters = { ...DEFAULT_FILTERS };
      state.visible = 15;
      renderFilters();
      renderFeed();
    });
    heading.append(reset);
    panel.append(heading);

    // 商品状态
    const quickGroup = document.createElement('div');
    quickGroup.className = 'rival-new-filter-group';
    quickGroup.append(Object.assign(document.createElement('span'), { textContent: '商品状态' }));
    const chips = document.createElement('div');
    chips.className = 'rival-new-chips';
    for (const [key, label] of QUICK) {
      const chip = document.createElement('button');
      chip.type = 'button';
      chip.className = 'rival-new-chip' + (state.filters.quick === key ? ' is-active' : '');
      chip.textContent = label;
      chip.dataset.quick = key;
      chip.addEventListener('click', () => {
        state.filters.quick = key;
        state.visible = 15;
        $$('[data-quick]').forEach((node) => node.classList.toggle('is-active', node.dataset.quick === key));
        renderSignals(applyFilters());
        renderFeed();
      });
      chips.append(chip);
    }
    quickGroup.append(chips);
    panel.append(quickGroup);

    // 竞店
    const storeGroup = document.createElement('label');
    storeGroup.className = 'rival-new-filter-group';
    storeGroup.append(Object.assign(document.createElement('span'), { textContent: '监控店铺' }));
    const storeSelect = document.createElement('select');
    storeSelect.className = 'ui-select';
    storeSelect.append(new Option(`全部店铺（${state.stores.length}）`, ''));
    for (const store of state.stores) {
      storeSelect.append(new Option(store.store_name || store.store_id, store.store_id));
    }
    storeSelect.value = state.filters.store;
    storeSelect.addEventListener('change', (event) => {
      state.filters.store = event.target.value;
      state.visible = 15;
      renderSignals(applyFilters());
      renderFeed();
    });
    storeGroup.append(storeSelect);
    panel.append(storeGroup);

    // 搜索
    const searchGroup = document.createElement('div');
    searchGroup.className = 'rival-new-filter-group';
    searchGroup.append(Object.assign(document.createElement('span'), { textContent: '商品标题或完整 ID' }));
    const search = document.createElement('input');
    search.className = 'ui-input';
    search.type = 'search';
    search.placeholder = '输入关键词';
    search.value = state.filters.query;
    search.addEventListener('input', (event) => {
      state.filters.query = event.target.value;
      state.visible = 15;
      renderSignals(applyFilters());
      renderFeed();
    });
    searchGroup.append(search);
    panel.append(searchGroup);

    // 观察天数
    const cohortGroup = document.createElement('label');
    cohortGroup.className = 'rival-new-filter-group';
    cohortGroup.append(Object.assign(document.createElement('span'), { textContent: '观察天数（同天数比较）' }));
    const cohortSelect = document.createElement('select');
    cohortSelect.className = 'ui-select';
    cohortSelect.append(new Option('全部 · 按天数分组排序', 'all'));
    for (const day of cohortDays()) {
      cohortSelect.append(new Option(`观察 ${day} 天`, String(day)));
    }
    cohortSelect.value = state.filters.cohort;
    cohortSelect.addEventListener('change', (event) => {
      state.filters.cohort = event.target.value;
      state.visible = 15;
      renderSignals(applyFilters());
      renderFeed();
    });
    cohortGroup.append(cohortSelect);
    panel.append(cohortGroup);

    // 数据说明
    const note = document.createElement('div');
    note.className = 'rival-new-filter-note';
    note.innerHTML = '<span class="rival-new-live-dot"></span>'
      + '<p><strong>数据来自竞品采集库</strong>'
      + '基于完整快照历史计算入池以来增长；口径未确认的店铺不参与计算。</p>';
    panel.append(note);

    host.append(panel);
  }

  /* ───────────────────────── 渲染：商品流 ───────────────────────── */

  function renderFeed() {
    const host = $('[data-rival-new-feed]');
    if (!host) return;
    const rows = applyFilters();
    host.replaceChildren();

    const toolbar = document.createElement('div');
    toolbar.className = 'rival-new-feed-toolbar';
    const heading = document.createElement('h2');
    heading.className = 'rival-new-feed-heading';
    heading.textContent = '商品快照';
    const count = document.createElement('small');
    count.textContent = `共 ${fmtInt(rows.length)} 件`;
    heading.append(count);
    toolbar.append(heading);
    host.append(toolbar);

    if (!rows.length) {
      const empty = document.createElement('p');
      empty.className = 'ui-empty';
      empty.textContent = '当前筛选下没有商品。';
      host.append(empty);
      return;
    }

    for (const item of rows.slice(0, state.visible)) host.append(buildCard(item));

    if (rows.length > state.visible) {
      const more = document.createElement('button');
      more.type = 'button';
      more.className = 'rival-new-more';
      more.textContent = `加载更多（还有 ${fmtInt(rows.length - state.visible)} 件）`;
      more.addEventListener('click', () => {
        state.visible += 15;
        renderFeed();
      });
      host.append(more);
    }
  }

  function buildCard(trend) {
    // 字段直接来自 /potential（后端已合并快照），不再查 state.snapshots
    const snap = trend;
    const card = document.createElement('article');
    card.className = 'rival-new-card';

    /* 左：图 + 标题 + 标签 + 数据行 */
    const left = document.createElement('div');
    left.className = 'rival-new-card__main';

    const image = safeHttpUrl(snap.pic_url);
    const link = safeHttpUrl(snap.item_url);
    const imgBox = document.createElement('div');
    imgBox.className = 'rival-new-card__img';
    if (image) {
      const img = document.createElement('img');
      img.src = image;
      img.alt = '';
      img.loading = 'lazy';
      img.referrerPolicy = 'no-referrer';
      imgBox.append(img);
    }

    const body = document.createElement('div');
    body.className = 'rival-new-card__body';

    // 标签行：店铺 + 活动
    const tags = document.createElement('div');
    tags.className = 'rival-new-card__tags';
    const storeName = state.storeNames.get(trend.store_id) || trend.store_id;
    const storeTag = document.createElement('span');
    storeTag.className = 'rival-new-card__store';
    storeTag.textContent = storeName;
    tags.append(storeTag);
    const activityLabel = normalizeActivity(snap.activity);
    if (activityLabel) {
      const tag = document.createElement('span');
      tag.className = 'rival-new-tag rival-new-tag--activity';
      tag.textContent = activityLabel;
      tag.title = snap.activity;
      tags.append(tag);
    }

    const title = document.createElement('div');
    title.className = 'rival-new-card__title';
    if (link) {
      const a = document.createElement('a');
      a.href = link;
      a.target = '_blank';
      a.rel = 'noopener noreferrer';
      a.textContent = snap.title || `商品 ${trend.item_id}`;
      title.append(a);
    } else if (trend.identity_missing) {
      // 只出现在历史快照里、从未进过该店当前「新品前 100」的商品，
      // 源库就没有标题/图片。说清楚是「已掉榜」，而不是显示一串 ID 让人困惑。
      title.textContent = `商品 ${trend.item_id}`;
      title.classList.add('is-missing');
    } else {
      title.textContent = trend.item_id;
    }

    // 数据行：页面销量 / 展示价 / 首次入池
    const facts = document.createElement('div');
    facts.className = 'rival-new-card__facts';
    const fact = (label, value, extraClass) => {
      const span = document.createElement('span');
      span.className = 'rival-new-fact' + (extraClass ? ' ' + extraClass : '');
      span.append(document.createTextNode(label + ' '));
      const strong = document.createElement('strong');
      strong.textContent = value;
      span.append(strong);
      return span;
    };
    facts.append(fact('页面销量', snap.sales_text || '--'));
    facts.append(fact('展示价', Number.isFinite(Number(snap.price)) ? fmtMoney(snap.price) : '--'));
    facts.append(fact('首次入池', trend.entry_label || '--'));
    facts.append(fact('店内第', `${trend.current_rank ?? '--'} 新`));

    body.append(tags, title, facts);
    left.append(imgBox, body);

    /* 右：入池以来增长 */
    const right = document.createElement('div');
    right.className = 'rival-new-card__growth';

    const growthLabel = document.createElement('span');
    growthLabel.className = 'rival-new-growth__label';
    growthLabel.textContent = '入池以来增长';
    right.append(growthLabel);

    const growthValue = document.createElement('strong');
    growthValue.className = 'rival-new-growth__value';
    if (trend.growth_rate != null) {
      growthValue.textContent = `${trend.growth_rate > 0 ? '+' : ''}${trend.growth_rate.toFixed(1)}%`;
      growthValue.classList.add(trend.growth_rate > 0 ? 'is-up' : 'is-flat');
    } else if (trend.zero_start) {
      growthValue.textContent = `+${fmtInt(trend.net_increase)}`;
      growthValue.classList.add('is-up');
    } else {
      growthValue.textContent = '数据不足';
      growthValue.classList.add('is-insufficient');
    }
    right.append(growthValue);

    const growthMeta = document.createElement('span');
    growthMeta.className = 'rival-new-growth__meta';
    growthMeta.textContent = trend.observation_days > 0
      ? `观察 ${trend.observation_days} 天${trend.provisional ? ' · 暂估' : ''}`
      : '无观察窗口';
    right.append(growthMeta);

    // 小基数徽标：入池基数 <10 时增长率被放大到几千个百分点（1→71 = +7000%），
    // 看着很猛其实只是基数小，不能和「100→170」相提并论。
    if (trend.small_base) {
      const warn = document.createElement('span');
      warn.className = 'rival-new-tag rival-new-tag--fuzzy';
      warn.textContent = `小基数 ${fmtInt(trend.baseline)}→${fmtInt(trend.current)}`;
      warn.title = '入池基数小于 10，增长率被放大；请结合净增量判断';
      right.append(warn);
    }

    // 迷你趋势线：用每日累计值画折线，缺采点断开
    if (Array.isArray(trend.daily) && trend.daily.length > 1) {
      right.append(buildSparkline(trend.daily));
    }

    const reason = document.createElement('p');
    reason.className = 'rival-new-growth__reason';
    reason.textContent = trend.reason || '';
    reason.title = trend.reason || '';
    right.append(reason);

    card.append(left, right);
    return card;
  }

  /** 迷你趋势线（SVG，无依赖）。缺采日断开，不连线、不补 0。 */
  function buildSparkline(daily) {
    const ns = 'http://www.w3.org/2000/svg';
    const width = 150;
    const height = 44;
    const pad = 4;
    const svg = document.createElementNS(ns, 'svg');
    svg.setAttribute('viewBox', `0 0 ${width} ${height}`);
    svg.setAttribute('class', 'rival-new-spark');
    svg.setAttribute('role', 'img');
    svg.setAttribute('aria-label', '入池以来累计趋势');

    const values = daily.map((d) => (d.value === null || d.value === undefined ? null : Number(d.value)));
    const numeric = values.filter((v) => Number.isFinite(v));
    if (!numeric.length) return svg;
    const max = Math.max(...numeric);
    const min = Math.min(...numeric);
    const span = max - min || 1;
    const stepX = daily.length > 1 ? (width - pad * 2) / (daily.length - 1) : 0;
    const yOf = (v) => height - pad - ((v - min) / span) * (height - pad * 2);

    // 连续段分段（缺采断开）
    let segment = [];
    const drawSegment = () => {
      if (segment.length < 2) { segment = []; return; }
      const path = document.createElementNS(ns, 'polyline');
      path.setAttribute('points', segment.map((p) => `${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(' '));
      path.setAttribute('fill', 'none');
      path.setAttribute('stroke', 'currentColor');
      path.setAttribute('stroke-width', '1.5');
      path.setAttribute('stroke-linejoin', 'round');
      svg.append(path);
      segment = [];
    };
    values.forEach((value, index) => {
      if (!Number.isFinite(value)) { drawSegment(); return; }
      segment.push({ x: pad + index * stepX, y: yOf(value) });
    });
    drawSegment();

    // 最后一个点标出来
    const lastIndex = values.reduce((acc, v, i) => (Number.isFinite(v) ? i : acc), -1);
    if (lastIndex >= 0) {
      const dot = document.createElementNS(ns, 'circle');
      dot.setAttribute('cx', String(pad + lastIndex * stepX));
      dot.setAttribute('cy', String(yOf(values[lastIndex])));
      dot.setAttribute('r', '2');
      dot.setAttribute('fill', 'currentColor');
      svg.append(dot);
    }
    return svg;
  }

  /* ───────────────────────── 初始化 ───────────────────────── */

  function renderAll() {
    renderHeader();
    renderMetrics();
    renderFilters();
    renderSignals(applyFilters());
    renderFeed();
  }

  async function init() {
    try {
      await loadAll();
      renderAll();
    } catch (error) {
      console.error('加载竞店新品数据失败:', error);
      const host = $('[data-rival-new-feed]');
      if (host) {
        const isNotReady = /未就绪|NOT_READY|尚未导入/.test(error.message || '');
        host.innerHTML = `<p class="ui-empty">${escapeHtml(isNotReady ? '新品监控数据尚未导入' : error.message)}</p>`;
      }
      renderHeader();
    }
  }

  if (window.TmallRuntime?.subscribeDateRange) {
    window.TmallRuntime.subscribeDateRange(() => init());
  } else {
    init();
  }
})();
