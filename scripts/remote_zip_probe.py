"""Read selected entries out of a remote zip over HTTP Range requests.

Why: the public release assets are ~156 MB and this link throttles single
connections to ~14 KB/s, so pulling a whole zip to inspect one small Mach-O is
not practical. A zip's central directory lists every entry's compressed size and
local-header offset, so the bytes we actually need can be fetched directly.

Usage:
    python scripts/remote_zip_probe.py URL --list
    python scripts/remote_zip_probe.py URL --extract 'Contents/MacOS/Dashboard' --out DIR
"""

from __future__ import annotations

import argparse
import pathlib
import struct
import sys
import time
import urllib.error
import urllib.request
import zlib

EOCD_SIG = b'PK\x05\x06'
EOCD64_LOCATOR_SIG = b'PK\x06\x07'
ZIP64_EOCD_SIG = b'PK\x06\x06'
CENTRAL_SIG = b'PK\x01\x02'
LOCAL_SIG = b'PK\x03\x04'


def fetch_range(url: str, start: int, end: int, attempts: int = 6) -> bytes:
    """Fetch inclusive byte range [start, end] with retries on short reads."""
    want = end - start + 1
    collected = bytearray()
    for attempt in range(attempts):
        if len(collected) >= want:
            break
        begin = start + len(collected)
        request = urllib.request.Request(url, headers={
            'Range': f'bytes={begin}-{end}',
            'User-Agent': 'curl/8.4.0',
        })
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                if response.status not in (200, 206):
                    raise RuntimeError(f'unexpected status {response.status}')
                while len(collected) < want:
                    chunk = response.read(65536)
                    if not chunk:
                        break
                    collected.extend(chunk[:want - len(collected)])
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            print(f'  retry {attempt + 1}/{attempts}: {error}', file=sys.stderr)
            time.sleep(2 + attempt * 2)
    if len(collected) < want:
        raise RuntimeError(f'short read: got {len(collected)} of {want} bytes')
    return bytes(collected)


def content_length(url: str, attempts: int = 6) -> int:
    last_error: Exception | None = None
    for attempt in range(attempts):
        request = urllib.request.Request(url, method='HEAD', headers={'User-Agent': 'curl/8.4.0'})
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return int(response.headers['Content-Length'])
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            last_error = error
            print(f'  head retry {attempt + 1}/{attempts}: {error}', file=sys.stderr)
            time.sleep(2 + attempt * 2)
    raise RuntimeError(f'HEAD failed: {last_error}')


def read_eocd(url: str, size: int) -> tuple[int, int]:
    """Return (central_directory_offset, central_directory_size)."""
    tail_len = min(size, 66_000)
    tail = fetch_range(url, size - tail_len, size - 1)
    index = tail.rfind(EOCD_SIG)
    if index < 0:
        raise RuntimeError('EOCD not found in tail')
    (_, disk, cd_disk, _entries_disk, entries, cd_size, cd_offset, _clen) = struct.unpack_from(
        '<4sHHHHIIH', tail, index
    )
    if cd_offset == 0xFFFFFFFF or cd_size == 0xFFFFFFFF or entries == 0xFFFF:
        locator_index = tail.rfind(EOCD64_LOCATOR_SIG, 0, index)
        if locator_index < 0:
            raise RuntimeError('zip64 locator not found')
        zip64_offset = struct.unpack_from('<Q', tail, locator_index + 8)[0]
        record = fetch_range(url, zip64_offset, zip64_offset + 55)
        if record[:4] != ZIP64_EOCD_SIG:
            raise RuntimeError('bad zip64 EOCD signature')
        entries = struct.unpack_from('<Q', record, 32)[0]
        cd_size = struct.unpack_from('<Q', record, 40)[0]
        cd_offset = struct.unpack_from('<Q', record, 48)[0]
    if disk != 0 or cd_disk != 0:
        raise RuntimeError('multi-disk archives are not supported')
    return cd_offset, cd_size


def parse_central_directory(blob: bytes) -> list[dict]:
    entries: list[dict] = []
    offset = 0
    while offset + 46 <= len(blob) and blob[offset:offset + 4] == CENTRAL_SIG:
        (_, _vmade, _vneed, flags, method, _mtime, _mdate, _crc, csize, usize,
         name_len, extra_len, comment_len, _disk, _iattr, _eattr, lho) = struct.unpack_from(
            '<4sHHHHHHIIIHHHHHII', blob, offset
        )
        name = blob[offset + 46:offset + 46 + name_len].decode('utf-8', 'replace')
        extra = blob[offset + 46 + name_len:offset + 46 + name_len + extra_len]
        # zip64 extended information resolves 0xFFFFFFFF placeholders
        if csize == 0xFFFFFFFF or usize == 0xFFFFFFFF or lho == 0xFFFFFFFF:
            csize, usize, lho = _apply_zip64_extra(extra, csize, usize, lho)
        entries.append({
            'name': name,
            'method': method,
            'flags': flags,
            'csize': csize,
            'usize': usize,
            'local_header_offset': lho,
        })
        offset += 46 + name_len + extra_len + comment_len
    return entries


def _apply_zip64_extra(extra: bytes, csize: int, usize: int, lho: int) -> tuple[int, int, int]:
    cursor = 0
    while cursor + 4 <= len(extra):
        header_id, size = struct.unpack_from('<HH', extra, cursor)
        body = extra[cursor + 4:cursor + 4 + size]
        if header_id == 0x0001:
            position = 0
            if usize == 0xFFFFFFFF and position + 8 <= len(body):
                usize = struct.unpack_from('<Q', body, position)[0]
                position += 8
            if csize == 0xFFFFFFFF and position + 8 <= len(body):
                csize = struct.unpack_from('<Q', body, position)[0]
                position += 8
            if lho == 0xFFFFFFFF and position + 8 <= len(body):
                lho = struct.unpack_from('<Q', body, position)[0]
        cursor += 4 + size
    return csize, usize, lho


def extract_entry(url: str, entry: dict) -> bytes:
    """Fetch one entry's bytes, using its local header to locate the payload."""
    header = fetch_range(url, entry['local_header_offset'], entry['local_header_offset'] + 29)
    if header[:4] != LOCAL_SIG:
        raise RuntimeError(f'bad local header for {entry["name"]}')
    name_len, extra_len = struct.unpack_from('<HH', header, 26)
    data_start = entry['local_header_offset'] + 30 + name_len + extra_len
    raw = fetch_range(url, data_start, data_start + entry['csize'] - 1) if entry['csize'] else b''
    if entry['method'] == 0:
        return raw
    if entry['method'] == 8:
        return zlib.decompress(raw, -15)
    raise RuntimeError(f'unsupported compression method {entry["method"]} for {entry["name"]}')


def _is_main_executable(name: str) -> bool:
    """True only for `<app>.app/Contents/MacOS/<binary>`; skips Helper sub-bundles."""
    parts = name.split('/')
    return (
        len(parts) == 4
        and parts[0].endswith('.app')
        and parts[1] == 'Contents'
        and parts[2] == 'MacOS'
        and bool(parts[3])
        and not parts[3].endswith('/')
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('url')
    parser.add_argument('--list', action='store_true', help='列出条目后退出')
    parser.add_argument('--match', default='', help='只显示名字包含该子串的条目')
    parser.add_argument('--extract', default='', help='解出名字包含该子串的条目')
    parser.add_argument(
        '--main-executable',
        action='store_true',
        help='只解出 <app>/Contents/MacOS/<exe> 这一层的主可执行文件（跳过 Helper 子 bundle）',
    )
    parser.add_argument('--out', type=pathlib.Path, default=pathlib.Path('.'))
    args = parser.parse_args()

    size = content_length(args.url)
    print(f'remote size: {size}')
    cd_offset, cd_size = read_eocd(args.url, size)
    print(f'central directory: offset={cd_offset} size={cd_size}')
    entries = parse_central_directory(fetch_range(args.url, cd_offset, cd_offset + cd_size - 1))
    print(f'entries: {len(entries)}')

    if args.list or (not args.extract and not args.main_executable):
        for entry in entries:
            if args.match and args.match not in entry['name']:
                continue
            print(f'  {entry["usize"]:>10}  {entry["csize"]:>10}  m{entry["method"]}  {entry["name"]}')
        if not args.extract and not args.main_executable:
            return 0

    targets = [e for e in entries if args.extract in e['name'] and not e['name'].endswith('/')]
    if args.main_executable:
        targets = [e for e in entries if _is_main_executable(e['name'])]
    if not targets:
        print(f'no entry matches {args.extract!r}', file=sys.stderr)
        return 1
    args.out.mkdir(parents=True, exist_ok=True)
    for entry in targets:
        print(f'extracting {entry["name"]} ({entry["csize"]} compressed bytes)')
        payload = extract_entry(args.url, entry)
        destination = args.out / pathlib.Path(entry['name']).name
        destination.write_bytes(payload)
        print(f'  -> {destination} ({len(payload)} bytes)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
