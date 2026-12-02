/*
 * Path planning for the dashboard-facing fork of the Taobao data download
 * helper. Kept in a standalone UMD file so the service worker, the popup and
 * Node tests all exercise the same rules.
 */
(function (root, factory) {
  "use strict";
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  if (root) root.TmallReportPaths = api;
})(typeof self !== "undefined" ? self : (typeof window !== "undefined" ? window : globalThis), function () {
  "use strict";

  const DEFAULT_DASHBOARD_ROOT = "tmall_data";
  const HELPER_ROOT = "淘宝店铺数据采集";
  const MAX_SEGMENT = 80;
  const MAX_ORIGINAL = 120;
  const MAX_ROOT_SEGMENTS = 6;
  const INVALID_CHARS = /[<>:"/\\|?*\u0000-\u001f]+/g;
  const RESERVED_NAMES = /^(con|prn|aux|nul|com[1-9]|lpt[1-9])$/i;

  /*
   * The dashboard scan job is configured per leaf folder. Each leaf carries a
   * source_type so a flat, non-recursive scan can import it without guessing.
   * paid_* keeps the upstream paid_export group in helper mode only.
   */
  const REPORT_LAYOUTS = Object.freeze({
    store_daily: { sourceType: "store_day", folder: "store_day__store_daily", group: null },
    product_daily: { sourceType: "product_day", folder: "product_day__product_daily", group: null },
    paid_scene: {
      sourceType: "promotion_channel_day",
      folder: "promotion_channel_day__paid_scene",
      group: "paid_export",
    },
    paid_item: {
      sourceType: "promotion_unit_day",
      folder: "promotion_unit_day__paid_item",
      group: "paid_export",
    },
    paid_content: {
      sourceType: "promotion_channel_day",
      folder: "promotion_channel_day__paid_content",
      group: "paid_export",
    },
    taoke_overview: {
      sourceType: "promotion_channel_day",
      folder: "promotion_channel_day__taoke_overview",
      group: null,
    },
  });

  function basename(value) {
    const text = String(value == null ? "" : value).replace(/\\/g, "/");
    return text.split("/").pop() || "";
  }

  function cleanName(value, fallback, maxLength, collapseWhitespace) {
    let text = String(value == null ? "" : value).trim();
    text = text.replace(INVALID_CHARS, "_");
    if (collapseWhitespace) text = text.replace(/\s+/g, "_");
    text = text.replace(/[. ]+$/g, "").slice(0, maxLength);
    if (!text || text === "." || text === "..") return fallback;
    if (RESERVED_NAMES.test(text.split(".")[0])) text = `_${text}`;
    return text;
  }

  function safeSegment(value, fallback) {
    return cleanName(value, fallback, MAX_SEGMENT, true);
  }

  function sanitizeOriginal(value) {
    const name = cleanName(basename(value), "report", 400, false);
    if (name.length <= MAX_ORIGINAL) return name;
    const dot = name.lastIndexOf(".");
    const extension = dot > 0 && name.length - dot <= 10 ? name.slice(dot) : "";
    const stem = extension ? name.slice(0, dot) : name;
    const keep = Math.max(1, MAX_ORIGINAL - extension.length);
    return `${stem.slice(0, keep)}${extension}`;
  }

  function sanitizeRoot(value) {
    const raw = String(value == null ? "" : value).trim();
    if (!raw) return DEFAULT_DASHBOARD_ROOT;
    const parts = raw.replace(/\\/g, "/").split("/");
    const safe = [];
    for (const part of parts) {
      const text = part.trim();
      if (!text || text === "." || text === "..") continue;
      // An absolute path is rejected before it reaches here; if one still
      // arrives, keep the last meaningful segments instead of escaping.
      const segment = safeSegment(text, "");
      if (!segment) continue;
      safe.push(segment);
      if (safe.length >= MAX_ROOT_SEGMENTS) break;
    }
    return safe.length ? safe.join("/") : DEFAULT_DASHBOARD_ROOT;
  }

  function isAbsoluteRoot(value) {
    const raw = String(value == null ? "" : value).trim();
    if (!raw) return false;
    return /^[A-Za-z]:[\\/]/.test(raw) || /^[\\/]/.test(raw) || /^~[\\/]/.test(raw) || /^~$/.test(raw);
  }

  function layoutFor(table) {
    return REPORT_LAYOUTS[table] || {
      sourceType: "unknown",
      folder: "report__unknown",
      group: null,
    };
  }

  function buildDownloadPath(options) {
    const input = options || {};
    const table = safeSegment(input.table, "report");
    const shop = safeSegment(input.shop, "未设置店铺");
    const dateLabel = safeSegment(input.dateLabel, "undated");
    const original = sanitizeOriginal(input.original);
    const fileName = `${table}_${shop}_${dateLabel}_${original}`;
    const layout = layoutFor(input.table);

    if (input.mode === "helper") {
      const reportDirectory = layout.group
        ? `${layout.group}/${table}`
        : table;
      return `${HELPER_ROOT}/${shop}/${reportDirectory}/${fileName}`;
    }

    return `${sanitizeRoot(input.root)}/${layout.folder}/${fileName}`;
  }

  return {
    DEFAULT_DASHBOARD_ROOT,
    HELPER_ROOT,
    REPORT_LAYOUTS,
    basename,
    safeSegment,
    sanitizeOriginal,
    sanitizeRoot,
    isAbsoluteRoot,
    layoutFor,
    buildDownloadPath,
  };
});