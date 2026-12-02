// 万相台关键词/人群/地域/单元维度视图。数据来自 /api/promotion/dimensions，
// 与总览/计划/商品的主事实分开，不跨粒度相加。
(function () {
  const DIMENSIONS = {
    keywords: {
      api: 'keyword', label: '关键词', nameLabel: '关键词', idLabel: '关键词ID',
      search: '搜索关键词或ID', hint: '关键词报表独立粒度；花费/成交不与总览相加。',
    },
    crowd: {
      api: 'crowd', label: '人群', nameLabel: '人群', idLabel: '人群ID',
      search: '搜索人群或ID', hint: '人群报表独立粒度；不代表人群包去重人数。',
    },
    areas: {
      api: 'area', label: '地域', nameLabel: '省份', idLabel: '省份',
      search: '搜索省份', hint: '地域报表仅省级，不含计划/商品归属。',
    },
    units: {
      api: 'unit', label: '推广单元', nameLabel: '单元ID', idLabel: '单元ID',
      search: '搜索单元/计划/商品ID', hint: '单元事实来自 promotion_daily_facts.grain=unit，缺失时为空。',
    },
  };
  const state = {
    view: '', pages: {}, data: {}, search: {}, sort: {}, zero: {}, min: {},
    pageSize: 50, timers: {}, tokens: {}, compare: {}, compareData: {}, visible: {},
  };
  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));

  const fmtMoney = (value) => {
    if (value === null || value === undefined || value === '') return '--';
    const num = Number(value);
    return Number.isFinite(num) ? `¥${num.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}` : '--';
  };
  const fmtNumber = (value) => {
    if (value === null || value === undefined || value === '') return '--';
    const num = Number(value);
    return Number.isFinite(num) ? num.toLocaleString('zh-CN') : '--';
  };
  const fmtRatio = (value) => {
    if (value === null || value === undefined || value === '') return '--';
    const num = Number(value);
    return Number.isFinite(num) ? num.toFixed(2) : '--';
  };
  const fmtPercent = (value) => {
    if (value === null || value === undefined || value === '') return '--';
    const num = Number(value);
    return Number.isFinite(num) ? `${num.toFixed(2)}%` : '--';
  };
  const range = () => {
    const value = window.TmallDateRange?.getState?.() || {};
    return { start: value.startDate || '', end: value.endDate || '' };
  };
  const shift = (date, days) => {
    const value = new Date(`${date}T00:00:00Z`);
    value.setUTCDate(value.getUTCDate() + days);
    return value.toISOString().slice(0, 10);
  };
  const previousPeriod = (start, end) => {
    const days = Math.round((Date.parse(`${end}T00:00:00Z`) - Date.parse(`${start}T00:00:00Z`)) / 86400000) + 1;
    if (!Number.isFinite(days) || days < 1) return null;
    const previousEnd = shift(start, -1);
    return { start: shift(previousEnd, -(days - 1)), end: previousEnd, days };
  };
  const columnsFor = (view) => {
    const config = DIMENSIONS[view];
    const columns = [
      { key: 'dimension_name', label: config.nameLabel, kind: 'text' },
      { key: 'dimension_id', label: config.idLabel, kind: 'text' },
      { key: 'channel', label: '渠道', kind: 'text' },
      { key: 'campaign_id', label: '计划ID', kind: 'text' },
      { key: 'unit_id', label: '单元ID', kind: 'text' },
      { key: 'product_id', label: '商品ID', kind: 'text' },
      { key: 'ad_spend', label: '花费', kind: 'money' },
      { key: 'attributed_payment_amount', label: '成交', kind: 'money' },
      { key: 'roi', label: 'ROI', kind: 'ratio' },
      { key: 'impressions', label: '展现', kind: 'number' },
      { key: 'clicks', label: '点击', kind: 'number' },
      { key: 'ctr', label: '点击率', kind: 'percent' },
      { key: 'cpc', label: '平均点击花费', kind: 'money' },
      { key: 'payment_buyers', label: '成交笔数', kind: 'number' },
      { key: 'cvr', label: '点击转化率', kind: 'percent' },
    ];
    if (view === 'areas') {
      return columns.filter((column) => !['dimension_id', 'campaign_id', 'unit_id', 'product_id'].includes(column.key));
    }
    if (view === 'units') {
      return columns.filter((column) => !['dimension_id', 'product_id'].includes(column.key));
    }
    return columns;
  };
  const loadVisible = (view) => {
    if (Array.isArray(state.visible[view]) && state.visible[view].length) return state.visible[view];
    const all = columnsFor(view).map((column) => column.key);
    let saved = null;
    try { saved = JSON.parse(localStorage.getItem(`promotion.dimension.columns.${view}`) || 'null'); } catch (_) {}
    state.visible[view] = Array.isArray(saved) ? all.filter((key) => saved.includes(key)) : all;
    if (!state.visible[view].length) state.visible[view] = all;
    return state.visible[view];
  };
  const visibleColumnsFor = (view) => {
    const keys = loadVisible(view);
    return columnsFor(view).filter((column) => keys.includes(column.key));
  };
  const saveVisible = (view) => {
    try { localStorage.setItem(`promotion.dimension.columns.${view}`, JSON.stringify(state.visible[view] || [])); } catch (_) {}
  };
  const valueText = (value, kind) => {
    if (kind === 'money') return fmtMoney(value);
    if (kind === 'ratio') return fmtRatio(value);
    if (kind === 'percent') return fmtPercent(value);
    if (kind === 'number') return fmtNumber(value);
    return value === null || value === undefined || value === '' ? '--' : String(value);
  };
  const copyText = async (text) => {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch (_) {
      try {
        const area = document.createElement('textarea');
        area.value = text;
        area.setAttribute('readonly', '');
        area.style.position = 'fixed';
        area.style.opacity = '0';
        document.body.append(area);
        area.select();
        const ok = document.execCommand('copy');
        area.remove();
        return ok;
      } catch (_) {
        return false;
      }
    }
  };
  const copyEvidence = (view, row, data) => {
    const config = DIMENSIONS[view];
    const text = [
      '万相台推广证据',
      `视图：${config.label}`,
      `日期：${data.date_range?.start || '--'} 至 ${data.date_range?.end || '--'}`,
      `对象：${row.dimension_name || '--'}（ID ${row.dimension_id || '--'}）`,
      `渠道：${row.channel || '--'}`,
      `计划：${row.campaign_id || '--'} / 单元：${row.unit_id || '--'} / 商品：${row.product_id || '--'}`,
      `花费：${valueText(row.ad_spend, 'money')} / 成交：${valueText(row.attributed_payment_amount, 'money')} / ROI：${valueText(row.roi, 'ratio')}`,
      `展现：${valueText(row.impressions, 'number')} / 点击：${valueText(row.clicks, 'number')} / 点击率：${valueText(row.ctr, 'percent')} / 平均点击花费：${valueText(row.cpc, 'money')}`,
      `成交笔数：${valueText(row.payment_buyers, 'number')} / 点击转化率：${valueText(row.cvr, 'percent')}`,
      `报表批次：${row.source_batch_id || '--'}`,
      '口径：维度事实独立表，不与总览相加；ROI=归因成交/花费，非利润率。',
    ].join('\n');
    const host = ensurePanel(view);
    const status = host ? $('[data-dimension-export-status]', host) : null;
    copyText(text).then((ok) => { if (status) status.textContent = ok ? '证据已复制' : '复制失败'; });
  };
  const openReview = (view) => {
    const data = state.data[view];
    const end = data?.date_range?.end || range().end;
    if (!end) return;
    const month = String(end).slice(0, 7);
    window.open(`/period-review?period_type=month&period_key=${encodeURIComponent(month)}`, '_blank', 'noopener');
  };
  const changeText = (current, previous) => {
    if (current === null || current === undefined) return '本期缺失';
    if (previous === null || previous === undefined) return '上期缺失';
    if (Number(previous) === 0) return Number(current) === 0 ? '持平' : '上期为0';
    const delta = (Number(current) - Number(previous)) / Math.abs(Number(previous)) * 100;
    if (!Number.isFinite(delta)) return '不可比';
    return `${delta > 0 ? '↑' : '↓'} ${Math.abs(delta).toFixed(2)}%`;
  };

  function ensurePanel(view) {
    const host = $(`[data-promotion-view-panel="${view}"]`);
    if (!host) return null;
    if (host.dataset.dimensionReady === '1') return host;
    const config = DIMENSIONS[view];
    host.innerHTML = `
      <section class="ui-panel promotion-dimension-panel" aria-label="${config.label}维度">
        <div class="panel__header">
          <div><h3 class="panel__title">${config.label}维度</h3><p class="panel__hint" data-dimension-hint>${config.hint}</p></div>
          <div class="panel__actions"><span class="ui-badge ui-badge--info" data-dimension-count>--</span></div>
        </div>
        <div class="ui-table-toolbar promotion-dimension-toolbar">
          <div class="ui-table-toolbar__main">
            <input class="input" data-dimension-search placeholder="${config.search}" aria-label="${config.search}">
            <select class="select" data-dimension-sort aria-label="排序字段">
              <option value="ad_spend">按花费</option>
              <option value="attributed_payment_amount">按成交</option>
              <option value="roi">按ROI</option>
              <option value="clicks">按点击</option>
              <option value="impressions">按展现</option>
              <option value="name">按名称</option>
            </select>
            <label class="promotion-dimension-check"><input type="checkbox" data-dimension-zero> 仅零成交</label>
            <input class="input" type="number" min="0" step="1" data-dimension-min placeholder="最低花费" aria-label="最低花费">
            <label class="promotion-dimension-check"><input type="checkbox" data-dimension-compare-toggle> 对比上期</label>
            <details class="promotion-dimension-columns">
              <summary>显示列</summary>
              <div class="promotion-dimension-column-list" data-dimension-columns></div>
            </details>
          </div>
          <div class="ui-table-toolbar__side">
            <span class="ui-table-toolbar__summary" data-dimension-export-status></span>
            <button class="ui-button" type="button" data-dimension-export><i data-lucide="download"></i>导出当前页</button>
            <button class="ui-button" type="button" data-dimension-review><i data-lucide="calendar"></i>打开复盘</button>
            <button class="ui-button" type="button" data-dimension-reload><i data-lucide="refresh-cw"></i>刷新维度</button>
          </div>
        </div>
        <div class="promotion-dimension-compare" data-dimension-compare hidden></div>
        <div class="ui-table-wrap" data-dimension-table><div class="ui-empty-state"><span>加载中…</span></div></div>
        <div class="promotion-dimension-footer">
          <span data-dimension-page>--</span>
          <div class="promotion-dimension-pager">
            <button class="ui-button" type="button" data-dimension-prev>上一页</button>
            <button class="ui-button" type="button" data-dimension-next>下一页</button>
          </div>
        </div>
      </section>`;
    host.dataset.dimensionReady = '1';

    const search = $('[data-dimension-search]', host);
    const sort = $('[data-dimension-sort]', host);
    const zero = $('[data-dimension-zero]', host);
    const minimum = $('[data-dimension-min]', host);
    const compare = $('[data-dimension-compare-toggle]', host);
    const columnsRoot = $('[data-dimension-columns]', host);
    const reload = $('[data-dimension-reload]', host);
    const exportButton = $('[data-dimension-export]', host);
    const reviewButton = $('[data-dimension-review]', host);
    const prev = $('[data-dimension-prev]', host);
    const next = $('[data-dimension-next]', host);
    const resetAndLoad = () => { state.pages[view] = 1; load(view); };

    visibleColumnsFor(view).forEach((column) => {
      const label = document.createElement('label');
      label.className = 'promotion-dimension-column-option';
      const input = document.createElement('input');
      input.type = 'checkbox';
      input.checked = true;
      input.dataset.dimensionColumnKey = column.key;
      input.addEventListener('change', () => {
        const checked = $$('[data-dimension-column-key]', columnsRoot)
          .filter((node) => node.checked)
          .map((node) => node.dataset.dimensionColumnKey);
        if (!checked.length) {
          input.checked = true;
          return;
        }
        state.visible[view] = checked;
        saveVisible(view);
        if (state.data[view]) render(view, state.data[view]);
      });
      label.append(input, document.createTextNode(column.label));
      columnsRoot.append(label);
    });

    search.addEventListener('input', () => {
      clearTimeout(state.timers[view]);
      state.search[view] = search.value.trim();
      state.timers[view] = setTimeout(resetAndLoad, 300);
    });
    sort.addEventListener('change', () => { state.sort[view] = sort.value; resetAndLoad(); });
    zero.addEventListener('change', () => { state.zero[view] = zero.checked; resetAndLoad(); });
    minimum.addEventListener('input', () => {
      clearTimeout(state.timers[view]);
      state.min[view] = minimum.value;
      state.timers[view] = setTimeout(resetAndLoad, 300);
    });
    compare.addEventListener('change', () => {
      state.compare[view] = compare.checked;
      resetAndLoad();
    });
    reload.addEventListener('click', () => load(view));
    exportButton.addEventListener('click', () => exportCsv(view));
    reviewButton.addEventListener('click', () => openReview(view));
    prev.addEventListener('click', () => {
      if ((state.pages[view] || 1) <= 1) return;
      state.pages[view] -= 1;
      load(view);
    });
    next.addEventListener('click', () => {
      const page = state.pages[view] || 1;
      if (page >= (state.data[view]?.pages || 1)) return;
      state.pages[view] = page + 1;
      load(view);
    });
    window.lucide?.createIcons?.();
    return host;
  }

  function renderMessage(view, message, isError = false) {
    const host = ensurePanel(view);
    if (!host) return;
    const root = $('[data-dimension-table]', host);
    root.replaceChildren();
    const empty = document.createElement('div');
    empty.className = 'ui-empty-state';
    empty.setAttribute('role', isError ? 'alert' : 'status');
    const text = document.createElement('span');
    text.textContent = message;
    empty.append(text);
    root.append(empty);
    $('[data-dimension-count]', host).textContent = isError ? '加载失败' : '--';
    $('[data-dimension-page]', host).textContent = '--';
    const compare = $('[data-dimension-compare]', host);
    if (compare) compare.hidden = true;
  }

  function renderCompare(view, data) {
    const host = ensurePanel(view);
    if (!host) return;
    const node = $('[data-dimension-compare]', host);
    if (!node) return;
    if (!state.compare[view]) {
      node.hidden = true;
      return;
    }
    node.hidden = false;
    node.replaceChildren();
    const current = data?.summary || {};
    const previous = state.compareData[view];
    if (!previous || previous.row_count === 0 || previous.row_count == null) {
      const empty = document.createElement('span');
      empty.textContent = '上期无数据或不可比；不补 0。';
      node.append(empty);
      return;
    }
    const items = [
      ['花费', current.ad_spend, previous.ad_spend, 'money'],
      ['成交', current.attributed_payment_amount, previous.attributed_payment_amount, 'money'],
      ['ROI', current.roi, previous.roi, 'ratio'],
      ['点击', current.clicks, previous.clicks, 'number'],
    ];
    items.forEach(([label, currentValue, previousValue, kind]) => {
      const item = document.createElement('span');
      item.className = 'promotion-dimension-compare__item';
      const name = document.createElement('span');
      name.textContent = `${label}：`;
      const value = document.createElement('strong');
      value.textContent = valueText(currentValue, kind);
      const previousText = document.createElement('span');
      previousText.textContent = ` / 上期 ${valueText(previousValue, kind)}（${changeText(currentValue, previousValue)}）`;
      item.append(name, value, previousText);
      node.append(item);
    });
  }

  function render(view, data) {
    const host = ensurePanel(view);
    if (!host) return;
    const config = DIMENSIONS[view];
    const columns = visibleColumnsFor(view);
    const root = $('[data-dimension-table]', host);
    root.replaceChildren();
    const total = Number(data?.total || 0);
    const page = Number(data?.page || 1);
    const pages = Math.max(1, Math.ceil(total / Number(data?.page_size || 50)));
    $('[data-dimension-count]', host).textContent = `${total} 项`;
    $('[data-dimension-page]', host).textContent = total ? `共 ${total} 项 · 第 ${page}/${pages} 页` : '共 0 项';
    const prev = $('[data-dimension-prev]', host);
    const next = $('[data-dimension-next]', host);
    prev.disabled = page <= 1;
    next.disabled = page >= pages;
    renderCompare(view, data);
    if (!data?.rows?.length) {
      const empty = document.createElement('div');
      empty.className = 'ui-empty-state';
      const text = document.createElement('span');
      text.textContent = `${config.label}维度当前日期范围没有数据；导入对应万相台报表后显示。`;
      empty.append(text);
      root.append(empty);
      return;
    }
    const table = document.createElement('table');
    table.className = 'ui-data-table';
    table.dataset.tablePagination = 'server';
    const thead = document.createElement('thead');
    const headRow = document.createElement('tr');
    columns.forEach((column) => {
      const th = document.createElement('th');
      th.textContent = column.label;
      if (column.kind !== 'text') th.className = 'num';
      headRow.append(th);
    });
    const actionHead = document.createElement('th');
    actionHead.textContent = '操作';
    headRow.append(actionHead);
    thead.append(headRow);
    table.append(thead);
    const tbody = document.createElement('tbody');
    data.rows.forEach((row) => {
      const tr = document.createElement('tr');
      columns.forEach((column) => {
        const td = document.createElement('td');
        td.textContent = valueText(row[column.key], column.kind);
        if (column.kind !== 'text') td.className = 'num';
        if (column.key === 'dimension_name' || column.key === 'dimension_id') {
          td.title = String(row[column.key] ?? '');
        }
        tr.append(td);
      });
      const actionCell = document.createElement('td');
      const actionButton = document.createElement('button');
      actionButton.type = 'button';
      actionButton.className = 'ui-button';
      actionButton.textContent = '复制证据';
      actionButton.addEventListener('click', () => copyEvidence(view, row, data));
      actionCell.append(actionButton);
      tr.append(actionCell);
      tbody.append(tr);
    });
    if (data.summary) {
      const tr = document.createElement('tr');
      tr.className = 'ui-summary-row';
      columns.forEach((column, index) => {
        const td = document.createElement('td');
        if (index === 0) td.textContent = '合计';
        else td.textContent = valueText(data.summary[column.key], column.kind);
        if (column.kind !== 'text') td.className = 'num';
        tr.append(td);
      });
      const summaryAction = document.createElement('td');
      tr.append(summaryAction);
      tbody.append(tr);
    }
    table.append(tbody);
    root.append(table);
  }

  function exportCsv(view) {
    const host = ensurePanel(view);
    if (!host) return;
    const data = state.data[view];
    const status = $('[data-dimension-export-status]', host);
    if (!data?.rows?.length) {
      if (status) status.textContent = '当前没有可导出的数据';
      return;
    }
    const config = DIMENSIONS[view];
    const columns = visibleColumnsFor(view);
    const escape = (value) => `"${String(value ?? '').replace(/"/g, '""')}"`;
    const lines = [columns.map((column) => column.label).map(escape).join(',')];
    data.rows.forEach((row) => {
      lines.push(columns.map((column) => escape(row[column.key])).join(','));
    });
    if (data.summary) {
      lines.push(columns.map((column, index) => escape(index === 0 ? '合计' : data.summary[column.key])).join(','));
    }
    const blob = new Blob([`\ufeff${lines.join('\r\n')}`], { type: 'text/csv;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = `推广_${config.label}_${data.date_range?.start || ''}_${data.date_range?.end || ''}.csv`;
    link.click();
    URL.revokeObjectURL(url);
    if (status) status.textContent = `已导出 ${data.rows.length} 行`;
  }

  function buildParams(view, start, end, page, pageSize) {
    const config = DIMENSIONS[view];
    const params = new URLSearchParams({
      dimension: config.api,
      start,
      end,
      page: String(page),
      page_size: String(pageSize),
      sort: state.sort[view] || 'ad_spend',
      order: 'desc',
    });
    if (state.search[view]) params.set('search', state.search[view]);
    if (state.zero[view]) params.set('zero_only', '1');
    if (state.min[view]) params.set('min_spend', state.min[view]);
    return params.toString();
  }

  async function load(view) {
    const config = DIMENSIONS[view];
    if (!config) return;
    const token = (state.tokens[view] || 0) + 1;
    state.tokens[view] = token;
    const host = ensurePanel(view);
    if (!host) return;
    const { start, end } = range();
    if (!start || !end) {
      renderMessage(view, '请先选择日期范围。');
      return;
    }
    const page = state.pages[view] || 1;
    const currentQuery = buildParams(view, start, end, page, state.pageSize);
    const previous = state.compare[view] ? previousPeriod(start, end) : null;
    const previousQuery = previous
      ? buildParams(view, previous.start, previous.end, 1, 1)
      : null;
    renderMessage(view, '加载中…');
    try {
      const [body, previousBody] = await Promise.all([
        window.DemoApi.domainRequest(`/api/promotion/dimensions?${currentQuery}`),
        previousQuery
          ? window.DemoApi.domainRequest(`/api/promotion/dimensions?${previousQuery}`).catch(() => null)
          : Promise.resolve(null),
      ]);
      if (token !== state.tokens[view]) return;
      state.compareData[view] = previousBody?.data?.summary || null;
      state.data[view] = {
        ...body.data,
        pages: Math.max(1, Math.ceil(Number(body.data?.total || 0) / Number(body.data?.page_size || state.pageSize))),
      };
      state.pages[view] = Number(body.data?.page || 1);
      render(view, state.data[view]);
    } catch (error) {
      if (token !== state.tokens[view]) return;
      renderMessage(view, error.message || '维度数据加载失败', true);
    }
  }

  function init() {
    document.addEventListener('click', (event) => {
      const button = event.target.closest('[data-promotion-view]');
      if (!button) return;
      const view = button.dataset.promotionView;
      if (DIMENSIONS[view]) {
        state.view = view;
        if (!state.pages[view]) state.pages[view] = 1;
        load(view);
      } else {
        state.view = '';
      }
    });
    window.addEventListener('tmall:date-range-change', () => {
      if (!state.view) return;
      state.pages[state.view] = 1;
      load(state.view);
    });
    window.addEventListener('tmall:refresh', () => {
      if (state.view) load(state.view);
    });
    const stored = sessionStorage.getItem('promotion.view');
    if (DIMENSIONS[stored]) {
      state.view = stored;
      state.pages[stored] = 1;
      setTimeout(() => load(stored), 0);
    }
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
