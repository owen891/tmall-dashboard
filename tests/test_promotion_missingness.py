"""T04: null/zero/partial values, frozen grain coverage and pure Node UI tests."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from app import create_app
from db import get_db


class PromotionMissingnessTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = str(Path(self.temp.name) / 'fixture.db')
        self.app = create_app({'TESTING': True, 'DATABASE_PATH': self.path})
        self.client = self.app.test_client()
        with get_db(self.path) as c:
            c.execute("INSERT INTO products(product_id,title) VALUES('p','fixture')")
            for day in ('2026-10-01', '2026-10-02'):
                c.execute("""INSERT INTO promotion_daily_facts(
                    date,channel,campaign_id,unit_id,product_id,grain,ad_spend,
                    attributed_payment_amount,impressions,clicks,payment_buyers,
                    direct_payment_amount,indirect_payment_amount,cart_adds,new_buyers)
                    VALUES(?, 'search','c','u','p','',10,50,100,10,2,30,NULL,0,0)""", (day,))
            c.commit()

    def get(self, grain='product', endpoint='/api/promotion', extra=''):
        response = self.client.get(f'{endpoint}?start=2026-10-01&end=2026-10-31&group_by={grain}{extra}')
        try:
            self.assertEqual(response.status_code, 200)
            return response.get_json()
        finally:
            response.close()

    def test_all_null_real_zero_partial_across_product_campaign_channel_and_unit(self):
        for values, status, expected_value, observed in (
                ((None, None), 'missing-fields', None, 0),
                ((0, 0), 'available', 0, 2),
                ((None, 7), 'partial', 7, 1)):
            with get_db(self.path) as c:
                for day, value in zip(('2026-10-01', '2026-10-02'), values):
                    c.execute('UPDATE promotion_daily_facts SET indirect_payment_amount=? WHERE date=?', (value, day))
                c.commit()
            for grain in ('product', 'campaign', 'channel', 'unit'):
                with self.subTest(values=values, grain=grain):
                    payload = self.get(grain)
                    self.assertEqual(payload['data']['rows'][0]['indirect_payment_amount'], expected_value)
                    for row in (payload['data']['rows'][0], payload['data']['summary']):
                        self.assertEqual(row['indirect_payment_amount'], expected_value)
                        self.assertEqual(row['metric_availability']['indirect_payment_amount'], status)
                        self.assertEqual(row['metric_coverage']['indirect_payment_amount'], {
                            'observed_rows': observed, 'expected_rows': 2,
                            'source': 'promotion_daily_facts', 'unit': 'fact_rows'})
                        self.assertEqual(row['source_window'], {'start': '2026-10-01', 'end': '2026-10-31'})
                        self.assertEqual(row['source_grain'], grain)
                        self.assertEqual(row['roi'], 5)  # no ROI formula substitution
                    self.assertEqual(payload['availability'], 'available')
                    if status == 'missing-fields':
                        self.assertIn('indirect_payment_amount', payload['missing_fields'])
                    self.assertEqual(payload['data']['coverage_unit'], 'selected_fact_rows_not_calendar_dates')

    def test_partial_inputs_and_zero_denominator_do_not_create_ratios(self):
        for column, values, status in (
                ('attributed_payment_amount', (None, 50), 'partial'),
                ('attributed_payment_amount', (None, None), 'missing-fields'),
                ('ad_spend', (0, 0), 'insufficient-data')):
            with get_db(self.path) as c:
                c.execute('UPDATE promotion_daily_facts SET ad_spend=10,attributed_payment_amount=50')
                for day, value in zip(('2026-10-01', '2026-10-02'), values):
                    c.execute(f'UPDATE promotion_daily_facts SET {column}=? WHERE date=?', (value, day))
                c.commit()
            for grain in ('product', 'campaign', 'channel'):
                with self.subTest(column=column, values=values, grain=grain):
                    data = self.get(grain)['data']
                    for row in (data['rows'][0], data['summary']):
                        self.assertIsNone(row['roi'])
                        self.assertEqual(row['metric_availability']['roi'], status)
        with get_db(self.path) as c:
            c.execute('UPDATE promotion_daily_facts SET ad_spend=10,attributed_payment_amount=0'); c.commit()
        self.assertEqual(self.get()['data']['rows'][0]['roi'], 0)

    def test_zero_fact_behavior_does_not_fall_back_to_nonzero_month(self):
        with get_db(self.path) as c:
            c.execute("INSERT INTO paid_detail(product_id,date_range,cart_adds,new_buyers,total_orders,favs) VALUES('p','2026-10',9,8,NULL,0)")
            c.commit()
        row = self.get()['data']['rows'][0]
        self.assertEqual(row['cart_adds'], 0)
        self.assertEqual(row['new_buyers'], 0)
        self.assertEqual(row['metric_availability']['cart_adds'], 'available')
        self.assertEqual(row['metric_coverage']['cart_adds']['source'], 'promotion_daily_facts')
        self.assertIsNone(row['total_orders'])
        self.assertEqual(row['metric_availability']['total_orders'], 'missing-fields')
        self.assertEqual(row['favs'], 0)
        with get_db(self.path) as c:
            c.execute('UPDATE promotion_daily_facts SET cart_adds=NULL,new_buyers=NULL'); c.commit()
        row = self.get()['data']['rows'][0]
        self.assertEqual(row['cart_adds'], 9)
        self.assertEqual(row['metric_coverage']['cart_adds'], {
            'source': 'paid_detail', 'unit': 'month_rows', 'observed_rows': 1, 'expected_rows': 1})

    def test_inactive_missing_impressions_are_excluded_from_ctr_coverage(self):
        with get_db(self.path) as c:
            c.execute("UPDATE promotion_daily_facts SET ad_spend=0, clicks=0, impressions=NULL WHERE date='2026-10-02'")
            c.commit()
        row = self.get()['data']['rows'][0]
        self.assertEqual(row['ctr'], 0.1)
        self.assertEqual(row['metric_availability']['ctr'], 'available')
        self.assertEqual(row['metric_coverage']['impressions'], {
            'observed_rows': 1, 'expected_rows': 1,
            'source': 'promotion_daily_facts', 'unit': 'fact_rows',
            'excluded_inactive_rows': 1,
        })

        with get_db(self.path) as c:
            c.execute("UPDATE promotion_daily_facts SET impressions=NULL WHERE date='2026-10-01'")
            c.commit()
        row = self.get()['data']['rows'][0]
        self.assertEqual(row['metric_availability']['ctr'], 'missing-fields')
        self.assertIsNone(row['ctr'])

    def test_all_inactive_missing_impressions_are_insufficient_not_missing(self):
        with get_db(self.path) as c:
            c.execute("UPDATE promotion_daily_facts SET ad_spend=0, clicks=0, impressions=NULL")
            c.commit()
        row = self.get()['data']['rows'][0]
        self.assertEqual(row['metric_coverage']['impressions'], {
            'observed_rows': 0, 'expected_rows': 0,
            'source': 'promotion_daily_facts', 'unit': 'fact_rows',
            'excluded_inactive_rows': 2,
        })
        self.assertEqual(row['metric_availability']['impressions'], 'insufficient-data')
        self.assertEqual(row['metric_availability']['ctr'], 'insufficient-data')
        self.assertEqual(row['metric_availability']['cpm'], 'insufficient-data')
        self.assertIsNone(row['ctr'])

    def test_summary_denominator_counts_facts_not_grouped_products(self):
        with get_db(self.path) as c:
            c.execute("INSERT INTO products(product_id,title) VALUES('p2','fixture2')")
            c.execute("""INSERT INTO promotion_daily_facts(date,channel,campaign_id,product_id,
                      ad_spend,attributed_payment_amount,indirect_payment_amount)
                      VALUES('2026-10-03','search','c2','p2',5,10,0)""")
            c.commit()
        data = self.get()['data']
        self.assertEqual(len(data['rows']), 2)
        self.assertEqual(data['summary']['metric_coverage']['indirect_payment_amount']['expected_rows'], 3)
        self.assertEqual(data['summary']['metric_coverage']['indirect_payment_amount']['observed_rows'], 1)
        self.assertEqual(data['summary']['metric_availability']['indirect_payment_amount'], 'partial')

    def test_details_and_plan_type_summary_preserve_missingness(self):
        with get_db(self.path) as c:
            c.execute("UPDATE promotion_daily_facts SET grain='campaign'")
            c.execute("INSERT INTO promotion_campaign_items(shop_id,campaign_id,product_id,campaign_name,channel) VALUES('default','c','p','控点击计划','search')")
            c.commit()
        detail = self.get(endpoint='/api/promotion/campaign-detail', extra='&campaign_id=c')['data']['summary']
        self.assertIsNone(detail['indirect_payment_amount'])
        self.assertEqual(detail['metric_availability']['indirect_payment_amount'], 'missing-fields')
        self.assertEqual(detail['metric_coverage']['indirect_payment_amount']['expected_rows'], 2)
        product = self.get(endpoint='/api/promotion/product-detail', extra='&product_id=p')['data']
        for row in (product['summary'], product['campaigns'][0], product['channel_mix'][0]):
            self.assertIsNone(row['indirect_payment_amount'])
            self.assertEqual(row['metric_availability']['indirect_payment_amount'], 'missing-fields')
        types = self.get(endpoint='/api/promotion/plan-types')['data']['rows'][0]
        self.assertIsNone(types['indirect_payment_amount'])
        self.assertEqual(types['metric_coverage']['indirect_payment_amount']['expected_rows'], 2)

    def test_pure_node_formatters_real_cards_tables_and_export_agree(self):
        root = Path(__file__).resolve().parents[1]
        script = r"""
const assert = require('node:assert/strict'), fs = require('node:fs'), vm = require('node:vm');
const metrics = require('./frontend/ui_demo/assets/promotion-live.js');
const live = fs.readFileSync('frontend/ui_demo/assets/promotion-live.js', 'utf8');
const views = fs.readFileSync('frontend/ui_demo/assets/promotion-views-live.js', 'utf8');
function fn(source, name) {
  const start = source.indexOf('  function ' + name + '(');
  const end = source.indexOf('\n  function ', start + 3);
  // The tested functions are followed immediately by another declaration.
  return source.slice(start, end).trim();
}
function row(value, status, observed=0) {
  const r = {channel:'search',campaign_id:'c',campaign_name:'fixture',metric_availability:{},metric_coverage:{}};
  ['ad_spend','attributed_payment_amount','direct_payment_amount','indirect_payment_amount','impressions','clicks','payment_buyers','link_gsv','roi','ctr','cvr','cart_adds','cart_cost','new_buyers','new_customer_cost'].forEach(k => {
    r[k]=value;r.metric_availability[k]=status;r.metric_coverage[k]={observed_rows:observed,expected_rows:2,source:'promotion_daily_facts',unit:'fact_rows'};
  }); return r;
}
assert.equal(metrics.chartValue(row(7,'partial',1),'indirect_payment_amount'),null);
assert.equal(metrics.chartValue(row(0,'available',2),'indirect_payment_amount'),0);
assert.equal(metrics.money(null), '--'); assert.equal(metrics.ratio(0), '0.00');
assert.equal(metrics.format(row(null,'missing-fields'),'indirect_payment_amount','money'), '--（未提供）');
assert.equal(metrics.format(row(0,'available',2),'indirect_payment_amount','money'), '￥0');
assert.match(metrics.format(row(7,'partial',1),'indirect_payment_amount','money'), /部分 1\/2/);
assert.match(metrics.exportValue(row(7,'partial',1),'indirect_payment_amount'), /部分 1\/2/);
const nodes = new Map(), handlers = {};
const $ = selector => { if(!nodes.has(selector)) nodes.set(selector,{textContent:'',innerHTML:'',value:'',dataset:{},querySelector(){return {textContent:''};},addEventListener(){}}); return nodes.get(selector); };
const context={promotionMetrics:metrics,metric:(r,k,kind)=>`<span title="${metrics.compactTitle(r,k,kind)}">${metrics.valueText(r,k,kind)}${metrics.statusLabel(r,k)?`<span class="promotion-metric__status">${metrics.statusLabel(r,k)}</span>`:''}</span>`,$,$$:()=>[],state:{period:'2026-10',view:'plans',campaignRows:[],channelRows:[]},number:metrics.number,money:metrics.money,moneyCompact:metrics.money,ratio:metrics.ratio,percent:metrics.percent,esc:String,roiTone:()=> 'muted',range:()=>({start:'2026-10-01',end:'2026-10-31'}),window:{addEventListener:(name,cb)=>handlers[name]=cb},loadCampaigns(){},switchView(){},exportCsv:(name,headers,rows)=>context.exported={headers,rows}};
vm.createContext(context);
vm.runInContext(fn(live,'renderKpis'),context);
vm.runInContext(fn(live,'renderCommandBoard'),context);
// Extract exact render body without triggering any browser, fetch or startup.
vm.runInContext(fn(views,'renderChannelCards'),context);
vm.runInContext(fn(views,'renderCampaignTable'),context);
vm.runInContext(fn(views,'bindViewTabs'),context);
context.bindViewTabs();
for(const r of [row(null,'missing-fields'),row(0,'available',2),row(7,'partial',1)]) {
 context.renderKpis([r]);
 const expected=metrics.valueText(metrics.summarize([r]),'indirect_payment_amount','money');
 assert.equal($('[data-promotion-kpi="indirect"]').textContent,expected);
 assert.equal($('[data-promotion-kpi-status="indirect"]').textContent,metrics.statusLabel(metrics.summarize([r]),'indirect_payment_amount'));
 if(r.metric_availability.indirect_payment_amount==='partial') assert.ok($('[data-promotion-quality-body]').textContent.includes('promotion_daily_facts'));
 context.state.campaignRows=[r];context.renderCampaignTable();
 assert.ok($('[data-promotion-campaigns-body]').innerHTML.includes(metrics.valueText(r,'attributed_payment_amount','money')));
 if(r.metric_availability.ctr==='partial') {
   assert.ok($('[data-promotion-campaigns-body]').innerHTML.includes('部分数据'));
   assert.ok($('[data-promotion-campaigns-body]').innerHTML.includes(metrics.format(r,'ctr','percent')));
 }
 handlers['tmall:export']({preventDefault(){}});
 assert.equal(context.exported.rows[0].at(-1),metrics.exportValue(r,'indirect_payment_amount'));
 assert.equal(context.exported.headers.length,context.exported.rows[0].length);
 const channel={...r};context.state.channelRows=[channel];context.renderChannelCards();
 assert.ok($('[data-promotion-channel-cards]').innerHTML.includes(metrics.valueText(channel,'roi','ratio')));
 if(channel.metric_availability.ctr==='partial') {
   assert.ok($('[data-promotion-channel-cards]').innerHTML.includes(metrics.valueText(channel,'ctr','percent')));
   assert.ok($('[data-promotion-channel-cards]').innerHTML.includes('promotion-metric__status'));
 }
 if(channel.metric_availability.roi==='partial') assert.ok($('[data-promotion-channel-cards]').innerHTML.includes(metrics.format(channel,'roi','ratio')));
 assert.ok(!$('[data-promotion-channel-cards]').innerHTML.includes('没有渠道推广数据'));
 assert.equal($('[data-promotion-channel-cards-count]').textContent,'1 个渠道');
 context.renderCommandBoard([r]);
 const q=metrics.summarize([r]);
 assert.equal($('[data-promotion-funnel-meta="clicks"]').textContent,`${metrics.compact(q,'impressions','number')} 次展现 · 点击率 ${metrics.compact(q,'ctr','percent')}`);
 assert.equal($('[data-promotion-funnel-meta="gmv"]').textContent,`推广成交 · 推广 ROI ${metrics.compact(q,'roi','ratio')}`);
 assert.equal($('[data-promotion-signal="paid_share"]').textContent,metrics.valueText(q,'paid_share','percent'));
 assert.equal($('[data-promotion-signal-status="paid_share"]').textContent,metrics.statusLabel(q,'paid_share'));
}
const realZero={...row(0,'available',2),ad_spend:10,paid_share:0};
context.renderCommandBoard([realZero]);
assert.equal($('[data-promotion-signal="roi"]').textContent,'0.00');
assert.equal($('[data-promotion-funnel-meta="gmv"]').textContent,'推广成交 · 推广 ROI 0.00');
assert.match($('[data-promotion-insight-copy]').textContent,/ROI 0.00/);
const realZeroShare={...realZero,attributed_payment_amount:10};context.renderCommandBoard([realZeroShare]);
assert.equal($('[data-promotion-signal="paid_share"]').textContent,'0.00%');
console.log('PROMOTION_MISSINGNESS_UI_OK');
"""
        completed = subprocess.run(['node', '-e', script], cwd=root, capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        self.assertIn('PROMOTION_MISSINGNESS_UI_OK', completed.stdout)


if __name__ == '__main__':
    unittest.main()
