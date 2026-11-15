import io
import os
import pathlib
import sys
import tempfile
import time
import unittest
from unittest import mock


PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)


class ReleaseGateTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(prefix='tmall-release-gates-')
        from app import create_app
        self.app = create_app({
            'TESTING': True,
            'DATABASE_PATH': os.path.join(self.temp_dir.name, 'dashboard.db'),
            'MAX_CONTENT_LENGTH': 1024,
        })
        self.client = self.app.test_client()

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_import_preview_rejects_request_over_configured_upload_limit(self):
        response = self.client.post('/api/imports/preview', data={
            'file': (io.BytesIO(b'x' * 2048), 'oversized.xlsx'),
        }, content_type='multipart/form-data')
        self.assertEqual(response.status_code, 413)
        payload = response.get_json()
        response.close()
        self.assertFalse(payload['ok'])
        self.assertEqual(payload['code'], 'PAYLOAD_TOO_LARGE')

    def test_overview_main_region_completes_under_five_seconds(self):
        started = time.perf_counter()
        response = self.client.get('/api/overview?start=2026-04-01&end=2026-04-30')
        elapsed = time.perf_counter() - started
        response.close()
        self.assertLess(elapsed, 5.0)

    def test_browser_gate_covers_capabilities_context_and_flow_impact(self):
        script = pathlib.Path(PROJECT_ROOT, 'scripts', 'browser_prd_gates.cjs').read_text(encoding='utf-8')
        for marker in (
            'can_drilldown', 'can_edit_stage', 'product_id',
            'data-modal-kind="flow"', '影响',
        ):
            self.assertIn(marker, script)

    def test_data_capability_catalog_is_covered_by_release_gates(self):
        script = pathlib.Path(PROJECT_ROOT, 'scripts', 'browser_prd_gates.cjs').read_text(encoding='utf-8')
        for marker in (
            'data-capability-summary', 'data-capability-filter="search"',
            'data-capability-detail', 'data-modal-kind',
            '当前不承诺完整市场机会分析',
        ):
            self.assertIn(marker, script)

    def test_browser_gate_restores_only_writable_settings(self):
        script = pathlib.Path(PROJECT_ROOT, 'scripts', 'browser_prd_gates.cjs').read_text(encoding='utf-8')
        self.assertIn('restoreWritableSettings', script)
        self.assertIn("delete writableSettings.field_catalog", script)

    def test_browser_gate_uses_a_unique_promotion_template_name(self):
        script = pathlib.Path(PROJECT_ROOT, 'scripts', 'browser_prd_gates.cjs').read_text(encoding='utf-8')
        self.assertIn('const promotionTemplateName = `浏览器推广模板-${Date.now()}`', script)
        self.assertIn('savedPromotionTemplate !== promotionTemplateName', script)

    def test_browser_gate_anchors_shortcuts_to_browser_day(self):
        script = pathlib.Path(PROJECT_ROOT, 'scripts', 'browser_prd_gates.cjs').read_text(encoding='utf-8')
        self.assertIn("const anchorValue = await page.evaluate(() => {", script)
        self.assertIn('const date = new Date();', script)
        self.assertNotIn("appliedRange.split('~').pop().trim()", script)

    def test_interaction_audit_respects_disabled_capability_options(self):
        script = pathlib.Path(PROJECT_ROOT, 'scripts', 'audit_core_interactions.cjs').read_text(encoding='utf-8')
        self.assertIn('disabled: option.disabled', script)
        self.assertIn('if (!option || option.disabled) return false;', script)

    def test_desktop_release_uploads_installer_and_updater_assets(self):
        workflow = pathlib.Path(PROJECT_ROOT, '.github', 'workflows', 'desktop-release.yml').read_text(encoding='utf-8')
        self.assertIn('scripts/build_desktop.ps1', workflow)
        self.assertIn('latest.yml', workflow)
        self.assertIn('*.exe.blockmap', workflow)
        self.assertIn('softprops/action-gh-release', workflow)
        self.assertIn('contents: write', workflow)
        self.assertIn('macos-15-intel', workflow)
        self.assertIn('macos-14', workflow)
        self.assertIn('scripts/build_backend.py', workflow)
        self.assertIn('*.dmg', workflow)
        self.assertIn('*.zip', workflow)
        self.assertIn('merge_mac_update_metadata.py', workflow)
        self.assertIn('pip install -r requirements.txt', workflow)

    def test_macos_release_syncs_and_checks_the_shared_version_before_packaging(self):
        workflow = pathlib.Path(PROJECT_ROOT, '.github', 'workflows', 'desktop-release.yml').read_text(encoding='utf-8')
        sync = workflow.index('python scripts/sync_desktop_version.py')
        backend = workflow.index('python scripts/build_backend.py')
        package = workflow.index('npm run dist:mac')
        self.assertLess(sync, backend)
        self.assertLess(backend, package)

        builder = pathlib.Path(PROJECT_ROOT, 'scripts', 'build_backend.py').read_text(encoding='utf-8')
        self.assertIn('assert_release_version_contract', builder)

    def test_mac_update_metadata_merges_both_architectures(self):
        from scripts.merge_mac_update_metadata import merge_metadata

        merged = merge_metadata([
            {'version': '1.0.5', 'files': [{'url': 'TmallDashboard-1.0.5-x64.zip', 'sha512': 'x', 'size': 1}]},
            {'version': '1.0.5', 'files': [{'url': 'TmallDashboard-1.0.5-arm64.zip', 'sha512': 'a', 'size': 2}]},
        ])
        self.assertEqual(merged['version'], '1.0.5')
        self.assertEqual({item['url'] for item in merged['files']}, {
            'TmallDashboard-1.0.5-x64.zip', 'TmallDashboard-1.0.5-arm64.zip',
        })

    def test_desktop_build_uses_the_root_version_and_complete_pipeline(self):
        script = pathlib.Path(PROJECT_ROOT, 'scripts', 'build_desktop.ps1').read_text(encoding='utf-8')
        for marker in (
            'sync_desktop_version.py', 'assert_release_version_contract', 'build_backend.ps1',
            'npm test', 'npm run build', 'npm run dist',
            'latest.yml', '.exe.blockmap',
        ):
            self.assertIn(marker, script)

        sync = pathlib.Path(PROJECT_ROOT, 'scripts', 'sync_desktop_version.py').read_text(encoding='utf-8')
        self.assertIn("PROJECT_ROOT / 'VERSION'", sync)
        self.assertIn("PROJECT_ROOT / 'desktop' / 'package.json'", sync)

    def test_macos_build_keeps_bundle_seal_requirements(self):
        # 无 Developer ID 证书时 electron-builder 静默跳过签名，产物没有
        # _CodeSignature/CodeResources，浏览器下载后 macOS 报「文件已损坏」。
        builder = pathlib.Path(PROJECT_ROOT, 'desktop', 'electron-builder.yml').read_text(encoding='utf-8')
        for marker in (
            'type: distribution',
            'hardenedRuntime: true',
            'gatekeeperAssess: false',
            'entitlements: build/entitlements.mac.plist',
            'entitlementsInherit: build/entitlements.mac.inherit.plist',
            'notarize: true',
        ):
            self.assertIn(marker, builder)

        for name in ('entitlements.mac.plist', 'entitlements.mac.inherit.plist'):
            path = pathlib.Path(PROJECT_ROOT, 'desktop', 'build', name)
            self.assertTrue(path.is_file(), name)
            content = path.read_text(encoding='utf-8')
            self.assertIn('com.apple.security.cs.allow-jit', content)
            self.assertIn('com.apple.security.cs.disable-library-validation', content)

    def test_macos_release_imports_certificate_and_verifies_signature(self):
        workflow = pathlib.Path(PROJECT_ROOT, '.github', 'workflows', 'desktop-release.yml').read_text(encoding='utf-8')
        self.assertIn('secrets.MAC_CERT_P12', workflow)
        self.assertIn('security import', workflow)
        self.assertIn('security set-key-partition-list', workflow)
        self.assertIn('secrets.APPLE_TEAM_ID', workflow)
        self.assertIn('scripts/verify_mac_release.py', workflow)
        self.assertIn('--require-developer-id true --require-notarization', workflow)
        # 证书缺失时必须直接失败，而不是让 electron-builder 悄悄跳过签名。
        # 本地 ad-hoc 构建走独立 overlay 配置：CLI 的 `-c.mac.identity=-` 会被
        # yargs 当成 config 文件路径（ENOENT: open '...\.mac.identity=-'）。
        self.assertNotIn('-c.mac.identity=', workflow)

        package = pathlib.Path(PROJECT_ROOT, 'desktop', 'package.json').read_text(encoding='utf-8')
        self.assertIn('scripts/dist-mac.cjs', package)

        launcher = pathlib.Path(PROJECT_ROOT, 'desktop', 'scripts', 'dist-mac.cjs').read_text(encoding='utf-8')
        self.assertIn('electron-builder.adhoc.yml', launcher)
        self.assertIn('MAC_ADHOC', launcher)

        overlay = pathlib.Path(PROJECT_ROOT, 'desktop', 'electron-builder.adhoc.yml').read_text(encoding='utf-8')
        self.assertIn('extends: ./electron-builder.yml', overlay)
        self.assertIn('identity: "-"', overlay)

        verifier = pathlib.Path(PROJECT_ROOT, 'scripts', 'verify_mac_release.py').read_text(encoding='utf-8')
        self.assertIn('_CodeSignature', verifier)
        self.assertIn('codesign', verifier)
        self.assertIn('stapler', verifier)

    def test_macos_release_requires_certificate_and_never_adhoc(self):
        """CI 发布链路必须硬性要求证书，且不存在 ad-hoc 回退。

        ad-hoc 包只有封印没有开发者签名，用户下载后仍会被 Gatekeeper 拦；
        发布链路一旦允许它通过，就等于把「文件已损坏」换个文案再发一次。
        """
        workflow = pathlib.Path(PROJECT_ROOT, '.github', 'workflows', 'desktop-release.yml').read_text(encoding='utf-8')
        signing_block = workflow.split('id: signing', 1)[1].split('name: Build macOS package', 1)[0]
        self.assertIn('if [ -z "$MAC_CERT_P12" ]', signing_block)
        self.assertIn('exit 1', signing_block)
        # 空证书分支只能直接失败：不许写 has_cert=false，也不许提示退回 ad-hoc。
        self.assertNotIn('has_cert=false', signing_block)
        self.assertNotIn('ad-hoc 签名', signing_block)

        build_block = workflow.split('name: Build macOS package', 1)[1].split('name: Verify macOS', 1)[0]
        self.assertIn("MAC_ADHOC: '0'", build_block)

        verify_block = workflow.split('name: Verify macOS', 1)[1].split('uses: actions/upload-artifact', 1)[0]
        self.assertIn('--require-notarization', verify_block)
        self.assertNotIn('notarization_args', verify_block)
        # 只验 .app 不够：用户下载的是 zip，ad-hoc 包同样带封印，必须审产物。
        self.assertIn('scripts/inspect_mac_signature.py', verify_block)
        self.assertIn('Audit shipped artifact signature', workflow)


class MacNotarizationVerifierTests(unittest.TestCase):
    def test_require_notarization_rejects_adhoc_signature(self):
        from scripts import verify_mac_release

        with tempfile.TemporaryDirectory(prefix='mac-notarization-test-') as temp_dir:
            app = pathlib.Path(temp_dir) / 'Fixture.app'
            executable_dir = app / 'Contents' / 'MacOS'
            executable_dir.mkdir(parents=True)
            (executable_dir / 'Dashboard').touch()
            signature_dir = app / 'Contents' / '_CodeSignature'
            signature_dir.mkdir()
            (signature_dir / 'CodeResources').touch()

            with mock.patch.object(verify_mac_release, 'check_signature', return_value=[]), \
                    mock.patch.object(verify_mac_release, 'signing_authority', return_value=('-', '')), \
                    mock.patch.object(verify_mac_release, 'check_notarization') as notarization_check:
                result = verify_mac_release.verify(app, require_developer_id=False, require_notarization=True)

        self.assertEqual(result, 1)
        notarization_check.assert_not_called()


if __name__ == '__main__':
    unittest.main()
