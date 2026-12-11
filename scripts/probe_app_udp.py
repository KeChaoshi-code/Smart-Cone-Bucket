"""Receive one real App SPV1 frame. Token is prompted privately, never printed."""
import argparse
import getpass
import json
import os
import secrets
import socket
import struct
import time
from urllib.parse import urlencode

HEADER = struct.Struct('!4sBBIIIHHH')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8082)
    parser.add_argument('--device-code', required=True)
    parser.add_argument('--timeout', type=float, default=15)
    parser.add_argument('--output', help='Optional NEW private JPEG file; existing files are never overwritten')
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535 or not 1 <= args.timeout <= 120:
        parser.error('port must be 1024–65535 and timeout 1–120 seconds')
    token = os.environ.get('RISK_APP_ACCESS_TOKEN') or getpass.getpass('App access token (hidden): ')
    if not token:
        parser.error('App access token is required')
    target = '/api/v1/device/video/stream?' + urlencode({'device_code':args.device_code, 'token':token, 'fps':10})
    cid = secrets.token_hex(8)
    subscribe = json.dumps(dict(v=1, t='sub', cid=cid, target=target)).encode()
    if len(subscribe) > 4096:
        parser.error('Subscription exceeds the 4 KiB protocol limit')
    sid = None
    active = None
    closed_frame = None
    frame_format = None
    chunks = {}
    deadline = time.monotonic() + args.timeout
    last_control = 0
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(.25)
        try:
            sock.connect((args.host, args.port))
            while time.monotonic() < deadline:
                now = time.monotonic()
                if now - last_control >= (2 if sid else 1):
                    sock.send(json.dumps(dict(v=1, t='hb', sid=sid)).encode() if sid else subscribe)
                    last_control = now
                try:
                    data = sock.recv(4096)
                except socket.timeout:
                    continue
                if not data.startswith(b'SPV1'):
                    try:
                        message = json.loads(data)
                    except (ValueError, UnicodeError):
                        continue
                    if not isinstance(message, dict) or message.get('cid') != cid:
                        continue
                    if message.get('t') == 'err':
                        error = message.get('error') or {}
                        print(f"UDP error {message.get('status')}: {error.get('code')}")
                        return 1
                    if message.get('t') == 'ack' and message.get('status') == 200:
                        candidate = message.get('sid')
                        if type(candidate) is int and 0 < candidate <= 0xFFFFFFFF:
                            sid = candidate
                            frame_format = message.get('format')
                            print(f"Subscribed: sid={sid}, format={frame_format}, fps={message.get('fps')}, width={message.get('w')}")
                    continue
                if sid is None or not 24 <= len(data) <= 1200:
                    continue
                magic, version, kind, actual_sid, frame_id, length, index, count, size = HEADER.unpack_from(data)
                if (version != 1 or kind != 1 or actual_sid != sid or not 4 <= length <= 256 * 1024
                        or count != (length + 1175) // 1176 or not 0 <= index < count
                        or size != min(1176, length - index * 1176) or len(data) != 24 + size):
                    continue
                if closed_frame is not None and ((frame_id - closed_frame) & 0xFFFFFFFF) >= 0x80000000:
                    continue
                if frame_id == closed_frame:
                    continue
                if active and frame_id != active[0]:
                    if ((frame_id - active[0]) & 0xFFFFFFFF) >= 0x80000000:
                        continue
                    chunks.clear()
                    active = None
                if active is None:
                    active = (frame_id, length, count)
                if active != (frame_id, length, count) or index in chunks and chunks[index] != data[24:]:
                    closed_frame, active = frame_id, None
                    chunks.clear()
                    continue
                chunks[index] = data[24:]
                if len(chunks) != count:
                    continue
                image = b''.join(chunks[part] for part in range(count))
                jpeg = frame_format == 'image/jpeg' and image.startswith(b'\xff\xd8') and image.endswith(b'\xff\xd9')
                png = frame_format == 'image/png' and image.startswith(b'\x89PNG\r\n\x1a\n')
                if not jpeg and not png:
                    print('Frame received, but image format does not match ack.format')
                    return 1
                if args.output:
                    fd = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                    with os.fdopen(fd, 'wb') as output:
                        output.write(image)
                print(f'Frame OK: device={args.device_code}, frame_id={frame_id}, bytes={len(image)}, fragments={count}')
                return 0
            print('No complete frame before timeout; check device UDP readiness, upstream frames and UDP firewall rules.')
            return 1
        except (OSError, ValueError):
            print('UDP probe failed; check host/port, network and output file permissions (existing output is not overwritten).')
            return 1
        finally:
            if sid:
                try:
                    sock.send(json.dumps(dict(v=1, t='unsub', sid=sid)).encode())
                except OSError:
                    pass


if __name__ == '__main__':
    raise SystemExit(main())
