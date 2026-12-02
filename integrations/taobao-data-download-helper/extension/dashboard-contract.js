/*
 * Versioned integration contract between the download helper and
 * tmall-dashboard. It is deliberately small: the dashboard owns the import
 * pipeline, the extension only promises which folders appear for which report.
 *
 * Keep this file in sync with report-paths.js (REPORT_LAYOUTS) and with
 * services/download_helper_preset_service.py in tmall-dashboard. selfCheck()
 * fails loudly when the two JS modules drift apart.
 */
(function (root, factory) {
  "use strict";
  const paths = root && root.TmallReportPaths ? root.TmallReportPaths : null;
  const api = factory(paths);
  if (typeof module === "object" && module.exports) module.exports = api;
  if (root) root.TmallDashboardContract = api;
})(typeof self !== "undefined" ? self : (typeof window !== "undefined" ? window : globalThis), function (injectedPaths) {
  "use strict";

  const CONTRACT_VERSION = "1.1.0";
  const DASHBOARD_NAME = "tmall-dashboard";

  /*
   * One row per capability. `key` must equal the TmallReportPaths.REPORT_LAYOUTS
   * key; `sourceType`/`folder` must equal the layout values so the flat scan
   * job the dashboard creates keeps matching what the extension writes.
   *
   * `fixedFields` is what the scan job pins when the export has no such column
   * (the item report has no channel, the taoke report has no channel either).
   *
   * `sourceType` is the granularity the report usually carries. `dashboardSourceType`
   * is what the scan job actually sends to tmall-dashboard: the four paid reports
   * use "auto" there because services/download_helper_preset_service.py lets the
   * importer detect the grain from the columns.
   */
  const REPORTS = Object.freeze([
    { key: "store_daily", label: "店铺经营日报", sourceType: "store_day", dashboardSourceType: "store_day", folder: "store_day__store_daily", group: null },
    { key: "product_daily", label: "商品数据", sourceType: "product_day", dashboardSourceType: "product_day", folder: "product_day__product_daily", group: null },
    { key: "paid_scene", label: "营销场景报表", sourceType: "promotion_channel_day", dashboardSourceType: "auto", folder: "promotion_channel_day__paid_scene", group: "paid_export" },
    { key: "paid_item", label: "商品推广报表", sourceType: "promotion_unit_day", dashboardSourceType: "promotion_product_day", folder: "promotion_unit_day__paid_item", group: "paid_export", fixedFields: { channel: "全部" } },
    { key: "paid_content", label: "内容推广明细", sourceType: "promotion_channel_day", dashboardSourceType: "auto", folder: "promotion_channel_day__paid_content", group: "paid_export" },
    { key: "taoke_overview", label: "淘宝联盟推广概览", sourceType: "promotion_channel_day", dashboardSourceType: "auto", folder: "promotion_channel_day__taoke_overview", group: null, fixedFields: { channel: "淘宝联盟" } },
  ]);

  function paths() {
    if (injectedPaths) return injectedPaths;
    if (typeof require === "function") return require("./report-paths.js");
    return null;
  }

  function layoutFor(key) {
    const module = paths();
    if (module && typeof module.layoutFor === "function") return module.layoutFor(key);
    const row = REPORTS.find((entry) => entry.key === key);
    return row ? { sourceType: row.sourceType, folder: row.folder, group: row.group } : null;
  }

  function selfCheck() {
    const problems = [];
    const module = paths();
    if (!module || !module.REPORT_LAYOUTS) {
      problems.push("report-paths.js 未加载");
      return { ok: false, problems, version: CONTRACT_VERSION, count: REPORTS.length };
    }
    const layouts = module.REPORT_LAYOUTS;
    const expected = Object.keys(layouts).sort();
    const actual = REPORTS.map((entry) => entry.key).sort();
    if (expected.join("|") !== actual.join("|")) {
      problems.push(`报表集合不一致：契约 [${actual.join(", ")}] vs 路径模块 [${expected.join(", ")}]`);
    }
    for (const entry of REPORTS) {
      const layout = layouts[entry.key];
      if (!layout) continue;
      if (layout.sourceType !== entry.sourceType) {
        problems.push(`${entry.key}: source_type 应为 ${entry.sourceType}，实际 ${layout.sourceType}`);
      }
      if (layout.folder !== entry.folder) {
        problems.push(`${entry.key}: 子目录应为 ${entry.folder}，实际 ${layout.folder}`);
      }
    }
    return { ok: problems.length === 0, problems, version: CONTRACT_VERSION, count: REPORTS.length };
  }

  function defaultRoot() {
    const module = paths();
    return (module && module.DEFAULT_DASHBOARD_ROOT) || "tmall_data";
  }

  function scanConfig(rootValue) {
    const root = String(rootValue == null ? "" : rootValue).trim() || defaultRoot();
    return REPORTS.map((entry) => ({
      report: entry.key,
      source_type: entry.dashboardSourceType,
      folder: `${root}/${entry.folder}`,
      file_pattern: "*",
      fixed_fields: entry.fixedFields || {},
    }));
  }

  function summary() {
    return `契约 v${CONTRACT_VERSION} · ${REPORTS.length} 类报表 · ${DASHBOARD_NAME}`;
  }

  return {
    CONTRACT_VERSION,
    DASHBOARD_NAME,
    REPORTS,
    defaultRoot,
    layoutFor,
    selfCheck,
    scanConfig,
    summary,
  };
});
