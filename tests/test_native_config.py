"""API documentation configuration checks retained for native development."""
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))
from app.core.config import api_docs_enabled


class NativeConfigTests(unittest.TestCase):
    def test_docs_flag_defaults_and_rejects_typo(self):
        with patch.dict(os.environ, {}, clear=True), patch('app.core.config._file_setting', return_value=''):
            self.assertTrue(api_docs_enabled())
        for value, expected in [('false', False), ('0', False), ('true', True), ('1', True)]:
            with patch.dict(os.environ, API_DOCS_ENABLED=value):
                self.assertEqual(api_docs_enabled(), expected)
        with patch.dict(os.environ, API_DOCS_ENABLED='flase'), self.assertRaises(ValueError):
            api_docs_enabled()

    def test_disabled_docs_routes_really_absent(self):
        env = {**os.environ, 'PYTHONPATH': str(ROOT / 'backend'), 'API_DOCS_ENABLED': 'false'}
        result = subprocess.run([sys.executable, '-c',
            'from app.main import app; paths={r.path for r in app.routes}; '
            'assert not paths.intersection({"/docs", "/redoc", "/openapi.json"}); assert not app.debug'],
            env=env, capture_output=True)
        self.assertEqual(result.returncode, 0, 'App must boot without documentation routes')
