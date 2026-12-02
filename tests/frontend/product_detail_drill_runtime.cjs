#!/usr/bin/env node
'use strict';
// Runs the production drilldown math module, not a copy of its formulas.
const assert = require('node:assert/strict');
const path = require('node:path');

const rootArg = process.argv.indexOf('--root');
const root = path.resolve(rootArg >= 0 ? process.argv[rootArg + 1] : path.join(__dirname, '..', '..'));
const drill = require(path.join(root, 'frontend/ui_demo/assets/product-detail-drill.js'));

const rows = [
  { date: '2026-11-02', payment_amount: 100, refund_amount: 10, net_sales: 90, product_visitors: 50, payment_buyers: 5, payment_qty: 60, ad_spend: 9, operating_profit: 30 },
  { date: '2026-11-03', payment_amount: 200, refund_amount: 0, net_sales: 200, product_visitors: 50, payment_buyers: 10, payment_qty: 120, ad_spend: 11, operating_profit: 70 },
  { date: '2026-11-09', payment_amount: 300, refund_amount: 30, net_sales: 270, product_visitors: 100, payment_buyers: 15, payment_qty: 180, ad_spend: 30, operating_profit: 100 },
];

let passed = 0;
function test(name, fn) {
  fn();
  passed += 1;
  console.log(`PASS ${name}`);
}

test('daily aggregation keeps one row per date and computes net sales', () => {
  const daily = drill.aggregate(rows, 'daily');
  assert.equal(daily.length, 3);
  assert.deepEqual(daily.map((row) => row.date), ['2026-11-02', '2026-11-03', '2026-11-09']);
  assert.equal(daily[0].net_sales, 90);
  assert.equal(daily[0].payment_buyers, 5);
});

test('weekly aggregation starts on Monday and labels the full week', () => {
  const weekly = drill.aggregate(rows, 'weekly');
  assert.deepEqual(weekly.map((row) => row.date), ['2026-11-02', '2026-11-09']);
  assert.equal(weekly[0].label, '2026-11-02 ~ 2026-11-08');
  assert.equal(weekly[0].payment_amount, 300);
  assert.equal(weekly[0].net_sales, 290);
  assert.equal(weekly[0].payment_buyers, 15);
});

test('monthly aggregation sums additive fields including operating profit', () => {
  const monthly = drill.aggregate(rows, 'monthly');
  assert.equal(monthly.length, 1);
  assert.equal(monthly[0].date, '2026-11');
  assert.equal(monthly[0].payment_amount, 600);
  assert.equal(monthly[0].net_sales, 560);
  assert.equal(monthly[0].product_visitors, 200);
  assert.equal(monthly[0].payment_buyers, 30);
  assert.equal(monthly[0].ad_spend, 50);
  assert.equal(monthly[0].operating_profit, 200);
});

test('payment conversion uses buyers, never payment quantity', () => {
  assert.equal(drill.metricValue(rows[0], 'payment_conversion_rate'), 0.1);
  const monthly = drill.aggregate(rows, 'monthly')[0];
  assert.equal(drill.metricValue(monthly, 'payment_conversion_rate'), 0.15);
});

test('average order value uses payment amount divided by buyers', () => {
  assert.equal(drill.metricValue(rows[0], 'average_order_value'), 20);
  const monthly = drill.aggregate(rows, 'monthly')[0];
  assert.equal(drill.metricValue(monthly, 'average_order_value'), 20);
});

test('expense ratio uses net sales, matching the product detail API', () => {
  assert.equal(drill.metricValue(rows[0], 'expense_ratio'), 0.1);
  const monthly = drill.aggregate(rows, 'monthly')[0];
  assert.ok(Math.abs(drill.metricValue(monthly, 'expense_ratio') - 50 / 560) < 1e-12);
});

test('rate summaries are weighted across the range instead of averaging ratios', () => {
  const summary = drill.summarize(rows, 'payment_conversion_rate');
  assert.equal(summary.aggregate, 0.15);
  assert.equal(summary.latest, 0.15);
  assert.equal(summary.max, 0.2);
  assert.equal(summary.min, 0.1);
  assert.equal(summary.aggregateLabel, '区间值');
  assert.equal(summary.count, 3);
});

test('additive summaries report the range total', () => {
  const summary = drill.summarize(rows, 'net_sales');
  assert.equal(summary.aggregate, 560);
  assert.equal(summary.aggregateLabel, '区间合计');
});

test('missing rows or unusable metrics return null instead of zero', () => {
  assert.equal(drill.summarize([], 'net_sales'), null);
  assert.equal(drill.metricValue({ payment_amount: 100, product_visitors: 0, payment_buyers: 0 }, 'payment_conversion_rate'), null);
  assert.equal(drill.metricValue({ payment_amount: 100, net_sales: 0, ad_spend: 10 }, 'expense_ratio'), null);
  assert.equal(drill.metricValue({ payment_amount: 100, payment_buyers: 0 }, 'average_order_value'), null);
});

console.log(`OK ${passed} drilldown contracts`);
