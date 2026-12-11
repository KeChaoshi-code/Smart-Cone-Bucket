"""App SPV1 contract over real UDP sockets, without device or database side effects."""
import asyncio
from datetime import timedelta
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from app.core.errors import APIError
from app.services.gateway import FrameStore, utc
from app.services.app_video_udp import AppVideoUdpServer, Grant, FRAME_HEADER, jpeg_width, parse_subscription

JPEG = (Path(__file__).parent / 'fixtures/business-chain.jpg').read_bytes()


async def send_json(sock, address, value):
    await asyncio.get_running_loop().sock_sendto(sock, json.dumps(value).encode(), address)


async def receive(sock, timeout=1):
    return (await asyncio.wait_for(asyncio.get_running_loop().sock_recvfrom(sock, 4096), timeout))[0]


async def receive_json(sock):
    while True:
        data = await receive(sock)
        if not data.startswith(b'SPV1'):
            return json.loads(data)


async def receive_frame(sock, sid):
    chunks = {}
    first = None
    while True:
        data = await receive(sock)
        if not data.startswith(b'SPV1'):
            continue
        fields = FRAME_HEADER.unpack_from(data)
        magic, version, kind, actual_sid, frame_id, length, index, count, payload_len = fields
        assert (magic, version, kind, actual_sid) == (b'SPV1', 1, 1, sid)
        assert len(data) <= 1200 and len(data) == 24 + payload_len
        assert count == (length + 1175) // 1176 and count <= 223
        assert payload_len == min(1176, length - index * 1176)
        if first is None:
            first = (frame_id, length, count)
        assert first == (frame_id, length, count)
        chunks[index] = data[24:]
        if len(chunks) == count:
            jpeg = b''.join(chunks[index] for index in range(count))
            assert len(jpeg) == length
            return frame_id, jpeg


class AppVideoProtocolTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.frames = FrameStore()
        self.events = []
        self.now = 100.
        self.wall = 1000.
        self.revoked = False
        def authorize(token, code):
            if token != 'fixture-access':
                raise APIError(401, 'unauthorized', '登录令牌无效')
            if code == 'DENIED':
                raise APIError(403, 'device_not_bound', '设备无权限')
            if code == 'OFFLINE':
                raise APIError(503, 'device_offline', '设备离线')
            if code not in {'CONE-M-001', 'CONE-M-002'}:
                raise APIError(404, 'unknown_device', '设备不存在')
            device_id = 1 if code.endswith('001') else 2
            return Grant(device_id, code, 1, device_id, self.frames.generation(device_id),
                         2000., {'app_session': 'fixture-session'}, jpeg_width(JPEG))
        def validate(grants):
            return {sid: APIError(401, 'unauthorized', '已退出登录') if self.revoked else None for sid in grants}
        self.server = AppVideoUdpServer(self.frames, authorize, validate,
            lambda *args: self.events.append(args[0]), clock=lambda: self.now, wall=lambda: self.wall)
        await self.server.start('127.0.0.1', 0)
        self.assertTrue(self.server.running)
        self.address = ('127.0.0.1', self.server.port)
        self.client = self.socket()

    def socket(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(('127.0.0.1', 0))
        sock.setblocking(False)
        self.addCleanup(sock.close)
        return sock

    async def asyncTearDown(self):
        await self.server.stop()

    async def subscribe(self, sock=None, cid='fixture01', code='CONE-M-001', token='fixture-access', extra=''):
        sock = sock or self.client
        await send_json(sock, self.address, dict(v=1, t='sub', cid=cid,
            target=f'/api/v1/device/video/stream?device_code={code}&token={token}{extra}'))
        return await receive_json(sock)

    def publish(self, device_id=1, jpeg=JPEG):
        self.frames.publish(device_id, 'fixture-frame', jpeg, '', {'transport': 'udp'})
        self.now += .11

    async def test_command_line_probe_receives_real_jpeg_and_unsubscribes(self):
        self.publish()
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / 'frame.jpg'
            process = await asyncio.create_subprocess_exec(sys.executable, '-B',
                str(Path(__file__).resolve().parents[1] / 'scripts/probe_app_udp.py'),
                '--host', '127.0.0.1', '--port', str(self.server.port),
                '--device-code', 'CONE-M-001', '--timeout', '3', '--output', str(output),
                env={**os.environ, 'RISK_APP_ACCESS_TOKEN':'fixture-access'},
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            stdout, stderr = await asyncio.wait_for(process.communicate(), 5)
            self.assertEqual(process.returncode, 0, stdout.decode())
            self.assertIn(b'Frame OK:', stdout)
            self.assertNotIn(b'fixture-access', stdout + stderr)
            self.assertEqual(output.read_bytes(), JPEG)
            self.assertEqual(output.stat().st_mode & 0o777, 0o600)
        await asyncio.sleep(.02)
        self.assertFalse(self.server.sessions)

    async def test_ack_precedes_frames_and_spv1_reconstructs_original_jpeg(self):
        self.publish()
        await send_json(self.client, self.address, {'v': 1, 't': 'sub', 'cid': 'first001',
            'target': '/api/v1/device/video/stream?device_code=CONE-M-001&token=fixture-access'})
        first = await receive(self.client)
        self.assertFalse(first.startswith(b'SPV1'))
        ack = json.loads(first)
        self.assertEqual((ack['status'], ack['format'], ack['fps'], ack['w']), (200, 'image/jpeg', 10, jpeg_width(JPEG)))
        frame_id, jpeg = await receive_frame(self.client, ack['sid'])
        self.assertEqual(frame_id, 1)
        self.assertEqual(jpeg, JPEG)
        self.assertNotIn('fixture-access', json.dumps(self.events))
        self.assertGreater(self.server.datagrams_sent, 1)

    async def test_sub_retry_keeps_sid_and_new_cid_replaces_session(self):
        first = await self.subscribe()
        retry = await self.subscribe()
        self.assertEqual(first['sid'], retry['sid'])
        changed = await self.subscribe(cid='replacement')
        self.assertNotEqual(first['sid'], changed['sid'])
        self.assertEqual(len(self.server.sessions), 1)
        self.assertNotIn(first['sid'], self.server.sessions)

    async def test_same_cid_cannot_switch_device(self):
        first = await self.subscribe()
        error = await self.subscribe(code='CONE-M-002')
        self.assertEqual(error['status'], 400)
        self.assertIn(first['sid'], self.server.sessions)

    async def test_multiple_viewers_and_devices_use_scoped_frames(self):
        second, third = self.socket(), self.socket()
        a = await self.subscribe()
        b = await self.subscribe(second, cid='viewer02')
        c = await self.subscribe(third, cid='viewer03', code='CONE-M-002')
        self.publish(1)
        other_jpeg = b'\xff\xd8other-device\xff\xd9'
        self.publish(2, other_jpeg)
        fa, fb, fc = await asyncio.gather(receive_frame(self.client, a['sid']),
            receive_frame(second, b['sid']), receive_frame(third, c['sid']))
        self.assertEqual(fa, fb)
        self.assertEqual(fc[1], other_jpeg)
        self.assertNotEqual(a['sid'], b['sid'])
        self.assertEqual(len(self.server.cache), 2)

    async def test_hb_refreshes_only_matching_source_and_unsub_cleans_cache(self):
        ack = await self.subscribe()
        wrong = self.socket()
        self.now += 3
        await send_json(wrong, self.address, {'v':1, 't':'hb', 'sid':ack['sid']})
        await asyncio.sleep(.01)
        self.assertEqual(self.server.sessions[ack['sid']].last_seen, 100)
        await send_json(self.client, self.address, {'v':1, 't':'hb', 'sid':ack['sid']})
        await asyncio.sleep(.01)
        self.assertEqual(self.server.sessions[ack['sid']].last_seen, 103)
        await send_json(wrong, self.address, {'v':1, 't':'unsub', 'sid':ack['sid']})
        await asyncio.sleep(.01)
        self.assertIn(ack['sid'], self.server.sessions)
        await send_json(self.client, self.address, {'v':1, 't':'unsub', 'sid':ack['sid']})
        await asyncio.sleep(.01)
        self.assertFalse(self.server.sessions)
        self.assertFalse(self.server.cache)

    async def test_six_seconds_without_hb_expires_session(self):
        ack = await self.subscribe()
        self.now += 6
        self.server._pump_once()
        self.assertNotIn(ack['sid'], self.server.sessions)
        self.assertTrue(any(row['event'] == 'timeout' for row in self.events))

    async def test_expired_token_and_logout_stop_stream(self):
        ack = await self.subscribe()
        self.revoked = True
        await self.server._refresh()
        self.assertEqual((await receive_json(self.client))['status'], 401)
        self.assertNotIn(ack['sid'], self.server.sessions)
        self.revoked = False
        ack = await self.subscribe(cid='expires01')
        self.wall = 2001
        self.server._pump_once()
        self.assertEqual((await receive_json(self.client))['error']['code'], 'token_expired')
        self.assertNotIn(ack['sid'], self.server.sessions)

    async def test_generation_change_stop_or_rebind_revokes_stream(self):
        ack = await self.subscribe()
        self.frames.clear(1)
        self.server._pump_once()
        self.assertEqual((await receive_json(self.client))['status'], 503)
        self.assertNotIn(ack['sid'], self.server.sessions)

    async def test_auth_errors_and_limits(self):
        for code, token, status in [('UNKNOWN','fixture-access',404), ('DENIED','fixture-access',403),
                                   ('OFFLINE','fixture-access',503), ('CONE-M-001','bad',401)]:
            self.assertEqual((await self.subscribe(code=code, token=token))['status'], status)
        await self.subscribe()
        second = self.socket()
        with patch('app.services.app_video_udp.MAX_SESSIONS', 1):
            self.assertEqual((await self.subscribe(second))['status'], 503)
        with patch('app.services.app_video_udp.MAX_PER_IP', 1):
            self.assertEqual((await self.subscribe(second))['status'], 503)
        self.assertEqual(len(self.server.sessions), 1)

    async def test_stale_frames_and_expired_authorization_lease_do_not_send(self):
        await self.subscribe()
        self.publish()
        self.frames.get(1)['at'] = utc() - timedelta(seconds=3)
        self.server._pump_once()
        with self.assertRaises(TimeoutError):
            await receive(self.client, .15)
        self.publish()
        self.now += 2
        self.server._pump_once()
        with self.assertRaises(TimeoutError):
            await receive(self.client, .15)

    async def test_malformed_control_is_bounded_and_does_not_crash_receiver(self):
        loop = asyncio.get_running_loop()
        for packet in [b'{', b'x' * 4097, b'[]', b'{"v":true,"t":"sub"}',
                       b'{"v":1,"t":[]}', b'{"v":1,"v":1,"t":"sub"}']:
            await loop.sock_sendto(self.client, packet, self.address)
        await asyncio.sleep(.02)
        self.assertFalse(self.server.sessions)
        self.assertEqual((await self.subscribe())['status'], 200)

    async def test_frame_ids_wrap_u32_and_frame_limit_is_fragmentable(self):
        ack = await self.subscribe()
        self.publish(jpeg=b'\xff\xd8' + b'a' * (256 * 1024 - 4) + b'\xff\xd9')
        self.frames.get(1)['sequence'] = 2 ** 32 + 3
        # Check the protocol maximum without treating OS UDP drops as a framing
        # failure. The real-socket tests above cover actual JPEG delivery.
        emitted = []
        original = self.server.transport
        class Capture:
            def sendto(self, data, peer): emitted.append(data)
        try:
            self.server.transport = Capture()
            self.server._pump_once()
        finally:
            self.server.transport = original
        self.assertEqual(len(emitted), 223)
        for index, packet in enumerate(emitted):
            header = FRAME_HEADER.unpack_from(packet)
            self.assertEqual(header[:7], (b'SPV1', 1, 1, ack['sid'], 3, 256 * 1024, index))
            self.assertEqual(header[7], 223)
            self.assertLessEqual(len(packet), 1200)
        self.assertEqual(b''.join(packet[24:] for packet in emitted), self.frames.get(1)['jpeg'])


class AppVideoParsingTests(unittest.TestCase):
    def test_only_live_urls_change_scheme_and_keep_business_port(self):
        from app.api.app_gateway import external_urls
        request = SimpleNamespace(base_url='http://47.108.26.28:8082/')
        value = {'videoUrl':'/api/v1/device/video/stream?device_code=CONE-M-001',
                 'photoUrls':['/api/v1/media/fixture.jpg'], 'url':'/api/v1/media/fixture.jpg',
                 'recording':{'videoUrl':'https://media.example.test/recording.mp4'}}
        with patch.dict('os.environ', {'PUBLIC_GATEWAY_URL':'http://47.108.26.28:8082'}):
            result = external_urls(value, request)
        self.assertEqual(result['videoUrl'], 'udp://47.108.26.28:8082/api/v1/device/video/stream?device_code=CONE-M-001')
        self.assertTrue(result['photoUrls'][0].startswith('http://'))
        self.assertTrue(result['url'].startswith('http://'))
        self.assertEqual(result['recording']['videoUrl'], value['recording']['videoUrl'])

    def test_target_validation_and_native_dimensions(self):
        target = '/api/v1/device/video/stream?device_code=CONE-M-001&token=fixture'
        cid, code, token, fps = parse_subscription({'cid':'probe001','target':target+'&fps=5&w=640'})
        self.assertEqual((cid, code, token, fps), ('probe001','CONE-M-001','fixture',5))
        for bad in [target+'&fps=0', target+'&fps=20', target+'&w=-1', target+'&token=other',
                    target.replace('device_code=', 'unknown='), 'udp://localhost'+target,
                    target.replace('/stream?', '/unknown?'), target+'#fragment', target.replace('&token=fixture','')]:
            with self.subTest(target=bad), self.assertRaises(APIError):
                parse_subscription({'cid':'probe001', 'target':bad})
        self.assertGreater(jpeg_width(JPEG), 0)
        self.assertEqual(jpeg_width(b'\xff\xd8\xff\xd9'), 0)
        self.assertEqual(FRAME_HEADER.size, 24)
