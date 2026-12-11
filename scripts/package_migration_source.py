"""Make a portable source archive without local credentials or generated files."""

from datetime import datetime
import hashlib
import os
from pathlib import Path, PurePosixPath
import subprocess
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[1]
EXCLUDES = ROOT / 'deploy' / 'migration-rsync-excludes.txt'
OUTPUT = ROOT / 'backups'
DENIED_DIRS = {'node_modules', 'backups', '.git', '.aws', '.agents', '.codex', '.venv', '__pycache__', '.runtime',
               '.tools', 'target', 'dist', '.pytest_cache', '.ruff_cache', '.mypy_cache', 'htmlcov', 'test-results', 'playwright-report'}
DENIED_NAMES = {'.env', 'risk-deploy.env', 'login.json', 'login-response.json', 'web-header.txt',
                'device-credential.json', 'device-header.txt', '.coverage', 'coverage.xml', 'coverage.json', 'junit.xml'}
REQUIRED = {'.env.example', 'environment.backend.yml', 'environment.frontend.yml',
            'environment.database.yml', 'frontend/package-lock.json',
            'frontend/src/assets/login-campus.png', 'deploy/risk-platform-db.service',
            'start.sh', 'stop.sh', 'scripts/manage_project.py',
            'scripts/dev_backend.sh', 'scripts/dev_frontend.sh',
            'docs/README.md', 'docs/QUICKSTART.md', 'docs/TESTING.md', 'tests/fixtures/business-chain.jpg',
            'scripts/verify_live_business_chain.py',
            'scripts/setup_native_database.py', 'scripts/package_migration_source.py'}
REQUIRED |= {'backend-java/pom.xml', 'backend-java/mvnw', 'backend-java/README.md',
             'backend-java/src/main/resources/db/migration/manifest.json',
             'scripts/setup_java.sh', 'scripts/java_backend.sh', 'scripts/java_artifact.py', 'scripts/format_java.sh',
             'scripts/backup_native_database.sh'}


def safe_name(name: str) -> bool:
    parts = PurePosixPath(name).parts
    if not parts or parts[0] != 'risk-incident-platform' or '..' in parts:
        return False
    for part in parts:
        public_examples = {('risk-incident-platform', '.env.example'), ('risk-incident-platform', 'frontend', '.env.example')}
        if part in DENIED_DIRS or part in DENIED_NAMES or part.startswith('.coverage.') or (part.startswith('.env.') and parts not in public_examples):
            return False
        if part.endswith(('.dump', '.backup', '.pem', '.key', '.log', '.pyc', '.pyo')):
            return False
    return True


def main() -> None:
    OUTPUT.mkdir(mode=0o700, exist_ok=True)
    os.chmod(OUTPUT, 0o700)
    fd, raw = tempfile.mkstemp(prefix='risk-source-', suffix='.tar.gz', dir=OUTPUT)
    os.close(fd)
    archive = Path(raw)
    checksum = archive.with_name(archive.name + '.sha256')
    try:
        with tempfile.TemporaryDirectory(prefix='risk-source-stage-') as temporary:
            stage = Path(temporary) / 'risk-incident-platform'
            stage.mkdir()
            subprocess.run(['rsync', '-a', f'--exclude-from={EXCLUDES}', f'{ROOT}/', f'{stage}/'],
                           check=True, stdout=subprocess.DEVNULL)
            if any(path.is_symlink() for path in stage.rglob('*')):
                raise ValueError('Source bundle contains symlinks')
            subprocess.run(['tar', '-C', temporary, '-czf', str(archive), 'risk-incident-platform'],
                           check=True, stdout=subprocess.DEVNULL)
        with tarfile.open(archive, 'r:gz') as bundle:
            members = bundle.getmembers()
            if any(not safe_name(item.name) or not (item.isfile() or item.isdir()) for item in members):
                raise ValueError('Source bundle contains disallowed paths')
            names = {item.name.removeprefix('risk-incident-platform/') for item in members}
            if not REQUIRED <= names:
                raise ValueError('Source bundle is incomplete')
        with archive.open('rb') as handle:
            digest = hashlib.file_digest(handle, 'sha256').hexdigest()
        checksum.write_text(f'{digest}  {archive.name}\n', encoding='utf-8')
        os.chmod(checksum, 0o600)
    except Exception as error:
        kind = type(error).__name__
        archive.unlink(missing_ok=True)
        checksum.unlink(missing_ok=True)
        raise SystemExit(f'Source bundle failed ({kind}); no usable archive was left') from None
    print(f'Source archive ready: {archive} ({archive.stat().st_size} bytes)')
    print(f'SHA-256 file ready: {checksum}')
    print('Database archive, private root .env and frontend/.env.local must be transferred separately.')


if __name__ == '__main__':
    main()
