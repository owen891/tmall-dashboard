"""Tests for scripts/inspect_mac_signature.py — synthetic Mach-O fixtures.

The inspector decides ad-hoc vs Developer ID from the embedded signature blob, so
these fixtures build a minimal 64-bit Mach-O with an LC_CODE_SIGNATURE command and
a SuperBlob whose CodeDirectory carries (or omits) the CS_ADHOC flag.
"""

import pathlib
import struct
import sys
import tempfile
import unittest
import zipfile

PROJECT_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts import inspect_mac_signature as inspector  # noqa: E402


BLOBWRAPPER_MAGIC = 0xFADE0B01


def _blob_wrapper(payload: bytes) -> bytes:
    return struct.pack('>II', BLOBWRAPPER_MAGIC, 8 + len(payload)) + payload


def _code_directory(adhoc: bool) -> bytes:
    flags = inspector.CS_ADHOC if adhoc else 0
    body = struct.pack('>IIII', inspector.CODEDIRECTORY_MAGIC, 16, 0x20400, flags)
    return body


def _superblob(adhoc: bool, with_cms: bool, empty_cms: bool = False) -> bytes:
    cd = _code_directory(adhoc)
    entries = [(inspector.CSSLOT_CODEDIRECTORY, 0)]
    payloads = [cd]
    if with_cms:
        entries.append((inspector.CSSLOT_SIGNATURESLOT, 0))
        payloads.append(_blob_wrapper(b'' if empty_cms else b'\x30\x82\x00\x01\x00'))

    header_len = 12 + 8 * len(entries)
    offsets = []
    cursor = header_len
    for payload in payloads:
        offsets.append(cursor)
        cursor += len(payload)

    table = b''.join(
        struct.pack('>II', slot, offset) for (slot, _), offset in zip(entries, offsets)
    )
    blob = struct.pack('>III', inspector.SUPERBLOB_MAGIC, cursor, len(entries)) + table
    return blob + b''.join(payloads)


def _macho(adhoc: bool, with_cms: bool, empty_cms: bool = False) -> bytes:
    signature = _superblob(adhoc, with_cms, empty_cms)
    header_size = 32
    cmd_size = 16
    sig_offset = header_size + cmd_size

    header = struct.pack(
        '<IiiIIIII',
        inspector.MH_MAGIC_64,
        0x0100000C,  # arm64
        0,
        2,  # MH_EXECUTE
        1,
        cmd_size,
        0,
        0,
    )
    load_command = struct.pack(
        '<IIII', inspector.LC_CODE_SIGNATURE, cmd_size, sig_offset, len(signature)
    )
    return header + load_command + signature


def _bundle_zip(path: pathlib.Path, macho: bytes, sealed: bool = True) -> None:
    with zipfile.ZipFile(path, 'w') as archive:
        archive.writestr('天猫数据仪表盘.app/Contents/MacOS/Dashboard', macho)
        if sealed:
            archive.writestr('天猫数据仪表盘.app/Contents/_CodeSignature/CodeResources', b'<?xml/>')


class InspectMacSignatureTests(unittest.TestCase):
    def test_flags_adhoc_signature_without_cms(self):
        with tempfile.TemporaryDirectory(prefix='mac-signature-') as temp_dir:
            archive = pathlib.Path(temp_dir) / 'adhoc.zip'
            _bundle_zip(archive, _macho(adhoc=True, with_cms=False))
            self.assertEqual(inspector.inspect_zip(archive), 1)

    def test_flags_empty_cms_slot_like_published_v212(self):
        """v2.1.2 ships CS_ADHOC with a present-but-empty CMS BlobWrapper."""
        with tempfile.TemporaryDirectory(prefix='mac-signature-') as temp_dir:
            archive = pathlib.Path(temp_dir) / 'published.zip'
            _bundle_zip(archive, _macho(adhoc=True, with_cms=True, empty_cms=True))
            self.assertEqual(inspector.inspect_zip(archive), 1)

    def test_accepts_developer_id_style_signature(self):
        with tempfile.TemporaryDirectory(prefix='mac-signature-') as temp_dir:
            archive = pathlib.Path(temp_dir) / 'developer-id.zip'
            _bundle_zip(archive, _macho(adhoc=False, with_cms=True))
            self.assertEqual(inspector.inspect_zip(archive), 0)

    def test_flags_missing_bundle_seal(self):
        with tempfile.TemporaryDirectory(prefix='mac-signature-') as temp_dir:
            archive = pathlib.Path(temp_dir) / 'unsealed.zip'
            _bundle_zip(archive, _macho(adhoc=False, with_cms=True), sealed=False)
            self.assertEqual(inspector.inspect_zip(archive), 1)

    def test_flags_unsigned_binary(self):
        with tempfile.TemporaryDirectory(prefix='mac-signature-') as temp_dir:
            archive = pathlib.Path(temp_dir) / 'unsigned.zip'
            header = struct.pack(
                '<IiiIIIII', inspector.MH_MAGIC_64, 0x01000007, 0, 2, 0, 0, 0, 0
            )
            _bundle_zip(archive, header)
            self.assertEqual(inspector.inspect_zip(archive), 1)


if __name__ == '__main__':
    unittest.main()
