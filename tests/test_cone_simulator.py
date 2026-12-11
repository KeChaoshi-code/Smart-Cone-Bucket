"""Local trail and safe transport tests; these do not claim a live simulation PASS."""
from contextlib import redirect_stdout
import errno
import io
from pathlib import Path
import socket
import ssl
import sys
import unittest
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError, URLError
from urllib.request import Request
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'backend'))
from simulate_cones import distance,offset,trail_lengths,trail_point
import simulate_cones as simulator
import verify_runtime as probe


class LocalFollowerTests(unittest.TestCase):
    def test_follower_uses_visited_history_at_metric_spacing(self):
        origin=(116.4,39.9)
        points=[offset(origin,index,0) for index in range(11)]
        lengths=trail_lengths(points)
        follower=trail_point(points,lengths,lengths[-1]-1.5)
        self.assertAlmostEqual(distance(follower,points[-1]),1.5,places=3)
        self.assertEqual(trail_point(points,lengths,-1),points[0])

    def test_turn_history_is_followed_in_order_without_target_array(self):
        origin=(116.4,39.9)
        points=[origin,offset(origin,10,0),offset(origin,10,10)]
        lengths=trail_lengths(points)
        before_turn=trail_point(points,lengths,5)
        after_turn=trail_point(points,lengths,15)
        self.assertAlmostEqual(before_turn[1],origin[1])
        self.assertGreater(after_turn[1],origin[1])
        self.assertAlmostEqual(after_turn[0],points[-1][0],places=6)

    def test_stationary_history_does_not_create_invalid_interpolation(self):
        points=[(116.4,39.9),(116.4,39.9),(116.401,39.9)]
        lengths=trail_lengths(points)
        self.assertEqual(trail_point(points,lengths,0),points[0])
        self.assertTrue(all(isinstance(value,float) for value in trail_point(points,lengths,1)))


class SimulatorTransportTests(unittest.TestCase):
    def test_refused_health_aborts_before_credentials_database_or_demo_writes(self):
        output=io.StringIO()
        error=URLError(ConnectionRefusedError(errno.ECONNREFUSED,'fixture-private'))
        with patch.object(simulator.sys,'prefix','/envs/riskplatform'), \
             patch.object(simulator,'check_health',side_effect=error), \
             patch.object(simulator,'login_admin') as login, \
             patch('app.db.session.get_engine') as engine, \
             patch.object(simulator,'Demo') as demo, \
             redirect_stdout(output):
            with self.assertRaises(SystemExit) as caught:
                simulator.main(['--prepare','--verify'])
        login.assert_not_called(); engine.assert_not_called(); demo.assert_not_called()
        message=str(caught.exception)
        self.assertIn('后端健康检查',message)
        self.assertIn('连接被拒绝',message)
        self.assertIn('尚未发送演示写入请求',message)
        self.assertNotIn('fixture-private',message+output.getvalue())

    def test_wrong_service_aborts_before_requesting_password(self):
        with patch.object(simulator.sys,'prefix','/envs/riskplatform'), \
             patch.object(probe,'read',return_value=(200,'application/json',b'{"status":"ok","service":"other-app"}')), \
             patch.object(simulator,'login_admin') as login:
            with self.assertRaises(SystemExit) as caught:
                simulator.main(['--prepare','--verify'])
        login.assert_not_called()
        self.assertIn('服务身份不匹配',str(caught.exception))
        self.assertIn('尚未发送演示写入请求',str(caught.exception))

    def test_login_connection_failure_reports_login_stage_after_read_only_preflight(self):
        connection=MagicMock()
        connection.scalar.return_value='0012_binding_secret'
        engine=MagicMock()
        engine.connect.return_value.__enter__.return_value=connection
        output=io.StringIO()
        with patch.object(simulator.sys,'prefix','/envs/riskplatform'), \
             patch.object(probe,'read',return_value=(200,'application/json',b'{"status":"ok","service":"risk-incident-platform"}')), \
             patch('app.db.session.get_engine',return_value=engine), \
             patch.object(simulator,'login_admin',side_effect=URLError(TimeoutError('fixture-private'))), \
             patch.object(simulator,'Demo') as demo, redirect_stdout(output):
            with self.assertRaises(SystemExit) as caught:
                simulator.main(['--prepare','--verify'])
        demo.assert_not_called()
        self.assertIn('后端健康检查通过',output.getvalue())
        self.assertIn('管理员登录',str(caught.exception))
        self.assertIn('超时',str(caught.exception))
        self.assertIn('尚未发送演示写入请求',str(caught.exception))
        self.assertNotIn('fixture-private',str(caught.exception)+output.getvalue())

    def test_transport_reasons_are_classified_without_echoing_exception_values(self):
        cases=[(ConnectionRefusedError(errno.ECONNREFUSED,'fixture-private'),'连接被拒绝'),
               (TimeoutError('fixture-private'),'超时'),
               (PermissionError(errno.EPERM,'fixture-private'),'执行环境'),
               (socket.gaierror(-2,'fixture-private'),'解析失败'),
               (ssl.SSLError(ssl.SSL_ERROR_SSL,'fixture-private'),'HTTPS/TLS'),
               (ConnectionResetError(errno.ECONNRESET,'fixture-private'),'连接中断'),
               (OSError(errno.ENETUNREACH,'fixture-private'),'地址不可达'),
               ('fixture-private','连接失败')]
        for reason,expected in cases:
            with self.subTest(reason_type=type(reason).__name__):
                message=simulator.failure_message(URLError(reason),'管理员登录')
                self.assertIn(expected,message)
                self.assertNotIn('fixture-private',message)

    def test_failed_write_is_reported_as_possibly_committed_without_tokens_or_paths(self):
        demo=simulator.Demo('http://127.0.0.1:8000',None,None,None,'fixture-private')
        demo.http=MagicMock()
        demo.http.open.side_effect=URLError(ConnectionResetError(errno.ECONNRESET,'fixture-private'))
        with self.assertRaises(URLError) as caught:
            demo.request('device-ingest/fixture-private/position',{'longitude':116.4,'latitude':39.9},token='fixture-private')
        self.assertTrue(demo.write_attempted)
        message=simulator.failure_message(caught.exception,demo.stage,demo.write_attempted)
        self.assertIn('设备位置同步',message)
        self.assertIn('写入可能已提交',message)
        self.assertNotIn('尚未发送',message)
        self.assertNotIn('fixture-private',message)

    def test_login_and_device_http_reject_redirects_and_bypass_environment_proxies(self):
        opener=simulator.local_http()
        self.assertTrue(any(isinstance(handler,probe.NoRedirect) for handler in opener.handlers))
        self.assertFalse(any(hasattr(handler,'proxies') and handler.proxies for handler in opener.handlers))
        handler=next(handler for handler in opener.handlers if isinstance(handler,probe.NoRedirect))
        for request in [Request('http://127.0.0.1:8000/api/v1/auth/login',data=b'{"password":"fixture-private"}'),
                        Request('http://127.0.0.1:8000/api/v1/devices',headers={'Authorization':'Bearer fixture-private'})]:
            with self.subTest(path=request.selector):
                self.assertIsNone(handler.redirect_request(request,None,307,'redirect',{},'http://example.com/'))

    def test_http_failures_hide_bodies_and_preserve_preparation_status(self):
        for status,hint in [(302,'重定向'),(401,'账号密码'),(404,'当前阶段'),(409,'冲突'),(500,'后端终端日志')]:
            with self.subTest(status=status):
                error=HTTPError('http://user:fixture-private@localhost/private',status,'fixture-private',{},io.BytesIO(b'fixture-private'))
                message=simulator.failure_message(error,'管理员登录')
                self.assertIn(f'HTTP {status}',message)
                self.assertIn(hint,message)
                self.assertIn('尚未发送演示写入请求',message)
                self.assertNotIn('fixture-private',message)
                error.close()

    def test_both_simulator_entrypoints_pass_valid_websocket_uri_to_client(self):
        import verify_phase8_runtime as phase8
        from websockets.uri import parse_uri
        for module,args in [(simulator,['--prepare','--verify']),(phase8,['--prepare'])]:
            for origin,expected in [('http://127.0.0.1:8000','ws://127.0.0.1:8000/ws/realtime'),
                                    ('https://localhost:8443/','wss://localhost:8443/ws/realtime'),
                                    ('http://[::1]:8000','ws://[::1]:8000/ws/realtime')]:
                with self.subTest(script=module.__name__,origin=origin):
                    connection=MagicMock();connection.scalar.return_value='0012_binding_secret'
                    engine=MagicMock();engine.connect.return_value.__enter__.return_value=connection
                    def validate_uri(uri,**kwargs):
                        self.assertEqual(uri,expected)
                        parsed=parse_uri(uri)  # Actual websockets parser; no network or database.
                        self.assertIsNone(parsed.username);self.assertIsNone(parsed.password)
                        self.assertEqual(parsed.path,'/ws/realtime')
                        raise probe.ProbeError('Validated URI; stop before network and demo writes')
                    with patch.object(module.sys,'prefix','/envs/riskplatform'), \
                         patch.object(module,'check_health'), \
                         patch('app.db.session.get_engine',return_value=engine), \
                         patch.object(module,'login_admin',return_value={'user':{'role':'admin'},'access_token':'fixture-private'}), \
                         patch('websockets.sync.client.connect',side_effect=validate_uri) as connect, \
                         patch.object(module,'Demo') as demo, redirect_stdout(io.StringIO()):
                        if module is simulator:
                            with self.assertRaises(SystemExit): module.main(args+['--base-url',origin])
                        else:
                            self.assertEqual(module.main(args+['--base-url',origin]),1)
                    connect.assert_called_once_with(expected,proxy=None,open_timeout=10)
                    demo.assert_not_called()
