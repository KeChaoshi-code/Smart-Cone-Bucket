import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class EnvironmentGeneratorTests(unittest.TestCase):
    def external_fixture(self):
        directory = tempfile.TemporaryDirectory(prefix="risk-external-env-")
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        (root / "scripts").mkdir()
        shutil.copyfile(ROOT / ".env.example", root / ".env.example")
        script = root / "scripts/init_local_env.py"
        shutil.copyfile(ROOT / "scripts/init_local_env.py", script)
        return root, script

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

    def test_existing_database_receives_independent_private_configuration(self):
        root, script = self.external_fixture()
        url = "postgresql://app_user:private-value%3Aencoded@127.0.0.1:15432/fresh?sslmode=disable"
        result = subprocess.run([sys.executable, str(script), "--external-database"], input=url + "\n", capture_output=True, text=True)
        self.assertEqual(result.returncode, 0)
        values = dict(line.split("=", 1) for line in (root / ".env").read_text().splitlines() if line and not line.startswith("#"))
        self.assertEqual(values["DATABASE_URL"], url)
        self.assertEqual(values["POSTGRES_PASSWORD"], "")
        self.assertEqual(len(values["SECRET_KEY"]), 64)
        self.assertNotIn("private-value", result.stdout + result.stderr)
        self.assertNotIn(values["SECRET_KEY"], result.stdout + result.stderr)
        self.assertEqual((root / ".env").stat().st_mode & 0o777, 0o600)

    def test_invalid_external_url_cannot_create_config_or_echo_credentials(self):
        for url in ["https://app:private-value@localhost/db", "postgresql://app:private-value@localhost/db#fragment", "postgresql://app:private-value@localhost:99999/db", "postgresql://app:private-value%xx@localhost/db"]:
            with self.subTest(url_type=url.split(":", 1)[0]):
                root, script = self.external_fixture()
                result = subprocess.run([sys.executable, str(script), "--external-database"], input=url + "\n", capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse((root / ".env").exists())
                self.assertNotIn("private-value", result.stdout + result.stderr)

    def test_external_config_generation_never_replaces_existing_settings(self):
        root, script = self.external_fixture()
        (root / ".env").write_text("existing-private-configuration\n")
        result = subprocess.run([sys.executable, str(script), "--external-database"], input="postgresql://app:private-value@localhost/new\n", capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((root / ".env").read_text(), "existing-private-configuration\n")


if __name__ == "__main__":
    unittest.main()
