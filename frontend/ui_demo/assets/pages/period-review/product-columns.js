(function (global) {
  'use strict';

  /** 周月复盘页「货品表格（列可配置）+ 字段设置对话框」模块。

   *  字段设置复用全站公共组件 DemoFieldSelector（field-selector.js：
   *  分组 / 搜索 / 拖拽排序 / 必锁字段，overview 同款），
   *  不再自建 popover——字段多了之后平铺浮层没有搜索和分组，不可用。
   *
   *  deps 契约（由 period-review-live.js 提供）：
   *  - h                     DOM 工厂
   *  - productShare          行 销售额占比计算
   *  - declineRate           行变化比例计算
   *  - safeMetric            缺失安全的指标格式化
   *  - openProductDiagnosis  打开单品诊断弹窗
   *  - openProductTrend      打开周趋势弹窗
   *  - renderProductAnalysis 列变更后重渲染货品区块
   *  - onColumnsChanged      可选；列变更后额外通知（货品证据表内嵌在六段里，
   *                          由 live.js 重渲染段落同步列配置）
   */

  function createProductColumns(deps) {
    const {
      h, productShare, declineRate, safeMetric, openProductDiagnosis, openProductTrend,
      renderProductAnalysis, onColumnsChanged,
    } = deps;

    // ------------------------------------------------- 货品表格（列可配置）
    // 每张榜单一套列开关（来自用户月复盘框架：「每个榜单的字段不一样，
    // 根据榜单的定义来定义展示字段」），共用同一份列定义；
    // 开关结果写进 localStorage，跨会话保留。
    const PRODUCT_COLUMN_KEY = 'dashboard.periodReviewProductColumns';
    // 列配置结构版本：v2 起存 {v, keys} 并支持「新增默认列自动补齐」。
    // 用户 2026-10-28：「付费单品 TOP10 字段不全」——列定义加了、但旧的 localStorage
    // 配置里没有这些键，界面照旧不显示。加版本号才能把新列迁移进已有配置。
    const PRODUCT_COLUMN_VERSION = 2;

    // 列定义。group: 字段设置里的分组；boards scope 同 BOARDS；
    // fixed: 不可关（商品标题列，整行只剩数字就无法定位商品）。
    // 字段清单对齐后端 decorate 返回的全量字段（XMind 净销售 TOP 榜字段集）。
    const PRODUCT_COLUMNS = [
      // —— 商品标识
      { key: 'product_id', label: '商品ID', kind: 'id', scope: 'both', group: 'identity', default: true },
      { key: 'title', label: '商品', kind: 'title', scope: 'both', group: 'identity', default: true, fixed: true },
      { key: 'category', label: '类目', kind: 'text', scope: 'both', group: 'identity', default: false },
      // —— 销售结果（XMind：销售额 / 净销售 / 销售件数 / 客单价）
      { key: 'gsv', label: '本期销售额', labelTop: '销售额', kind: 'money', scope: 'both', group: 'sales', default: true },
      { key: 'prev_gsv', label: '上期销售额', kind: 'money', scope: 'delta', group: 'sales', default: true, reason: '不可判断' },
      { key: 'net_sales', label: '净销售额', kind: 'money', scope: 'both', group: 'sales', default: true },
      { key: 'payment_qty', label: '销售件数', kind: 'number', scope: 'both', group: 'sales', default: false },
      { key: 'share_of_gsv', label: '销售额占比', kind: 'percent', scope: 'top', group: 'sales', default: true },
      { key: 'aov', label: '客单价', kind: 'money', scope: 'both', group: 'sales', default: false },
      { key: 'refund_amount', label: '退款金额', kind: 'money', scope: 'both', group: 'sales', default: false },
      // —— 流量与转化（XMind：访客数 / 转化率）
      { key: 'visitors', label: '访客数', kind: 'number', scope: 'both', group: 'traffic', default: false },
      { key: 'buyers', label: '支付买家数', kind: 'number', scope: 'both', group: 'traffic', default: false },
      { key: 'conversion', label: '支付转化率', kind: 'percent', scope: 'both', group: 'traffic', default: false },
      // —— 利润（XMind：净利润 / 推广费 / 退款率）
      { key: 'operating_profit', label: '利润（支付预估）', kind: 'money', scope: 'both', group: 'profit', default: true },
      { key: 'profit_rate', label: '利润率', kind: 'percent', scope: 'both', group: 'profit', default: true },
      { key: 'gross_profit', label: '毛利', kind: 'money', scope: 'both', group: 'profit', default: false },
      { key: 'product_cost', label: '货品成本', kind: 'money', scope: 'both', group: 'profit', default: false },
      // —— 推广（XMind：推广费 / 净费比；净费比=花费÷净销售额，与概览汇总表同口径）
      { key: 'ad_spend', label: '推广花费', kind: 'money', scope: 'both', group: 'ads', default: false },
      { key: 'net_expense_ratio', label: '净费比', kind: 'percent', scope: 'both', group: 'ads', default: false },
      // —— 推广效率（单品口径）。用户 2026-10-28：「付费单品 TOP10 字段不全啊，
      // 单品的总投产 直接投产 引导潜客占比 加购成本 拉新成本 付费新客占比等字段都没有」。
      // 全部来自推广事实表（promotion_daily_facts / promotion_lead_daily），
      // 后端字段以 promo_ 前缀区分于店铺级同名指标；基线字段是 prev_promo_ / yoy_promo_，
      // 与 baselineOf 的 `${prefix}_${key}` 拼法正好对上。
      // 数据缺口是数据事实不是 bug：promotion_lead_daily 只有 2026-10-04~10-20 的窗口，
      // promotion_daily_facts 在 2025-10~2026-03 断档，所以引导潜客占比与同比行会留空。
      { key: 'promo_roi', label: '总投产', kind: 'decimal', scope: 'both', group: 'ads', default: false, reason: '本期无推广数据' },
      { key: 'promo_direct_roi', label: '直接投产', kind: 'decimal', scope: 'both', group: 'ads', default: false, reason: '本期无推广数据' },
      { key: 'promo_lead_potential_rate', label: '引导潜客占比', kind: 'percent', scope: 'both', group: 'ads', default: false, reason: '本期无潜客数据' },
      { key: 'promo_cart_cost', label: '加购成本', kind: 'money', scope: 'both', group: 'ads', default: false, reason: '本期无加购数据' },
      { key: 'promo_new_cost', label: '拉新成本', kind: 'money', scope: 'both', group: 'ads', default: false, reason: '本期无新客数据' },
      { key: 'promo_new_buyer_share', label: '付费新客占比', kind: 'percent', scope: 'both', group: 'ads', default: false, reason: '本期无新客数据' },
      { key: 'promo_cart_rate', label: '推广加购率', kind: 'percent', scope: 'both', group: 'ads', default: false, reason: '本期无点击数据' },
      { key: 'promo_lead_visitors', label: '引导进店访客', kind: 'number', scope: 'both', group: 'ads', default: false, reason: '本期无潜客数据' },
      { key: 'promo_lead_potential', label: '引导潜客人数', kind: 'number', scope: 'both', group: 'ads', default: false, reason: '本期无潜客数据' },
      // —— 环比变化（下滑榜定位跌在哪里）
      // 4-3：极性统一走 MetricPolarity。polarityKey 声明「这列表达的是哪个指标的涨跌」——
      // 变化 / 变化比例都是销售额的派生列，极性跟随 gsv（越高越好）。
      { key: 'delta', label: '变化', kind: 'money', scope: 'delta', group: 'delta', default: true, signed: true, polarityKey: 'gsv', reason: '不可判断' },
      { key: 'change_rate', label: '变化比例', kind: 'percent', scope: 'delta', group: 'delta', default: true, polarityKey: 'gsv' },
      // —— 其他
      { key: 'refund_rate', label: '退款率', kind: 'percent', scope: 'both', group: 'other', default: false },
      { key: 'tags', label: '商品标签', kind: 'text', scope: 'both', group: 'other', default: false },
      // —— 同比（去年同周期）变化：同比下滑榜专用。
      // 与 delta/change_rate 严格分开：那两列是环比基线，混用会把同比读成环比。
      { key: 'yoy_gsv', label: '去年同期销售额', kind: 'money', scope: 'yoy', group: 'yoy', default: true, reason: '去年无可比数据' },
      { key: 'yoy_delta', label: '同比变化', kind: 'money', scope: 'yoy', group: 'yoy', default: true, signed: true, polarityKey: 'gsv', reason: '去年无可比数据' },
      { key: 'yoy_change_rate', label: '同比变化比例', kind: 'percent', scope: 'yoy', group: 'yoy', default: true, polarityKey: 'gsv', reason: '去年无可比数据' },
      // —— 同比下滑归因：销售额 = 访客 × 转化率 × 客单价。
      // 「变多少」和「为什么变」分开：rate 是乘数自身的变化率，impact 是这个乘数
      // 对销售额的贡献金额（三项之和 == 同比变化额）。只看 rate 会误判——转化率
      // 掉 5% 可能比访客掉 20% 更伤钱，必须看 impact 才能排优先级。
      { key: 'yoy_visitors_change', label: '访客同比', kind: 'percent', scope: 'yoy', group: 'drivers', default: true, polarityKey: 'visitors', reason: '去年无访客数据' },
      { key: 'yoy_visitors_impact', label: '访客影响额', kind: 'money', scope: 'yoy', group: 'drivers', default: true, signed: true, polarityKey: 'gsv', reason: '去年无访客数据' },
      { key: 'yoy_conversion_change', label: '转化率同比', kind: 'percent', scope: 'yoy', group: 'drivers', default: true, polarityKey: 'conversion', reason: '去年无转化数据' },
      { key: 'yoy_conversion_impact', label: '转化影响额', kind: 'money', scope: 'yoy', group: 'drivers', default: true, signed: true, polarityKey: 'gsv', reason: '去年无转化数据' },
      { key: 'yoy_aov_change', label: '客单价同比', kind: 'percent', scope: 'yoy', group: 'drivers', default: true, polarityKey: 'aov', reason: '去年无客单价数据' },
      { key: 'yoy_aov_impact', label: '客单价影响额', kind: 'money', scope: 'yoy', group: 'drivers', default: true, signed: true, polarityKey: 'gsv', reason: '去年无客单价数据' },
      // 主因：后端在三个乘数里挑对销售额负贡献最大的那个，直接给中文标签。
      { key: 'yoy_primary_driver', label: '主要拖累项', kind: 'text', scope: 'yoy', group: 'drivers', default: true },
      // 下滑原因：一句话说明哪个指标跌了多少、少卖多少钱，回答「为啥下滑」。
      { key: 'decline_reason', label: '下滑原因', kind: 'reason', scope: 'yoy', group: 'drivers', default: true },
      // 异常线索：下滑榜专属固定列，直接展示后端 anomaly_tags（最多 3 个），
      // 不用逐条打开诊断弹窗就知道是流量/转化/退款问题。同比榜同一诉求，共用一列。
      { key: 'anomaly_tags', label: '异常线索', kind: 'anomaly', scope: ['delta', 'yoy'], group: 'other', fixed: true },
    ];

    const COLUMN_GROUPS = [
      { label: '商品标识', keys: 'identity' },
      { label: '销售结果', keys: 'sales' },
      { label: '流量与转化', keys: 'traffic' },
      { label: '利润', keys: 'profit' },
      { label: '推广', keys: 'ads' },
      { label: '环比变化', keys: 'delta' },
      { label: '同比变化', keys: 'yoy' },
      { label: '同比归因', keys: 'drivers' },
      { label: '其他', keys: 'other' },
    ];

    // 榜单维度配置：board（存 localStorage 的键名）+ 该榜支持的列 scope + 默认列覆盖。
    // scope: both=所有榜通用列；delta=仅下滑榜；top=仅销售榜（沿用旧 scope 语义，
    // paid/profit/loss/new 复用 both 列集，靠 defaults 差异化默认值）。
    const BOARDS = [
      {
        key: 'top', label: '净销售额 TOP10', withDelta: false, scope: 'top',
        // 字段集对齐 XMind「净销售 TOP10」：GSV/退款率/净利润/推广费/净费比/访客/转化/件数/客单价。
        defaults: {
          product_id: true, title: true, gsv: true, net_sales: true, share_of_gsv: true,
          refund_rate: true, operating_profit: true, profit_rate: true, ad_spend: true, net_expense_ratio: true,
          visitors: true, conversion: true, payment_qty: true, aov: true,
        },
      },
      {
        key: 'decline', label: '下滑榜', withDelta: true, scope: 'delta',
        defaults: { product_id: true, title: true, prev_gsv: true, gsv: true, delta: true, change_rate: true, operating_profit: true, profit_rate: true },
      },
      {
        // 同比下滑榜：与环比下滑榜并列存在。榜单独占一套字段，避免两榜共用
        // localStorage 配置——环比列在同比榜上没有任何意义。
        key: 'decline_yoy', label: '同比下滑榜', withDelta: false, scope: 'yoy',
        defaults: {
          product_id: true, title: true, yoy_gsv: true, gsv: true, yoy_delta: true, yoy_change_rate: true,
          // 归因列默认全开：「跌多少」和「为什么跌」必须同时出现，否则榜单只能
          // 告诉人哪个商品掉了，回答不了用户问的「哪个数据指标下滑的」。
          yoy_visitors_change: true, yoy_visitors_impact: true,
          yoy_conversion_change: true, yoy_conversion_impact: true,
          yoy_aov_change: true, yoy_aov_impact: true,
          yoy_primary_driver: true, decline_reason: true,
          operating_profit: true, profit_rate: true,
        },
      },
      {
        key: 'paid', label: '付费榜', withDelta: false, scope: 'both',
        // 付费榜默认带全套推广效率字段：这一榜的全部意义就是「这个单品投放划不划算」，
        // 只给花费和净费比，回答不了「投产多少、拉新多少钱一个人、有没有带来潜客」。
        defaults: {
          product_id: true, title: true, gsv: true, ad_spend: true, net_expense_ratio: true,
          promo_roi: true, promo_direct_roi: true, promo_lead_potential_rate: true,
          promo_cart_cost: true, promo_new_cost: true, promo_new_buyer_share: true,
          operating_profit: true, profit_rate: true, refund_rate: true,
        },
      },
      {
        key: 'profit', label: '盈利榜', withDelta: false, scope: 'both',
        defaults: { product_id: true, title: true, gsv: true, net_sales: true, operating_profit: true, profit_rate: true, share_of_gsv: true },
      },
      {
        key: 'loss', label: '亏损榜', withDelta: false, scope: 'both',
        // 亏损榜同样需要推广效率：亏钱往往就是投产倒挂 / 加购与拉新成本过高。
        defaults: {
          product_id: true, title: true, gsv: true, ad_spend: true, net_expense_ratio: true,
          promo_roi: true, promo_direct_roi: true, promo_cart_cost: true, promo_new_cost: true,
          operating_profit: true, profit_rate: true, refund_rate: true,
        },
      },
      {
        key: 'new', label: '新品榜（净销）', withDelta: false, scope: 'both',
        defaults: { product_id: true, title: true, gsv: true, net_sales: true, buyers: true, conversion: true, operating_profit: true },
      },
      {
        key: 'new_paid', label: '新品榜（付费）', withDelta: false, scope: 'both',
        // 新品付费榜看两件事：打法能不能延续（投产）、拉新是否健康（新客占比）。
        defaults: {
          product_id: true, title: true, gsv: true, ad_spend: true, conversion: true,
          promo_roi: true, promo_direct_roi: true, promo_new_cost: true,
          promo_new_buyer_share: true, promo_lead_potential_rate: true,
          operating_profit: true,
        },
      },
    ];

    const PRODUCT_IDENTITY_KINDS = ['id', 'title'];

    function boardOf(boardKey) {
      return BOARDS.find((item) => item.key === boardKey) || BOARDS[0];
    }

    /** 某榜可用的列（scope 匹配），供字段设置对话框分组展示。
     *  scope 允许写成数组，便于一列服务多个榜（如异常线索同属环比/同比下滑榜）。 */
    function boardColumns(boardKey) {
      const board = boardOf(boardKey);
      const boardScope = Array.isArray(board.scope) ? board.scope : [board.scope];
      return PRODUCT_COLUMNS.filter((col) => {
        const colScope = Array.isArray(col.scope) ? col.scope : [col.scope];
        return colScope.includes('both') || colScope.some((item) => boardScope.includes(item));
      });
    }

    function defaultProductColumns(boardKey) {
      const board = boardOf(boardKey);
      // 白名单：defaults 里显式为 true 的列 + 固定列（商品）才默认展示。
      return new Set(
        boardColumns(board.key).filter((col) => col.fixed || board.defaults[col.key] === true).map((col) => col.key),
      );
    }

    function readProductColumns(boardKey) {
      try {
        const raw = localStorage.getItem(`${PRODUCT_COLUMN_KEY}.${boardKey}`);
        if (raw) {
          const parsed = JSON.parse(raw);
          // v1 存的是纯数组；v2 起存 {v, keys}。旧配置照旧读，只补新增的默认列。
          const stored = Array.isArray(parsed) ? parsed : (parsed && Array.isArray(parsed.keys) ? parsed.keys : null);
          const storedVersion = Array.isArray(parsed) || !parsed ? 1 : Number(parsed.v) || 1;
          if (stored) {
            const alive = new Set(stored.filter((key) => PRODUCT_COLUMNS.some((col) => col.key === key)));
            // 新增字段要能出现在已保存过配置的榜上，否则老用户永远看不到新列
            // （localStorage 里没有这个 key，白光靠 defaults 也补不进去）。
            // 只补「默认开启且属于该榜」的新列，用户主动关掉的旧列不会被重新打开。
            defaultProductColumns(boardKey).forEach((key) => {
              if (!stored.includes(key)) alive.add(key);
            });
            // 迁移一次，避免每次读都重算；写回后 storedVersion 就与当前一致。
            if (storedVersion !== PRODUCT_COLUMN_VERSION) storeProductColumns(boardKey, alive);
            return alive;
          }
        }
      } catch (_) { /* localStorage 不可用时退回默认列 */ }
      return defaultProductColumns(boardKey);
    }

    function storeProductColumns(boardKey, keys) {
      try {
        localStorage.setItem(`${PRODUCT_COLUMN_KEY}.${boardKey}`,
          JSON.stringify({ v: PRODUCT_COLUMN_VERSION, keys: Array.from(keys) }));
      } catch (_) { /* 忽略写入失败 */ }
    }

    function productTableColumns(boardKey) {
      const board = boardOf(boardKey);
      const enabled = readProductColumns(board.key);
      // 商品ID 并入标题列副行；旧的列配置仍可读取，但不再重复占一列。
      const columns = boardColumns(board.key).filter((col) => col.kind !== 'id' && (col.fixed || enabled.has(col.key)));
      // 商品列不能全关，否则整行只剩数字，无法定位到具体商品。
      if (!columns.some((col) => PRODUCT_IDENTITY_KINDS.includes(col.kind))) {
        columns.unshift(PRODUCT_COLUMNS.find((col) => col.kind === 'title'));
      }
      return columns;
    }

    // ------------------------------------------- 榜单单元格的环比/同比小字
    // 用户 2026-10-28：「所有商品榜单数据都没有同比环比的数据啊」。
    // 后端 decorate 早就为每个指标同时下发了 prev_（环比基线）与 yoy_（去年同期），
    // 但前端只在「下滑榜 / 同比下滑榜」把差值做成独立列，其余榜单一个数都没有——
    // 于是「本期 2.7 万，上期多少、去年多少」在榜上完全读不出来。
    // 做法与「本期汇总」表保持一致：值下面挂一行小字，不新增列、不加宽表格。
    // 变化率一律由 现值 ÷ 基线 − 1 现算，基线缺失或为 0 时整行留白（不编百分比）。
    const NO_DELTA_KEYS = new Set([
      'delta', 'change_rate', 'yoy_delta', 'yoy_change_rate', 'share_of_gsv',
    ]);

    function hasDeltaLine(col) {
      if (NO_DELTA_KEYS.has(col.key)) return false;
      if (col.kind !== 'money' && col.kind !== 'number' && col.kind !== 'percent'
        && col.kind !== 'decimal') return false;
      if (col.key.endsWith('_change') || col.key.endsWith('_impact')) return false;
      return true;
    }

    /** 该列在行上的两个基线值。后端字段名统一 prev_ / yoy_ 前缀，缺失即 undefined。 */
    function baselineOf(row, col, prefix) {
      const raw = row[`${prefix}_${col.key}`];
      if (raw === null || raw === undefined || raw === '') return null;
      const value = Number(raw);
      return Number.isFinite(value) ? value : null;
    }

    /** 环比/同比两行小字；基线不可用时对应那行不出现。 */
    function productDeltaLines(row, col) {
      if (!hasDeltaLine(col)) return [];
      const current = Number(row[col.key]);
      if (row[col.key] === null || row[col.key] === undefined || !Number.isFinite(current)) return [];
      const polarityKey = col.polarityKey || col.key;
      const lines = [];
      [['prev', '环比'], ['yoy', '同比']].forEach(([prefix, label]) => {
        const baseline = baselineOf(row, col, prefix);
        if (baseline === null || baseline === 0) return;
        const change = Math.round(((current - baseline) / Math.abs(baseline)) * 1000) / 10;
        const good = global.MetricPolarity
          ? global.MetricPolarity.isGood(polarityKey, change)
          : null;
        lines.push({ label, change, good });
      });
      return lines;
    }

    function deltaLineNode(line) {
      const cls = line.good === null || line.good === undefined
        ? 'pr-cell-delta'
        : `pr-cell-delta ${line.good ? 'is-up' : 'is-down'}`;
      return h('span', { class: cls },
        h('span', { class: 'pr-cell-delta__tag', text: line.label }),
        h('span', { text: `${line.change > 0 ? '+' : ''}${line.change}%` }));
    }

    /** 值 + 变化率两行小字；没有可比基线时退回纯文本，保持单元格结构一致。 */
    function stackContent(text, lines, valueClass) {
      if (!lines.length) return text;
      return h('div', { class: 'pr-cell-stack' },
        h('span', { class: `pr-cell-value${valueClass ? ` ${valueClass}` : ''}`, text }),
        h('div', { class: 'pr-cell-deltas' }, ...lines.map(deltaLineNode)));
    }

    function productCellValue(row, col, withDelta) {
      if (col.kind === 'percent') {
        if (col.key === 'share_of_gsv') {
          const share = productShare(row);
          return { text: share === null ? '不可判断' : `${(share * 100).toFixed(2)}%`, cls: 'num' };
        }
        if (col.key === 'change_rate') {
          const rate = declineRate(row);
          if (rate === null) return { text: '不可判断', cls: 'num' };
          return { text: `${(rate * 100).toFixed(2)}%`, cls: `num pr-delta ${MetricPolarity.deltaClass(col.polarityKey || col.key, rate)}` };
        }
        // 同比变化比例等自带极性声明的百分比列：有值才染色，缺失就是「不可判断」，
        // 绝不拿环比值回填（同比榜上出现环比数字会直接被读错）。
        if (col.polarityKey) {
          const value = row[col.key];
          if (value === null || value === undefined) return { text: col.reason || '不可判断', cls: 'num' };
          return { text: safeMetric(value, 'percent'), cls: `num pr-delta ${MetricPolarity.deltaClass(col.polarityKey, Number(value))}` };
        }
        return { text: safeMetric(row[col.key], 'percent'), cls: 'num' };
      }
      if (col.kind === 'id') {
        return { text: row.product_id || '--', cls: 'pr-table__pid' };
      }
      if (col.kind === 'text') {
        return { text: row[col.key] ? String(row[col.key]) : '--', cls: 'pr-table__tags' };
      }
      if (col.kind === 'anomaly') {
        const tags = (row.anomaly_tags || []).slice(0, 3);
        return { text: tags.length ? tags.join(' / ') : '无异常标签', cls: 'pr-table__anomaly' + (tags.length ? ' has-tags' : '') };
      }
      // 下滑原因：长句子，走专用样式（允许折行），缺失显示原因而不是空白。
      if (col.kind === 'reason') {
        const text = row[col.key];
        return { text: text || '未检出下滑驱动指标', cls: 'pr-table__reason' };
      }
      const value = row[col.key];
      const signable = col.signed && value !== null && value !== undefined;
      return {
        text: safeMetric(value, col.kind, col.reason || '暂无数据'),
        cls: signable ? `num pr-delta ${MetricPolarity.deltaClass(col.polarityKey || col.key, Number(value))}` : 'num',
      };
    }

    // 所有可比较的数值列都支持数据条；商品标识、文本和异常标签不加。
    // 归一化只发生在当前榜单、当前字段内，不改变原始数值或排序。
    const DATA_BAR_KINDS = new Set(['money', 'number', 'percent', 'decimal']);

    function isDataBarColumn(col) {
      return DATA_BAR_KINDS.has(col.kind);
    }

    function numericProductMetric(row, col) {
      if (!isDataBarColumn(col)) return null;
      if (col.key === 'share_of_gsv') {
        const value = productShare(row);
        return Number.isFinite(value) ? value : null;
      }
      if (col.key === 'change_rate') {
        const value = declineRate(row);
        return Number.isFinite(value) ? value : null;
      }
      const value = Number(row[col.key]);
      return Number.isFinite(value) ? value : null;
    }

    function productDataBarMeta(rows, columns) {
      const meta = new Map();
      columns.forEach((col) => {
        if (!isDataBarColumn(col)) return;
        const values = rows.map((row) => numericProductMetric(row, col))
          .filter((value) => value !== null);
        if (!values.length) return;
        const max = Math.max(...values.map((value) => Math.abs(value)));
        if (!(max > 0)) return;
        meta.set(col.key, {
          max,
          // 同列同时存在正负值时以 0 为中心；全正/全负列仍使用完整轨道。
          centered: values.some((value) => value < 0) && values.some((value) => value > 0),
        });
      });
      return meta;
    }

    function productTitleCell(row, showProductId) {
      return h('td', { class: 'pr-table__title' }, TmallUI.productIdentity({
        title: row.title || row.product_id,
        id: row.product_id,
        imageUrl: row.image_url,
        showId: showProductId,
        maxTitleChars: 8,
        className: 'pr-table__identity',
        titleClassName: 'pr-table__title-text',
      }));
    }

    // 商品身份列宽度写死，富余宽度让给数值列：否则 table-layout: auto 会把多出来的空间按内容长度比例分给标题列。
    // 商品列按「图 32px + 标题 + ID 副行 + 内边距」收窄，避免长标题挤压数值列。
    const PRODUCT_HEAD_WIDTH = { id: '132px', title: '150px' };

    // 可点看周折线的指标列（XMind「点击字段指标 → 周维度折线预览」）：
    // 键与后端 _product_trend 周序列字段一一对应；prev_/share/anomaly 等派生列不在此列。
    const TRENDABLE_METRIC_KEYS = new Set([
      'gsv', 'net_sales', 'visitors', 'buyers', 'payment_qty', 'conversion',
      'aov', 'refund_rate', 'ad_spend', 'net_expense_ratio', 'operating_profit', 'profit_rate',
    ]);

    // 问题/投放榜直接进入动作闭环；正向榜仍保留“趋势 + 查看诊断”的轻量操作。
    const ACTION_BOARD_KEYS = new Set(['decline', 'decline_yoy', 'loss', 'paid', 'new_paid']);

    function renderProductTable(rows, boardKey) {
      if (!rows || !rows.length) return null;
      const board = boardOf(boardKey);
      // 同比榜的诊断弹窗要读去年同期字段，用诊断来源标记区分（不能靠 withDelta 猜）。
      const diagnosisSource = board.key === 'decline_yoy' ? { yoy: true } : null;
      const enabledColumns = readProductColumns(board.key);
      const columns = productTableColumns(board.key);
      const barMeta = productDataBarMeta(rows, columns);
      const renderRow = (row) => h('tr', null,
        ...columns.map((col) => {
          if (col.kind === 'title') return productTitleCell(row, enabledColumns.has('product_id'));
          const cell = productCellValue(row, col, board.withDelta);
          // 数值指标单元格可点：点哪个字段看哪个字段的近 8 周折线。
          const clickable = TRENDABLE_METRIC_KEYS.has(col.key)
            && row[col.key] !== null && row[col.key] !== undefined;
          const metricValue = numericProductMetric(row, col);
          const bar = metricValue !== null ? barMeta.get(col.key) : null;
          // 每个数值列都带环比/同比小字：榜单要能直接回答「比上期、比去年涨跌多少」。
          const lines = productDeltaLines(row, col);
          let td;
          if (bar) {
            const ratio = Math.min(1, Math.abs(metricValue) / bar.max);
            const left = bar.centered && metricValue < 0 ? 50 - ratio * 50 : (bar.centered ? 50 : 0);
            const width = ratio * (bar.centered ? 50 : 100);
            td = h('td', { class: `${cell.cls} pr-table__bar-cell${clickable ? ' pr-cell-trend' : ''}` },
              h('span', { class: `pr-table__bar-track${bar.centered ? ' is-centered' : ''}`, 'aria-hidden': 'true' },
                h('span', {
                  class: `pr-table__bar-fill${metricValue < 0 ? ' is-negative' : ''}`,
                  style: `left:${left}%;width:${width}%`,
                })),
              h('div', { class: 'pr-table__bar-value' }, stackContent(cell.text, lines)));
          } else if (lines.length) {
            td = h('td', { class: cell.cls + (clickable ? ' pr-cell-trend' : '') }, stackContent(cell.text, lines));
          } else {
            td = h('td', { class: cell.cls + (clickable ? ' pr-cell-trend' : ''), text: cell.text });
          }
          if (bar) td.setAttribute('aria-label', `${col.label}: ${cell.text}`);
          if (clickable) {
            td.setAttribute('title', bar ? `${cell.text}；点击查看该指标近 8 周折线` : '点击查看该指标近 8 周折线');
            td.setAttribute('role', 'button');
            td.setAttribute('tabindex', '0');
            td.addEventListener('click', () => openProductTrend(row, col.key));
            td.addEventListener('keydown', (event) => {
              if (event.key === 'Enter' || event.key === ' ') {
                event.preventDefault();
                openProductTrend(row, col.key);
              }
            });
          }
          return td;
        }),
      );
      return h('div', { class: 'pr-table-scroll' },
        window.TmallUI.table({
          tableClass: 'pr-table pr-table--products',
          columns: [
            ...columns.map((col) => ({
              key: col.key,
              label: board.withDelta ? col.label : (col.labelTop || col.label),
              numeric: !(PRODUCT_IDENTITY_KINDS.includes(col.kind) || col.kind === 'text'),
              headerClassName: PRODUCT_HEAD_WIDTH[col.kind] ? `pr-table__head--${col.kind}` : '',
              renderHeader: () => {
                const label = board.withDelta ? col.label : (col.labelTop || col.label);
                return PRODUCT_HEAD_WIDTH[col.kind]
                  ? h('span', { style: `display:block;width:${PRODUCT_HEAD_WIDTH[col.kind]}`, text: label })
                  : label;
              },
            })),
            { key: '_actions', label: '操作', headerClassName: 'pr-table__head--actions' },
          ],
          rows,
          renderRow: (row) => {
            const tr = renderRow(row);
            tr.append(h('td', { class: 'pr-table__action' },
              h('button', {
                type: 'button', class: 'ui-button ui-button--ghost ui-button--compact', text: '趋势',
                title: '近 8 周指标折线，弹窗内可切换字段',
                onclick: () => openProductTrend(row),
              }),
              h('button', {
                type: 'button', class: 'ui-button ui-button--ghost ui-button--compact', text: '查看诊断',
                onclick: () => openProductDiagnosis(row, board.withDelta, diagnosisSource),
              }),
              ACTION_BOARD_KEYS.has(board.key) ? h('button', {
                type: 'button', class: 'ui-button ui-button--ghost ui-button--compact', text: '创建动作',
                title: '打开单品诊断并填写运营动作',
                onclick: () => openProductDiagnosis(row, board.withDelta, diagnosisSource),
              }) : null));
            return tr;
          },
        }));
    }

    // ------------------------------------------------ 货品表格字段设置（公共组件）
    // 复用全站 DemoFieldSelector（field-selector.js）：分组 / 搜索 / 拖拽排序 / 必锁列，
    // 与 overview 的字段设置同款体验。
    // 对话框挂在 body 上按需创建；一次只编辑一张榜单，切换榜单时重设配置。
    let fieldDialog = null;
    let fieldSelector = null;
    let fieldBoard = null;
    let lastProductContext = null;

    function refreshProductTables() {
      if (lastProductContext) renderProductAnalysis(lastProductContext);
      // 货品证据表（六段板块数据内）也用同一份列配置，一并同步。
      if (typeof onColumnsChanged === 'function') onColumnsChanged();
    }

    // 主闭包渲染货品区块时登记 context，供列开关变更后重渲染使用。
    function rememberContext(context) {
      lastProductContext = context;
    }

    function ensureFieldDialog() {
      if (fieldDialog) return fieldDialog;
      fieldDialog = h('dialog', { class: 'modal-form ui-field-selector-dialog pr-columns-dialog' });
      document.body.append(fieldDialog);
      // 点击遮罩自动关闭：backdrop 的点击 target 就是 dialog 本身；
      // 按下起点在内容里（拖拽排序后松在遮罩上）则不关。
      let pressedInside = false;
      fieldDialog.addEventListener('pointerdown', (event) => {
        pressedInside = event.target !== fieldDialog;
      });
      fieldDialog.addEventListener('click', (event) => {
        if (event.target === fieldDialog && !pressedInside) fieldDialog.close();
      });
      fieldDialog.addEventListener('close', () => { fieldDialog.close(); });
      return fieldDialog;
    }

    function fieldGroupsFor(boardKey) {
      const columns = boardColumns(boardKey);
      return COLUMN_GROUPS
        .map((group) => ({
          label: group.label,
          fields: columns
            .filter((col) => col.group === group.keys)
            .map((col) => ({ key: col.key, label: col.label, required: false, locked: Boolean(col.fixed) })),
        }))
        .filter((group) => group.fields.length);
    }

    function closeProductFieldDialog() {
      if (fieldDialog?.open) fieldDialog.close();
      fieldBoard = null;
    }

    // 字段选择器单例 + 挂载点也单例：DemoFieldSelector 闭包绑定创建时的 root 元素，
    // 每次打开换新 div 会导致它渲染进旧的 detached 节点（第二次打开空白）。
    let fieldSelectorRoot = null;

    function openProductFieldDialog(boardKey) {
      const board = boardOf(boardKey);
      const dialog = ensureFieldDialog();
      fieldBoard = board.key;
      const selected = [...readProductColumns(board.key)];
      if (!fieldSelectorRoot) {
        fieldSelectorRoot = h('div');
        document.body.append(fieldSelectorRoot);
        fieldSelectorRoot.hidden = true;
      }
      const root = fieldSelectorRoot;
      dialog.replaceChildren(
        // 结构对齐公共约定：modal-form__header / __body / __footer
        // （components.css 的 ui-field-selector-dialog 布局按这三个类划分 grid 行）。
        h('div', { class: 'modal-form__header' },
          h('div', null,
            h('span', { class: 'section-kicker', text: '字段设置' }),
            h('h3', { id: 'prColumnsTitle', text: `${board.label} · 展示字段` }),
            h('p', { text: '勾选要展示的字段，拖动调整列顺序；每张榜单单独保存。' })),
          h('button', {
            type: 'button', class: 'pr-dialog-close', 'aria-label': '关闭', text: '×',
            onclick: () => closeProductFieldDialog(),
          })),
        h('div', { class: 'modal-form__body' },
          h('div', { 'data-pr-product-field-selector': '' }),
          h('p', { class: 'modal-form__status', 'data-pr-columns-status': '' })),
        h('div', { class: 'modal-form__footer' },
          h('button', {
            type: 'button', class: 'ui-button ui-button--ghost ui-button--compact', text: '恢复默认',
            onclick: () => {
              storeProductColumns(board.key, defaultProductColumns(board.key));
              syncFromDialog();
              refreshProductTables();
            },
          }),
          h('button', {
            type: 'button', class: 'ui-button ui-button--primary', text: '应用',
            onclick: () => { syncFromDialog(); closeProductFieldDialog(); },
          })),
      );
      if (!fieldSelector) {
        fieldSelector = window.DemoFieldSelector.create({
          root,
          emptyText: '尚未选择字段',
          searchPlaceholder: '搜索字段名称',
          onChange: () => {
            // 勾选即保存即重渲染（即时反馈一致），
            // 「应用」按钮只负责关对话框。
            syncFromDialog();
            const status = dialog.querySelector('[data-pr-columns-status]');
            if (status) status.textContent = `已更新 ${fieldSelector.getSelected().length} 列。`;
          },
        });
      }
      fieldSelector.setConfig({ groups: fieldGroupsFor(board.key), selected });
      const mount = dialog.querySelector('[data-pr-product-field-selector]');
      mount.replaceChildren(root);
      root.hidden = false;
      dialog.setAttribute('aria-labelledby', 'prColumnsTitle');
      if (!dialog.open) dialog.showModal();
      window.lucide?.createIcons();
    }

    /** 把字段选择器当前勾选写回 localStorage 并重渲染表格。 */
    function syncFromDialog() {
      if (!fieldSelector || !fieldBoard) return;
      const keys = fieldSelector.getSelected()
        // 过滤掉该榜不支持的列（field-selector 的 selected 可能混入其他榜的 key）。
        .filter((key) => boardColumns(fieldBoard).some((col) => col.key === key));
      storeProductColumns(fieldBoard, new Set(keys));
      refreshProductTables();
    }

    // 兼容旧入口：主闭包切走货品页签时调用（原浮层收起）。
    function closeProductFieldPopover() {
      closeProductFieldDialog();
    }

    function productTableToolbar(boardKey) {
      const board = boardOf(boardKey);
      const button = h('button', {
        type: 'button',
        class: 'ui-button ui-button--ghost ui-button--compact',
        'aria-haspopup': 'dialog',
        text: '字段设置',
        onclick: (event) => {
          event.stopPropagation();
          openProductFieldDialog(board.key);
        },
      });
      return h('div', { class: 'pr-table-toolbar' },
        h('div', { class: 'pr-table-toolbar__meta' },
          h('span', { text: board.label }),
          h('small', { text: '列可勾选与排序；商品名只显示前 8 个字，悬停可看全文。' })),
        button);
    }

    // 每张榜一个面板（含该榜专属的字段设置工具栏），供主闭包统一渲染。
    function productBoardPanel(title, hint, rows, boardKey, emptyText) {
      const table = renderProductTable(rows, boardKey);
      return h('article', { class: 'ui-panel pr-analysis-panel' },
        h('div', { class: 'panel__header' },
          h('div', null, h('h3', { class: 'panel__title', text: title }), h('p', { class: 'panel__hint', text: hint })),
          productTableToolbar(boardKey)),
        h('div', { class: 'ui-panel__body' },
          table || h('p', { class: 'pr-material__empty', text: emptyText || '暂无数据。' })),
      );
    }

    /** 证据块用：仅按钮的轻量字段设置入口（块标题由外层 material 承载）。 */
    function fieldSettingsButton(boardKey) {
      const board = boardOf(boardKey);
      return h('button', {
        type: 'button',
        class: 'ui-button ui-button--ghost ui-button--compact',
        'aria-haspopup': 'dialog',
        text: '字段设置',
        onclick: (event) => {
          event.stopPropagation();
          openProductFieldDialog(board.key);
        },
      });
    }

    return {
      rememberContext,
      renderProductTable,
      productTableToolbar,
      productBoardPanel,
      fieldSettingsButton,
      closeProductFieldPopover,
    };
  }

  global.createProductColumns = createProductColumns;
})(window);
