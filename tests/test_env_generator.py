import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class EnvironmentGeneratorTests(unittest.TestCase):
    def test_exclusive_secret_generation(self):
        with tempfile.TemporaryDirectory(prefix="risk-phase2-env-") as tmp:
            root = Path(tmp)
            (root / "scripts").mkdir()
            shutil.copyfile(ROOT / ".env.example", root / ".env.example")
            script = root / "scripts/init_local_env.py"
            shutil.copyfile(ROOT / "scripts/init_local_env.py", script)
            first = subprocess.run([sys.executable, str(script)], capture_output=True, text=True)
            self.assertEqual(first.returncode, 0)
            env = root / ".env"
            content = env.read_text()
            values = dict(line.split("=", 1) for line in content.splitlines() if line and not line.startswith("#"))
            password = values["POSTGRES_PASSWORD"]
            self.assertEqual(len(password), 64)
            self.assertIn(password, values["DATABASE_URL"])
            self.assertIn("@127.0.0.1:5433/risk_incident", values["DATABASE_URL"])
            self.assertIn("//risk_user:", values["DATABASE_URL"])
            self.assertNotIn(password, first.stdout + first.stderr)
            self.assertEqual(len(values["SECRET_KEY"]), 64)
            self.assertNotEqual(values["SECRET_KEY"], password)
            self.assertNotIn(values["SECRET_KEY"], first.stdout + first.stderr)
            self.assertEqual(os.stat(env).st_mode & 0o777, 0o600)
            second = subprocess.run([sys.executable, str(script)], capture_output=True, text=True)
            self.assertNotEqual(second.returncode, 0)
            self.assertEqual(env.read_text(), content)


if __name__ == "__main__":
    unittest.main()
