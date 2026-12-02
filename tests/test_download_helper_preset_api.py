import json
import os
import tempfile
import unittest
from pathlib import Path

from tests.test_download_helper_preset_service import REPORT_FOLDERS


class DownloadHelperPresetApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='tmall-helper-preset-api-')
        self.root = os.path.join(self.tmp.name, 'tmall_data')
        for folder in REPORT_FOLDERS:
            os.makedirs(os.path.join(self.root, folder))
        from app import create_app
        self.app = create_app({
            'TESTING': True,
            'DATABASE_PATH': os.path.join(self.tmp.name, 'api.db'),
            'IMPORT_SCAN_ALLOWED_ROOTS': [self.root],
        })
        self.ctx = self.app.app_context()
        self.ctx.push()
        self.client = self.app.test_client()

    def tearDown(self):
        self.ctx.pop()
        self.tmp.cleanup()

    def test_discover_and_apply_endpoints(self):
        discovered = self.client.get(
            '/api/import-scans/presets/download-helper', query_string={'root_path': self.root},
        )
        self.assertEqual(discovered.status_code, 200)
        payload = discovered.get_json()['data']
        self.assertEqual(payload['available_count'], 6)
        self.assertEqual(payload['missing'], [])

        applied = self.client.post(
            '/api/import-scans/presets/download-helper',
            json={'root_path': self.root, 'cron_expr': '*/10 * * * *', 'enabled': True},
        )
        self.assertEqual(applied.status_code, 201)
        result = applied.get_json()['data']
        self.assertEqual(result['created'], 6)
        self.assertEqual(result['errors'], [])

        listed = self.client.get('/api/import-scans')
        jobs = listed.get_json()['data']
        self.assertEqual(len(jobs), 6)
        taoke = next(job for job in jobs if job['task_name'].endswith('淘宝联盟推广概览'))
        self.assertEqual(taoke['fixed_fields'], {'channel': '淘宝联盟'})

    def test_missing_root_returns_validation_error(self):
        response = self.client.get(
            '/api/import-scans/presets/download-helper',
            query_string={'root_path': os.path.join(self.tmp.name, 'missing')},
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.get_json()['code'], 'SCAN_FOLDER_NOT_FOUND')
    def test_download_helper_info_endpoint(self):
        response = self.client.get('/api/integrations/download-helper')
        self.assertEqual(response.status_code, 200)
        data = response.get_json()['data']
        manifest_path = (
            Path(__file__).resolve().parents[1]
            / 'integrations' / 'taobao-data-download-helper' / 'extension' / 'manifest.json'
        )
        if not manifest_path.is_file():
            self.skipTest('download helper extension is not bundled in this checkout')
        self.assertTrue(data['exists'])
        # 契约：接口回报的版本必须与随仓库分发的扩展 manifest 一致，不再硬编码旧版本。
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
        self.assertEqual(data['version'], manifest['version'])
        self.assertTrue(data['extension_path'].replace('\\', '/').endswith('/extension'))