"""Private, content-addressed Java releases; building never replaces a running release."""
import hashlib
import os
from pathlib import Path
import re
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
RELEASE_NAME = re.compile(r'[0-9a-f]{64}\.jar')


class ArtifactError(Exception):
    pass


class JavaArtifacts:
    def __init__(self, root=ROOT):
        self.root = Path(root).resolve()
        self.build = self.root / 'backend-java/target/risk-platform-backend-1.0.0.jar'
        self.runtime = self.root / '.runtime'
        self.releases = self.runtime / 'java-releases'
        self.selection = self.runtime / 'java-release'

    def private_directories(self):
        for directory in (self.runtime, self.releases):
            if directory.is_symlink():
                raise ArtifactError('Java 发布目录必须是项目内的普通目录。')
            directory.mkdir(mode=0o700, exist_ok=True)
            directory.chmod(0o700)

    def is_release(self, path):
        path = Path(path)
        return (path.parent == self.releases and RELEASE_NAME.fullmatch(path.name) is not None
                and not self.runtime.is_symlink() and not self.releases.is_symlink()
                and not path.is_symlink() and path.is_file())

    @staticmethod
    def digest(path):
        fingerprint = hashlib.sha256()
        with path.open('rb') as handle:
            while chunk := handle.read(1024 * 1024):
                fingerprint.update(chunk)
        return fingerprint.hexdigest()

    def validate(self, path):
        path = Path(path)
        if not self.is_release(path) or self.digest(path) != path.stem:
            raise ArtifactError('Java 发布文件路径或 SHA-256 校验无效；未修改运行中的服务。')
        return path

    def stage(self, source=None):
        source = Path(source) if source is not None else self.build
        if self.is_release(source):
            return self.validate(source)
        if source != self.build or source.is_symlink() or not source.is_file():
            raise ArtifactError('Java 构建产物缺失或路径无效，请先执行 bash scripts/java_backend.sh build。')
        self.private_directories()
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(prefix='.stage-', dir=self.releases, delete=False) as output:
                temporary = Path(output.name)
                fingerprint = hashlib.sha256()
                with source.open('rb') as handle:
                    while chunk := handle.read(1024 * 1024):
                        output.write(chunk)
                        fingerprint.update(chunk)
                output.flush()
                os.fchmod(output.fileno(), 0o400)
                os.fsync(output.fileno())
            destination = self.releases / (fingerprint.hexdigest() + '.jar')
            try:
                # No replace: an existing running artifact is never opened for writing.
                os.link(temporary, destination)
            except FileExistsError:
                self.validate(destination)
            return destination
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def selected(self):
        if not self.selection.exists() and not self.selection.is_symlink():
            return self.stage()
        if self.selection.is_symlink() or self.selection.stat().st_size > 80:
            raise ArtifactError('Java 发布选择文件无效。')
        name = self.selection.read_text(encoding='ascii').strip()
        if RELEASE_NAME.fullmatch(name) is None:
            raise ArtifactError('Java 发布选择文件无效。')
        return self.validate(self.releases / name)

    def remember(self, path):
        path = self.validate(path)
        self.private_directories()
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='ascii', prefix='.java-release-', dir=self.runtime, delete=False) as output:
                temporary = Path(output.name)
                output.write(path.name + '\n')
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, self.selection)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def check_build_safety(self, proc=Path('/proc')):
        for entry in proc.iterdir():
            if not entry.name.isdigit():
                continue
            try:
                args = [os.fsdecode(arg) for arg in (entry / 'cmdline').read_bytes().split(b'\0') if arg]
                if not args or Path(args[0]).name != 'java' or '-jar' not in args:
                    continue
                artifact = Path(args[args.index('-jar') + 1])
                cwd = (entry / 'cwd').resolve(strict=True)
                if not artifact.is_absolute():
                    artifact = cwd / artifact
                if artifact.resolve() == self.build.resolve():
                    raise ArtifactError('构建目录中的 JAR 仍被 Java 使用。请先运行 ./start.sh restart-backend，将服务移至独立发布文件后再构建；测试 JVM 请先结束。')
            except (OSError, ValueError, IndexError):
                continue


def main():
    store = JavaArtifacts()
    try:
        if sys.argv[1:] == ['stage']:
            print(store.stage())
        elif sys.argv[1:] == ['select']:
            print(store.selected())
        elif len(sys.argv) == 3 and sys.argv[1] == 'validate':
            print(store.validate(sys.argv[2]))
        elif sys.argv[1:] == ['build-check']:
            store.check_build_safety()
        else:
            raise ArtifactError('用法：java_artifact.py {stage|select|validate PATH|build-check}')
    except (ArtifactError, OSError, UnicodeError) as error:
        print(str(error) if isinstance(error, ArtifactError) else '无法读取或保存 Java 发布文件。', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
