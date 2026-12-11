"""A supplied archive must never bypass the official JDK integrity check."""
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(platform.system() == 'Linux' and platform.machine() in {'x86_64', 'amd64'}, 'Automatic bootstrap supports Linux x86_64')
class JavaBootstrapTests(unittest.TestCase):
    def test_tampered_local_archive_is_rejected_before_installation_or_other_downloads(self):
        with tempfile.TemporaryDirectory(prefix='risk-bootstrap-integrity-') as temporary:
            project = Path(temporary)
            (project / 'scripts').mkdir()
            script = project / 'scripts/setup_java.sh'
            shutil.copyfile(ROOT / 'scripts/setup_java.sh', script)
            archive = project / 'tampered.tar.gz'
            archive.write_bytes(b'this is not the official JDK archive')
            environment = {**os.environ, 'RISK_BOOTSTRAP_PYTHON': sys.executable,
                           'RISK_JAVA_ARCHIVE': str(archive)}
            result = subprocess.run(['bash', str(script)], env=environment, capture_output=True, text=True, timeout=15)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('Checksum mismatch', result.stdout + result.stderr)
            self.assertFalse((project / '.tools/jdk-21').exists())
            self.assertFalse((project / '.tools/maven').exists())
            self.assertEqual(list((project / '.tools').glob('risk-java-bootstrap-*')), [])


if __name__ == '__main__':
    unittest.main()
