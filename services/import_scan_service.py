"""Local, lease-protected folder scanning for canonical imports.

The scanner owns discovery and scheduling only. Parsing, validation and writes
remain in ImportService so manual uploads and automatic imports share behavior.
"""

import fnmatch
import hashlib
import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

from flask import current_app, has_app_context, has_request_context, request
from db import get_db, get_shop_id
from repos.audit_repo import AuditRepo
from services.import_service import import_service
from services.import_scan_lease import LeaseKeeper, ScanClaim, ScanLeaseLost
from services.import_fixed_fields import FixedFieldError, validate_fixed_fields
from utils.cache import bump_mutation_generation


SUPPORTED_SUFFIXES = {'.xlsx', '.xls', '.csv', '.zip'}
DEFAULT_FILE_PATTERN = '*.xlsx;*.xls;*.csv;*.zip'
LEASE_SECONDS = 120
CRON_TIMEZONE = ZoneInfo('Asia/Shanghai')


class ImportScanValidationError(ValueError):
    def __init__(self, message, code='SCAN_VALIDATION_ERROR'):
        super().__init__(message)
        self.code = code


class ImportScanConflictError(RuntimeError):
    def __init__(self, message, code='SCAN_CONFLICT'):
        super().__init__(message)
        self.code = code


def _utc_now():
    return datetime.now(timezone.utc)


def _iso(value):
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).replace(microsecond=0).isoformat()
    return str(value)


def _parse_time(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except ValueError:
        return None


def _is_stale_importing(row, now=None):
    if row['status'] != 'importing':
        return False
    updated_at = _parse_time(row['updated_at'])
    if updated_at is None:
        return False
    reference = now or _utc_now()
    return updated_at <= reference - timedelta(seconds=LEASE_SECONDS)


def _row(row):
    if row is None:
        return None
    item = dict(row)
    if 'mapping_template_json' in item:
        try:
            item['mapping_template'] = json.loads(item.pop('mapping_template_json') or '{}')
        except json.JSONDecodeError:
            item['mapping_template'] = {}
    if 'fixed_fields_json' in item:
        try:
            item['fixed_fields'] = json.loads(item.pop('fixed_fields_json') or '{}')
        except json.JSONDecodeError:
            item['fixed_fields'] = {}
    for key in ('enabled',):
        if key in item:
            item[key] = bool(item[key])
    return item


def _allowed_roots():
    configured = current_app.config.get('IMPORT_SCAN_ALLOWED_ROOTS') if has_app_context() else None
    if not configured:
        root = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'data', 'import-inbox')
        configured = [root]
    if isinstance(configured, str):
        configured = [configured]
    return [os.path.realpath(os.path.abspath(str(item))) for item in configured if str(item).strip()]


def _is_within_root(candidate, root):
    try:
        return os.path.commonpath([candidate, root]) == root
    except ValueError:
        # Windows drives (or other incompatible path roots) cannot overlap.
        return False


def _validate_folder(value):
    raw = str(value or '').strip()
    if not raw or raw.startswith('\\\\') or raw.startswith('//'):
        raise ImportScanValidationError('folder_path must be a local path', 'SCAN_FOLDER_LOCAL_ONLY')
    normalized = raw.replace('\\', '/')
    if any(part == '..' for part in normalized.split('/')):
        raise ImportScanValidationError('folder_path cannot contain ..', 'SCAN_FOLDER_TRAVERSAL')
    candidate = os.path.realpath(os.path.abspath(raw))
    if not os.path.isdir(candidate):
        raise ImportScanValidationError('folder_path must be an existing directory', 'SCAN_FOLDER_NOT_FOUND')
    if os.path.islink(raw):
        raise ImportScanValidationError('symlink folders are not supported', 'SCAN_FOLDER_SYMLINK_UNSUPPORTED')
    configured_desktop_mode = current_app.config.get('TMALL_DESKTOP_MODE') if has_app_context() else None
    desktop_mode = str(configured_desktop_mode or os.environ.get('TMALL_DESKTOP_MODE') or '').strip() == '1'
    if not desktop_mode and not any(_is_within_root(candidate, root) for root in _allowed_roots()):
        raise ImportScanValidationError(
            'folder_path is outside IMPORT_SCAN_ALLOWED_ROOTS',
            'SCAN_FOLDER_NOT_ALLOWED',
        )
    return candidate


def _validate_pattern(value):
    raw = str(value or DEFAULT_FILE_PATTERN).strip()
    patterns = [item.strip() for item in re.split(r'[;,]', raw) if item.strip()]
    if not patterns:
        raise ImportScanValidationError('file_pattern must contain at least one pattern')
    for pattern in patterns:
        if pattern in {'.', '..'} or '/' in pattern or '\\' in pattern:
            raise ImportScanValidationError('file_pattern must match direct children only')
        if '..' in pattern:
            raise ImportScanValidationError('file_pattern cannot contain ..')
    return ';'.join(patterns)


def _matches_pattern(filename, pattern):
    patterns = [item.strip() for item in re.split(r'[;,]', str(pattern or DEFAULT_FILE_PATTERN)) if item.strip()]
    return any(fnmatch.fnmatch(filename, item) for item in patterns)


def _validate_cron(value):
    cron = str(value or '').strip()
    if len(cron.split()) != 5 or not re.fullmatch(r'[0-9*/?,\-]+(?:\s+[0-9*/?,\-]+){4}', cron):
        raise ImportScanValidationError('cron_expr must contain five cron fields')
    minute, hour, day, month, weekday = cron.split()
    _cron_values(minute, 0, 59)
    _cron_values(hour, 0, 23)
    _cron_values(day, 1, 31)
    _cron_values(month, 1, 12)
    _cron_values(weekday, 0, 7, normalize_sunday=True)
    return cron


def _cron_values(field, minimum, maximum, normalize_sunday=False):
    values = set()
    for item in field.split(','):
        base, separator, step_text = item.partition('/')
        step = int(step_text) if separator else 1
        if step <= 0:
            raise ImportScanValidationError('cron step must be positive')
        if base in {'*', '?'}:
            start, end = minimum, maximum
        elif '-' in base:
            start_text, end_text = base.split('-', 1)
            start, end = int(start_text), int(end_text)
        else:
            start = end = int(base)
        if start < minimum or end > maximum or start > end:
            raise ImportScanValidationError('cron field is outside the supported range')
        values.update(range(start, end + 1, step))
    if normalize_sunday and 7 in values:
        values.remove(7)
        values.add(0)
    return values


def _next_cron_run(cron_expr, after):
    minute_field, hour_field, day_field, month_field, weekday_field = _validate_cron(cron_expr).split()
    minutes = _cron_values(minute_field, 0, 59)
    hours = _cron_values(hour_field, 0, 23)
    days = _cron_values(day_field, 1, 31)
    months = _cron_values(month_field, 1, 12)
    weekdays = _cron_values(weekday_field, 0, 7, normalize_sunday=True)
    day_wildcard = day_field in {'*', '?'}
    weekday_wildcard = weekday_field in {'*', '?'}
    candidate = after.astimezone(CRON_TIMEZONE).replace(second=0, microsecond=0) + timedelta(minutes=1)
    for _ in range(366 * 24 * 60 * 2):
        day_match = candidate.day in days
        weekday_match = ((candidate.weekday() + 1) % 7) in weekdays
        if day_wildcard:
            calendar_match = weekday_match
        elif weekday_wildcard:
            calendar_match = day_match
        else:
            calendar_match = day_match or weekday_match
        if (
            candidate.minute in minutes
            and candidate.hour in hours
            and candidate.month in months
            and calendar_match
        ):
            return candidate.astimezone(timezone.utc)
        candidate += timedelta(minutes=1)
    raise ImportScanValidationError('cron expression has no run time within two years')


def _validate_source(source_type):
    value = str(source_type or 'auto').strip()
    from services.import_service import SOURCE_REQUIREMENTS
    if value != 'auto' and value not in SOURCE_REQUIREMENTS:
        raise ImportScanValidationError(f'unsupported source_type: {value}')
    return value


def _validate_mapping(value):
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ImportScanValidationError('mapping_template must be an object')
    return value


def _validate_fixed_fields(value, source_type):
    try:
        from services.import_service import SOURCE_ALLOWED_FIELDS
        allowed = SOURCE_ALLOWED_FIELDS.get(source_type) if source_type != 'auto' else None
        return validate_fixed_fields(value, source_type, allowed)
    except FixedFieldError as error:
        raise ImportScanValidationError(str(error)) from error


class ImportScanService:
    @staticmethod
    def _shop_id(shop_id=None):
        if shop_id is None and has_request_context():
            requested = (request.args.get('shop_id') or '').strip()
            if requested:
                return requested
        return str(shop_id or get_shop_id() or 'default')

    @classmethod
    def scan_environment(cls, shop_id=None):
        configured = current_app.config.get('TMALL_DESKTOP_MODE') if has_app_context() else None
        desktop_mode = str(configured or os.environ.get('TMALL_DESKTOP_MODE') or '').strip() == '1'
        roots = _allowed_roots()
        labels = []
        for root in roots:
            labels.append(os.path.basename(root.rstrip(os.sep)) or root[:1])
        view_users = set(current_app.config.get('IMPORT_SCAN_VIEW_USERS') or ()) if has_app_context() else set()
        manage_users = set(current_app.config.get('IMPORT_SCAN_MANAGE_USERS') or ()) if has_app_context() else set()
        username = (request.authorization.username or '').strip() if has_request_context() and request.authorization else ''
        can_view = not view_users or username in view_users
        can_manage = can_view and (not manage_users or username in manage_users)
        return {
            'mode': 'desktop' if desktop_mode else 'web',
            'desktop_mode': desktop_mode,
            'picker_available': desktop_mode,
            'scheduler': 'external' if desktop_mode else 'manual',
            'shop_id': cls._shop_id(shop_id),
            'allowed_root_count': len(roots),
            'allowed_roots': labels,
            'supported_suffixes': sorted(SUPPORTED_SUFFIXES),
            'max_file_size': int(current_app.config.get('MAX_CONTENT_LENGTH', 25 * 1024 * 1024)) if has_app_context() else 25 * 1024 * 1024,
            'cron_timezone': 'Asia/Shanghai',
            'can_view': can_view,
            'can_manage': can_manage,
        }

    @staticmethod
    def _audit_context(operator='admin', reason=''):
        return operator, reason

    @classmethod
    def validate_folder(cls, value):
        """Public wrapper used by the download-helper preset discovery."""
        return _validate_folder(value)

    @classmethod
    def create_job(cls, payload, *, operator='admin', reason='创建本地扫描任务'):
        payload = payload or {}
        shop_id = cls._shop_id(payload.get('shop_id'))
        task_name = str(payload.get('task_name') or '').strip()

        if not task_name:
            raise ImportScanValidationError('task_name is required')
        folder = _validate_folder(payload.get('folder_path'))
        pattern = _validate_pattern(payload.get('file_pattern', DEFAULT_FILE_PATTERN))
        source_type = _validate_source(payload.get('source_type', 'auto'))
        mapping = _validate_mapping(payload.get('mapping_template'))
        fixed_fields = _validate_fixed_fields(payload.get('fixed_fields'), source_type)
        cron = _validate_cron(payload.get('cron_expr', '* * * * *'))
        enabled = 1 if payload.get('enabled', True) else 0
        now = _utc_now()
        next_run = _next_cron_run(cron, now)
        with get_db() as conn:
            cursor = conn.execute(
                '''INSERT INTO import_scan_jobs
                   (shop_id, task_name, folder_path, file_pattern, source_type,
                    mapping_template_json, fixed_fields_json, cron_expr, enabled, status, next_run,
                    created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
                (shop_id, task_name, folder, pattern, source_type, json.dumps(mapping, ensure_ascii=False),
                 json.dumps(fixed_fields, ensure_ascii=False),
                 cron, enabled, 'active' if enabled else 'disabled', _iso(next_run), _iso(now), _iso(now)),
            )
            job_id = cursor.lastrowid
            after = dict(conn.execute('SELECT * FROM import_scan_jobs WHERE id=? AND shop_id=?', (job_id, shop_id)).fetchone())
            AuditRepo.record('import_scan_job', job_id, 'create', operator, reason, {}, after, connection=conn)
            conn.commit()
        return cls.get_job(job_id, shop_id)

    @classmethod
    def get_job(cls, job_id, shop_id=None):
        shop_id = cls._shop_id(shop_id)
        with get_db() as conn:
            return _row(conn.execute('SELECT * FROM import_scan_jobs WHERE id = ? AND shop_id = ?', (job_id, shop_id)).fetchone())

    @classmethod
    def list_jobs(cls, shop_id=None):
        shop_id = cls._shop_id(shop_id)
        with get_db() as conn:
            rows = conn.execute('SELECT * FROM import_scan_jobs WHERE shop_id = ? ORDER BY id DESC', (shop_id,)).fetchall()
            jobs = [_row(item) for item in rows]
            # 批量查询 file_count（避免 N+1）
            if jobs:
                job_ids = [job['id'] for job in jobs]
                placeholders = ','.join('?' * len(job_ids))
                counts = conn.execute(
                    f'SELECT job_id, COUNT(*) as cnt FROM import_scan_files WHERE job_id IN ({placeholders}) GROUP BY job_id',
                    job_ids,
                ).fetchall()
                count_map = {row[0]: row[1] for row in counts}
                for job in jobs:
                    job['file_count'] = count_map.get(job['id'], 0)
            else:
                for job in jobs:
                    job['file_count'] = 0
            return jobs

    @classmethod
    def update_job(cls, job_id, payload, *, operator='admin', reason='更新本地扫描任务'):
        shop_id = cls._shop_id()
        current = cls.get_job(job_id, shop_id)
        if current is None:
            raise ImportScanValidationError('scan job not found', 'SCAN_JOB_NOT_FOUND')
        merged = {**current, **(payload or {})}
        folder = _validate_folder(merged.get('folder_path'))
        pattern = _validate_pattern(merged.get('file_pattern'))
        source_type = _validate_source(merged.get('source_type'))
        mapping = _validate_mapping(merged.get('mapping_template'))
        fixed_fields = _validate_fixed_fields(merged.get('fixed_fields'), source_type)
        cron = _validate_cron(merged.get('cron_expr'))
        enabled = 1 if merged.get('enabled', True) else 0
        status = 'active' if enabled else 'disabled'
        now_dt = _utc_now()
        next_run = _next_cron_run(cron, now_dt)
        now = _iso(now_dt)
        with get_db() as conn:
            conn.execute(
                '''UPDATE import_scan_jobs
                   SET task_name=?, folder_path=?, file_pattern=?, source_type=?,
                       mapping_template_json=?, fixed_fields_json=?, cron_expr=?, enabled=?, status=?,
                       next_run=?, lease_token=NULL, lease_until=NULL, updated_at=?
                   WHERE id=? AND shop_id=?''',
                (str(merged.get('task_name') or '').strip(), folder, pattern, source_type,
                 json.dumps(mapping, ensure_ascii=False), json.dumps(fixed_fields, ensure_ascii=False),
                 cron, enabled, status, _iso(next_run), now, job_id, shop_id),
            )
            after = dict(conn.execute('SELECT * FROM import_scan_jobs WHERE id=? AND shop_id=?', (job_id, shop_id)).fetchone())
            AuditRepo.record('import_scan_job', job_id, 'update', operator, reason, current, after, connection=conn)
            conn.commit()
        return _row(after)

    @classmethod
    def disable_job(cls, job_id, *, operator='admin', reason='停用本地扫描任务'):
        shop_id = cls._shop_id()
        current = cls.get_job(job_id, shop_id)
        if current is None:
            raise ImportScanValidationError('scan job not found', 'SCAN_JOB_NOT_FOUND')
        now = _iso(_utc_now())
        with get_db() as conn:
            conn.execute(
                "UPDATE import_scan_jobs SET enabled=0, status='disabled', lease_token=NULL, lease_until=NULL, updated_at=? WHERE id=? AND shop_id=?",
                (now, job_id, shop_id),
            )
            after = dict(conn.execute('SELECT * FROM import_scan_jobs WHERE id=? AND shop_id=?', (job_id, shop_id)).fetchone())
            AuditRepo.record('import_scan_job', job_id, 'disable', operator, reason, current, after, connection=conn)
            conn.commit()
        return _row(after)

    @classmethod
    def delete_job(cls, job_id, *, operator='admin', reason='删除本地扫描任务'):
        shop_id = cls._shop_id()
        current = cls.get_job(job_id, shop_id)
        if current is None:
            raise ImportScanValidationError('scan job not found', 'SCAN_JOB_NOT_FOUND')
        if current.get('status') == 'running' or current.get('lease_token'):
            raise ImportScanConflictError('扫描任务正在运行，暂时不能删除', 'SCAN_CONFLICT')
        with get_db() as conn:
            conn.execute('DELETE FROM import_scan_files WHERE job_id=?', (job_id,))
            conn.execute('DELETE FROM import_scan_runs WHERE job_id=?', (job_id,))
            conn.execute('DELETE FROM import_scan_jobs WHERE id=? AND shop_id=?', (job_id, shop_id))
            AuditRepo.record('import_scan_job', job_id, 'delete', operator, reason, current, {}, connection=conn)
            conn.commit()
        return {'id': job_id, 'deleted': True}

    @classmethod
    def list_runs(cls, job_id):
        shop_id = cls._shop_id()
        if cls.get_job(job_id, shop_id) is None:
            raise ImportScanValidationError('scan job not found', 'SCAN_JOB_NOT_FOUND')
        with get_db() as conn:
            return [dict(row) for row in conn.execute(
                '''SELECT r.* FROM import_scan_runs r
                   JOIN import_scan_jobs j ON j.id = r.job_id
                   WHERE r.job_id=? AND j.shop_id=? ORDER BY r.started_at DESC''', (job_id, shop_id)
            ).fetchall()]

    @classmethod
    def list_files(cls, job_id, status=None):
        shop_id = cls._shop_id()
        if cls.get_job(job_id, shop_id) is None:
            raise ImportScanValidationError('scan job not found', 'SCAN_JOB_NOT_FOUND')
        with get_db() as conn:
            query = '''SELECT f.* FROM import_scan_files f
                       JOIN import_scan_jobs j ON j.id = f.job_id
                       WHERE f.job_id=? AND j.shop_id=?'''
            params = [job_id, shop_id]
            if status:
                query += ' AND status=?'
                params.append(status)
            query += ' ORDER BY updated_at DESC, id DESC'
            return [dict(row) for row in conn.execute(query, params).fetchall()]

    @staticmethod
    def _file_hash(path):
        digest = hashlib.sha256()
        with open(path, 'rb') as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b''):
                digest.update(chunk)
        return digest.hexdigest()

    @classmethod
    def _read_stable_file(cls, item):
        """Read only when the discovered file is unchanged at read time."""
        canonical, _, expected_size, expected_mtime_ns, expected_hash = item
        try:
            before = os.stat(canonical, follow_symlinks=False)
            with open(canonical, 'rb') as handle:
                content = handle.read()
            after = os.stat(canonical, follow_symlinks=False)
        except OSError as error:
            raise ImportScanConflictError('文件在读取期间不可用，请等待下一次扫描', 'FILE_UNSTABLE') from error
        actual_hash = hashlib.sha256(content).hexdigest()
        if (
            before.st_size != expected_size
            or before.st_mtime_ns != expected_mtime_ns
            or after.st_size != expected_size
            or after.st_mtime_ns != expected_mtime_ns
            or actual_hash != expected_hash
        ):
            raise ImportScanConflictError('文件在读取期间发生变化，请等待下一次扫描', 'FILE_UNSTABLE')
        return content

    @classmethod
    def _discover(cls, job, force=False):
        folder = _validate_folder(job['folder_path'])
        pattern = _validate_pattern(job['file_pattern'])
        now = _utc_now().timestamp()
        max_size = int(current_app.config.get('MAX_CONTENT_LENGTH', 25 * 1024 * 1024))
        candidates = []
        for entry in os.scandir(folder):
            if not entry.is_file(follow_symlinks=False) or entry.is_symlink():
                continue
            if not _matches_pattern(entry.name, pattern):
                continue
            suffix = Path(entry.name).suffix.lower()
            if suffix not in SUPPORTED_SUFFIXES:
                continue
            stat = entry.stat(follow_symlinks=False)
            canonical = os.path.realpath(entry.path)
            if stat.st_size <= 0 or stat.st_size > max_size:
                cls._record_unstable(job['id'], canonical, entry.name, stat.st_size, stat.st_mtime_ns)
                continue
            if not force and now - stat.st_mtime < 60:
                cls._record_unstable(job['id'], canonical, entry.name, stat.st_size, stat.st_mtime_ns)
                continue
            with get_db() as conn:
                previous = conn.execute(
                    '''SELECT * FROM import_scan_files WHERE job_id=? AND canonical_path=?
                       ORDER BY id DESC LIMIT 1''', (job['id'], canonical)
                ).fetchone()
            stable = previous is not None and previous['size_bytes'] == stat.st_size and previous['mtime_ns'] == stat.st_mtime_ns
            if not force and not stable:
                cls._record_unstable(job['id'], canonical, entry.name, stat.st_size, stat.st_mtime_ns)
                continue
            source_hash = cls._file_hash(canonical)
            candidates.append((canonical, entry.name, stat.st_size, stat.st_mtime_ns, source_hash))
        return candidates

    @staticmethod
    def _record_unstable(job_id, canonical, filename, size, mtime_ns):
        now = _iso(_utc_now())
        with get_db() as conn:
            existing = conn.execute(
                '''SELECT id FROM import_scan_files WHERE job_id=? AND canonical_path=?
                   AND size_bytes=? AND mtime_ns=? ORDER BY id DESC LIMIT 1''',
                (job_id, canonical, size, mtime_ns),
            ).fetchone()
            if existing:
                conn.execute('UPDATE import_scan_files SET updated_at=? WHERE id=?', (now, existing['id']))
            else:
                conn.execute(
                    '''INSERT INTO import_scan_files
                       (job_id, canonical_path, source_filename, size_bytes, mtime_ns,
                        source_hash, status, error_code, error_message, updated_at)
                       VALUES (?, ?, ?, ?, ?, '', 'ignored', 'FILE_UNSTABLE', ?, ?)''',
                    (job_id, canonical, filename, size, mtime_ns,
                     'file must remain unchanged across two scans', now),
                )
            conn.commit()

    @classmethod
    def _upsert_discovered(cls, job_id, item, token=None):
        canonical, filename, size, mtime_ns, source_hash = item
        now = _iso(_utc_now())
        with get_db() as conn:
            conn.execute('BEGIN IMMEDIATE')
            job = conn.execute('SELECT lease_token, lease_until, enabled FROM import_scan_jobs WHERE id=?', (job_id,)).fetchone()
            live = bool(job and job['enabled'] and job['lease_token'] and job['lease_until'] and job['lease_until'] > _iso(_utc_now()))
            if token is not None and (not live or job['lease_token'] != token):
                raise ScanLeaseLost('SCAN_LEASE_LOST: discovery owner expired or changed')
            existing = conn.execute(
                '''SELECT * FROM import_scan_files WHERE job_id=? AND canonical_path=? AND source_hash=?''',
                (job_id, canonical, source_hash),
            ).fetchone()
            if existing is None:
                existing = conn.execute(
                    '''SELECT * FROM import_scan_files WHERE job_id=? AND canonical_path=?
                       AND source_hash='' AND size_bytes=? AND mtime_ns=?
                       ORDER BY id DESC LIMIT 1''',
                    (job_id, canonical, size, mtime_ns),
                ).fetchone()
                if existing is not None:
                    conn.execute(
                        '''UPDATE import_scan_files SET source_hash=?, status='discovered',
                           error_code=NULL, error_message=NULL, updated_at=? WHERE id=?''',
                        (source_hash, now, existing['id']),
                    )
                    conn.commit()
                    return {**dict(existing), 'source_hash': source_hash, 'status': 'discovered'}, True
            if existing:
                if existing['batch_id']:
                    return dict(existing), False
                active_owner = live and existing['lease_token'] == job['lease_token']
                orphan = existing['lease_token'] and not active_owner
                if not active_owner and (orphan or _is_stale_importing(existing)) and existing['status'] in {'discovered', 'importing'}:
                    conn.execute(
                        '''UPDATE import_scan_files SET status='discovered', lease_token=NULL, error_code=NULL,
                           error_message=NULL, updated_at=? WHERE id=?''',
                        (now, existing['id']),
                    )
                    conn.commit()
                    return {**dict(existing), 'status': 'discovered', 'lease_token': None, 'updated_at': now}, True
                if existing['status'] in {'imported', 'blocked', 'failed', 'importing'}:
                    return dict(existing), False
                conn.execute('UPDATE import_scan_files SET updated_at=? WHERE id=?', (now, existing['id']))
                conn.commit()
                return dict(existing), True
            cursor = conn.execute(
                '''INSERT INTO import_scan_files
                   (job_id, canonical_path, source_filename, size_bytes, mtime_ns,
                    source_hash, status, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, 'discovered', ?)''',
                (job_id, canonical, filename, size, mtime_ns, source_hash, now),
            )
            conn.commit()
            return {'id': cursor.lastrowid, 'status': 'discovered', 'source_hash': source_hash}, True

    @classmethod
    def _claim_discovered_file(cls, file_id, token=None):
        """Claim only as the live job owner; reclaim an abandoned prior token.

        A file timestamp alone never overrides the active job's token. Legacy
        unowned importing rows retain their stability wait until stale.
        """
        with get_db() as conn:
            conn.execute('BEGIN IMMEDIATE')
            now = _iso(_utc_now())
            stale_before = _iso(_utc_now() - timedelta(seconds=LEASE_SECONDS))
            result = conn.execute(
                '''UPDATE import_scan_files
                   SET status='importing', lease_token=?, updated_at=?
                   WHERE id=? AND batch_id IS NULL
                     AND EXISTS (SELECT 1 FROM import_scan_jobs j
                         WHERE j.id=import_scan_files.job_id AND j.lease_token=?
                           AND j.enabled=1 AND j.lease_until>?)
                     AND ((status='discovered'
                           AND (lease_token IS NULL OR lease_token = ?))
                          OR (status='importing'
                              AND (updated_at <= ?
                                   OR lease_token IS NULL
                                   OR lease_token = ?)))''',
                (token, now, file_id, token, now, token, stale_before, token),
            )
            conn.commit()
            return result.rowcount == 1

    @classmethod
    def _touch_lease(cls, job_id, token, shop_id=None):
        """Renew the lease so a long import is not stolen mid-flight.

        Returns True while this holder still owns the job.  ``_acquire_lease``
        grants no more than ``LEASE_SECONDS``; a folder holding large or many
        workbooks routinely needs longer, and without a heartbeat the lease
        expires and a second runner takes over -- which is exactly the duplicate
        import this token exists to prevent.  A False return means the lease was
        already stolen; callers must stop before mutating anything else.
        """
        shop_id = cls._shop_id(shop_id)
        with get_db() as conn:
            conn.execute('PRAGMA busy_timeout=1000')
            conn.execute('BEGIN IMMEDIATE')
            now = _utc_now()  # sample after lock acquisition, never before waiting
            result = conn.execute(
                '''UPDATE import_scan_jobs SET lease_until=?, updated_at=?
                   WHERE id=? AND shop_id=? AND lease_token=? AND enabled=1 AND lease_until>?''',
                (_iso(now + timedelta(seconds=LEASE_SECONDS)), _iso(now), job_id, shop_id, token, _iso(now)),
            )
            conn.commit()
            return result.rowcount == 1

    @staticmethod
    def _assert_job_lease(connection, job_id, token, shop_id):
        """Authoritative check under the caller's writer transaction; no revival."""
        row = connection.execute(
            'SELECT lease_token, lease_until, enabled FROM import_scan_jobs WHERE id=? AND shop_id=?',
            (job_id, shop_id),
        ).fetchone()
        if (not row or not row['enabled'] or row['lease_token'] != token
                or not row['lease_until'] or row['lease_until'] <= _iso(_utc_now())):
            raise ScanLeaseLost('SCAN_LEASE_LOST: job expired or changed owner before run completion')

    @classmethod
    def _update_file(cls, file_id, token=None, **values):
        """Write file state only while the caller still owns the file row.

        This is the second half of the fence: if the lease expired and a runner
        took the file over, the former holder's late ``status='imported'`` write
        would otherwise clobber the new owner's state and hide a live import.
        """
        if not values:
            return
        values['updated_at'] = _iso(_utc_now())
        assignments = ', '.join(f'{key}=?' for key in values)
        with get_db() as conn:
            conn.execute('BEGIN IMMEDIATE')
            conn.execute(
                f'UPDATE import_scan_files SET {assignments}'
                ' WHERE id=? AND batch_id IS NULL AND import_scan_files.lease_token = ?'
                ' AND EXISTS (SELECT 1 FROM import_scan_jobs j WHERE j.id=import_scan_files.job_id'
                ' AND j.lease_token=? AND j.enabled=1 AND j.lease_until>?)',
                (*values.values(), file_id, token, token, _iso(_utc_now())),
            )
            conn.commit()

    @classmethod
    def retry_file(cls, job_id, file_id, *, operator='admin', reason='重试本地扫描文件'):
        shop_id = cls._shop_id()
        if cls.get_job(job_id, shop_id) is None:
            raise ImportScanValidationError('scan job not found', 'SCAN_JOB_NOT_FOUND')
        now = _iso(_utc_now())
        with get_db() as conn:
            row = conn.execute(
                '''SELECT f.* FROM import_scan_files f
                   JOIN import_scan_jobs j ON j.id = f.job_id
                   WHERE f.id=? AND f.job_id=? AND j.shop_id=?''',
                (file_id, job_id, shop_id),
            ).fetchone()
            if row is None:
                raise ImportScanValidationError('scan file not found', 'SCAN_FILE_NOT_FOUND')
            if row['status'] not in {'blocked', 'failed'}:
                raise ImportScanConflictError('only blocked or failed files can be retried')
            conn.execute(
                '''UPDATE import_scan_files
                   SET status='discovered', preview_id=NULL, lease_token=NULL,
                       error_code=NULL, error_message=NULL, imported_at=NULL, updated_at=?
                   WHERE id=? AND job_id=?''',
                (now, file_id, job_id),
            )
            conn.execute(
                '''UPDATE import_scan_jobs
                   SET next_run=?, updated_at=?
                   WHERE id=? AND shop_id=? AND enabled=1''',
                (now, now, job_id, shop_id),
            )
            after = dict(conn.execute(
                '''SELECT f.* FROM import_scan_files f
                   JOIN import_scan_jobs j ON j.id = f.job_id
                   WHERE f.id=? AND f.job_id=? AND j.shop_id=?''',
                (file_id, job_id, shop_id),
            ).fetchone())
            AuditRepo.record('import_scan_file', file_id, 'retry', operator, reason, dict(row), after, connection=conn)
            conn.commit()
            return after

    @classmethod
    def _acquire_lease(cls, job_id):
        shop_id = cls._shop_id()
        token = uuid4().hex
        with get_db() as conn:
            conn.execute('BEGIN IMMEDIATE')
            now = _utc_now()
            until = _iso(now + timedelta(seconds=LEASE_SECONDS))
            exists = conn.execute('SELECT id FROM import_scan_jobs WHERE id=? AND shop_id=?', (job_id, shop_id)).fetchone()
            if exists is None:
                raise ImportScanValidationError('scan job not found', 'SCAN_JOB_NOT_FOUND')
            result = conn.execute(
                '''UPDATE import_scan_jobs SET lease_token=?, lease_until=?, updated_at=?
                   , status='running'
                   WHERE id=? AND shop_id=? AND enabled=1 AND status IN ('active', 'running')
                   AND (lease_until IS NULL OR lease_until <= ?)''',
                (token, until, _iso(now), job_id, shop_id, _iso(now)),
            )
            conn.commit()
        if result.rowcount != 1:
            with get_db() as conn:
                current = conn.execute(
                    'SELECT enabled, status, lease_until FROM import_scan_jobs WHERE id=? AND shop_id=?', (job_id, shop_id)
                ).fetchone()
            if current is not None and not current['enabled']:
                raise ImportScanConflictError('扫描任务已停用', 'SCAN_DISABLED')
            raise ImportScanConflictError('扫描任务正在运行，请稍后重试', 'SCAN_RUNNING')
        return token

    @classmethod
    def _release_lease(cls, job_id, token, shop_id=None, **fields):
        shop_id = cls._shop_id(shop_id)
        fields.setdefault('status', 'active')
        fields.update({'lease_token': None, 'lease_until': None, 'updated_at': _iso(_utc_now())})
        assignments = ', '.join(f'{key}=?' for key in fields)
        with get_db() as conn:
            conn.execute(
                f'UPDATE import_scan_jobs SET {assignments} WHERE id=? AND shop_id=? AND lease_token=?',
                (*fields.values(), job_id, shop_id, token),
            )
            # Drop ownership from the files this run claimed, but never touch
            # files whose row is already terminal: imported/blocked rows keep
            # their batch/error evidence, and a file re-claimed by a successor
            # after the lease was stolen now carries that successor's token.
            conn.execute(
                """UPDATE import_scan_files SET lease_token=NULL
                   WHERE job_id=? AND lease_token=? AND status IN ('discovered', 'importing')""",
                (job_id, token),
            )
            conn.commit()

    @classmethod
    def run_job_once(cls, job_id, force=False, *, operator='admin', reason='手动运行本地扫描任务'):
        shop_id = cls._shop_id()
        token = cls._acquire_lease(job_id)
        run_id = uuid4().hex
        started = _utc_now()
        job = None
        counters = {'discovered_count': 0, 'imported_count': 0, 'blocked_count': 0, 'failed_count': 0}
        with get_db() as conn:
            conn.execute(
                '''INSERT INTO import_scan_runs (id, job_id, started_at, status) VALUES (?, ?, ?, 'running')''',
                (run_id, job_id, _iso(started)),
            )
            conn.commit()
        app = current_app._get_current_object()
        def renew():
            with app.app_context():
                return cls._touch_lease(job_id, token, shop_id=shop_id)
        keeper = LeaseKeeper(renew, max(1, LEASE_SECONDS / 3)).start()
        try:
            job = cls.get_job(job_id, shop_id)
            if not job:
                raise ImportScanValidationError('scan job not found', 'SCAN_JOB_NOT_FOUND')
            items = cls._discover(job, force=force)
            keeper.pulse()  # also fence an empty discovery after a slow directory walk
            for item in items:
                # Serialize this checkpoint with the background heartbeat;
                # the business transaction supplies the authoritative final fence.
                keeper.pulse()
                scan_file, should_process = cls._upsert_discovered(job_id, item, token)
                if not should_process:
                    continue
                file_id = scan_file['id']
                if not cls._claim_discovered_file(file_id, token):
                    # A terminal/non-claimable file can legitimately be skipped,
                    # but a lost job is an aborted run, never completed-with-zero.
                    with keeper.lock, get_db() as conn:
                        conn.execute('BEGIN IMMEDIATE')
                        keeper.check()
                        cls._assert_job_lease(conn, job_id, token, shop_id)
                    continue
                counters['discovered_count'] += 1
                canonical, filename, _, _, _ = item
                try:
                    content = cls._read_stable_file(item)
                    preview = import_service.preview(
                        filename, content, job['source_type'], job.get('mapping_template') or None,
                        fixed_fields=job.get('fixed_fields') or None,
                    )
                    keeper.check()
                    if preview.get('required_unmapped') or preview.get('invalid_rows') or preview.get('duplicate_keys'):
                        cls._update_file(
                            file_id, token, status='blocked', preview_id=preview.get('id'),
                            error_code='QUALITY_BLOCKED', error_message=json.dumps(preview, ensure_ascii=False),
                        )
                        counters['blocked_count'] += 1
                        continue
                    claim = ScanClaim(job_id, file_id, token, str(shop_id), item[4], preview['id'],
                                      keeper, lambda: _utc_now(), LEASE_SECONDS)
                    import_service.confirm(preview['id'], preview.get('mapping') or {}, scan_claim=claim)
                    counters['imported_count'] += 1
                except ScanLeaseLost:
                    # Do not turn an abandoned file into failed: successor resumes it.
                    raise
                except ImportScanConflictError as error:
                    cls._update_file(file_id, token, status='failed', error_code=error.code, error_message=str(error))
                    counters['failed_count'] += 1
                except Exception as error:
                    cls._update_file(file_id, token, status='failed', error_code='IMPORT_FAILED', error_message=str(error))
                    counters['failed_count'] += 1
            status = 'completed' if not (counters['failed_count'] or counters['blocked_count']) else 'partial'
            finished = _utc_now()
            with keeper.lock, get_db() as conn:
                conn.execute('BEGIN IMMEDIATE')
                keeper.check()
                cls._assert_job_lease(conn, job_id, token, shop_id)
                conn.execute(
                    '''UPDATE import_scan_runs SET completed_at=?, status=?, discovered_count=?, imported_count=?, blocked_count=?, failed_count=? WHERE id=?''',
                    (_iso(finished), status, counters['discovered_count'], counters['imported_count'], counters['blocked_count'], counters['failed_count'], run_id),
                )
                after_run = dict(conn.execute('SELECT * FROM import_scan_runs WHERE id=?', (run_id,)).fetchone())
                AuditRepo.record('import_scan_run', run_id, 'run', operator, reason, {'job_id': job_id, 'status': 'running'}, after_run, connection=conn)
                # 扫描进程是独立进程，Web 进程的 cache.clear() 不会被触发；
                # 自增库内 generation 让 Web 侧缓存在下一次请求就失效（CACHE-01）。
                bump_mutation_generation(conn)
                cls._assert_job_lease(conn, job_id, token, shop_id)
                conn.commit()
            next_run = _next_cron_run(job['cron_expr'], finished)
            keeper.close()
            cls._release_lease(
                job_id, token, shop_id=shop_id, last_run=_iso(finished), next_run=_iso(next_run), last_error=None,
            )
            return {'id': run_id, 'job_id': job_id, 'status': status, **counters}
        except Exception as error:
            keeper.close()
            finished = _utc_now()
            with get_db() as conn:
                conn.execute(
                    '''UPDATE import_scan_runs SET completed_at=?, status='failed', error_message=?,
                       discovered_count=?, imported_count=?, blocked_count=?, failed_count=? WHERE id=?''',
                    (_iso(finished), str(error), counters['discovered_count'], counters['imported_count'],
                     counters['blocked_count'], counters['failed_count'], run_id),
                )
                after_run = dict(conn.execute('SELECT * FROM import_scan_runs WHERE id=?', (run_id,)).fetchone())
                AuditRepo.record('import_scan_run', run_id, 'run_failed', operator, reason, {'job_id': job_id, 'status': 'running'}, after_run, connection=conn)
                conn.commit()
            release_fields = {'last_run': _iso(finished), 'last_error': str(error)}
            if job:
                # Keep a broken directory from creating a tight retry loop on
                # every request.  The operator can repair the folder and
                # re-enable the job from the settings surface.
                release_fields['next_run'] = _iso(_next_cron_run(job['cron_expr'], finished))
                if isinstance(error, ImportScanValidationError):
                    release_fields.update({'status': 'error', 'enabled': 0})
            cls._release_lease(job_id, token, shop_id=shop_id, **release_fields)
            if isinstance(error, ScanLeaseLost):
                raise ImportScanConflictError(str(error), 'SCAN_LEASE_LOST') from error
            raise
        finally:
            keeper.close()

    @classmethod
    def run_due_jobs(cls, now=None, shop_id=None):
        shop_id = cls._shop_id(shop_id)
        current = now or _utc_now()
        with get_db() as conn:
            rows = conn.execute(
                "SELECT id FROM import_scan_jobs WHERE shop_id=? AND enabled=1 AND (status='active' OR (status='running' AND (lease_until IS NULL OR lease_until<=?))) AND (next_run IS NULL OR next_run <= ?)",
                (shop_id, _iso(current), _iso(current)),
            ).fetchall()
        results = []
        for row in rows:
            try:
                results.append(cls.run_job_once(row['id']))
            except Exception as error:
                if isinstance(error, ImportScanValidationError):
                    current_app.logger.warning('Scheduled import scan job %s is not runnable: %s', row['id'], error)
                else:
                    current_app.logger.exception('Scheduled import scan job %s failed', row['id'])
                results.append({'job_id': row['id'], 'status': 'failed', 'error': str(error)})
        return results
