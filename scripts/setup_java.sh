#!/usr/bin/env bash
# Project-local, checksum-verified build tools; never changes existing services.
set -euo pipefail
project_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
tools_dir="$project_dir/.tools"
mkdir -p "$tools_dir"
python_bin="${RISK_BOOTSTRAP_PYTHON:-$(command -v python3 || true)}"
if [[ -z "$python_bin" ]]; then
    echo 'Java 工具安装需要 Python 3.11+ 标准库，或通过 JAVA_HOME/MAVEN_HOME 使用已安装的工具。' >&2
    exit 1
fi
if ! "$python_bin" -c 'import sys; raise SystemExit(sys.version_info < (3, 11))'; then
    fallback_python="${RISK_CONDA_ROOT:-/opt/miniforge3}/envs/riskplatform/bin/python"
    if [[ -z "${RISK_BOOTSTRAP_PYTHON:-}" && -x "$fallback_python" ]]; then
        python_bin="$fallback_python"
    fi
fi
if ! "$python_bin" -c 'import sys; raise SystemExit(sys.version_info < (3, 11))'; then
    echo '安装工具需要 Python 3.11+；请激活 riskplatform 或设置 RISK_BOOTSTRAP_PYTHON。' >&2
    exit 1
fi
"$python_bin" -B - "$tools_dir" <<'PY'
import hashlib,os,platform,shutil,sys,tarfile,tempfile,time,urllib.request
from pathlib import Path
root=Path(sys.argv[1]).resolve()
if platform.system()!='Linux' or platform.machine() not in {'x86_64','amd64'}:
    raise SystemExit('Automatic bootstrap currently supports Linux x86_64; configure JAVA_HOME and MAVEN_HOME on other platforms.')
def fetch(url,path):
    for attempt in range(3):
        try:
            request=urllib.request.Request(url,headers={'User-Agent':'RiskPlatform-Java-Bootstrap/1','Accept-Encoding':'identity','Cache-Control':'no-cache'})
            with urllib.request.urlopen(request,timeout=120) as response,path.open('wb') as target:
                if response.status!=200:raise OSError('Incomplete download response')
                length=response.headers.get('Content-Length')
                shutil.copyfileobj(response,target,length=1024*1024)
            if length is not None and path.stat().st_size!=int(length):raise OSError('Truncated download')
            return
        except (OSError,ValueError):
            path.unlink(missing_ok=True)
            if attempt==2:raise SystemExit('Download failed after three attempts; check network access or configure JAVA_HOME/MAVEN_HOME.') from None
            print('Retrying public tool download...',flush=True)
            time.sleep(attempt+1)
def install(name,url,digest,local_archive=None):
    destination=root/name
    if destination.is_dir():
        print(name+' already installed');return
    with tempfile.TemporaryDirectory(prefix='risk-java-bootstrap-',dir=root) as work:
        work=Path(work);archive=work/'download.tar.gz'
        if local_archive:
            source=Path(local_archive)
            if not source.is_file():raise SystemExit('Configured JDK archive does not exist')
            shutil.copyfile(source,archive)
        else:fetch(url,archive)
        with archive.open('rb') as handle:actual=hashlib.file_digest(handle,'sha256').hexdigest()
        if actual.lower()!=digest.lower():raise SystemExit('Checksum mismatch: '+name)
        unpack=work/'unpack';unpack.mkdir()
        with tarfile.open(archive) as bundle:bundle.extractall(unpack,filter='data')
        children=list(unpack.iterdir())
        if len(children)!=1 or not children[0].is_dir():raise SystemExit('Unexpected archive layout: '+name)
        children[0].rename(destination)
    print(name+' installed with verified SHA-256')
if not (root/'jdk-21').is_dir():
    # Official release: https://github.com/corretto/corretto-21/releases/tag/21.0.13.1.2
    version='21.0.13.1.2'
    url=f'https://corretto.aws/downloads/resources/{version}/amazon-corretto-{version}-linux-x64.tar.gz'
    digest='2aaa2a9a43143b20ff0b28c8d0da27407b97dc40b160d9a2f60a26965815e948'
    install('jdk-21',url,digest,os.environ.get('RISK_JAVA_ARCHIVE'))
version='3.9.12'
base=f'https://repo.maven.apache.org/maven2/org/apache/maven/apache-maven/{version}/apache-maven-{version}-bin.tar.gz'
if not (root/'maven').is_dir():
    with urllib.request.urlopen(base+'.sha512',timeout=30) as response:expected=response.read().decode().split()[0]
    with tempfile.TemporaryDirectory(prefix='risk-maven-bootstrap-',dir=root) as work:
        work=Path(work);archive=work/'maven.tar.gz';fetch(base,archive)
        with archive.open('rb') as handle:actual=hashlib.file_digest(handle,'sha512').hexdigest()
        if actual.lower()!=expected.lower():raise SystemExit('Maven checksum mismatch')
        with tarfile.open(archive) as bundle:bundle.extractall(work,filter='data')
        (work/('apache-maven-'+version)).rename(root/'maven')
    print('Maven installed with verified SHA-512')
formatter=root/'google-java-format-1.24.0-all-deps.jar'
formatter_sha256='812f805f58112460edf01bf202a8e61d0fd1f35c0d4fabd54220640776ec57a1'
if not formatter.is_file():
    with tempfile.TemporaryDirectory(prefix='risk-java-format-',dir=root) as work:
        downloaded=Path(work)/'formatter.jar'
        fetch('https://repo.maven.apache.org/maven2/com/google/googlejavaformat/google-java-format/1.24.0/google-java-format-1.24.0-all-deps.jar',downloaded)
        if hashlib.sha256(downloaded.read_bytes()).hexdigest()!=formatter_sha256:raise SystemExit('Formatter checksum mismatch')
        downloaded.rename(formatter)
if hashlib.sha256(formatter.read_bytes()).hexdigest()!=formatter_sha256:raise SystemExit('Installed formatter checksum mismatch')
PY
"$tools_dir/jdk-21/bin/java" -version
JAVA_HOME="$tools_dir/jdk-21" "$tools_dir/maven/bin/mvn" -version
