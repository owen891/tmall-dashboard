(function () {
  const T = window.TmallUI;
  const escapeHtml = window.DemoFormat?.escapeHtml
    ? window.DemoFormat.escapeHtml
    : (value) => String(value ?? '').replace(/[&<>"']/g, (char) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[char]);

  const state = { start: '', end: '', productId: '', currentItem: null, products: [], detail: null, requestId: 0, listSummary: {}, detailKeys: null, columnsModal: null, pickerModal: null, candidateItems: [] };

  const money = (value) => (value == null ? '--' : `¥${Number(value).toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`);
  const moneyShort = (value) => {
    if (value == null) return '--';
    const num = Number(value);
    if (Math.abs(num) >= 10000) return `¥${(num / 10000).toFixed(2)}万`;
    return `¥${num.toLocaleString('zh-CN', { maximumFractionDigits: 0 })}`;
  };
  const number = (value) => (value == null ? '--' : Number(value).toLocaleString('zh-CN', { maximumFractionDigits: 0 }));
  const percent = (value) => (value == null ? '--' : `${(Number(value) * 100).toFixed(2)}%`);
  const ratio = (value) => (value == null ? '--' : Number(value).toFixed(2));
  // 合计行里「本来就不该有合计」的列，用这个符号代替 --，避免被误读成数据缺失。
  const footNote = (label, hint) => {
    const node = T.create('span', 'ct-foot-note', '—');
    node.title = `${label}：${hint}`;
    node.setAttribute('aria-label', `${label}：${hint}`);
    return node;
  };
  const iso = (date) => `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`;
  const shiftDays = (date, days) => { const next = new Date(date); next.setDate(next.getDate() + days); return next; };
  const shortDate = (value) => (value ? String(value).slice(5) : '--');

  function tone(value, { invert = false } = {}) {
    if (value == null || Number.isNaN(Number(value))) return 'ct-tone--flat';
    if (Number(value) === 0) return 'ct-tone--flat';
    const positive = invert ? Number(value) < 0 : Number(value) > 0;
    return positive ? 'ct-tone--up' : 'ct-tone--down';
  }

  // 列分组只影响表头视觉：第一段不分组，之后每段一个跨列表头，
  // 让「流量来源 / 转化 / 成交与利润 / 推广」四块一眼分得开。
  const DETAIL_COLUMNS = [
    { key: 'date', label: '日期', rowHeader: true, className: 'ct-col-date', required: true },
    // 序号和比率型指标没有「合计」，但直接渲染 -- 会被当成数据缺失。
    // 合计行改渲染一个带 title 的说明符号，鼠标悬停能读到原因。
    { key: 'day_index', label: '第N天', numeric: true, render: (value, row, rowIndex, columnIndex, isFooter) => (isFooter ? footNote('序号', '第 N 天是序号，不做合计') : (value == null ? '--' : String(value))) },

    { key: 'search_visitors', label: '搜索', numeric: true, group: '流量来源', render: (value) => number(value) },
    { key: 'visitors', label: '访客', numeric: true, group: '流量来源', render: (value) => number(value) },
    { key: 'recommend_visitors', label: '手淘推荐', numeric: true, group: '流量来源', render: (value) => number(value) },
    { key: 'keyword_visitors', label: '直通车', numeric: true, group: '流量来源', render: (value) => number(value) },
    { key: 'crowd_visitors', label: '引力魔方', numeric: true, group: '流量来源', render: (value) => number(value) },

    { key: 'conversion_rate', label: '转化率', numeric: true, group: '转化', render: (value) => percent(value) },
    { key: 'search_conversion_rate', label: '搜索转化率', numeric: true, group: '转化', render: (value, row, rowIndex, columnIndex, isFooter) => (isFooter ? footNote('比率', '比率型指标不能相加，请看上面的日值') : percent(value)) },
    { key: 'cart_users', label: '加购', numeric: true, group: '转化', render: (value) => number(value) },
    { key: 'cart_rate', label: '加购率', numeric: true, group: '转化', render: (value) => percent(value) },
    { key: 'cart_qty', label: '加购件数', numeric: true, group: '转化', render: (value) => number(value) },
    { key: 'fav_users', label: '收藏', numeric: true, group: '转化', render: (value) => number(value) },
    { key: 'orders', label: '单量', numeric: true, group: '转化', render: (value) => number(value) },
    { key: 'average_order_value', label: '客单价', numeric: true, group: '转化', render: (value) => money(value) },
    { key: 'uv_value', label: 'UV价值', numeric: true, group: '转化', render: (value) => money(value) },

    { key: 'gsv', label: '成交金额', numeric: true, group: '成交与利润', render: (value) => money(value) },
    { key: 'operating_profit', label: '利润', numeric: true, group: '成交与利润', render: (value) => T.create('span', tone(value), money(value)) },
    { key: 'gross_margin', label: '毛利率', numeric: true, group: '成交与利润', render: (value) => percent(value) },
    { key: 'refund_amount', label: '退款', numeric: true, group: '成交与利润', render: (value) => money(value) },

    { key: 'ad_spend', label: '总花费', numeric: true, group: '推广', render: (value) => money(value) },
    { key: 'expense_ratio', label: '投入占比', numeric: true, group: '推广', render: (value) => percent(value) },
    { key: 'total_roi', label: '总投产', numeric: true, group: '推广', render: (value) => ratio(value) },
    { key: 'direct_roi', label: '直接投产', numeric: true, group: '推广', render: (value) => ratio(value) },
    { key: 'ad_cart_rate', label: '推广加购率', numeric: true, group: '推广', render: (value) => percent(value) },
    { key: 'cart_cost', label: '加购成本', numeric: true, group: '推广', render: (value) => money(value) },
    { key: 'new_buyer_cost', label: '拉新成本', numeric: true, group: '推广', render: (value) => money(value) },
  ];

  // 默认 19 列：飞书原表的指标全在，另加推广四件套。序号（第N天）、搜索转化率、
  // 客单价、毛利率、加购件数、收藏这 6 列默认不选——前四个是派生值、后两个用得少，
  // 全开是 27 列，1360px 里要横拖 369px 才看得完，扫一天的表反而更慢。
  // 需要时在「字段」里勾回来，选择记在本机。
  const DEFAULT_DETAIL_KEYS = [
    'date',
    'search_visitors', 'visitors', 'recommend_visitors', 'keyword_visitors', 'crowd_visitors',
    'conversion_rate', 'cart_users', 'cart_rate', 'orders',
    'gsv', 'operating_profit', 'refund_amount',
    'ad_spend', 'expense_ratio', 'total_roi', 'direct_roi', 'cart_cost', 'new_buyer_cost',
  ];
  // 列集合变了，旧 key 里的 23 列会让老浏览器一直看到旧布局，换版本号让默认值生效一次。
  const COLUMN_STORAGE_KEY = 'core-tracking.detail-columns.v2';

  // 核心款清单用 T.table 渲染，一行一款；主图放进首列，既能看图又能横向比数。
  const PRODUCT_COLUMNS = [
    { key: 'title', label: '款', rowHeader: true, className: 'ct-col-product', render: (value, row, rowIndex, columnIndex, isFooter) => (isFooter ? T.create('span', 'ct-foot-label', '合计') : productCell(row)) },
    { key: 'gsv', label: '成交金额', numeric: true, render: (value) => money(value) },
    { key: 'ad_spend', label: '花费', numeric: true, render: (value) => money(value) },
    { key: 'operating_profit', label: '利润', numeric: true, render: (value) => T.create('span', tone(value), money(value)) },
    { key: 'ad_roi', label: '总投产', numeric: true, render: (value) => ratio(value) },
    { key: 'cart_cost', label: '加购成本', numeric: true, render: (value) => money(value) },
    { key: 'new_buyer_cost', label: '拉新成本', numeric: true, render: (value) => money(value) },
    { key: 'trend', label: '近 7 天成交', className: 'ct-col-trend', render: (value, row, rowIndex, columnIndex, isFooter) => (isFooter ? '' : sparkline(value)) },
  ];

  function readStoredColumns() {
    try {
      const raw = window.localStorage?.getItem(COLUMN_STORAGE_KEY);
      if (!raw) return null;
      const keys = JSON.parse(raw);
      if (!Array.isArray(keys)) return null;
      const known = new Set(DETAIL_COLUMNS.map((column) => column.key));
      const valid = keys.filter((key) => known.has(key));
      return valid.length ? valid : null;
    } catch (error) {
      return null;
    }
  }

  function persistColumns(keys) {
    try {
      window.localStorage?.setItem(COLUMN_STORAGE_KEY, JSON.stringify(keys));
    } catch (error) {
      // 隐私模式 / 配额满时静默降级为仅本次会话有效。
    }
  }

  /** 把字段 key 列表按 DETAIL_COLUMNS 的固定顺序归位，保证同组字段相邻、日期在首列。 */
  function canonicalOrder(keys) {
    const rank = new Map(DETAIL_COLUMNS.map((column, index) => [column.key, index]));
    return [...new Set(keys)]
      .filter((key) => rank.has(key))
      .sort((a, b) => rank.get(a) - rank.get(b));
  }

  /** 按用户选择返回列定义，顺序固定为分组顺序。 */
  function activeDetailColumns() {
    const byKey = new Map(DETAIL_COLUMNS.map((column) => [column.key, column]));
    const columns = canonicalOrder(state.detailKeys || DEFAULT_DETAIL_KEYS)
      .map((key) => byKey.get(key))
      .filter(Boolean);
    return columns.length ? columns : DETAIL_COLUMNS;
  }

  function detailFieldGroups() {
    const order = ['基础', '流量来源', '转化', '成交与利润', '推广'];
    const buckets = new Map(order.map((label) => [label, []]));
    DETAIL_COLUMNS.forEach((column) => {
      const label = column.group || '基础';
      if (!buckets.has(label)) buckets.set(label, []);
      buckets.get(label).push({ key: column.key, label: column.label, required: Boolean(column.required) });
    });
    return [...buckets.entries()]
      .filter(([, fields]) => fields.length)
      .map(([label, fields]) => ({ label, fields }));
  }

  /** 给 T.table 生成的两行以上表头补一行跨列分组标题。 */
  function applyGroups(tableWrap, columns) {
    const table = tableWrap.querySelector('table');
    if (!table) return;
    const groups = [];
    columns.forEach((column) => {
      const label = column.group || '';
      const last = groups[groups.length - 1];
      if (last && last.label === label) last.span += 1;
      else groups.push({ label, span: 1 });
    });
    if (groups.filter((group) => group.label).length === 0) return;
    const head = table.querySelector('thead');
    if (!head) return;
    table.classList.add('has-groups');
    const row = document.createElement('tr');
    row.className = 'ct-group-row';
    groups.forEach((group) => {
      const cell = document.createElement('th');
      cell.colSpan = group.span;
      cell.scope = 'colgroup';
      if (group.label) cell.textContent = group.label;
      else cell.className = 'ct-group-blank';
      row.append(cell);
    });
    head.prepend(row);
  }

  function sparkline(values, { width = 92, height = 28 } = {}) {
    const wrap = document.createElement('span');
    wrap.className = 'ct-spark';
    const series = (values || []).map(Number).filter((value) => !Number.isNaN(value));
    if (series.length < 2) {
      wrap.append(T.create('span', 'ct-spark-empty', '趋势待积累'));
      return wrap;
    }
    const pad = 3;
    const max = Math.max(...series);
    const min = Math.min(...series);
    const span = max - min || 1;
    const step = (width - pad * 2) / (series.length - 1);
    const points = series.map((value, index) => {
      const x = pad + index * step;
      const y = height - pad - ((value - min) / span) * (height - pad * 2);
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    });
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('viewBox', `0 0 ${width} ${height}`);
    svg.setAttribute('class', 'ct-spark-svg');
    svg.setAttribute('aria-hidden', 'true');
    const line = document.createElementNS('http://www.w3.org/2000/svg', 'polyline');
    line.setAttribute('points', points.join(' '));
    line.setAttribute('class', 'ct-spark-line');
    svg.append(line);
    wrap.append(svg);
    return wrap;
  }

  function thumbnail(url, { size = 48, className = 'ct-thumb' } = {}) {
    const frame = document.createElement('span');
    frame.className = className;
    frame.style.setProperty('--ct-thumb-size', `${size}px`);
    if (!url) {
      frame.classList.add('is-empty');
      frame.append(T.create('span', 'ct-thumb-fallback', '无图'));
      return frame;
    }
    const img = document.createElement('img');
    img.src = url;
    img.alt = '';
    img.loading = 'lazy';
    img.decoding = 'async';
    img.addEventListener('error', () => {
      frame.classList.add('is-empty');
      frame.replaceChildren(T.create('span', 'ct-thumb-fallback', '无图'));
    }, { once: true });
    frame.append(img);
    return frame;
  }

  /**
   * 清单首列的「主图 + 款名」单元格。用原生 button 承载选中语义，
   * 这样键盘 Enter/Space 天然可用，不需要给 <tr> 加 role="button" 破坏表格语义。
   */
  function productCell(item) {
    const trigger = document.createElement('button');
    trigger.type = 'button';
    trigger.className = 'ct-product';
    trigger.dataset.ctRow = item.product_id;
    trigger.setAttribute('aria-pressed', 'false');
    trigger.append(thumbnail(item.image_url, { size: 40, className: 'ct-thumb ct-thumb--row' }));
    const box = document.createElement('span');
    box.className = 'ct-product-text';
    box.append(T.create('span', 'ct-product-name', item.title || item.product_id));
    const subParts = [];
    if (item.list_date) subParts.push(`上架 ${String(item.list_date).slice(5)}`);
    subParts.push(`访客 ${number(item.visitors)}`);
    const sub = T.create('span', 'ct-product-sub', subParts.join(' · '));
    // 亏损款要一眼看得出来：利润列只把数字染红，扫表时很容易漏掉，
    // 而亏损款恰恰是最需要当天处理的。徽标并进副信息同一行——单独占一行会把
    // 这一行的行高从 40 撑到 60，五行表里只有一行高，看着像错位。
    if (Number(item.operating_profit) < 0) {
      sub.append(T.badge('亏损', 'danger'));
    }
    box.append(sub);
    trigger.append(box);
    return trigger;
  }

  function buildShell() {
    const root = document.querySelector('[data-ct-page]');
    if (!root) return;
    root.replaceChildren();
    state.detailKeys = readStoredColumns() || [...DEFAULT_DETAIL_KEYS];

    const refresh = T.button({ label: '刷新', icon: 'refresh-cw', variant: 'secondary' });
    refresh.dataset.ctRefresh = 'true';

    const header = T.pageHeader({
      title: '核心款追踪',
      description: '按天还原核心款的流量来源、转化效率与推广投入，看清哪一天、哪一项在掉。',
      scope: '基础盘取商品日报，流量来源取生意参谋渠道树，推广盘取万相台；总投产=归因成交/花费，直接投产=直接成交/花费。',
      actions: refresh,
    });

    // 区间完全跟随顶部「统计时间」选择器，页内不再自带日期输入，
    // 避免两处时间控件打架。优先级：URL 参数（跨页跳转契约，
    // navigation.js 白名单含 start/end）> 状态仓已就绪的区间 > 近 30 天。
    const today = new Date();
    const params = new URLSearchParams(window.location.search);
    const shared = window.TmallDateRange?.getState?.() || {};
    state.end = params.get('end') || shared.endDate || iso(today);
    state.start = params.get('start') || shared.startDate || iso(shiftDays(today, -29));

    // 「选择商品」入口收进追踪款面板标题栏：清单本身就是选款器（点行即切），
    // 弹窗只用来从全店捞款、并用行内星标标记/取消核心款。
    const pickerButton = T.button({ label: '选择商品', icon: 'search', variant: 'secondary', size: 'sm' });
    pickerButton.dataset.ctPicker = 'true';
    pickerButton.setAttribute('aria-haspopup', 'dialog');
    const listTools = document.createElement('div');
    listTools.append(pickerButton);

    const listPanel = T.panel({ title: '追踪款', hint: '点任意一行切换下方逐日明细，汇总在表格末行', tools: listTools, className: 'ct-panel--flush' });
    const listBody = listPanel.querySelector('.ui-panel__body');
    const listMeta = document.createElement('div');
    listMeta.className = 'ct-panel-meta';
    listMeta.dataset.ctListMeta = 'true';
    const listHost = document.createElement('div');
    listHost.className = 'ct-list';
    listHost.dataset.ctList = 'true';
    listBody.append(listMeta, listHost);

    const columnsButton = T.button({ label: '字段', variant: 'secondary', size: 'sm' });
    columnsButton.dataset.ctColumns = 'true';
    const dailyTools = document.createElement('div');
    dailyTools.append(columnsButton);
    const dailyPanel = T.panel({ title: '逐日追踪', hint: '一行一天，合计行在表尾', tools: dailyTools, className: 'ct-panel--flush' });
    const dailyBody = dailyPanel.querySelector('.ui-panel__body');
    const dailyHead = document.createElement('div');
    dailyHead.className = 'ct-detail-head';
    dailyHead.dataset.ctDailyHead = 'true';
    const dailyMeta = document.createElement('div');
    dailyMeta.className = 'ct-panel-meta';
    dailyMeta.dataset.ctDailyMeta = 'true';
    const dailyHost = document.createElement('div');
    dailyHost.className = 'ct-scroll';
    dailyHost.dataset.ctDaily = 'true';
    dailyBody.append(dailyHead, dailyMeta, dailyHost);

    // 「待整改方案」：原飞书表每个核心款都有一块文字结论（内功/付费/定位 + 待整改方案）。
    // 这里复用已有的商品备注接口（/api/notes）把它落到 product_notes 表，
    // 不再另建表；切换核心款时自动带出该款的备注。
    const planPanel = T.panel({ title: '待整改方案', hint: '记录当前这款要改什么，换款时自动带出该款的记录' });
    const planBody = planPanel.querySelector('.ui-panel__body');
    const planList = document.createElement('div');
    planList.className = 'ct-plan-list';
    planList.dataset.ctPlanList = 'true';
    const planForm = document.createElement('div');
    planForm.className = 'ct-plan-form';
    const planInput = document.createElement('input');
    planInput.type = 'text';
    planInput.className = 'input';
    planInput.placeholder = '例如：主图第二张换场景图，直通车加 2 个精准词';
    planInput.setAttribute('aria-label', '新增待整改方案');
    planInput.dataset.ctPlanInput = 'true';
    const planAdd = T.button({ label: '添加', size: 'sm' });
    planAdd.dataset.ctPlanAdd = 'true';
    planForm.append(planInput, planAdd);
    planBody.append(planList, planForm);

    // 面板头统一带一行 hint：四块面板并列时，只有这一块高 49px、其余 75px，
    // 差一眼就看得出没对齐。hint 顺带把「为什么有缺口」讲清楚。
    const notesPanel = T.panel({ title: '口径与缺口', hint: '口径按支付金额统一；标 -- 的是当天没采到，不是 0' });
    const notes = document.createElement('ul');
    notes.className = 'ct-notes';
    [
      '搜索=搜索访客，访客=商品访客数，手淘推荐/直通车/引力魔方=生意参谋流量来源的渠道访客数。',
      '流量来源是多触点口径，同一访客可被多个渠道计入，所以「搜索+手淘推荐+直通车+引力魔方」之和可能大于总访客，这不是数据错误。',
      '加购=加购人数，加购件数=加购件数，收藏=收藏人数，单量=支付买家数，退款=退款金额，利润=经营利润。',
      '成交金额=支付金额（买家实付，未扣退款），也就是常说的「坑产」，不是净销；净销=成交金额-退款。清单、逐日表、合计行三处都是支付口径，只有「投入占比」的分母用净销。',
      '转化率=单量/访客，客单价=成交金额/单量，加购率=加购/访客，UV价值=成交金额/访客，投入占比=总花费/(成交金额-退款)，毛利率=毛利/成交金额。',
      '总花费优先取万相台 channel=全部 的花费，缺失时回退商品日报花费；总投产=归因成交/花费，直接投产=直接成交/花费。',
      '推广加购率=推广加购数/推广点击量，加购成本=总花费/推广加购数，拉新成本=总花费/推广新客数。',
      '加购成本与拉新成本的分母统一用万相台推广盘口径，单款行、清单合计行、逐日合计行三处一致，可以逐行相加核对。',
      '某天流量来源未采集时该行显示为空而不是 0，避免把缺失读成没有；页面顶部会标注数据截至哪一天。',
      '核心款优先取打了「核心款」标签的商品，区间内零成交的也会保留在清单里；未打标签时按区间成交金额 Top N 兜底，清单标题会标明当前模式。',
    ].forEach((text) => notes.append(T.create('li', '', text)));
    notesPanel.querySelector('.ui-panel__body').append(notes);

    const stateNode = T.create('div', 'ct-state', '加载中…');
    stateNode.dataset.ctState = 'true';
    stateNode.setAttribute('role', 'status');
    stateNode.setAttribute('aria-live', 'polite');

    root.append(header, stateNode, listPanel, dailyPanel, planPanel, notesPanel);

    refresh.addEventListener('click', () => load());
    pickerButton.addEventListener('click', () => openPicker());
    columnsButton.addEventListener('click', () => openColumnsDialog());
    planAdd.addEventListener('click', () => addPlan());
    planInput.addEventListener('keydown', (event) => {
      if (event.key === 'Enter') {
        event.preventDefault();
        addPlan();
      }
    });
    listHost.addEventListener('click', (event) => {
      const trigger = event.target.closest('.ct-product');
      if (!trigger) return;
      selectProduct(trigger.dataset.ctRow);
    });
    planList.addEventListener('click', (event) => {
      const remove = event.target.closest('[data-ct-plan-delete]');
      if (!remove) return;
      removePlan(remove.dataset.ctPlanDelete);
    });
  }

  function setStateText(text, isError = false) {
    const node = document.querySelector('[data-ct-state]');
    if (!node) return;
    node.textContent = text;
    node.className = isError ? 'ct-state is-error' : 'ct-state';
  }

  function markSelected() {
    document.querySelectorAll('.ct-product').forEach((trigger) => {
      const active = trigger.dataset.ctRow === state.productId;
      trigger.setAttribute('aria-pressed', active ? 'true' : 'false');
      const row = trigger.closest('tr');
      if (row) row.classList.toggle('is-selected', active);
    });
    // 选款弹窗开着时，同步每行星标与「核心款」徽标，避免标记后弹窗内还是旧状态。
    // 判定用行自己的 `data-ct-candidate-core`：清单只含前 N 款，用
    // `state.products.some()` 会把清单外的核心款误显示成未标记。
    document.querySelectorAll('[data-ct-candidate]').forEach((node) => {
      const isCore = node.dataset.ctCandidateCore === 'true';
      const star = node.querySelector('[data-ct-candidate-star]');
      if (star) {
        star.setAttribute('aria-pressed', isCore ? 'true' : 'false');
        star.setAttribute('aria-label', isCore ? '取消核心款标记' : '标为核心款');
        star.classList.toggle('is-on', isCore);
        star.textContent = isCore ? '★' : '☆';
      }
      const badge = node.querySelector('[data-ct-candidate-badge]');
      if (isCore && !badge) {
        const created = T.badge('核心款', 'brand');
        created.dataset.ctCandidateBadge = 'true';
        node.querySelector('.ct-candidate-copy')?.append(created);
      } else if (!isCore && badge) {
        badge.remove();
      }
    });
  }

  /** 逐日字段选择：复用全站的 ui-field-selector，勾选即生效并持久化到本机。 */
  function openColumnsDialog() {
    if (!T.fieldSelector) {
      setStateText('字段选择组件未加载，请刷新页面', true);
      return;
    }
    if (state.columnsModal) {
      state.columnsModal.open();
      return;
    }
    const selectorRoot = document.createElement('div');
    const handle = T.modal({
      title: '逐日字段',
      description: '勾选要展示的字段；列顺序按分组固定，「日期」固定为首列。',
      body: selectorRoot,
      size: 'lg',
    });
    state.columnsModal = handle;
    let selector = null;
    selector = T.fieldSelector({
      root: selectorRoot,
      groups: detailFieldGroups(),
      selected: activeDetailColumns().map((column) => column.key),
      availableTitle: '可选字段',
      availableHint: '勾选后立即生效',
      previewTitle: '已选字段',
      previewHint: '按表格列顺序展示',
      optionDataAttribute: 'data-ct-field-key',
      previewDataAttribute: 'data-ct-field-preview',
      onChange: (next) => {
        if (!next || !next.length) return;
        // 分组表头依赖「同组字段相邻」，所以勾选结果要按固定顺序归位；
        // setSelected 默认不回调 onChange，不会造成循环。
        const ordered = canonicalOrder(next);
        state.detailKeys = ordered;
        persistColumns(ordered);
        renderDetail(state.detail);
        if (ordered.join(',') !== next.join(',')) selector?.setSelected(ordered);
      },
    });
    handle.open();
  }

  function toast(message) {
    if (window.DemoShell?.showToast) window.DemoShell.showToast(message);
  }

  /**
   * 标记/取消核心款。入口在选款弹窗每行的星标上：
   * 已打标签的再点一次即取消，没打的点一下即加入清单。
   *
   * 「当前是否已标记」以该行自己的 `data-ct-candidate-core` 为准，不能拿
   * `state.products.some()` 判断 —— 清单只取前 N 款，超出 N 的核心款不在
   * `state.products` 里，用它判断会把「取消标记」错发成「再次标记」。
   */
  async function toggleCore(productId) {
    if (!productId) return;
    const row = document.querySelector(`[data-ct-candidate="${productId}"]`);
    const isCore = row ? row.dataset.ctCandidateCore === 'true'
      : state.products.some((item) => item.product_id === productId);
    const method = isCore ? 'DELETE' : 'POST';
    const star = row?.querySelector('[data-ct-candidate-star]');
    if (star) star.disabled = true;
    try {
      const payload = await window.DemoApi.request('/api/products/batch-tags', {
        method,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ product_ids: [productId], tag: '核心款' }),
      });
      const data = (payload && payload.data) || {};
      const changed = Number((isCore ? data.deleted_count : data.affected_count) || 0);
      let message;
      if (isCore) {
        message = changed > 0 ? '已取消核心款，已从清单移除' : '该商品本来就不在核心款清单里';
      } else {
        message = changed > 0 ? '已标为核心款，已加入清单' : '该商品已经在核心款清单里';
      }
      // 先把这一行的真值翻过来，再重取清单；否则 `load()` 期间若用户
      // 再点一次星标，仍会按旧状态发出同一个方向的请求。
      if (row) row.dataset.ctCandidateCore = isCore ? 'false' : 'true';
      toast(message);
      await load();
      setStateText(message);
    } catch (error) {
      toast(`标记失败：${error.message}`);
      setStateText(`标记失败：${error.message}`, true);
    } finally {
      if (star) star.disabled = false;
    }
  }

  /** 状态栏文案：数据截至 + 清单模式 + 当前是否在看非核心款。 */
  function renderStateText() {
    const rows = (state.detail && state.detail.rows) || [];
    const lastDay = rows.length ? rows[rows.length - 1].date : null;
    const coverage = lastDay ? `数据截至 ${lastDay}` : (state.end ? `区间至 ${state.end}` : '数据区间未知');
    const parts = [coverage];
    if (state.modeText) parts.push(state.modeText);
    if (state.products.length) parts.push(`共 ${state.products.length} 款核心款`);
    const viewingCore = state.products.some((item) => item.product_id === state.productId);
    if (state.productId && !viewingCore) parts.push('当前查看非核心款');
    setStateText(parts.join(' · '));
  }

  /** 打开选款弹窗：全店候选，带主图、支持搜索，不限于已打「核心款」标签的商品。 */
  function openPicker() {
    if (state.pickerModal) {
      state.pickerModal.open();
      loadCandidates(state.pickerSearch?.value || '');
      return;
    }
    const search = document.createElement('input');
    search.type = 'search';
    search.className = 'input ct-picker-search';
    search.placeholder = '搜索商品标题或商品 ID';
    search.dataset.ctPickerSearch = 'true';

    const host = document.createElement('div');
    host.className = 'ct-picker-list';
    host.dataset.ctPickerList = 'true';

    const body = document.createElement('div');
    body.className = 'ct-picker-body';
    body.append(search, host);

    const handle = T.modal({
      title: '选择追踪商品',
      description: '点整行切换要追踪的商品；点行尾星标把该款加入或移出核心款清单。',
      body,
      size: 'lg',
    });
    state.pickerModal = handle;
    state.pickerSearch = search;
    state.pickerHost = host;

    let timer = null;
    search.addEventListener('input', () => {
      window.clearTimeout(timer);
      timer = window.setTimeout(() => loadCandidates(search.value), 260);
    });
    host.addEventListener('click', (event) => {
      const star = event.target.closest('[data-ct-candidate-star]');
      if (star) {
        event.preventDefault();
        event.stopPropagation();
        const row = star.closest('[data-ct-candidate]');
        toggleCore(row?.dataset.ctCandidate);
        return;
      }
      const row = event.target.closest('[data-ct-candidate]');
      if (!row) return;
      const productId = row.dataset.ctCandidate;
      if (!productId) return;
      handle.close();
      selectProduct(productId);
    });
    host.addEventListener('keydown', (event) => {
      if (event.key !== 'Enter' && event.key !== ' ') return;
      const row = event.target.closest('[data-ct-candidate]');
      if (!row || event.target.closest('[data-ct-candidate-star]')) return;
      event.preventDefault();
      handle.close();
      selectProduct(row.dataset.ctCandidate);
    });
    handle.open();
    loadCandidates('');
  }

  /** 拉取选款弹窗的候选列表。 */
  async function loadCandidates(query) {
    const host = state.pickerHost || document.querySelector('[data-ct-picker-list]');
    if (!host) return;
    const keyword = (query || '').trim();
    host.replaceChildren(T.create('p', 'ct-picker-empty', '加载中…'));
    const params = new URLSearchParams({ limit: '120' });
    if (keyword) params.set('q', keyword);
    if (state.start) params.set('start', state.start);
    if (state.end) params.set('end', state.end);
    try {
      const payload = await window.DemoApi.domainRequest(`/api/core-tracking/candidates?${params}`);
      const data = payload.data || {};
      const items = data.items || [];
      if (!items.length) {
        host.replaceChildren(T.create('p', 'ct-picker-empty',
          keyword ? `没有标题或商品 ID 命中「${keyword}」的商品` : '该区间内没有可追踪的商品'));
        return;
      }
      const nodes = items.map((item) => {
        // 行本身是 div[role=button]：里面还要放星标按钮，button 不能嵌套 button。
        const row = document.createElement('div');
        row.className = 'ct-candidate' + (item.product_id === state.productId ? ' is-selected' : '');
        row.dataset.ctCandidate = item.product_id;
        // 星标状态以候选接口返回的 is_core 为唯一真值，toggleCore 也读它。
        row.dataset.ctCandidateCore = item.is_core ? 'true' : 'false';
        row.setAttribute('role', 'button');
        row.tabIndex = 0;
        row.setAttribute('aria-pressed', item.product_id === state.productId ? 'true' : 'false');
        const thumb = document.createElement('span');
        thumb.className = 'ct-candidate-thumb';
        if (item.image_url) {
          const img = document.createElement('img');
          img.src = item.image_url;
          img.alt = '';
          img.loading = 'lazy';
          img.referrerPolicy = 'no-referrer';
          img.addEventListener('error', () => {
            thumb.replaceChildren(T.create('span', 'ct-picker-thumb-fallback', '无图'));
          }, { once: true });
          thumb.append(img);
        } else {
          thumb.append(T.create('span', 'ct-picker-thumb-fallback', '无图'));
        }
        const copy = document.createElement('span');
        copy.className = 'ct-candidate-copy';
        copy.append(
          T.create('span', 'ct-candidate-name', item.title || item.product_id),
          T.create('span', 'ct-candidate-meta', `成交 ${moneyShort(item.gsv)} · 访客 ${number(item.visitors)}`),
        );
        if (item.is_core) {
          const badge = T.badge('核心款', 'brand');
          badge.dataset.ctCandidateBadge = 'true';
          copy.append(badge);
        }
        const star = document.createElement('button');
        star.type = 'button';
        star.className = 'ct-star' + (item.is_core ? ' is-on' : '');
        star.dataset.ctCandidateStar = 'true';
        star.setAttribute('aria-pressed', item.is_core ? 'true' : 'false');
        star.setAttribute('aria-label', item.is_core ? '取消核心款标记' : '标为核心款');
        star.title = item.is_core ? '取消核心款标记' : '标为核心款';
        star.textContent = item.is_core ? '★' : '☆';
        row.append(thumb, copy, star);
        return row;
      });
      host.replaceChildren(...nodes);
    } catch (error) {
      host.replaceChildren(T.create('p', 'ct-picker-empty', `候选加载失败：${error.message}`));
    }
  }

  /** 清单面板的元信息行：区间、取数模式、款数，以及清单级派生比率（原 KPI 卡片并到这里）。 */
  function renderListMeta(data, items) {
    const meta = document.querySelector('[data-ct-list-meta]');
    if (!meta) return;
    const summary = data.summary || {};
    meta.replaceChildren();
    const modeText = data.mode === 'tag' ? '已按「核心款」标签取数' : '未打「核心款」标签，按区间成交金额 Top N 兜底';
    meta.append(T.create('span', '', `区间 ${data.start || '--'} 至 ${data.end || '--'}`));
    meta.append(T.create('span', 'ct-meta-mode', modeText));
    const totalCount = Number(data.total_count) || items.length;
    if (data.truncated && totalCount > items.length) {
      // 截断必须说出来：否则用户以为清单就是全部核心款，合计也只是前 N 款的合计。
      meta.append(T.create('span', 'ct-meta-warn',
        `核心款共 ${totalCount} 款，清单只显示成交金额前 ${items.length} 款，合计不含其余 ${totalCount - items.length} 款`));
    } else {
      meta.append(T.create('span', '', `共 ${items.length} 款`));
    }
    if (!items.length) return;
    const visitors = Number(summary.visitors) || 0;
    const cartRate = visitors > 0 ? (Number(summary.cart_users) || 0) / visitors : null;
    meta.append(T.create('span', '', `投入占比 ${percent(summary.expense_ratio)}`));
    meta.append(T.create('span', '', `利润率 ${percent(summary.profit_rate)}`));
    meta.append(T.create('span', '', `直接投产 ${ratio(summary.direct_roi)}`));
    meta.append(T.create('span', '', `加购率 ${percent(cartRate)}`));
    meta.append(T.create('span', '', `访客 ${number(visitors)}`));
  }

  /**
   * 待整改方案的增删与渲染。数据落在 product_notes（已有表与接口），
   * 按商品区分，所以切换核心款时要重新拉一次。
   */
  async function loadPlans() {
    const host = document.querySelector('[data-ct-plan-list]');
    if (!host) return;
    if (!state.productId) {
      host.replaceChildren(T.dataState('no-data', { message: '先选一个核心款，再记录待整改方案' }));
      return;
    }
    try {
      const payload = await window.DemoApi.request(`/api/notes/${encodeURIComponent(state.productId)}`);
      const rows = Array.isArray(payload) ? payload : ((payload && payload.data) || []);
      if (!rows.length) {
        host.replaceChildren(T.dataState('no-data', { message: '还没有待整改方案' }));
        return;
      }
      const list = document.createElement('ul');
      list.className = 'ct-plan-items';
      rows.forEach((note) => {
        const item = document.createElement('li');
        item.className = 'ct-plan-item';
        item.append(T.create('span', 'ct-plan-text', note.note || ''));
        item.append(T.create('span', 'ct-plan-time', String(note.created_at || '').slice(0, 16)));
        const remove = T.button({ label: '删除', variant: 'ghost', size: 'sm' });
        remove.dataset.ctPlanDelete = String(note.id);
        item.append(remove);
        list.append(item);
      });
      host.replaceChildren(list);
    } catch (error) {
      host.replaceChildren(T.create('p', 'ct-plan-empty', `加载失败：${error.message}`));
    }
  }

  async function addPlan() {
    const input = document.querySelector('[data-ct-plan-input]');
    const button = document.querySelector('[data-ct-plan-add]');
    if (!input || !button) return;
    const note = input.value.trim();
    if (!note) return;
    if (!state.productId) {
      toast('先选一个核心款');
      return;
    }
    button.disabled = true;
    try {
      await window.DemoApi.request('/api/notes', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ product_id: state.productId, note }),
      });
      input.value = '';
      await loadPlans();
      toast('已添加待整改方案');
    } catch (error) {
      toast(`添加失败：${error.message}`);
    } finally {
      if (button.isConnected) button.disabled = false;
    }
  }

  async function removePlan(noteId) {
    try {
      await window.DemoApi.request(`/api/notes/${Number(noteId)}`, { method: 'DELETE' });
      await loadPlans();
      toast('已删除');
    } catch (error) {
      toast(`删除失败：${error.message}`);
    }
  }

  async function selectProduct(productId) {
    if (!productId) return;
    state.productId = productId;
    state.currentItem = state.products.find((item) => item.product_id === productId)
      || state.candidateItems?.find((item) => item.product_id === productId)
      || null;
    markSelected();
    await loadDetail();
    await loadPlans();
    renderStateText();
  }

  function renderList(data) {
    const host = document.querySelector('[data-ct-list]');
    if (!host) return;
    const items = data.items || [];
    renderListMeta(data, items);
    if (!items.length) {
      // 两种空态要分开说：已打标签但区间没数据 ≠ 还没打过标签。
      // 混在一起会让用户以为标签丢了，跑去重新标记。
      const detail = data.mode === 'tag'
        ? '核心款标签还在，但这些款在该区间内没有任何成交或日报数据；换个时间区间再看。'
        : '该区间没有成交商品，也还没打「核心款」标签；可在右上「选择商品」里标记核心款。';
      host.replaceChildren(T.dataState('no-data', { message: detail }));
      return;
    }
    const summary = data.summary || {};
    host.replaceChildren(T.table({
      caption: '追踪款清单',
      columns: PRODUCT_COLUMNS,
      rows: items,
      footerRows: [{
        title: '合计',
        gsv: summary.gsv,
        ad_spend: summary.ad_spend,
        operating_profit: summary.operating_profit,
        ad_roi: summary.total_roi,
        cart_cost: summary.cart_cost,
        new_buyer_cost: summary.new_buyer_cost,
        trend: null,
      }],
      tableClass: 'ct-product-table',
      wrapClass: 'ct-table-wrap',
      rowClassName: (row) => (row.product_id === state.productId ? 'is-selected' : ''),
    }));
    markSelected();
  }

  function renderDetailHead(detail) {
    const host = document.querySelector('[data-ct-daily-head]');
    if (!host) return;
    host.replaceChildren();
    if (!detail || !detail.available) { host.hidden = true; return; }
    host.hidden = false;
    const product = detail.product || {};
    host.append(thumbnail(product.image_url, { size: 40, className: 'ct-thumb ct-thumb--head' }));
    const box = document.createElement('div');
    box.className = 'ct-detail-title';
    box.append(T.create('span', 'ct-detail-name', product.title || product.product_id));
    const sub = [`上架 ${product.list_date || '--'}`];
    if (product.tier) sub.push(product.tier);
    sub.push(`区间 ${detail.start} 至 ${detail.end}`);
    box.append(T.create('span', 'ct-detail-sub', sub.join(' · ')));
    host.append(box);
  }

  function renderDetail(detail) {
    const host = document.querySelector('[data-ct-daily]');
    const meta = document.querySelector('[data-ct-daily-meta]');
    if (!host || !meta) return;
    meta.replaceChildren();
    renderDetailHead(detail);
    if (!detail || !detail.available) {
      host.replaceChildren(T.dataState('no-data', { message: '该区间没有逐日数据' }));
      return;
    }
    const product = detail.product || {};
    // 逐日明细按日期倒序展示（最新在最上面），后端仍返回升序，
    // 这样「数据截至」取末行、趋势序列都不用跟着改。
    const rows = [...(detail.rows || [])].reverse();
    const columns = activeDetailColumns();
    meta.append(T.create('span', '', `共 ${rows.length} 天`));
    meta.append(T.create('span', '', `合计成交 ${money(detail.totals?.gsv)}`));
    meta.append(T.create('span', 'ct-muted', `${columns.length} 个字段`));
    const missing = detail.missing_fields || [];
    if (missing.includes('flow_source')) {
      meta.append(T.create('span', 'ct-muted', '部分日期流量来源未采集'));
    }
    // 毛利率缺口必须显式说出来：`--` 与「毛利率为 0」在视觉上没区别，
    // 不提示就会被读成这款不赚钱。
    if (missing.includes('gross_profit')) {
      const gapDays = rows.filter((row) => row.gross_margin == null).length;
      const warn = T.create('span', 'ct-meta-warn',
        gapDays ? `毛利率有 ${gapDays} 天未采集（显示 --）` : '毛利率数据未采集');
      meta.append(warn);
    }
    const totals = detail.totals || {};
    const footer = [{
      date: '合计',
      day_index: null,
      search_visitors: totals.search_visitors,
      visitors: totals.visitors,
      recommend_visitors: totals.recommend_visitors,
      keyword_visitors: totals.keyword_visitors,
      crowd_visitors: totals.crowd_visitors,
      conversion_rate: totals.conversion_rate,
      search_conversion_rate: null,
      cart_users: totals.cart_users,
      cart_rate: totals.cart_rate,
      cart_qty: totals.cart_qty,
      fav_users: totals.fav_users,
      orders: totals.buyers,
      average_order_value: totals.average_order_value,
      uv_value: totals.uv_value,
      gsv: totals.gsv,
      operating_profit: totals.operating_profit,
      gross_margin: totals.gross_margin,
      refund_amount: totals.refund_amount,
      ad_spend: totals.ad_spend,
      expense_ratio: totals.expense_ratio,
      total_roi: totals.total_roi,
      direct_roi: totals.direct_roi,
      ad_cart_rate: totals.ad_cart_rate,
      cart_cost: totals.cart_cost,
      new_buyer_cost: totals.new_buyer_cost,
    }];
    const tableWrap = T.table({
      caption: `${product.title || product.product_id} 逐日追踪`,
      columns,
      rows,
      footerRows: footer,
      tableClass: 'ct-table',
      wrapClass: 'ct-table-wrap',
      emptyMessage: '该区间没有逐日数据',
    });
    applyGroups(tableWrap, columns);
    host.replaceChildren(tableWrap);
  }

  async function loadDetail() {
    if (!state.productId) { renderDetail(null); return; }
    const params = new URLSearchParams({ product_id: state.productId });
    if (state.start) params.set('start', state.start);
    if (state.end) params.set('end', state.end);
    try {
      const payload = await window.DemoApi.domainRequest(`/api/core-tracking/daily?${params}`);
      state.detail = payload.data || null;
      if (state.detail?.product) {
        state.currentItem = {
          ...(state.currentItem || {}),
          product_id: state.productId,
          title: state.detail.product.title || state.currentItem?.title,
          image_url: state.detail.product.image_url || state.currentItem?.image_url,
        };
      }
      renderDetail(state.detail);
      markSelected();
    } catch (error) {
      state.detail = null;
      renderDetail(null);
      setStateText(`逐日数据加载失败：${error.message}`, true);
    }
  }

  async function load() {
    const token = ++state.requestId;
    setStateText('加载中…');
    // limit 与后端默认上限保持一致：写死更小的值会让第 13 款之后的核心款
    // 既不进清单、也无法在清单里取消标记。
    const params = new URLSearchParams({ limit: '30' });
    if (state.start) params.set('start', state.start);
    if (state.end) params.set('end', state.end);
    try {
      const payload = await window.DemoApi.domainRequest(`/api/core-tracking/products?${params}`);
      if (token !== state.requestId) return;
      const data = payload.data || {};
      state.products = data.items || [];
      state.listSummary = data.summary || {};
      state.start = data.start || state.start;
      state.end = data.end || state.end;
      renderList(data);
      // 只在没有选中商品时才默认选清单第一个；已选的（可能是非核心款）要保留，
      // 否则换一下时间就被弹回核心款，用户还得重新选一遍。
      if (!state.productId) {
        state.productId = state.products[0]?.product_id || '';
      }
      markSelected();
      if (!state.products.length) {
        state.detail = null;
        state.productId = '';
        renderDetail(null);
        await loadPlans();
        setStateText('该区间没有可追踪的核心款');
        return;
      }
      await loadDetail();
      await loadPlans();
      if (token !== state.requestId) return;
      state.modeText = data.mode === 'tag' ? '标签模式' : '成交金额 Top N 模式';
      renderStateText();
    } catch (error) {
      if (token !== state.requestId) return;
      setStateText(`加载失败：${error.message}`, true);
    }
  }

  function init() {
    buildShell();
    load();
    // 顶部「统计时间」变化时同步页内起止日期并重取数据。
    // 注意：runtime/date-range-scope.js 目前并没有被 shell.js 加载
    // （shell.js:622 只动态载入 runtime/date-range-store.js），
    // 所以不能只依赖 TmallRuntime.subscribeDateRange，直接用
    // 状态仓派发的事件，行为与 flow-source-live.js 的回退分支一致。
    const applyRange = (range) => {
      const nextStart = range?.startDate;
      const nextEnd = range?.endDate;
      if (!nextStart || !nextEnd) return;
      if (nextStart === state.start && nextEnd === state.end) return;
      state.start = nextStart;
      state.end = nextEnd;
      load();
    };
    window.addEventListener('tmall:date-range-change', (event) => applyRange(event.detail));
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
