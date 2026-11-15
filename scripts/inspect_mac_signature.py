"""Inspect a macOS .app inside a release zip for its code signature.

Why: a bundle seal (Contents/_CodeSignature/CodeResources) exists for both a real
Developer ID signature and an ad-hoc signature, so its presence alone cannot tell
whether Gatekeeper will accept the download. The distinguishing evidence lives in
the Mach-O LC_CODE_SIGNATURE blob: an ad-hoc signature carries no CMS blob
(CSSLOT_SIGNATURESLOT), so the certificate chain is empty.

Usage:
    python scripts/inspect_mac_signature.py path/to/TmallDashboard-x.y.z-arm64.zip
"""

from __future__ import annotations

import argparse
import pathlib
import struct
import sys
import zipfile

MH_MAGIC_64 = 0xFEEDFACF
MH_CIGAM_64 = 0xCFFAEDFE
FAT_MAGIC = 0xCAFEBABE
FAT_MAGIC_64 = 0xCAFEBABF
LC_CODE_SIGNATURE = 0x1D
SUPERBLOB_MAGIC = 0xFADE0CC0
CODEDIRECTORY_MAGIC = 0xFADE0C02
CSSLOT_CODEDIRECTORY = 0
CSSLOT_REQUIREMENTS = 2
CSSLOT_ENTITLEMENTS = 5
CSSLOT_SIGNATURESLOT = 0x10000
CS_ADHOC = 0x00000002

CPU_NAMES = {0x0100000C: 'arm64', 0x01000007: 'x86_64'}


def macho_slices(raw: bytes) -> list[tuple[int, int]]:
    """Return (offset, size) for each Mach-O slice; single-arch files yield one."""
    if len(raw) < 8:
        return []
    magic = struct.unpack_from('>I', raw, 0)[0]
    if magic not in (FAT_MAGIC, FAT_MAGIC_64):
        return [(0, len(raw))]
    nfat = struct.unpack_from('>I', raw, 4)[0]
    wide = magic == FAT_MAGIC_64
    step, fmt = (32, '>iiQQ') if wide else (20, '>iiII')
    return [struct.unpack_from(fmt, raw, 8 + index * step)[2:4] for index in range(nfat)]


def parse_slice(slice_bytes: bytes) -> dict:
    """Parse the load commands of one thin Mach-O slice and decode its signature."""
    magic, cpu_type, _sub, _filetype, _ncmds, sizeofcmds, _flags, _reserved = struct.unpack_from(
        '<IiiIIIII', slice_bytes, 0
    )
    if magic == MH_CIGAM_64:
        raise ValueError('big-endian Mach-O not expected for macOS release builds')
    if magic != MH_MAGIC_64:
        raise ValueError(f'unexpected Mach-O magic 0x{magic:08x}')

    info: dict = {'arch': CPU_NAMES.get(cpu_type, hex(cpu_type)), 'signed': False}
    offset, end = 32, 32 + sizeofcmds
    while offset + 8 <= end:
        cmd, cmdsize = struct.unpack_from('<II', slice_bytes, offset)
        if cmdsize < 8:
            break
        if cmd == LC_CODE_SIGNATURE:
            dataoff, datasize = struct.unpack_from('<II', slice_bytes, offset + 8)
            info.update(_parse_superblob(slice_bytes[dataoff:dataoff + datasize]))
            info['signed'] = True
        offset += cmdsize
    return info


def _parse_superblob(blob: bytes) -> dict:
    if len(blob) < 12:
        return {'error': 'signature blob truncated'}
    magic, _length, count = struct.unpack_from('>III', blob, 0)
    if magic != SUPERBLOB_MAGIC:
        return {'error': f'unexpected SuperBlob magic 0x{magic:08x}'}

    slots: dict[int, int] = {}
    for index in range(count):
        slot_type, slot_offset = struct.unpack_from('>II', blob, 12 + index * 8)
        slots[slot_type] = slot_offset

    # An ad-hoc signature still carries a CSSLOT_SIGNATURESLOT entry, but it is an
    # empty BlobWrapper (8-byte header, zero payload). Only a non-empty CMS blob
    # means a real certificate chain is embedded.
    cms_payload = 0
    cms_offset = slots.get(CSSLOT_SIGNATURESLOT)
    if cms_offset is not None and cms_offset + 8 <= len(blob):
        cms_payload = max(0, struct.unpack_from('>I', blob, cms_offset + 4)[0] - 8)

    detail: dict = {
        'slots': sorted(slots),
        'has_cms': cms_payload > 0,
        'cms_bytes': cms_payload,
        'has_requirements': CSSLOT_REQUIREMENTS in slots,
        'has_entitlements': CSSLOT_ENTITLEMENTS in slots,
        'adhoc': True,
    }
    cd_offset = slots.get(CSSLOT_CODEDIRECTORY)
    if cd_offset is not None and cd_offset + 16 <= len(blob):
        cd_magic, _cd_len, _version, cd_flags = struct.unpack_from('>IIII', blob, cd_offset)
        if cd_magic == CODEDIRECTORY_MAGIC:
            detail['cd_flags'] = cd_flags
            detail['adhoc'] = bool(cd_flags & CS_ADHOC)
    return detail


def inspect_zip(archive: pathlib.Path) -> int:
    failures = 0
    with zipfile.ZipFile(archive) as bundle:
        names = bundle.namelist()
        apps = sorted({name.split('/')[0] for name in names if name.split('/')[0].endswith('.app')})
        if not apps:
            print('FAIL  zip 里没有 .app')
            return 1
        for app in apps:
            print(f'== {app} ==')
            sealed = [n for n in names if n.startswith(f'{app}/Contents/_CodeSignature/')]
            print(f'  seal files: {len(sealed)}')
            if not any(n.endswith('CodeResources') for n in sealed):
                print('  FAIL  缺少 Contents/_CodeSignature/CodeResources')
                failures += 1

            executables = [
                n for n in names
                if n.startswith(f'{app}/Contents/MacOS/') and not n.endswith('/')
            ]
            if not executables:
                print('  FAIL  Contents/MacOS 下没有可执行文件')
                failures += 1
                continue

            for name in executables:
                raw = bundle.read(name)
                try:
                    slices = macho_slices(raw)
                except ValueError as error:
                    print(f'  FAIL  {pathlib.Path(name).name}: {error}')
                    failures += 1
                    continue
                for index, (offset, size) in enumerate(slices):
                    try:
                        info = parse_slice(raw[offset:offset + size])
                    except (ValueError, struct.error) as error:
                        print(f'  FAIL  {pathlib.Path(name).name} slice[{index}]: {error}')
                        failures += 1
                        continue
                    print(f'  exe={pathlib.Path(name).name} slice[{index}] arch={info["arch"]}')
                    if not info['signed']:
                        print('    FAIL  没有 LC_CODE_SIGNATURE（完全未签名，必然报「已损坏」）')
                        failures += 1
                        continue
                    if info.get('error'):
                        print(f'    FAIL  {info["error"]}')
                        failures += 1
                        continue
                    print(
                        f'    slots={info["slots"]} cms_bytes={info["cms_bytes"]} '
                        f'cd_adhoc_flag={info["adhoc"]}'
                    )
                    if info['adhoc'] or not info['has_cms']:
                        print('    FAIL  签名是 ad-hoc：无 CMS 证书链，Gatekeeper 不会认可')
                        failures += 1
                    else:
                        print('    OK    签名带 CMS 证书链（Developer ID 形态）')
    return 1 if failures else 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('archive', type=pathlib.Path, help='发布用 zip（内含 .app）')
    args = parser.parse_args()
    target = args.archive.resolve()
    if not target.is_file():
        raise SystemExit(f'找不到文件: {target}')
    if target.suffix.lower() != '.zip':
        raise SystemExit('目前只支持 zip（dmg 需先挂载或解包）')
    return inspect_zip(target)


if __name__ == '__main__':
    sys.exit(main())
