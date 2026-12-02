# NOTICE

This tree is a fork of **淘宝商家数据下载助手**:

- Upstream: https://github.com/dstmg/taobao-data-download-helper
- Upstream commit: `1ca407a19e0749e5535de824c51327b6257c9937` (2026-10-16)
- Upstream license: MIT (see `LICENSE`)
- Fork purpose: add a dashboard-facing output mode for the `tmall-dashboard` public edition.

## Changes in this fork

- Added `extension/report-paths.js` with path planning, Windows filename sanitization and report-to-`source_type` mapping.
- Added the “输出到天猫数据仪表盘” setting and root-directory field to the popup.
- Added `tests/report-paths.test.cjs` (9 tests).
- Updated manifest version to `1.3.0` and the extension display name to “淘宝商家数据下载助手 · 仪表盘对接版”.
- The official export flow, permissions, scheduled tasks and upload behavior are unchanged.

## Attribution and boundaries

The upstream copyright notice and MIT permission notice are retained in `LICENSE`. This fork is not an official Taobao, Tmall or Alimama product and is not affiliated with those platforms. It does not bypass login, CAPTCHA, risk controls or data permissions. Users are responsible for using it within the accounts and platform rules they are authorized to access.