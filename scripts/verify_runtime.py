"""Read-only native HTTP/proxy/WebSocket checks, without accounts or secrets.

Start the existing backend and frontend first, then run in Conda riskplatform.
This does not replace authenticated movement or browser acceptance.
"""

import argparse
import json
import re
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


class ProbeError(Exception):
    pass


def local_origin(value):
    try:
        url = urlsplit(value)
        if (url.scheme not in {"http", "https"} or url.hostname not in {"127.0.0.1", "localhost", "::1"}
                or url.username or url.password or url.query or url.fragment or url.path not in {"", "/"}):
            raise ValueError()
        if url.port is not None and not 1 <= url.port <= 65535:
            raise ValueError()
    except ValueError:
        raise argparse.ArgumentTypeError("只接受不含凭证的本机 HTTP(S) 地址") from None
    return value.rstrip("/")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        # A different service on the chosen port must not redirect this probe
        # to external hosts or credential-bearing URLs.
        return None


def realtime_url(origin):
    url = urlsplit(local_origin(origin))
    return ("wss" if url.scheme == "https" else "ws") + "://" + url.netloc + "/ws/realtime"


def read(origin, path):
    opener = build_opener(ProxyHandler({}), NoRedirect())
    request = Request(origin + path, headers={"Accept": "application/json, text/html", "Cache-Control": "no-cache"})
    try:
        with opener.open(request, timeout=10) as response:
            body = response.read(262145)
            content_type = response.headers.get_content_type()
            status = response.status
    except HTTPError as error:
        status, content_type, body = error.code, error.headers.get_content_type(), error.read(262145)
        error.close()
    if len(body) > 262144:
        raise ProbeError("响应过大；请检查端口上运行的服务")
    return status, content_type, body


def document(origin, path):
    status, content_type, body = read(origin, path)
    if status != 200 or content_type != "application/json":
        raise ProbeError(f"{path} 未返回 JSON / HTTP 200（HTTP {status}）")
    try:
        value = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        raise ProbeError(f"{path} JSON 格式无效") from None
    if not isinstance(value, dict):
        raise ProbeError(f"{path} JSON 对象格式无效")
    return value


def check_health(origin):
    if document(origin, "/health") != {"status": "ok", "service": "risk-incident-platform"}:
        raise ProbeError("/health 服务身份不匹配；请检查占用端口的进程")


def check_page(origin, path):
    status, content_type, body = read(origin, path)
    try:
        html = body.decode("utf-8")
    except UnicodeDecodeError:
        raise ProbeError("前端页面不是有效 UTF-8") from None
    if (status != 200 or content_type != "text/html" or "智警领航" not in html
            or not re.search(r'id=[\"\']app[\"\']', html)):
        raise ProbeError("前端页面不是本项目；请检查所选前端端口的占用进程")


def check_websocket(frontend):
    from websockets.exceptions import ConnectionClosed
    from websockets.sync.client import connect
    ws_url = realtime_url(frontend)
    with connect(ws_url, origin=frontend, open_timeout=10, close_timeout=2, proxy=None) as websocket:
        # Invalid test text is not an account/device credential and is never
        # placed in the URL or persisted. Expect the real authentication gate.
        websocket.send(json.dumps({"type": "authenticate", "token": "invalid-runtime-probe"}))
        try:
            websocket.recv(timeout=10)
        except ConnectionClosed as error:
            if error.rcvd is not None and error.rcvd.code == 4401:
                return
            raise ProbeError("WebSocket 拒绝码不符合认证协议；检查 Origin 与代理") from None
        raise ProbeError("WebSocket 接受了无效凭证")


def main(argv=None):
    parser = argparse.ArgumentParser(description="检查本机前六阶段服务入口；不创建账号或演示数据")
    parser.add_argument("--backend-url", type=local_origin, default="http://127.0.0.1:8000")
    parser.add_argument("--frontend-url", type=local_origin, default="http://127.0.0.1:8080")
    args = parser.parse_args(argv)
    try:
        check_health(args.backend_url)
        print("PASS: 后端 /health HTTP 200，服务身份正确")
        check_page(args.frontend_url, "/")
        check_page(args.frontend_url, "/map")
        print("PASS: 前端首页和深层页面返回本项目 UTF-8 HTML")
        check_health(args.frontend_url)
        setup = document(args.frontend_url, "/api/v1/auth/setup")
        if (type(setup.get("initialization_required")) is not bool or type(setup.get("setup_available")) is not bool
                or setup.get("password_min_length") != 5):
            raise ProbeError("账号初始化接口版本不匹配；请重启后端")
        status, content_type, body = read(args.frontend_url, "/api/v1/devices")
        if status != 401:
            raise ProbeError("设备读取接口没有按预期拒绝未登录请求")
        print("PASS: 前端 /health、账号 API 代理和未登录权限检查")
        check_websocket(args.frontend_url)
        print("PASS: 前端 WebSocket 升级、Origin 和无效凭证拒绝（4401）")
        print("运行入口检查通过；仍需认证模拟闭环与浏览器交互验收。")
        return 0
    except ProbeError as error:
        print("NOT PASS:", str(error))
    except Exception as error:
        # Do not print HTTP bodies, URL reprs, cookies or exception values.
        print(f"NOT PASS ({type(error).__name__})：检查本机服务、端口、依赖和代理；未输出凭证。")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
