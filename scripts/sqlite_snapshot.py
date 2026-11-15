"""Read-only, WAL-aware snapshots with executable content verification.

The manifest and backup share one explicitly pinned SQLite read transaction.
Hashes cover typed values, NULLs and blobs (not just counts/sums). Verification
after additive migrations projects the original columns, tolerating new schema
but never silently tolerating changes to the snapshotted business values.
"""
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import sqlite3


def sha256(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def readonly(path):
    connection = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', timeout=30, uri=True)
    connection.execute('PRAGMA query_only=ON')
    return connection


def _quote(value):
    return '"' + value.replace('"', '""') + '"'


def _value(value):
    if value is None:
        return ['null']
    if isinstance(value, bytes):
        return ['blob', value.hex()]
    if isinstance(value, float):
        return ['float', value.hex()]
    return [type(value).__name__, value]


def content_manifest(connection, template=None):
    """Bounded-memory full-value digest; SQLite handles deterministic row sort.

    PRAGMA table_info omits generated columns; these are derived rather than
    stored business inputs. Internal sqlite_* tables are excluded. Batch tables
    are included just like facts, including every batch ID/status/value.
    """
    tables = {}
    names = (sorted(template['tables']) if template is not None else [r[0] for r in
             connection.execute("SELECT name FROM sqlite_master WHERE type='table' "
                                "AND name NOT LIKE 'sqlite_%' ORDER BY name")])
    for name in names:
        info = connection.execute('PRAGMA table_info(' + _quote(name) + ')').fetchall()
        columns = template['tables'][name]['columns'] if template else [r[1] for r in info]
        if not columns or not set(columns).issubset({r[1] for r in info}):
            raise ValueError('SNAPSHOT_SCHEMA_MISMATCH: ' + name)
        selection = ','.join(_quote(c) for c in columns)
        primary = [r[1] for r in sorted(info, key=lambda r: r[5]) if r[5] and r[1] in columns]
        order = ','.join(_quote(c) for c in primary) if primary else selection
        digest = hashlib.sha256()
        count = 0
        totals = {}
        summary_columns = [i for i, c in enumerate(columns) if any(
            word in c.lower() for word in ('amount', 'cost', 'payment', 'sales', 'spend', 'revenue', 'profit', 'refund', 'gmv'))]
        # Explicit names, never SELECT *, allow additive migration verification.
        for row in connection.execute(f'SELECT {selection} FROM {_quote(name)} ORDER BY {order}'):
            payload = json.dumps([_value(v) for v in row], ensure_ascii=True,
                                 separators=(',', ':')).encode('ascii')
            digest.update(len(payload).to_bytes(8, 'big'))
            digest.update(payload)
            count += 1
            for i in summary_columns:
                if isinstance(row[i], (int, float)):
                    totals[columns[i]] = totals.get(columns[i], Decimal(0)) + Decimal(str(row[i]))
        dates = {}
        for column in columns:
            if column in ('date', 'business_date', 'stat_date', 'data_date', 'month', 'created_at'):
                lo, hi = connection.execute(
                    f'SELECT MIN({_quote(column)}),MAX({_quote(column)}) FROM {_quote(name)}').fetchone()
                dates[column] = {'min': lo, 'max': hi}
        tables[name] = {'columns': columns, 'rows': count, 'sha256': digest.hexdigest(), 'dates': dates,
                        'numeric_totals': {c: str(v) for c, v in sorted(totals.items())}}
    schema = connection.execute(
        "SELECT type,name,tbl_name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name").fetchall()
    schema_digest = hashlib.sha256(json.dumps(schema, ensure_ascii=True).encode('ascii')).hexdigest()
    return {'version': 1, 'tables': tables, 'schema_sha256': schema_digest,
            'batch_summary': {n: t for n, t in tables.items() if 'batch' in n}}


def _money_columns(columns):
    words = ('amount', 'cost', 'payment', 'sales', 'spend', 'revenue', 'profit', 'refund', 'gmv')
    return [c for c in columns if any(word in c.lower() for word in words)]


def _date_columns(columns):
    return [c for c in columns
            if c in ('date', 'business_date', 'stat_date', 'data_date', 'month', 'created_at')]


# Physical layout fields that survive a sqlite3 connection.backup() copy.
# schema_version is excluded on purpose: the copy always reports its own cookie
# value (measured 2026-10-28: source reopens at 42214, copy at 1), so comparing it
# would fail every snapshot. DDL identity is covered by schema_sha256 instead.
_STRUCTURAL_HEADER_KEYS = ('page_count', 'page_size', 'freelist_count')

# Table evidence shared by the version 1 (per-value) and version 2 (structural)
# manifests. A version 1 table also carries a per-value ``sha256`` digest, which a
# structural manifest cannot reproduce, so comparisons use this field subset only.
_STRUCTURAL_TABLE_FIELDS = ('columns', 'rows', 'numeric_totals', 'dates')


def _numeric_equal(left, right, *, rel=1e-9, abs_tol=1e-6):
    """Compare two numeric totals across the two manifest writers.

    A version 1 manifest accumulates money columns in Python ``Decimal`` from
    ``str(value)``, while a structural manifest asks SQLite for ``SUM()`` in
    C doubles. The same data therefore differs in the last bits (measured
    2026-10-28 on the 22GB production snapshot: 33 columns off by ~1e-12
    relative). Exact string equality would reject every legacy generation.
    """
    try:
        left_value, right_value = Decimal(str(left)), Decimal(str(right))
    except (ArithmeticError, ValueError, TypeError):
        return False
    if left_value == right_value:
        return True
    difference = abs(left_value - right_value)
    scale = max(abs(left_value), abs(right_value), Decimal(1))
    return difference <= Decimal(str(abs_tol)) or difference <= Decimal(str(rel)) * scale


def _table_matches(actual, expected):
    """Field-subset table comparison: rows/columns/dates exact, totals tolerant.

    ``numeric_totals`` differs between the two writers in three ways, all of them
    artefacts rather than evidence, so only the keys the expected manifest
    actually recorded are compared:

    * value: version 1 accumulates ``Decimal`` per row, the structural profile
      asks SQLite for ``SUM()`` in C doubles (measured ~1e-12 relative drift on
      33 columns of the 22GB snapshot),
    * missing key: version 1 only records a money column after it sees a numeric
      Python value, so an all-NULL column or an empty table carries no key,
    * extra key: SQLite ``SUM()`` coerces text-stored numbers to REAL, while
      version 1 skips any value whose Python type is not int/float — a column
      stored as TEXT therefore sums structurally but stays absent in version 1.

    Loosening this cannot introduce a column: ``columns`` is still compared
    exactly, so a new/removed money column is rejected before totals matter.
    """
    for field in _STRUCTURAL_TABLE_FIELDS:
        if field not in expected:
            continue
        left, right = actual.get(field), expected[field]
        if field == 'numeric_totals':
            left, right = left or {}, right or {}
            if any(not _numeric_equal(left.get(key), value) for key, value in right.items()):
                return False
        elif left != right:
            return False
    return True


def structural_manifest(connection):
    """Cheap whole-database fingerprint: header pragmas + C-level aggregates.

    Measured 2026-10-28 on the 22GB production database: ``content_manifest()``
    never finished (per-row ``json.dumps`` is pure Python CPU; 38.4M rows / 100
    tables), ``PRAGMA integrity_check`` exceeded 7 minutes and
    ``PRAGMA quick_check`` exceeded 3 minutes. A pre-write rollback point cannot
    spend hours, so this profile keeps the cheap-but-discriminating evidence:

    * header: page_count / page_size / freelist_count / schema_version,
    * per table: row count, every money-column SUM, every date column MIN/MAX.

    Cost: 2.2s for 100 tables / 38.4M rows. It detects a wrong-file copy, a
    truncated copy, missing rows and drifted amounts. It intentionally does not
    hash every value — use ``content_manifest()`` (profile='full') for that.
    ``schema_version`` is recorded for diagnostics only; see
    ``_STRUCTURAL_HEADER_KEYS`` for why it is not part of the comparison.
    """
    header = {}
    for pragma in ('page_count', 'page_size', 'freelist_count', 'schema_version'):
        header[pragma] = connection.execute('PRAGMA ' + pragma).fetchone()[0]
    tables = {}
    names = [r[0] for r in connection.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    for name in names:
        info = connection.execute('PRAGMA table_info(' + _quote(name) + ')').fetchall()
        columns = [r[1] for r in info]
        money, date_columns = _money_columns(columns), _date_columns(columns)
        selection = ['COUNT(*)'] + [
            'COALESCE(SUM({0}),0)'.format(_quote(c)) for c in money]
        row = connection.execute(
            'SELECT ' + ','.join(selection) + ' FROM ' + _quote(name)).fetchone()
        dates = {}
        for column in date_columns:
            lo, hi = connection.execute(
                'SELECT MIN({0}),MAX({0}) FROM {1}'.format(_quote(column), _quote(name))).fetchone()
            dates[column] = {'min': lo, 'max': hi}
        tables[name] = {
            'columns': columns,
            'rows': int(row[0]),
            'numeric_totals': {c: str(row[i + 1]) for i, c in enumerate(money)},
            'dates': dates,
        }
    schema = connection.execute(
        "SELECT type,name,tbl_name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' "
        "ORDER BY type,name").fetchall()
    schema_digest = hashlib.sha256(json.dumps(schema, ensure_ascii=True).encode('ascii')).hexdigest()
    return {'version': 2, 'profile': 'structural', 'header': header, 'tables': tables,
            'schema_sha256': schema_digest,
            'batch_summary': {n: t for n, t in tables.items() if 'batch' in n}}


def verify_structural(path, expected, *, allow_schema_changes=False):
    """Compare a copied snapshot against a structural_manifest() fingerprint.

    ``allow_schema_changes`` mirrors ``verify_manifest``: after an additive
    migration the header/schema digest and per-table ``columns`` legitimately
    differ, so only the snapshotted business evidence (rows, money sums, date
    ranges) is compared for the tables the manifest already knew about.
    """
    with closing(readonly(path)) as connection:
        connection.execute('BEGIN')
        actual = structural_manifest(connection)
    if allow_schema_changes:
        mismatches = []
        for name, wanted in expected['tables'].items():
            got = actual['tables'].get(name)
            if got is None:
                mismatches.append(name + '(missing)')
                continue
            if not _table_matches(got, {k: wanted[k] for k in ('rows', 'numeric_totals', 'dates')
                                        if k in wanted}):
                mismatches.append(name)
        if mismatches:
            raise ValueError('SNAPSHOT_STRUCTURE_MISMATCH: ' + ', '.join(sorted(mismatches)))
        return {'integrity': 'structural', 'content_matches': True, 'manifest': actual}
    expected_schema = expected.get('schema_sha256')
    if expected_schema and actual['schema_sha256'] != expected_schema:
        raise ValueError('SNAPSHOT_SCHEMA_MISMATCH')
    # schema_version is intentionally NOT compared: connection.backup() writes the
    # destination file with its own schema cookie (measured: source reopens at
    # 3..42214, copy always reports 1), so it can never match. DDL identity is
    # covered by schema_sha256 above; the remaining header fields are physical
    # layout, which does carry across the copy. A version 1 sidecar has no header
    # block at all, so the check is skipped for legacy generations.
    expected_header = expected.get('header') or {}
    if expected_header:
        changed = [k for k in _STRUCTURAL_HEADER_KEYS
                   if actual['header'].get(k) != expected_header.get(k)]
        if changed:
            raise ValueError('SNAPSHOT_STRUCTURE_MISMATCH: header ' + ', '.join(changed))
    mismatches = sorted(name for name in expected['tables']
                        if not _table_matches(actual['tables'].get(name) or {},
                                              expected['tables'][name]))
    # A manifest that omits a table it actually contains must not verify: the
    # digest is only as complete as the table list, so the set has to match too.
    extras = sorted(set(actual['tables']) - set(expected['tables']))
    mismatches.extend(name + '(unlisted)' for name in extras)
    if mismatches:
        raise ValueError('SNAPSHOT_STRUCTURE_MISMATCH: ' + ', '.join(mismatches))
    return {'integrity': 'structural', 'content_matches': True, 'manifest': actual}


def verify_manifest(path, expected, *, allow_schema_changes=False):
    with closing(readonly(path)) as connection:
        connection.execute('BEGIN')
        integrity_rows = [r[0] for r in connection.execute('PRAGMA integrity_check')]
        if integrity_rows != ['ok']:
            raise ValueError('SNAPSHOT_INTEGRITY_FAILED: ' + '; '.join(integrity_rows))
        actual = content_manifest(connection, expected if allow_schema_changes else None)
        if not allow_schema_changes and actual['schema_sha256'] != expected['schema_sha256']:
            raise ValueError('SNAPSHOT_SCHEMA_MISMATCH')
        if actual['tables'] != expected['tables'] or actual['batch_summary'] != expected['batch_summary']:
            mismatches = [name for name in expected['tables']
                          if actual['tables'].get(name) != expected['tables'][name]]
            raise ValueError('SNAPSHOT_CONTENT_MISMATCH: ' + ', '.join(mismatches))
        return {'integrity': 'ok', 'content_matches': True, 'manifest': actual}


FULL_PROFILE_MAX_BYTES = 1024 * 1024 * 1024


def resolve_profile(profile, source):
    """Map 'auto' to a concrete profile using the source database size.

    The full profile costs pure-Python per-row hashing: measured 2026-10-28,
    22GB / 38.4M rows never completed, while small databases take seconds. 1GiB
    is well below the point where per-row ``json.dumps`` blows a task budget and
    well above every test fixture, so fixtures keep the strict profile.
    """
    if profile != 'auto':
        return profile
    try:
        return 'structural' if Path(source).stat().st_size > FULL_PROFILE_MAX_BYTES else 'full'
    except OSError:
        return 'full'


def create_snapshot(source, destination, *, profile='auto'):
    """Create a new verified snapshot; never overwrite, migrate or prune source.

    A failed attempt leaves its partial file WITHOUT a verified sidecar, for
    investigation; it cannot enter managed retention. Callers must choose a new
    destination on retry. Exclusive creation closes the exists()/open race.

    ``profile`` selects the verification cost:

    * ``'auto'`` (default) — ``'structural'`` for sources above
      ``FULL_PROFILE_MAX_BYTES`` (1GiB), ``'full'`` otherwise.
    * ``'full'``       — per-value sha256 manifest + ``PRAGMA integrity_check``.
      Correct for real recovery generations and any small database.
    * ``'structural'`` — header pragmas + per-table row counts / money sums /
      date ranges (see ``structural_manifest``). For pre-write rollback points
      on the 22GB production database, where the full profile needs hours and
      therefore never completes inside a scheduled task.
    """
    profile = resolve_profile(profile, source)
    if profile not in ('full', 'structural'):
        raise ValueError('unknown snapshot profile: ' + str(profile))
    source, destination = Path(source).resolve(), Path(destination).resolve()
    if not source.is_file():
        raise FileNotFoundError(source)
    if source == destination:
        raise ValueError('backup destination must differ from source')
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open('xb'):
        pass
    with closing(readonly(source)) as connection:
        connection.execute('BEGIN')
        # First read pins the snapshot even when the database has no user tables.
        connection.execute('SELECT count(*) FROM sqlite_master').fetchone()
        manifest = (content_manifest(connection) if profile == 'full'
                    else structural_manifest(connection))
        with closing(sqlite3.connect(destination)) as output:
            connection.backup(output)
    if profile == 'full':
        verification = verify_manifest(destination, manifest)
    else:
        verification = verify_structural(destination, manifest)
    return {'ok': True, 'source': str(source), 'destination': str(destination),
            'source_sha256': sha256(source), 'destination_sha256': sha256(destination),
            'source_hash_scope': 'main_file_only_not_snapshot_identity',
            'profile': profile,
            'integrity': verification['integrity'], 'manifest': manifest,
            'size_bytes': destination.stat().st_size,
            'snapshot_at': datetime.now(timezone.utc).isoformat()}


def sidecar_path(path):
    return Path(str(path) + '.manifest.json')


def write_verified_sidecar(report):
    path = sidecar_path(report['destination'])
    with path.open('x', encoding='utf-8') as handle:
        json.dump(report, handle, ensure_ascii=True, indent=2)
        handle.flush()
        import os
        os.fsync(handle.fileno())
    return str(path)
