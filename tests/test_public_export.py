import json
import pathlib
import tempfile
import unittest
from pathlib import Path


class PublicExportTests(unittest.TestCase):
    def test_export_is_deterministic_and_keeps_import_routes(self):
        from scripts.export_public import export_public
        from scripts.verify_public_export import verify_public

        root = Path(__file__).resolve().parents[1]
        # 输出必须落在源码树之外；受限环境下 TMPDIR 可能回退到仓库根，
        # 因此显式指定仓库的父目录作为临时区。
        temp_root = pathlib.Path(__file__).resolve().parents[1].parent
        with tempfile.TemporaryDirectory(prefix="tmall-public-export-", dir=temp_root) as temp:
            first = Path(temp) / "first"
            second = Path(temp) / "second"
            first_meta = export_public(root, first)
            second_meta = export_public(root, second)
            self.assertEqual(first_meta["tree_sha256"], second_meta["tree_sha256"])
            self.assertEqual(
                json.loads((first / "PUBLIC-EDITION.json").read_text(encoding="utf-8"))["tree_sha256"],
                first_meta["tree_sha256"],
            )
            self.assertEqual(verify_public(first)["result"], "PASS_PUBLIC_EXPORT")
            self.assertFalse((first / "data").exists())
            self.assertEqual(verify_public(first)["result"], "PASS_PUBLIC_EXPORT")
            self.assertFalse((first / "data").exists())
            self.assertFalse((first / "api" / "collect_api.py").exists())
            self.assertFalse((first / "frontend" / "ui_demo" / "assets" / "downloads").exists())
            for relative in (
                "requirements-desktop.txt",
                "scripts/build_backend.py",
                "scripts/build_desktop.ps1",
                "desktop/electron-builder.yml",
                "desktop/tsconfig.json",
            ):
                self.assertTrue((first / relative).is_file(), relative)
            desktop_config = (first / "desktop" / "electron-builder.yml").read_text(encoding="utf-8")
            self.assertNotIn("gitcode.com", desktop_config)
            self.assertNotIn("github.com/owen891", desktop_config)
            desktop_package = json.loads((first / "desktop" / "package.json").read_text(encoding="utf-8"))
            desktop_lock = json.loads((first / "desktop" / "package-lock.json").read_text(encoding="utf-8"))
            self.assertNotIn("electron-updater", desktop_package.get("dependencies", {}))
            self.assertNotIn("electron-updater", desktop_lock["packages"][""].get("dependencies", {}))
            self.assertNotIn("node_modules/electron-updater", desktop_lock["packages"])
            updater = (first / "desktop" / "src" / "updater.ts").read_text(encoding="utf-8")
            self.assertNotIn("UPDATE_FEEDS", updater)
            self.assertNotIn("electron-updater", updater)
            self.assertEqual(
                json.loads((first / "PUBLIC-EDITION.json").read_text(encoding="utf-8"))["source_root"],
                "private-source",
            )
            self.assertTrue((first / "api" / "imports_api.py").exists())


if __name__ == "__main__":
    unittest.main()
