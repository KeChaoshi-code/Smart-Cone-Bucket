"""Native Linux lifecycle shared by start.sh / stop.sh; no port-based killing."""
import argparse
from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from urllib.request import ProxyHandler, build_opener

from verify_runtime import NoRedirect, check_health, check_page, local_origin
from java_artifact import ArtifactError, JavaArtifacts

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / 'frontend'
RUNTIME = ROOT / '.runtime'
DATABASE_SERVICE = 'risk-platform-db.service'
JAVA_ARTIFACTS = JavaArtifacts(ROOT)


class LifecycleError(Exception):
    pass


@dataclass(frozen=True)
class Process:
    pid: int
    ppid: int
    started: str
    state: str
    cwd: Path
    args: tuple[str, ...]


def read_process(pid):
    try:
        proc = Path('/proc') / str(pid)
        fields = (proc / 'stat').read_text().rsplit(')', 1)[1].split()
        return Process(int(pid), int(fields[1]), fields[19], fields[0],
                       (proc / 'cwd').resolve(strict=True),
                       tuple(os.fsdecode(value) for value in (proc / 'cmdline').read_bytes().split(b'\0') if value))
    except (OSError, ValueError, IndexError):
        return None


def processes():
    return {p.pid: p for entry in Path('/proc').iterdir()
            if entry.name.isdigit() and (p := read_process(entry.name)) is not None}


def matches_role(process, role):
    args = process.args
    if not args or process.state == 'Z':
        return False
    if role == 'backend':
        return backend_kind(process) is not None
    if process.cwd != FRONTEND:
        return False
    vite = any(Path(arg).name in {'vite', 'vite.js'} and 'node_modules' in Path(arg).parts for arg in args)
    npm = (args[0] == 'npm run dev' or args[0].startswith('npm run dev ')) or ('run' in args and 'dev' in args and any('npm' in Path(arg).name for arg in args[:2]))
    return vite or npm


def backend_kind(process):
    if process.cwd != ROOT or not process.args or process.state == 'Z':
        return None
    args = process.args
    if 'app.main:app' in args and any(Path(arg).name == 'uvicorn' for arg in args):
        return 'python'
    if Path(args[0]).name != 'java' or '-jar' not in args:
        return None
    index = args.index('-jar')
    if '-Drisk.lifecycle=true' not in args[:index]:
        return None
    if index + 1 >= len(args) or any(arg in args for arg in ('--database-check', '--migrate', '--version', '--alarm-sweep', '--init-admin')):
        return None
    artifact = Path(args[index + 1])
    if not artifact.is_absolute():
        artifact = process.cwd / artifact
    if artifact.resolve() == JAVA_ARTIFACTS.build.resolve() or JAVA_ARTIFACTS.is_release(artifact):
        return 'java'
    return None


def roots(role, snapshot):
    matches = {pid: p for pid, p in snapshot.items() if matches_role(p, role)}
    result = []
    for process in matches.values():
        parent = process.ppid
        seen = set()
        while parent in snapshot and parent not in seen and parent not in matches:
            seen.add(parent)
            parent = snapshot[parent].ppid
        if parent not in matches:
            result.append(process)
    return result


def descendants(parents, snapshot):
    result = {p.pid: p for p in parents}
    while True:
        children = {pid: p for pid, p in snapshot.items() if p.ppid in result and pid not in result}
        if not children:
            return list(result.values())
        result.update(children)


def alive(process):
    current = read_process(process.pid)
    return current is not None and current.started == process.started and current.state != 'Z'


def send_signal(process, sig):
    if alive(process):
        try:
            os.kill(process.pid, sig)
        except ProcessLookupError:
            pass


def wait_stopped(targets, seconds):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not any(alive(p) for p in targets):
            return True
        time.sleep(.1)
    return not any(alive(p) for p in targets)


def terminate(parents):
    targets = descendants(parents, processes())
    for process in parents:
        send_signal(process, signal.SIGTERM)
    if not wait_stopped(targets, 15):
        for process in targets:
            send_signal(process, signal.SIGTERM)
        if not wait_stopped(targets, 5):
            for process in targets:
                send_signal(process, signal.SIGKILL)
            if not wait_stopped(targets, 3):
                raise LifecycleError('仍有项目进程未退出，请检查当前账号的进程管理权限。')


def port_free(port):
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(('0.0.0.0', port))
            return True
        except OSError:
            return False


def private_file(path, flags):
    fd = os.open(path, flags | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    os.fchmod(fd, 0o600)
    return fd


@contextmanager
def operation_lock():
    if RUNTIME.is_symlink():
        raise LifecycleError('.runtime 必须是项目内的普通目录。')
    RUNTIME.mkdir(mode=0o700, exist_ok=True)
    RUNTIME.chmod(0o700)
    fd = private_file(RUNTIME / 'lifecycle.lock', os.O_RDWR)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise LifecycleError('另一个启动或关闭操作正在执行，请稍后重试。') from None
        yield
    finally:
        os.close(fd)


def service_active():
    return subprocess.run(['systemctl', 'is-active', '--quiet', DATABASE_SERVICE],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


def database_service(action):
    command = ['systemctl', '--no-ask-password', action, DATABASE_SERVICE]
    if os.geteuid() != 0:
        command = ['sudo', '-n', *command]
    result = subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=65)
    if result.returncode:
        raise LifecycleError(f'无法{action}数据库服务；请在有权限的终端执行 systemctl {action} {DATABASE_SERVICE}。')


def backend_environment(backend, java_release=None):
    environment = {**os.environ, 'RISK_BACKEND': backend, 'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONUNBUFFERED': '1'}
    for name in ('DATABASE_URL', 'SECRET_KEY', 'TEST_DATABASE_URL', 'RISK_JAVA_RELEASE'):
        environment.pop(name, None)
    if java_release is not None:
        environment['RISK_JAVA_RELEASE'] = str(java_release)
    return environment


def preferred_backend():
    value = os.environ.get('RISK_BACKEND')
    preference = RUNTIME / 'backend-choice'
    if value is None and preference.exists():
        if preference.is_symlink() or preference.stat().st_size > 32:
            raise LifecycleError('后端选择文件无效，请检查 .runtime/backend-choice。')
        value = preference.read_text(encoding='ascii').strip()
    value = value or 'java'
    if value not in {'java', 'python'}:
        raise LifecycleError('后端类型必须是 java 或 python。')
    return value


def remember_backend(backend):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='ascii', prefix='.backend-choice-', dir=RUNTIME, delete=False) as handle:
            temporary = Path(handle.name)
            os.fchmod(handle.fileno(), 0o600)
            handle.write(backend + '\n')
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, RUNTIME / 'backend-choice')
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def check_database(backend='python', java_release=None):
    if backend == 'java':
        result = subprocess.run(['bash', str(ROOT / 'scripts/java_backend.sh'), 'check'], cwd=ROOT,
                                env=backend_environment(backend, java_release), timeout=75, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if result.returncode:
            raise LifecycleError('Java 数据库检查未通过。请运行 bash scripts/java_backend.sh check 查看结构检查结果；首次迁移使用 migrate 子命令。')
        return
    legacy_python = Path(os.environ.get('RISK_CONDA_ROOT', '/opt/miniforge3')) / 'envs/riskplatform/bin/python'
    if Path(sys.executable).resolve() != legacy_python.resolve():
        result = subprocess.run([str(legacy_python), '-B', str(Path(__file__).resolve()), 'check-legacy-database'],
                                cwd=ROOT, env=backend_environment(backend), timeout=30,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if result.returncode:
            raise LifecycleError('原 Python 后端数据库检查失败，请检查 Conda 环境、私有配置与 Alembic 迁移版本。')
        return
    sys.path.insert(0, str(ROOT / 'backend'))
    # Match dev_backend.sh: configuration comes from this project's private .env.
    for name in ('DATABASE_URL', 'SECRET_KEY', 'TEST_DATABASE_URL'):
        os.environ.pop(name, None)
    from app.core.config import get_database_url
    from app.core.security import signing_key
    from alembic.config import Config
    from alembic.runtime.migration import MigrationContext
    from alembic.script import ScriptDirectory
    from sqlalchemy import create_engine, text
    url = get_database_url()
    if (url.host, url.port, url.database, url.username) != ('127.0.0.1', 5433, 'risk_incident', 'risk_user'):
        raise LifecycleError('请将项目 .env 配置为当前原生开发数据库；未修改数据库配置。')
    signing_key()
    engine = create_engine(url, connect_args={'connect_timeout': 5}, hide_parameters=True)
    try:
        with engine.connect() as connection:
            connection.execute(text('SELECT 1'))
            config = Config(str(ROOT / 'backend' / 'alembic.ini'))
            config.set_main_option('script_location', str(ROOT / 'backend' / 'alembic'))
            expected = set(ScriptDirectory.from_config(config).get_heads())
            if set(MigrationContext.configure(connection).get_current_heads()) != expected:
                raise LifecycleError('数据库结构尚未更新，请先在 riskplatform 环境执行 alembic -c backend/alembic.ini upgrade head。')
    finally:
        engine.dispose()


def check_component(role):
    if role == 'frontend':
        check_page('http://127.0.0.1:8080', '/')
        check_health('http://127.0.0.1:8080')
    else:
        check_health('http://127.0.0.1:8000')
        opener = build_opener(ProxyHandler({}), NoRedirect())
        with opener.open('http://127.0.0.1:8082/health', timeout=2) as response:
            if json.loads(response.read(4096)).get('service') != 'risk-incident-business-gateway':
                raise LifecycleError('8082服务身份不匹配。')
        if any(backend_kind(process) == 'java' for process in roots('backend', processes())):
            for port in (8000, 8082):
                with opener.open(f'http://127.0.0.1:{port}/ready', timeout=7) as response:
                    if json.loads(response.read(4096)).get('status') != 'ready':
                        raise LifecycleError('Java 后端尚未完成数据库和全部监听端口的就绪检查。')


def wait_ready(role, process=None):
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if process is not None and not alive(process):
            break
        try:
            check_component(role)
            return
        except Exception:
            time.sleep(.3)
    raise LifecycleError(f'{role}未就绪，请查看 .runtime/{role}.log；已有服务异常时可先运行 stop.sh 再启动。')


def start_component(role, created, backend='python', java_release=None):
    existing = roots(role, processes())
    if existing:
        if role == 'backend' and any(backend_kind(process) != backend for process in existing):
            raise LifecycleError(f'当前后端与目标 {backend} 不同；请使用 start.sh switch-backend --to {backend} 执行检查、切换及失败回退。')
        wait_ready(role)
        print(f'{role} 已运行，复用现有服务。', flush=True)
        return
    ports = (8000, 8082) if role == 'backend' else (8080,)
    if any(not port_free(port) for port in ports):
        raise LifecycleError(f'{role}所需端口 {ports} 已被其他进程占用；未终止占用进程。')
    fd = private_file(RUNTIME / f'{role}.log', os.O_WRONLY | os.O_APPEND)
    try:
        child = subprocess.Popen(['bash', str(ROOT / 'scripts' / f'dev_{role}.sh')], cwd=ROOT,
                                 stdin=subprocess.DEVNULL, stdout=fd, stderr=fd, start_new_session=True,
                                 env=backend_environment(backend, java_release))
    finally:
        os.close(fd)
    process = read_process(child.pid)
    if process is None:
        raise LifecycleError(f'{role}启动失败，请查看 .runtime/{role}.log。')
    created.append(process)
    wait_ready(role, process)
    print(f'{role} 启动完成。', flush=True)


def browser_command(url):
    configured = os.environ.get('BROWSER', '')
    if configured:
        command = shlex.split(configured)
        if command:
            return [part.replace('%s', url) for part in command] if any('%s' in part for part in command) else [*command, url]
    code = shutil.which('code')
    if code and os.environ.get('VSCODE_IPC_HOOK_CLI'):
        helper = Path(code).resolve().parent.parent / 'helpers' / 'browser.sh'
        if helper.is_file():
            return [str(helper), url]
    if (os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY')) and shutil.which('xdg-open'):
        return ['xdg-open', url]
    return None


def open_browser(url):
    command = browser_command(url)
    if command:
        try:
            child = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, start_new_session=True)
            try:
                if child.wait(timeout=5) != 0:
                    raise OSError()
            except subprocess.TimeoutExpired:
                pass
            print('已请求浏览器打开网页。', flush=True)
            return
        except (OSError, ValueError):
            pass
    print('当前终端无法自动打开浏览器；可访问服务器IP:8080，或使用SSH转发后的本机地址。', flush=True)


def check_backend_tools(backend, java_release=None):
    if backend == 'java':
        java = Path(os.environ.get('JAVA_HOME', str(ROOT / '.tools/jdk-21'))) / 'bin/java'
        artifact = Path(java_release) if java_release is not None else JAVA_ARTIFACTS.build
        if not java.is_file() or not os.access(java, os.X_OK) or not artifact.is_file():
            raise LifecycleError('Java 工具或 JAR 缺失，请先执行 bash scripts/setup_java.sh 和 bash scripts/java_backend.sh build。')
    else:
        conda = Path(os.environ.get('RISK_CONDA_ROOT', '/opt/miniforge3'))
        for relative in ('etc/profile.d/conda.sh', 'envs/riskplatform/bin/python'):
            if not (conda / relative).is_file():
                raise LifecycleError('Python 回退环境缺失，请按 README 准备 riskplatform Conda 环境。')


def start(args):
    conda = Path(os.environ.get('RISK_CONDA_ROOT', '/opt/miniforge3'))
    java_release = JAVA_ARTIFACTS.selected() if args.backend == 'java' else None
    check_backend_tools(args.backend, java_release)
    for relative in ('etc/profile.d/conda.sh', 'envs/riskweb/bin/node'):
        if not (conda / relative).is_file():
            raise LifecycleError('Conda开发环境不完整，请先按 README 完成环境安装。')
    if not (FRONTEND / 'node_modules' / 'vite').is_dir():
        raise LifecycleError('前端依赖未安装，请在 riskweb 环境的 frontend 目录执行 npm ci。')
    if not (ROOT / '.env').is_file():
        raise LifecycleError('缺少项目 .env，请先按 README 完成首次配置。')
    if not service_active():
        print('正在启动项目数据库……', flush=True)
        database_service('start')
    check_database(args.backend, java_release)
    print('数据库连接正常。', flush=True)
    created = []
    try:
        start_component('backend', created, args.backend, java_release)
        start_component('frontend', created)
        if java_release is not None:
            # If an existing Java process was reused, remember its actual artifact.
            running = roots('backend', processes())
            JAVA_ARTIFACTS.remember(java_release_for(running[0]))
        remember_backend(args.backend)
    except BaseException:
        if created:
            terminate(created)
        raise
    print(f'项目已就绪（本机）：{args.url}/\n其他电脑访问：http://<服务器IP>:8080/\n服务器Web端口：8080；App/设备端口：8082。\n运行日志：{RUNTIME}', flush=True)
    if not args.no_browser:
        open_browser(args.url + '/')


def java_release_for(process):
    artifact = Path(process.args[process.args.index('-jar') + 1])
    if not artifact.is_absolute():
        artifact = process.cwd / artifact
    return JAVA_ARTIFACTS.stage(artifact)


def switch_backend(args):
    replace_backend(args.to)


def restart_backend(_args):
    replace_backend(None, restart=True)


def replace_backend(target, restart=False):
    existing = roots('backend', processes())
    if len(existing) != 1:
        raise LifecycleError('切换要求恰好一个属于本项目的后端进程；未修改运行中的服务。')
    previous = backend_kind(existing[0])
    target = target or previous
    if previous == target and not restart:
        wait_ready('backend')
        print(f'{target} 后端已经运行，无需切换；发布新版本使用 restart-backend。', flush=True)
        return
    previous_release = java_release_for(existing[0]) if previous == 'java' else None
    target_release = JAVA_ARTIFACTS.stage() if target == 'java' else None
    check_backend_tools(previous, previous_release)
    check_backend_tools(target, target_release)
    check_database(target, target_release)
    print(f'目标 {target} 已通过依赖、发布文件和数据库检查，开始更新；Web 与数据库保持运行。', flush=True)
    terminate(existing)
    created = []
    try:
        start_component('backend', created, target, target_release)
        if target_release is not None:
            JAVA_ARTIFACTS.remember(target_release)
        remember_backend(target)
    except BaseException:
        if created:
            terminate(created)
        print(f'目标后端启动失败，正在恢复 {previous} 后端。', file=sys.stderr, flush=True)
        try:
            rollback = []
            start_component('backend', rollback, previous, previous_release)
            if previous_release is not None:
                JAVA_ARTIFACTS.remember(previous_release)
            remember_backend(previous)
        except Exception:
            if rollback:
                terminate(rollback)
            raise LifecycleError(f'自动恢复未成功，请检查 .runtime/backend.log，并执行 start.sh start --backend {previous} --no-browser。') from None
        raise LifecycleError(f'切换失败，原 {previous} 后端已恢复；数据库未回退或清空。') from None
    print(f'已更新为 {target} 后端，双入口健康检查通过。', flush=True)


def status(_args):
    for role in ('backend', 'frontend'):
        found = roots(role, processes())
        if not found:
            print(f'{role}: 未运行')
        for process in found:
            kind = backend_kind(process) if role == 'backend' else 'vite'
            release = ''
            if kind == 'java':
                artifact = Path(process.args[process.args.index('-jar') + 1])
                if JAVA_ARTIFACTS.is_release(artifact):
                    release = f'，发布 {artifact.stem[:12]}'
            print(f'{role}: {kind}，PID {process.pid}{release}')


def stop(args):
    for role in ('frontend', 'backend'):
        found = roots(role, processes())
        if found:
            terminate(found)
            print(f'{role} 已停止。', flush=True)
        else:
            print(f'{role} 未运行。', flush=True)
    if roots('backend', processes()) or roots('frontend', processes()):
        raise LifecycleError('仍有项目服务运行，数据库未停止。')
    if args.keep_db:
        print('数据库保持运行。', flush=True)
    elif service_active():
        database_service('stop')
        print('项目数据库已停止，数据保留。', flush=True)
    else:
        print('项目数据库未运行。', flush=True)
    print('项目已关闭。', flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description='智警领航项目一键启停与 Java / Python 后端切换（Linux）')
    commands = parser.add_subparsers(dest='action', required=True)
    launch = commands.add_parser('start', help='后台启动数据库、后端、Web并打开网页')
    launch.add_argument('--no-browser', action='store_true', help='仅启动，不打开浏览器')
    launch.add_argument('--backend', choices=('java', 'python'), help='选择后端；默认 Java，后续记住最近成功启动或回退的类型')
    launch.add_argument('--url', type=local_origin, default=os.environ.get('RISK_WEB_URL', 'http://127.0.0.1:8080'), help='本机浏览器地址，可指定SSH转发的8081端口')
    shutdown = commands.add_parser('stop', help='关闭项目服务及数据库')
    shutdown.add_argument('--keep-db', action='store_true', help='保留数据库运行，仅关闭前后端')
    switching = commands.add_parser('switch-backend', help='仅切换后端，失败时自动恢复原后端')
    switching.add_argument('--to', choices=('java', 'python'), required=True)
    commands.add_parser('restart-backend', help='发布当前构建并仅重启后端，失败时恢复原发布文件')
    commands.add_parser('status', help='只读显示本项目运行进程')
    commands.add_parser('check-legacy-database', help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        if args.action == 'start':
            args.backend = args.backend or preferred_backend()
        if args.action == 'check-legacy-database':
            check_database('python')
        elif args.action == 'status':
            status(args)
        else:
            with operation_lock():
                {'start': start, 'stop': stop, 'switch-backend': switch_backend, 'restart-backend': restart_backend}[args.action](args)
        return 0
    except KeyboardInterrupt:
        print('操作已中断。', file=sys.stderr)
        return 130
    except Exception as error:
        # Driver/OS errors can contain private configuration; never render them.
        print(str(error) if isinstance(error, (LifecycleError, ArtifactError)) else f'操作失败（{type(error).__name__}）；请检查私有配置、服务权限和运行日志。', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
