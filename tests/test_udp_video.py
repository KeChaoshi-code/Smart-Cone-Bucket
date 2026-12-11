"""SCU1 boundaries, bounded reassembly and real UDP listener lifecycle."""
import asyncio
from datetime import timedelta
from pathlib import Path
import socket
import sys
import unittest
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from app.services.gateway import FrameStore, utc
from app.services.udp_video import HEADER, MAX_SESSIONS, UdpVideoReceiver, UdpVideoListener


def packets(jpeg, seq=1, code='CONE-M-001', boot='1' * 16, age=0, **changes):
    count = (len(jpeg) + 999) // 1000
    result = []
    for index in range(count):
        payload = jpeg[index * 1000:(index + 1) * 1000]
        fields = dict(magic=b'SCU1', kind=1, flags=0, header=72, code=(code.encode() if isinstance(code, str) else code).ljust(24, b'\0'),
                      boot=boot.encode() if isinstance(boot, str) else boot, seq=seq, total=len(jpeg), crc=zlib.crc32(jpeg), age=age,
                      index=index, count=count, size=len(payload), reserved=0)
        fields.update(changes)
        result.append(HEADER.pack(*fields.values()) + payload)
    return result


class UdpVideoTests(unittest.TestCase):
    def setUp(self):
        self.now = 100.
        self.store = FrameStore()
        self.receiver = UdpVideoReceiver(self.store, lambda: self.now)
        self.receiver.sync('CONE-M-001', 1, '1' * 16, True, 8)
        self.jpeg = b'\xff\xd8' + b'x' * 2100 + b'\xff\xd9'

    def send(self, **kwargs):
        result = None
        for data in packets(self.jpeg, **kwargs):
            result = self.receiver.receive(data)
        return result

    def stats(self):
        return self.receiver.info('CONE-M-001')['udp']

    def test_out_of_order_identical_duplicates_and_latest_frame_only(self):
        data = packets(self.jpeg)
        for index in (2, 2, 0):
            self.assertIsNone(self.receiver.receive(data[index]))
        result = self.receiver.receive(data[1])
        self.assertEqual(result['frame_seq'], 1)
        self.assertEqual(self.store.get(1)['jpeg'], self.jpeg)
        self.send(seq=2)
        self.assertEqual(self.store.get(1)['sequence'], 2)
        self.assertEqual(self.stats()['frames'], 2)
        self.assertEqual(len(self.store.frames), 1)

    def test_header_validation_before_allocation(self):
        variants = [dict(magic=b'SCV0'), dict(kind=2), dict(flags=1), dict(header=71),
                    dict(code=b'x' * 24), dict(code=b'CONE-M-001\0x'.ljust(24, b'\0')),
                    dict(boot=b'A' * 16), dict(seq=0), dict(total=12289), dict(total=3),
                    dict(age=2001), dict(count=0), dict(count=14), dict(index=3),
                    dict(size=999), dict(reserved=1)]
        for changes in variants:
            with self.subTest(changes=changes):
                self.assertIsNone(self.receiver.receive(packets(self.jpeg, **changes)[0]))
                self.assertIsNone(self.receiver.sessions['CONE-M-001'].pending)
        for data in (b'', b'x' * 71, b'x' * 1073, packets(self.jpeg)[0][:-1]):
            self.assertIsNone(self.receiver.receive(data))
        self.assertEqual(self.stats()['frames'], 0)

    def test_crc_and_jpeg_rejected(self):
        self.assertIsNone(self.send(crc=123))
        self.assertEqual(self.stats()['dropped_frames'], 1)
        for data in packets(b'not-a-jpeg', seq=2):
            self.assertIsNone(self.receiver.receive(data))
        self.assertEqual(self.stats()['dropped_frames'], 2)
        self.assertIsNone(self.store.get(1))

    def test_conflicting_duplicate_closes_frame(self):
        data = packets(self.jpeg)
        self.receiver.receive(data[0])
        self.receiver.receive(data[0][:-1] + b'y')
        for packet in data:
            self.assertIsNone(self.receiver.receive(packet))
        self.assertEqual(self.stats()['dropped_frames'], 1)
        self.assertEqual(self.stats()['frames'], 0)
        self.assertIsNotNone(self.send(seq=2))

    def test_conflicting_metadata_closes_frame(self):
        self.receiver.receive(packets(self.jpeg)[0])
        self.receiver.receive(packets(self.jpeg, crc=123)[1])
        self.assertEqual(self.stats()['dropped_frames'], 1)
        self.assertIsNone(self.send())

    def test_new_frame_replaces_incomplete_frame_and_old_frames_are_stale(self):
        self.receiver.receive(packets(self.jpeg)[0])
        self.assertIsNotNone(self.send(seq=2))
        self.assertEqual(self.stats()['dropped_frames'], 1)
        self.assertIsNone(self.send())
        self.assertIsNone(self.send(seq=2))
        self.assertEqual(self.stats()['frames'], 1)

    def test_source_age_and_later_packets_tighten_deadline(self):
        self.receiver.receive(packets(self.jpeg, age=100)[0])
        self.now += .1
        self.receiver.receive(packets(self.jpeg, age=1950)[1])
        self.now += .06
        self.assertIsNone(self.receiver.receive(packets(self.jpeg, age=0)[2]))
        self.assertEqual(self.stats()['dropped_frames'], 1)
        self.assertEqual(self.stats()['frames'], 0)

    def test_missing_frame_expires_without_more_datagrams(self):
        self.receiver.receive(packets(self.jpeg, age=1500)[0])
        self.now += .501
        self.receiver.expire()
        self.assertIsNone(self.receiver.sessions['CONE-M-001'].pending)
        self.assertEqual(self.stats()['dropped_frames'], 1)

    def test_unknown_device_wrong_boot_and_disabled_preview(self):
        self.assertIsNone(self.send(code='UNKNOWN'))
        self.assertNotIn('UNKNOWN', self.receiver.sessions)
        self.assertIsNone(self.send(boot='2' * 16))
        self.receiver.sync('CONE-M-001', 1, '1' * 16, False, 8)
        self.assertIsNone(self.send())
        self.assertEqual(self.stats()['frames'], 0)

    def test_video_packets_do_not_renew_http_lease(self):
        self.assertIsNotNone(self.send())
        expiry = self.receiver.sessions['CONE-M-001'].expires
        self.now += 7.9
        self.assertIsNotNone(self.send(seq=2))
        self.assertEqual(self.receiver.sessions['CONE-M-001'].expires, expiry)
        self.now += .1
        self.assertIsNone(self.send(seq=3))
        self.assertEqual(self.stats()['frames'], 2)

    def test_boot_change_and_stop_clear_partial_and_refuse_old_packets(self):
        self.receiver.receive(packets(self.jpeg)[0])
        self.store.clear(1)
        self.receiver.sync('CONE-M-001', 1, '2' * 16, True, 8)
        self.assertIsNone(self.send())
        self.assertIsNotNone(self.send(boot='2' * 16))
        self.receiver.receive(packets(self.jpeg, seq=2, boot='2' * 16)[0])
        self.store.clear(1)
        self.receiver.expire()
        self.assertIsNone(self.send(seq=2, boot='2' * 16))
        self.assertIsNone(self.store.get(1))

    def test_generation_change_during_publish_cannot_restore_old_frame(self):
        original = self.store.publish
        def invalidated(*args, **kwargs):
            self.store.clear(1)
            return original(*args, **kwargs)
        self.store.publish = invalidated
        self.assertIsNone(self.send())
        self.assertIsNone(self.store.get(1))
        self.assertEqual(self.stats()['frames'], 0)

    def test_older_http_commit_cannot_restore_old_boot(self):
        self.receiver.sync('CONE-M-001', 1, '2' * 16, True, 8, http_at=20)
        self.receiver.sync('CONE-M-001', 1, '1' * 16, True, 8, http_at=10)
        self.assertIsNone(self.send())
        self.assertIsNotNone(self.send(boot='2' * 16))

    def test_maximum_jpeg_and_smallest_frame(self):
        self.jpeg = b'\xff\xd8' + b'a' * 12284 + b'\xff\xd9'
        self.assertEqual(len(packets(self.jpeg)), 13)
        self.assertIsNotNone(self.send())
        self.jpeg = b'\xff\xd8\xff\xd9'
        self.assertIsNotNone(self.send(seq=2))

    def test_session_memory_is_bounded(self):
        for number in range(MAX_SESSIONS * 2):
            self.receiver.sync(f'CONE-{number}', number + 10, '1' * 16, True, 8)
        self.assertEqual(len(self.receiver.sessions), MAX_SESSIONS)

    def test_udp_fps_zero_after_two_seconds_and_age_includes_sender_age(self):
        self.send(age=250)
        first = self.store.get(1)['at']
        self.send(seq=2, age=250)
        info = self.store.info(1, True, first + timedelta(milliseconds=500))
        self.assertEqual(info['transport'], 'udp')
        self.assertGreaterEqual(info['frame_age_ms'], 250)
        self.assertGreater(info['fps'], 0)
        self.assertEqual(self.store.info(1, True, utc() + timedelta(seconds=2.1))['fps'], 0)
        self.assertIsNotNone(self.store.get(1, fresh=True))
        self.store.get(1)['at'] = utc() - timedelta(seconds=2)
        self.assertIsNone(self.store.get(1, fresh=True))
        self.assertIsNotNone(self.store.get(1))  # existing snapshot semantics remain


class UdpListenerTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_datagrams_and_listener_shutdown(self):
        store = FrameStore()
        receiver = UdpVideoReceiver(store)
        receiver.sync('CONE-M-001', 1, '1' * 16, True, 8)
        received = asyncio.Event()
        listener = UdpVideoListener(receiver, lambda *args: received.set())
        await listener.start('127.0.0.1', 0)
        self.assertTrue(receiver.running)
        sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            jpeg = b'\xff\xd8' + b'x' * 2048 + b'\xff\xd9'
            for packet in reversed(packets(jpeg)):
                sender.sendto(packet, ('127.0.0.1', receiver.port))
            await asyncio.wait_for(received.wait(), 2)
            self.assertEqual(store.get(1)['jpeg'], jpeg)
            self.assertEqual(receiver.info('CONE-M-001')['udp']['frames'], 1)
        finally:
            sender.close()
            await listener.stop()
        self.assertFalse(receiver.running)
        self.assertIsNone(listener.timer)

    async def test_port_conflict_and_invalid_config_report_error(self):
        blocker = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        blocker.bind(('127.0.0.1', 0))
        try:
            receiver = UdpVideoReceiver(FrameStore())
            listener = UdpVideoListener(receiver)
            await listener.start('127.0.0.1', blocker.getsockname()[1])
            self.assertFalse(receiver.running)
            self.assertTrue(receiver.error)
            self.assertIsNone(listener.timer)
            await listener.start('127.0.0.1', -1)
            self.assertFalse(receiver.running)
            await listener.stop()
        finally:
            blocker.close()
