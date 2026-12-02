"""One-click wiring for the optional Taobao data download helper.

The helper is a separate browser extension. It writes one flat folder per
report. This service only discovers those folders and creates ordinary local
scan jobs; no collector code, credentials or network calls live here.
"""

from __future__ import annotations

import os

from services.import_scan_service import ImportScanService, ImportScanValidationError


DEFAULT_ROOT = os.path.expanduser(os.path.join('~', 'Downloads', 'tmall_data'))
DEFAULT_CRON = '*/10 * * * *'

REPORTS = (
    {
        'key': 'store_daily',
        'label': '店铺经营日报',
        'folder': 'store_day__store_daily',
        'source_type': 'store_day',
        'fixed_fields': {},
    },
    {
        'key': 'product_daily',
        'label': '商品数据',
        'folder': 'product_day__product_daily',
        'source_type': 'product_day',
        'fixed_fields': {},
    },
    {
        'key': 'paid_scene',
        'label': '营销场景报表',
        'folder': 'promotion_channel_day__paid_scene',
        'source_type': 'auto',
        'fixed_fields': {},
    },
    {
        'key': 'paid_item',
        'label': '商品推广报表',
        # 官方“商品报表”是商品粒度（主体ID/主体类型=商品），没有渠道列。
        # 落成 promotion_product_day + channel=全部：PromotionRepo 按 grain
        # 过滤，product 行只进商品视图，不参与渠道汇总，避免重复计花费。
        # 文件夹名保留 promotion_unit_day__paid_item 以兼容已下载的历史文件。
        'folder': 'promotion_unit_day__paid_item',
        'source_type': 'promotion_product_day',
        'fixed_fields': {'channel': '全部'},
    },
    {
        'key': 'paid_content',
        'label': '内容推广明细',
        'folder': 'promotion_channel_day__paid_content',
        'source_type': 'auto',
        'fixed_fields': {},
    },
    {
        'key': 'taoke_overview',
        'label': '淘宝联盟推广概览',
        'folder': 'promotion_channel_day__taoke_overview',
        'source_type': 'auto',
        'fixed_fields': {'channel': '淘宝联盟'},
    },
)

REPORT_BY_KEY = {item['key']: item for item in REPORTS}


def _normalize_root(value):
    raw = str(value or DEFAULT_ROOT).strip()
    if not raw:
        raw = DEFAULT_ROOT
    return os.path.abspath(os.path.expanduser(os.path.expandvars(raw)))


def _canonical(path):
    return os.path.normcase(os.path.realpath(path))


class DownloadHelperPresetService:
    @classmethod
    def discover(cls, root_path=None):
        root = _normalize_root(root_path)
        if not os.path.isdir(root):
            raise ImportScanValidationError(
                '下载助手根目录不存在，请先在插件里完成一次下载或修正路径',
                'SCAN_FOLDER_NOT_FOUND',
            )
        reports = []
        missing = []
        for report in REPORTS:
            folder = os.path.join(root, *report['folder'].split('/'))
            exists = os.path.isdir(folder)
            allowed = False
            folder_path = folder
            error = None
            if exists:
                try:
                    folder_path = ImportScanService.validate_folder(folder)
                    allowed = True
                except ImportScanValidationError as exc:
                    error = {'code': exc.code, 'message': str(exc)}
            if not exists:
                missing.append(report['key'])
            reports.append({
                **report,
                'folder_path': folder_path,
                'exists': exists,
                'allowed': allowed,
                'error': error,
            })
        return {
            'root_path': root,
            'default_root': DEFAULT_ROOT,
            'default_cron': DEFAULT_CRON,
            'reports': reports,
            'available_count': sum(1 for item in reports if item['exists'] and item['allowed']),
            'missing': missing,
        }

    @classmethod
    def apply(cls, payload, *, operator='admin', reason='接入淘宝数据下载助手'):
        data = dict(payload or {})
        discovery = cls.discover(data.get('root_path'))
        cron_expr = str(data.get('cron_expr') or DEFAULT_CRON).strip()
        enabled_value = data.get('enabled', True)
        if isinstance(enabled_value, str):
            enabled = enabled_value.strip().lower() not in {'', '0', 'false', 'no', 'off'}
        else:
            enabled = bool(enabled_value)
        requested = data.get('reports')
        if isinstance(requested, str):
            requested = [item.strip() for item in requested.split(',') if item.strip()]
        if requested is not None:
            if not isinstance(requested, list):
                raise ImportScanValidationError('reports must be a list of report keys')
            unknown = sorted(set(str(item) for item in requested) - set(REPORT_BY_KEY))
            if unknown:
                raise ImportScanValidationError(f'unknown download-helper report: {", ".join(unknown)}')
            selected = {str(item) for item in requested}
        else:
            selected = set(REPORT_BY_KEY)

        shop_id = data.get('shop_id')
        existing = ImportScanService.list_jobs(shop_id)
        by_folder = {}
        for job in existing:
            by_folder.setdefault(_canonical(job.get('folder_path') or ''), []).append(job)

        created = 0
        updated = 0
        skipped = 0
        errors = []
        for report in discovery['reports']:
            if report['key'] not in selected:
                continue
            if not report['exists']:
                continue
            if not report['allowed']:
                errors.append({
                    'key': report['key'],
                    'error': report.get('error') or {'code': 'SCAN_FOLDER_NOT_ALLOWED', 'message': '目录不在允许扫描范围内'},
                })
                continue
            job_payload = {
                'task_name': f"下载助手 · {report['label']}",
                'folder_path': report['folder_path'],
                'file_pattern': '*',
                'source_type': report['source_type'],
                'fixed_fields': report['fixed_fields'],
                'cron_expr': cron_expr,
                'enabled': enabled,
            }
            matches = by_folder.get(_canonical(report['folder_path']), [])
            current = matches[0] if matches else None
            if current is None:
                create_payload = dict(job_payload)
                if shop_id:
                    create_payload['shop_id'] = shop_id
                ImportScanService.create_job(create_payload, operator=operator, reason=reason)
                created += 1
                continue
            comparable = (
                current.get('task_name') == job_payload['task_name']
                and current.get('folder_path') == job_payload['folder_path']
                and current.get('file_pattern') == job_payload['file_pattern']
                and current.get('source_type') == job_payload['source_type']
                and (current.get('fixed_fields') or {}) == job_payload['fixed_fields']
                and current.get('cron_expr') == job_payload['cron_expr']
                and bool(current.get('enabled')) == enabled
            )
            if current.get('status') == 'running' or current.get('lease_token'):
                errors.append({
                    'key': report['key'],
                    'error': {'code': 'SCAN_RUNNING', 'message': '扫描任务正在运行，请稍后再更新'},
                })
                continue
            if comparable:
                skipped += 1
                continue
            ImportScanService.update_job(current['id'], job_payload, operator=operator, reason=reason)
            updated += 1

        return {
            'root_path': discovery['root_path'],
            'created': created,
            'updated': updated,
            'skipped': skipped,
            'missing': discovery['missing'],
            'errors': errors,
            'reports': discovery['reports'],
        }
