/*
 * 单品详情 KPI 趋势下钻的数据整形与指标口径。
 *
 * 单独的模块便于 Node 契约测试直接跑生产代码；页面只负责渲染。
 * 口径必须与 api/product_detail_api.py 的 _aggregate_detail_rows 保持一致：
 *   支付转化率 = 支付人数 / 访客数
 *   客单价     = 支付金额 / 支付人数
 *   费比       = 推广花费 / 净销售额
 */
(function (root, factory) {
  const api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.ProductDetailDrill = api;
})(typeof window !== 'undefined' ? window : globalThis, function () {
  'use strict';

  const METRIC_LABELS = {
    net_sales: '净销售额',
    payment_amount: '支付金额',
    operating_profit: '利润(支付预估)',
    payment_conversion_rate: '支付转化率',
    expense_ratio: '费比',
    average_order_value: '客单价',
  };
  const RATE_METRICS = new Set(['payment_conversion_rate', 'expense_ratio', 'average_order_value']);
  const SUM_FIELDS = [
    'payment_amount', 'net_sales', 'operating_profit', 'product_visitors',
    'ad_spend', 'payment_buyers', 'payment_qty',
  ];

  function toNumber(value) {
    if (value === null || value === undefined || value === '') return null;
    const number = Number(value);
    return Number.isFinite(number) ? number : null;
  }

  function pad2(value) {
    return String(value).padStart(2, '0');
  }

  function dateParts(value) {
    const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(value || ''));
    if (!match) return null;
    return { year: Number(match[1]), month: Number(match[2]), day: Number(match[3]) };
  }

  function formatDate(parts) {
    return `${parts.year}-${pad2(parts.month)}-${pad2(parts.day)}`;
  }

  // 以周一为一周起点；用 UTC 只做“日期 + 天数”的算术，避免本地时区把日期挪一天。
  function weekKey(value) {
    const parts = dateParts(value);
    const raw = String(value || '').slice(0, 10);
    if (!parts) return { key: raw, label: raw };
    const day = new Date(Date.UTC(parts.year, parts.month - 1, parts.day));
    const offset = (day.getUTCDay() + 6) % 7;
    const start = new Date(day.getTime() - offset * 86400000);
    const end = new Date(start.getTime() + 6 * 86400000);
    const startKey = formatDate({ year: start.getUTCFullYear(), month: start.getUTCMonth() + 1, day: start.getUTCDate() });
    const endKey = formatDate({ year: end.getUTCFullYear(), month: end.getUTCMonth() + 1, day: end.getUTCDate() });
    return { key: startKey, label: `${startKey} ~ ${endKey}` };
  }

  function monthKey(value) {
    const raw = String(value || '').slice(0, 10);
    return { key: raw.slice(0, 7), label: raw.slice(0, 7) };
  }

  function netSales(row) {
    const explicit = toNumber(row.net_sales);
    if (explicit !== null) return explicit;
    const payment = toNumber(row.payment_amount);
    const refund = toNumber(row.refund_amount);
    return payment !== null && refund !== null ? payment - refund : null;
  }

  function emptyGroup(date, label) {
    const group = { date, label };
    SUM_FIELDS.forEach((field) => { group[field] = null; });
    group._present = {};
    return group;
  }

  function add(group, field, value) {
    const number = toNumber(value);
    if (number === null) return;
    group[field] = (group[field] || 0) + number;
    group._present[field] = true;
  }

  function accumulate(group, row) {
    add(group, 'payment_amount', row.payment_amount);
    add(group, 'net_sales', netSales(row));
    add(group, 'operating_profit', row.operating_profit);
    add(group, 'product_visitors', row.product_visitors != null ? row.product_visitors : row.ipv);
    add(group, 'ad_spend', row.ad_spend);
    add(group, 'payment_buyers', row.payment_buyers != null ? row.payment_buyers : row.buyers);
    add(group, 'payment_qty', row.payment_qty);
  }

  function finalize(group) {
    SUM_FIELDS.forEach((field) => {
      if (!group._present[field]) group[field] = null;
    });
    delete group._present;
    return group;
  }

  function aggregate(rows, period) {
    const mode = period === 'weekly' || period === 'monthly' ? period : 'daily';
    const groups = new Map();
    (Array.isArray(rows) ? rows : []).forEach((row) => {
      if (!row || !row.date) return;
      const raw = String(row.date).slice(0, 10);
      let key = raw;
      let label = raw;
      if (mode === 'weekly') {
        const bucket = weekKey(raw);
        key = bucket.key;
        label = bucket.label;
      } else if (mode === 'monthly') {
        const bucket = monthKey(raw);
        key = bucket.key;
        label = bucket.label;
      }
      let group = groups.get(key);
      if (!group) {
        group = emptyGroup(key, label);
        groups.set(key, group);
      }
      accumulate(group, row);
    });
    return [...groups.values()]
      .map(finalize)
      .sort((left, right) => String(left.date).localeCompare(String(right.date)));
  }

  function metricValue(row, metric) {
    if (!row) return null;
    if (metric === 'net_sales') return toNumber(row.net_sales);
    if (metric === 'payment_amount') return toNumber(row.payment_amount);
    if (metric === 'operating_profit') return toNumber(row.operating_profit);
    if (metric === 'payment_conversion_rate') {
      const visitors = toNumber(row.product_visitors != null ? row.product_visitors : row.ipv);
      const buyers = toNumber(row.payment_buyers != null ? row.payment_buyers : row.buyers);
      return buyers !== null && visitors !== null && visitors > 0 ? buyers / visitors : null;
    }
    if (metric === 'expense_ratio') {
      const sales = toNumber(row.net_sales);
      const spend = toNumber(row.ad_spend);
      return sales !== null && sales > 0 && spend !== null ? spend / sales : null;
    }
    if (metric === 'average_order_value') {
      const payment = toNumber(row.payment_amount);
      const buyers = toNumber(row.payment_buyers != null ? row.payment_buyers : row.buyers);
      return payment !== null && buyers !== null && buyers > 0 ? payment / buyers : null;
    }
    return null;
  }

  function totals(rows) {
    const group = emptyGroup('', '');
    (Array.isArray(rows) ? rows : []).forEach((row) => {
      if (row) accumulate(group, row);
    });
    return finalize(group);
  }

  function summarize(rows, metric) {
    const list = (Array.isArray(rows) ? rows : [])
      .slice()
      .sort((left, right) => String(left.date).localeCompare(String(right.date)));
    const values = list
      .map((row) => metricValue(row, metric))
      .filter((value) => value !== null && Number.isFinite(value));
    if (!values.length) return null;
    const totalRow = totals(list);
    const aggregateValue = RATE_METRICS.has(metric)
      ? metricValue(totalRow, metric)
      : values.reduce((sum, value) => sum + value, 0);
    return {
      latest: values[values.length - 1],
      max: Math.max(...values),
      min: Math.min(...values),
      aggregate: aggregateValue,
      aggregateLabel: RATE_METRICS.has(metric) ? '区间值' : '区间合计',
      count: values.length,
      total: totalRow,
    };
  }

  return { METRIC_LABELS, RATE_METRICS, aggregate, metricValue, summarize, totals };
});
