from contextlib import redirect_stdout
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import configure_amap


class AMapSettingsTests(unittest.TestCase):
    def test_migration_includes_empty_examples_but_excludes_credentials_and_temporary_files(self):
        from package_migration_source import safe_name
        self.assertTrue(safe_name('risk-incident-platform/frontend/.env.example'))
        for name in ['risk-incident-platform/frontend/.env.local', 'risk-incident-platform/frontend/.env.amap-tmp-fixture', 'risk-incident-platform/.env', 'risk-incident-platform/risk-deploy.env', 'risk-incident-platform/.runtime/test.log',
                     'risk-incident-platform/frontend/dist/index.html', 'risk-incident-platform/.pytest_cache/result.json',
                     'risk-incident-platform/.coverage.worker', 'risk-incident-platform/coverage.xml',
                     'risk-incident-platform/playwright-report/index.html']:
            self.assertFalse(safe_name(name))
    def test_native_code_is_private_and_public_security_misconfiguration_is_removed(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / '.env.local'
            target.write_text('VITE_MAP_TILE_URL=https://tiles.example/{z}/{x}/{y}\nVITE_AMAP_KEY=old-fixture\nVITE_AMAP_SECURITY_JSCODE=old-code\n', encoding='utf-8')
            configure_amap.save_settings(target, 'public-key-fixture', 'private-code-fixture')
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)
            content = target.read_text()
            self.assertIn('VITE_AMAP_KEY=public-key-fixture', content)
            self.assertIn('AMAP_SECURITY_JSCODE=private-code-fixture', content)
            self.assertNotIn('VITE_AMAP_SECURITY', content)
            self.assertIn('VITE_MAP_TILE_URL=https://tiles.example/{z}/{x}/{y}', content)

    def test_invalid_credentials_do_not_write(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / '.env.local'
            target.write_text('untouched=fixture\n')
            for private in ['bad\nVALUE=injection', '"unsafe-quote', '', ' ']:
                with self.assertRaises(ValueError): configure_amap.save_settings(target, 'public-key-fixture', private)
                self.assertEqual(target.read_text(), 'untouched=fixture\n')

    def test_interactive_output_never_contains_credentials(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(configure_amap, 'ROOT', Path(directory)):
            (Path(directory) / 'frontend').mkdir()
            output = io.StringIO()
            with patch.object(configure_amap.sys.stdin, 'isatty', return_value=True), patch.object(configure_amap, 'getpass', side_effect=['public-key-fixture', 'private-code-fixture']), redirect_stdout(output):
                self.assertEqual(configure_amap.main([]), 0)
            self.assertNotIn('public-key-fixture', output.getvalue())
            self.assertNotIn('private-code-fixture', output.getvalue())
