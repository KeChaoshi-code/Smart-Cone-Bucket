"""Prepare a new local Conda PostgreSQL cluster; never overwrite an existing one.

Run as root after scripts/setup_conda.sh. This does not import or overwrite data.
"""
import os
from pathlib import Path
import pwd
import shlex
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
PG_BIN = Path('/opt/miniforge3/envs/riskdb/bin')
DATA = Path('/var/lib/risk-incident-platform/pgdata')
SERVICE = Path('/etc/systemd/system/risk-platform-db.service')


def settings(path):
    values = {}
    for line in path.read_text().splitlines():
        key, separator, raw = line.strip().removeprefix('export ').partition('=')
        if separator and key and not key.startswith('#'):
            parts = shlex.split(raw, comments=True)
            if len(parts) > 1:
                raise ValueError('Configuration must contain literal settings')
            values[key.strip()] = parts[0] if parts else ''
    return values


def run(args, **kwargs):
    result = subprocess.run(args, capture_output=True, **kwargs)
    if result.returncode:
        raise RuntimeError(f'{Path(args[0]).name} failed; output withheld to protect configuration')
    return result


def main():
    if os.geteuid() != 0:
        raise SystemExit('Run as root to create the database service account and service.')
    if DATA.exists() or SERVICE.exists() or (ROOT / '.env').exists():
        raise SystemExit('Existing native database/service/.env detected; nothing overwritten. Inspect before continuing.')
    if not (PG_BIN / 'initdb').is_file():
        raise SystemExit('Create Conda riskdb first.')
    try:
        pwd.getpwnam('riskdb')
    except KeyError:
        run(['useradd', '--system', '--user-group', '--no-create-home',
             '--home-dir', str(DATA.parent), '--shell', '/usr/sbin/nologin', 'riskdb'])
    account = pwd.getpwnam('riskdb')
    DATA.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chown(DATA.parent, account.pw_uid, account.pw_gid)
    os.chmod(DATA.parent, 0o700)
    print('Initializing PostgreSQL 18 on loopback port 5433...', flush=True)
    run(['runuser', '-u', 'riskdb', '--', str(PG_BIN / 'initdb'),
         '-D', str(DATA), '--encoding=UTF8', '--locale=C.UTF-8',
         '--auth-local=peer', '--auth-host=scram-sha-256'])
    with (DATA / 'postgresql.conf').open('a') as handle:
        handle.write("\n# Native platform development\nlisten_addresses='127.0.0.1'\nport=5433\n"
                     f"unix_socket_directories='{DATA.parent}'\n"
                     "log_statement='none'\nlog_min_error_statement='panic'\n"
                     "log_parameter_max_length_on_error=0\n")
    shutil.copyfile(ROOT / 'deploy/risk-platform-db.service', SERVICE)
    os.chmod(SERVICE, 0o644)
    run(['systemctl', 'daemon-reload'])
    run(['systemctl', 'enable', '--now', SERVICE.name])
    # pg_isready waits are bounded; service startup may precede the first socket.
    import time
    for attempt in range(30):
        check = subprocess.run([str(PG_BIN / 'pg_isready'), '-h', '127.0.0.1', '-p', '5433'], capture_output=True)
        if check.returncode == 0:
            break
        time.sleep(1)
    else:
        raise RuntimeError('Native PostgreSQL did not become ready')
    run([sys.executable, str(ROOT / 'scripts/init_local_env.py')])
    env_path = ROOT / '.env'
    config = settings(env_path)
    password = config['POSTGRES_PASSWORD']
    os.chmod(env_path, 0o600)
    sql = (f"CREATE ROLE risk_user LOGIN PASSWORD '{password}';\n"
           "CREATE DATABASE risk_incident OWNER risk_user;\n"
           "\\connect risk_incident\nCREATE EXTENSION postgis;\n")
    run(['runuser', '-u', 'riskdb', '--', str(PG_BIN / 'psql'),
         '-X', '-v', 'ON_ERROR_STOP=1', '-h', str(DATA.parent), '-p', '5433', '-d', 'postgres'],
        input=sql.encode())
    print('Native PostgreSQL/PostGIS ready; private .env and a new JWT key created.')
    print('Native business tables are still empty; apply Alembic migrations before starting the application.')


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        raise SystemExit(f'Native database setup stopped ({type(error).__name__}); no existing data was deleted.') from None
