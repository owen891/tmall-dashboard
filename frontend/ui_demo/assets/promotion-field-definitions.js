(function () {
  // 智效引擎「无界监控」四组列（2026-11-12 重构）：
  // 基础信息 → 成交表现 → 退款表现 → 利润表现 → 营销表现。
  // 退款/利润列来自 daily_data（BI 运营视窗口径），缺失时后端给 None，前端显示 '--'。
  const columns = [
    { key: 'product', label: '商品主图 / 商品', group: '基础信息' },
    { key: 'priority_level', label: '处理优先级', group: '基础信息', format: 'priority' },
    { key: 'link_gsv', label: '支付金额', group: '成交表现', format: 'moneyNullable' },
    { key: 'link_net_sales', label: '支付金额(去退款)', group: '成交表现', format: 'moneyNullable' },
    { key: 'total_orders', label: '推广订单数', group: '成交表现', format: 'numberNullable' },
    { key: 'link_refund_amount', label: '退款金额', group: '退款表现', format: 'moneyNullable' },
    { key: 'refund_rate', label: '退款率(金额)', group: '退款表现', format: 'percentNullable' },
    { key: 'link_operating_profit', label: '利润(预估)', group: '利润表现', format: 'moneyNullable' },
    { key: 'profit_rate', label: '利润率(预估)', group: '利润表现', format: 'percentNullable' },
    { key: 'link_gross_profit', label: '毛利率基准利润', group: '利润表现', format: 'moneyNullable' },
    { key: 'impressions', label: '营销展现量', group: '营销表现', format: 'number' },
    { key: 'clicks', label: '营销点击量', group: '营销表现', format: 'number' },
    { key: 'ctr', label: '营销点击率', group: '营销表现', format: 'percent' },
    { key: 'ad_spend', label: '营销花费', group: '营销表现', format: 'money' },
    { key: 'cpc', label: '营销平均点击花费', group: '营销表现', format: 'moneyNullable' },
    { key: 'cpm', label: '千次展现花费', group: '营销表现', format: 'moneyNullable' },
    { key: 'attributed_payment_amount', label: '营销总成交金额', group: '营销表现', format: 'money' },
    { key: 'cvr', label: '营销点击转化率', group: '营销表现', format: 'percent' },
    { key: 'roi', label: '营销投产比(ROI)', group: '营销表现', format: 'ratio' },
    { key: 'expense_ratio', label: '营销花费占比(费比)', group: '营销表现', format: 'percent' },
    { key: 'cart_adds', label: '加购次数', group: '营销表现', format: 'numberNullable' },
    { key: 'cart_rate', label: '营销加购率', group: '营销表现', format: 'percent' },
    { key: 'cart_cost', label: '加购成本', group: '营销表现', format: 'moneyNullable' },
    { key: 'new_buyers', label: '拉新买家数', group: '营销表现', format: 'numberNullable' },
    { key: 'new_buyer_ratio', label: '拉新占比', group: '营销表现', format: 'percent' },
    { key: 'new_customer_cost', label: '拉新成本', group: '营销表现', format: 'moneyNullable' },
    { key: 'payment_buyers', label: '支付买家数', group: '营销表现', format: 'number' },
    { key: 'favs', label: '收藏次数', group: '营销表现', format: 'numberNullable' },
    { key: 'direct_cart_adds', label: '直接加购', group: '归因构成', format: 'numberNullable' },
    { key: 'indirect_cart_adds', label: '间接加购', group: '归因构成', format: 'numberNullable' },
    { key: 'direct_payment_amount', label: '直接付费成交', group: '归因构成', format: 'money' },
    { key: 'indirect_payment_amount', label: '间接付费成交', group: '归因构成', format: 'money' },
    { key: 'paid_share', label: '付费成交占比', group: '归因构成', format: 'percent' },
    { key: 'action', label: '操作', group: '基础信息' },
  ];
  const templates = [
    // 默认模板对齐智效引擎「无界监控」首屏：四组各取核心列
    { id: 'products-monitor', name: '无界监控', fields: ['product', 'priority_level', 'link_gsv', 'link_net_sales', 'link_refund_amount', 'refund_rate', 'link_operating_profit', 'profit_rate', 'impressions', 'clicks', 'ad_spend', 'attributed_payment_amount', 'roi', 'action'] },
    { id: 'products-diagnosis', name: '经营诊断', fields: ['product', 'priority_level', 'ad_spend', 'attributed_payment_amount', 'link_net_sales', 'expense_ratio', 'roi', 'ctr', 'cvr', 'cart_cost', 'new_customer_cost', 'action'] },
    { id: 'products-profit', name: '盈亏诊断', fields: ['product', 'priority_level', 'link_gsv', 'link_refund_amount', 'refund_rate', 'link_operating_profit', 'profit_rate', 'ad_spend', 'roi', 'action'] },
    { id: 'products-traffic', name: '流量转化', fields: ['product', 'impressions', 'clicks', 'ctr', 'cpm', 'payment_buyers', 'cvr', 'cart_adds', 'cart_rate', 'cart_cost'] },
    { id: 'products-acquisition', name: '拉新经营', fields: ['product', 'ad_spend', 'attributed_payment_amount', 'new_buyers', 'new_buyer_ratio', 'new_customer_cost', 'roi', 'paid_share'] },
    { id: 'products-attribution', name: '成交归因', fields: ['product', 'ad_spend', 'attributed_payment_amount', 'direct_payment_amount', 'indirect_payment_amount', 'direct_cart_adds', 'indirect_cart_adds', 'paid_share', 'roi'] },
    { id: 'products-complete', name: '完整明细', fields: ['product', 'priority_level', 'link_gsv', 'link_net_sales', 'link_refund_amount', 'refund_rate', 'link_operating_profit', 'profit_rate', 'link_gross_profit', 'impressions', 'clicks', 'ctr', 'ad_spend', 'cpc', 'cpm', 'attributed_payment_amount', 'cvr', 'roi', 'expense_ratio', 'cart_adds', 'cart_rate', 'cart_cost', 'new_buyers', 'new_buyer_ratio', 'new_customer_cost', 'payment_buyers', 'total_orders', 'favs', 'direct_payment_amount', 'indirect_payment_amount', 'paid_share', 'action'] },
    { id: 'products-efficiency', name: '投放效率', fields: ['product', 'ad_spend', 'attributed_payment_amount', 'link_gsv', 'link_net_sales', 'expense_ratio', 'roi', 'paid_share', 'cart_cost', 'new_customer_cost'] },
    { id: 'products-action', name: '优化动作', fields: ['product', 'roi', 'ctr', 'cvr', 'ad_spend', 'action'] },
  ];
  window.DemoPromotionFields = Object.freeze({ products: Object.freeze({
    label: '商品表现', title: '商品推广表现', columns: Object.freeze(columns), templates: Object.freeze(templates),
  }) });
})();
