"""Explicit constant fields for import sources.

Some official exports (for example the Taoke promotion overview) carry the
required grain but omit a column the dashboard needs, such as ``channel``.
A scan job may attach a very small allowlist of constants; the importer
materialises each constant as a synthetic column so the existing mapping,
quality and confirm path stays unchanged.
"""

from __future__ import annotations

FIXED_FIELD_ALLOWLIST = frozenset({'channel'})
MAX_VALUE_LENGTH = 80


class FixedFieldError(ValueError):
    """Raised when a fixed-field payload is not safe or not supported."""


def validate_fixed_fields(value, source_type=None, allowed_fields=None):
    if value in (None, ''):
        return {}
    if not isinstance(value, dict):
        raise FixedFieldError('fixed_fields must be an object')
    clean = {}
    for field, raw in value.items():
        key = str(field or '').strip()
        if key not in FIXED_FIELD_ALLOWLIST:
            raise FixedFieldError(f'unsupported fixed field: {key}')
        if allowed_fields is not None and key not in allowed_fields:
            raise FixedFieldError(f'fixed field is not allowed for {source_type}: {key}')
        text = str(raw if raw is not None else '').strip()
        if not text:
            raise FixedFieldError(f'fixed field value is empty: {key}')
        if len(text) > MAX_VALUE_LENGTH:
            raise FixedFieldError(f'fixed field value is too long: {key}')
        clean[key] = text
    return clean


def fixed_column_name(frame_columns, field):
    base = f'__tmall_fixed__{field}'
    name = base
    index = 2
    columns = {str(column) for column in frame_columns}
    while name in columns:
        name = f'{base}_{index}'
        index += 1
    return name


def apply_fixed_fields(frame, fixed_fields):
    columns = {}
    for field, value in (fixed_fields or {}).items():
        column = fixed_column_name(frame.columns, field)
        frame[column] = value
        columns[field] = column
    return frame, columns