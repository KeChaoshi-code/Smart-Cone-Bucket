"""Privately configure AMap JS API credentials without touching database settings."""
import argparse
from getpass import getpass
import os
from pathlib import Path
import re
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def save_settings(target: Path, key: str, security_code: str) -> None:
    if not all(re.fullmatch(r'[A-Za-z0-9_-]{8,128}', value) for value in (key, security_code)):
        raise ValueError('地图凭证格式无效；未输出输入值')
    if target.is_symlink() or (target.exists() and not target.is_file()):
        raise ValueError('配置目标不是普通文件')
    fields = {'VITE_AMAP_KEY': key, 'AMAP_SECURITY_JSCODE': security_code}
    content = target.read_text(encoding='utf-8') if target.exists() else '# 本机高德地图配置；勿提交或分享。\n'
    rows = []
    for line in content.splitlines():
        name = line.strip().removeprefix('export ').partition('=')[0].strip()
        if name in fields or name in {'VITE_AMAP_SECURITY_JSCODE', 'VITE_AMAP_SECURITY_CODE'}:
            continue
        rows.append(line)
    rows.extend(f'{name}={value}' for name, value in fields.items())
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=target.parent, prefix='.env.amap-tmp-', delete=False) as handle:
            temporary = Path(handle.name)
            os.chmod(temporary, 0o600)
            handle.write('\n'.join(rows) + '\n'); handle.flush(); os.fsync(handle.fileno())
        os.replace(temporary, target)
    finally:
        if temporary is not None: temporary.unlink(missing_ok=True)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args(argv)
    if not sys.stdin.isatty():
        print('请在交互终端运行本工具，凭证必须通过隐藏输入填写。')
        return 1
    try:
        key = getpass('高德 Web端(JS API) Key（隐藏输入）：').strip()
        code = getpass('高德安全密钥 securityJsCode（隐藏输入）：').strip()
        target = ROOT / 'frontend/.env.local'
        save_settings(target, key, code)
    except (Exception, KeyboardInterrupt) as error:
        print(f'地图配置未完成（{type(error).__name__}）；检查文件权限和凭证格式。未输出凭证。')
        return 1
    print('地图配置已保存（0600），数据库配置未更改，未输出凭证。')
    print('请停止并重新运行 bash scripts/dev_frontend.sh，然后刷新浏览器。')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
