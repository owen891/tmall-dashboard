// 商品×计划关系视图。基于 promotion_campaign_items 当前快照 + 计划级事实，
// 只做关系展示，不把单元级事实重复相加。
(function () {
  const state = { ready: false, rows: [], summary: null, search: '', timer: null, token: 0 };
  const $ = (selector, root = document) => root.querySelector(selector);
  const money = (value) => {
    if (value === null || value === undefined || value === '') return '--';
    const num = Number(value);
    return Number.isFinite(num) ? `¥${num.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}` : '--';
  };
  const number = (value) => {
    if (value === null || value === undefined || value === '') return '--';
    const num = Number(value);
    return Number.isFinite(num) ? num.toLocaleString('zh-CN') : '--';
  };
  const ratio = (value) => {
    if (value === null || value === undefined || value === '') return '--';
    const num = Number(value);
    return Number.isFinite(num) ? num.toFixed(2) : '--';
  };
  const percent = (value) => {
    if (value === null || value === undefined || value === '') return '--';
    const num = Number(value);
    return Number.isFinite(num) ? `${num.toFixed(2)}%` : '--';
  };
  const range = () => {
    const value = window.TmallDateRange?.getState?.() || {};
    return { start: value.startDate || '', end: value.endDate || '' };
  };
  const columns = [
    ['product_name', '商品', 'text'],
    ['product_id', '商品ID', 'text'],
    ['campaign_name', '计划', 'text'],
    ['campaign_id', '计划ID', 'text'],
    ['channel', '渠道', 'text'],
    ['plan_type', '投放方式', 'text'],
    ['ad_spend', '花费', 'money'],
    ['attributed_payment_amount', '成交', 'money'],
    ['roi', 'ROI', 'ratio'],
    ['clicks', '点击', 'number'],
    ['impressions', '展现', 'number'],
    ['ctr', '点击率', 'percent'],
    ['cpc', '平均点击花费', 'money'],
  ];
  const valueText = (value, kind) => {
    if (kind === 'money') return money(value);
    if (kind === 'ratio') return ratio(value);
    if (kind === 'percent') return percent(value);
    if (kind === 'number') return number(value);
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
  const copyEvidence = (row, data) => {
    const text = [
      '万相台商品×计划证据',
      `日期：${data.date_range?.start || '--'} 至 ${data.date_range?.end || '--'}`,
      `商品：${row.product_name || '--'}（ID ${row.product_id || '--'}）`,
      `计划：${row.campaign_name || '--'}（ID ${row.campaign_id || '--'}）`,
      `渠道：${row.channel || '--'} / 投放方式：${row.plan_type || '--'}`,
      `花费：${money(row.ad_spend)} / 成交：${money(row.attributed_payment_amount)} / ROI：${ratio(row.roi)}`,
      `点击：${number(row.clicks)} / 展现：${number(row.impressions)} / 点击率：${percent(row.ctr)} / 平均点击花费：${money(row.cpc)}`,
      `报表批次：${row.source_batch_id || '--'}`,
      '口径：基于计划商品当前快照 + 计划级事实；多商品计划整体计入，不做均摊。',
    ].join('\n');
    const host = ensurePanel();
    const status = host ? $('[data-relation-export-status]', host) : null;
    copyText(text).then((ok) => { if (status) status.textContent = ok ? '证据已复制' : '复制失败'; });
  };
  const openReview = () => {
    const end = state.summaryDate || range().end;
    if (!end) return;
    const month = String(end).slice(0, 7);
    window.open(`/period-review?period_type=month&period_key=${encodeURIComponent(month)}`, '_blank', 'noopener');
  };
  function ensurePanel() {
    const host = $('[data-promotion-view-panel="relations"]');
    if (!host) return null;
    if (host.dataset.relationReady === '1') return host;
    host.innerHTML = `
      <section class="ui-panel promotion-dimension-panel" aria-label="商品与计划关系">
        <div class="panel__header">
          <div><h3 class="panel__title">商品 ↔ 计划关系</h3><p class="panel__hint">基于计划商品当前快照 + 计划级事实；只展示已确认的精确关系，不做均摊。</p></div>
          <div class="panel__actions"><span class="ui-badge ui-badge--info" data-relation-count>--</span></div>
        </div>
        <div class="ui-table-toolbar promotion-dimension-toolbar">
          <div class="ui-table-toolbar__main">
            <input class="input" data-relation-search placeholder="搜索商品、计划或ID" aria-label="搜索商品、计划或ID">
          </div>
          <div class="ui-table-toolbar__side">
            <span class="ui-table-toolbar__summary" data-relation-export-status></span>
            <button class="ui-button" type="button" data-relation-export><i data-lucide="download"></i>导出当前页</button>
            <button class="ui-button" type="button" data-relation-review><i data-lucide="calendar"></i>打开复盘</button>
            <button class="ui-button" type="button" data-relation-reload><i data-lucide="refresh-cw"></i>刷新关系</button>
          </div>
        </div>
        <div class="ui-table-wrap" data-relation-table><div class="ui-empty-state"><span>加载中…</span></div></div>
        <div class="promotion-dimension-footer"><span data-relation-page>--</span></div>
      </section>`;
    host.dataset.relationReady = '1';
    const search = $('[data-relation-search]', host);
    search.addEventListener('input', () => {
      clearTimeout(state.timer);
      state.search = search.value.trim();
      state.timer = setTimeout(load, 300);
    });
    $('[data-relation-reload]', host).addEventListener('click', load);
    $('[data-relation-export]', host).addEventListener('click', exportCsv);
    $('[data-relation-review]', host).addEventListener('click', openReview);
    window.lucide?.createIcons?.();
    return host;
  }

  function renderMessage(message, isError = false) {
    const host = ensurePanel();
    if (!host) return;
    const root = $('[data-relation-table]', host);
    root.replaceChildren();
    const empty = document.createElement('div');
    empty.className = 'ui-empty-state';
    empty.setAttribute('role', isError ? 'alert' : 'status');
    const text = document.createElement('span');
    text.textContent = message;
    empty.append(text);
    root.append(empty);
    $('[data-relation-count]', host).textContent = isError ? '加载失败' : '--';
    $('[data-relation-page]', host).textContent = '--';
  }

  function render(data) {
    const host = ensurePanel();
    if (!host) return;
    const root = $('[data-relation-table]', host);
    root.replaceChildren();
    const rows = data?.rows || [];
    const total = Number(data?.total || rows.length || 0);
    const multiProduct = rows.some((row) => Number(row.campaign_product_count) > 1);
    const multiHint = multiProduct ? ' · 多商品计划行不可相加，合计按计划去重' : '';
    $('[data-relation-count]', host).textContent = `${total} 组关系`;
    $('[data-relation-page]', host).textContent = total
      ? `共 ${total} 组 · 花费 ${money(data.summary?.ad_spend)} · ROI ${ratio(data.summary?.roi)}${multiHint}`
      : '共 0 组';
    if (!rows.length) {
      const empty = document.createElement('div');
      empty.className = 'ui-empty-state';
      const text = document.createElement('span');
      text.textContent = '当前日期范围没有已确认的商品×计划关系；计划商品映射或计划事实缺失时为空。';
      empty.append(text);
      root.append(empty);
      return;
    }
    const table = document.createElement('table');
    table.className = 'ui-data-table';
    table.dataset.tablePagination = 'server';
    const thead = document.createElement('thead');
    const headRow = document.createElement('tr');
    columns.forEach(([, label, kind]) => {
      const th = document.createElement('th');
      th.textContent = label;
      if (kind !== 'text') th.className = 'num';
      headRow.append(th);
    });
    const actionHead = document.createElement('th');
    actionHead.textContent = '操作';
    headRow.append(actionHead);
    thead.append(headRow);
    table.append(thead);
    const tbody = document.createElement('tbody');
    rows.forEach((row) => {
      const tr = document.createElement('tr');
      columns.forEach(([key, , kind]) => {
        const td = document.createElement('td');
        td.textContent = valueText(row[key], kind);
        if (kind !== 'text') td.className = 'num';
        if (key === 'product_name' || key === 'campaign_name') td.title = String(row[key] ?? '');
        tr.append(td);
      });
      const actionCell = document.createElement('td');
      const actionButton = document.createElement('button');
      actionButton.type = 'button';
      actionButton.className = 'ui-button';
      actionButton.textContent = '复制证据';
      actionButton.addEventListener('click', () => copyEvidence(row, data));
      actionCell.append(actionButton);
      tr.append(actionCell);
      tbody.append(tr);
    });
    if (data.summary) {
      const tr = document.createElement('tr');
      tr.className = 'ui-summary-row';
      columns.forEach(([key, , kind], index) => {
        const td = document.createElement('td');
        if (index === 0) td.textContent = '合计';
        else td.textContent = valueText(data.summary[key], kind);
        if (kind !== 'text') td.className = 'num';
        tr.append(td);
      });
      const summaryAction = document.createElement('td');
      tr.append(summaryAction);
      tbody.append(tr);
    }
    table.append(tbody);
    root.append(table);
    state.rows = rows;
    state.summary = data.summary || null;
    state.summaryDate = data.date_range?.end || range().end || '';
  }

  function exportCsv() {
    const host = ensurePanel();
    if (!host) return;
    const status = $('[data-relation-export-status]', host);
    if (!state.rows.length) {
      if (status) status.textContent = '当前没有可导出的数据';
      return;
    }
    const escape = (value) => `"${String(value ?? '').replace(/"/g, '""')}"`;
    const lines = [columns.map(([, label]) => label).map(escape).join(',')];
    state.rows.forEach((row) => {
      lines.push(columns.map(([key]) => escape(row[key])).join(','));
    });
    if (state.summary) {
      lines.push(columns.map(([key], index) => escape(index === 0 ? '合计' : state.summary[key])).join(','));
    }
    const blob = new Blob([`\ufeff${lines.join('\r\n')}`], { type: 'text/csv;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = `商品计划关系_${range().start || ''}_${range().end || ''}.csv`;
    link.click();
    URL.revokeObjectURL(url);
    if (status) status.textContent = `已导出 ${state.rows.length} 行`;
  }

  async function load() {
    const host = ensurePanel();
    if (!host) return;
    const { start, end } = range();
    if (!start || !end) {
      renderMessage('请先选择日期范围。');
      return;
    }
    const token = ++state.token;
    const params = new URLSearchParams({ start, end });
    if (state.search) params.set('search', state.search);
    renderMessage('加载中…');
    try {
      const body = await window.DemoApi.domainRequest(`/api/promotion/relations?${params.toString()}`);
      if (token !== state.token) return;
      render(body.data);
    } catch (error) {
      if (token !== state.token) return;
      renderMessage(error.message || '商品×计划关系加载失败', true);
    }
  }

  function init() {
    document.addEventListener('click', (event) => {
      const button = event.target.closest('[data-promotion-view="relations"]');
      if (button) {
        ensurePanel();
        load();
      }
    });
    window.addEventListener('tmall:date-range-change', () => {
      const panel = document.querySelector('[data-promotion-view-panel="relations"]');
      if (panel && !panel.hidden) load();
    });
    window.addEventListener('tmall:refresh', () => {
      const panel = document.querySelector('[data-promotion-view-panel="relations"]');
      if (panel && !panel.hidden) load();
    });
    const stored = sessionStorage.getItem('promotion.view');
    if (stored === 'relations') setTimeout(load, 0);
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
