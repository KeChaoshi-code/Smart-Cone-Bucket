"""Isolated Java process smoke check. No credentials or production DB are used."""
from pathlib import Path
import json
import os
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def main():
    management, business = free_port(), free_port()
    while management == business:
        business = free_port()
    environment = {**os.environ, 'RISK_UDP_ENABLED': 'false', 'API_DOCS_ENABLED': 'true', 'RISK_MANAGEMENT_PORT': str(management), 'RISK_BUSINESS_PORT': str(business),
                   'RISK_MANAGEMENT_HOST': '127.0.0.1', 'RISK_BUSINESS_HOST': '127.0.0.1',
                   'DATABASE_URL': 'postgresql+psycopg://unused:unused@127.0.0.1:1/unused',
                   'SECRET_KEY': 'isolated-java-smoke-key-no-production-data-0123456789'}
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    response_headers = {}
    def request(port, path, method='GET', data=None):
        packet = None if data is None else json.dumps(data).encode()
        req = urllib.request.Request(f'http://127.0.0.1:{port}{path}', data=packet, method=method,
                                     headers={'Content-Type': 'application/json'})
        try:
            response = opener.open(req, timeout=10 if path == '/ready' else 2)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            response_headers.clear()
            response_headers.update(response.headers.items())
            return response.status, json.load(response)
    with tempfile.NamedTemporaryFile(prefix='risk-java-core-', suffix='.log') as output:
        process = subprocess.Popen([str(ROOT / '.tools/jdk-21/bin/java'), '-Drisk.project-root=' + str(ROOT),
            '-jar', str(ROOT / 'backend-java/target/risk-platform-backend-1.0.0.jar')],
            cwd=ROOT, env=environment, stdin=subprocess.DEVNULL, stdout=output, stderr=output, start_new_session=True)
        try:
            deadline = time.monotonic() + 40
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    output.seek(0)
                    print(output.read().decode()[-5000:])
                    raise RuntimeError('Java process exited before startup')
                try:
                    assert request(management, '/health')[0] == 200
                    assert request(business, '/health')[0] == 200
                    break
                except (OSError, AssertionError):
                    time.sleep(.2)
            else:
                raise RuntimeError('Java startup timeout')
            assert request(management, '/health')[1] == {'status': 'ok', 'service': 'risk-incident-platform'}
            assert request(business, '/health')[1]['service'] == 'risk-incident-business-gateway'
            assert request(management, '/api/v1/users')[0] == 401
            assert response_headers.get('WWW-Authenticate') == 'Bearer'
            assert request(business, '/api/v1/auth/profile')[0] == 401
            assert response_headers.get('WWW-Authenticate') == 'Bearer'
            assert request(management, '/api/v1/auth/login', 'POST', {})[0] == 422
            assert request(business, '/api/v1/auth/login', 'POST', {})[0] == 400
            assert request(business, '/api/v1/auth/refresh', 'POST', {})[0] == 401
            assert '/api/v1/users' in request(management, '/openapi.json')[1]['paths']
            assert '/api/v1/users' not in request(business, '/openapi.json')[1]['paths']
            for port in (management, business):
                assert '/ready' in request(port, '/openapi.json')[1]['paths']
                assert request(port, '/health', 'POST', {})[0] == 405
                assert 'GET' in response_headers.get('Allow', '')
            assert request(management, '/ready')[0] == 503
            print('PASS: isolated Java entrypoints, legacy Web/App validation, Bearer/Allow headers, documented readiness and unavailable database; no production database connection.')
        finally:
            process.terminate()
            try:
                process.wait(timeout=12)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


if __name__ == '__main__':
    main()
