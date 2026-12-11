"""Run the business ingress inside the single native API worker."""
import asyncio
import logging
import json
import os
import socket
import uvicorn
from app.core.config import _file_setting
from app.services.port_debug import ReceiverServer
from app.services.business_trace import business_monitor


class GatewayRuntime:
    def __init__(self):
        self.server = None
        self.task = None
        self.error = ''
        self.video_listener = None
        self.app_video_listener = None
        self.intervention_task = None

    async def start(self):
        enabled = os.environ.get('BUSINESS_GATEWAY_ENABLED', _file_setting('BUSINESS_GATEWAY_ENABLED') or 'true')
        if enabled.lower() in {'0', 'false'}:
            return
        host = os.environ.get('BUSINESS_GATEWAY_HOST', '0.0.0.0')
        port = int(os.environ.get('BUSINESS_GATEWAY_PORT', '8082'))
        sock = None
        try:
            if host not in {'0.0.0.0', '127.0.0.1'} or not 1024 <= port <= 65535:
                raise ValueError()
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.setblocking(False)
            sock.bind((host, port))
            sock.listen(128)
            from app.business import app
            config = uvicorn.Config(app, host=host, port=port, lifespan='off', log_config=None, access_log=False,
                proxy_headers=False, ws_max_size=4096, timeout_keep_alive=5, timeout_graceful_shutdown=2,
                limit_concurrency=128, backlog=128, h11_max_incomplete_event_size=16384)
            self.server = ReceiverServer(config)
            self.task = asyncio.create_task(self.server.serve(sockets=[sock]))
            async with asyncio.timeout(5):
                while not self.server.started:
                    if self.task.done():
                        await self.task
                        raise RuntimeError()
                    await asyncio.sleep(.01)
            self.intervention_task = asyncio.create_task(self.intervention_watchdog())
            business_monitor.port = port
            business_monitor.host = host
            business_monitor.running = True
            from app.services.gateway import udp_video
            from app.services.udp_video import UdpVideoListener

            def trace_frame(result, peer, udp_port):
                business_monitor.record(json.dumps(result).encode(), peer, protocol='udp', port=udp_port,
                    client_kind='device', device_code=result['device_code'], device_type=result['device_type'],
                    path='SCU1/video', method='FRAME', note='UDP完整JPEG已校验；每设备每秒最多一条摘要，不保存视频负载')

            self.video_listener = UdpVideoListener(udp_video, trace_frame)
            udp_host = os.environ.get('VIDEO_UDP_HOST', _file_setting('VIDEO_UDP_HOST') or '0.0.0.0')
            try:
                udp_port = int(os.environ.get('VIDEO_UDP_PORT', _file_setting('VIDEO_UDP_PORT') or '8083'))
                if not 1024 <= udp_port <= 65535:
                    udp_port = -1
            except ValueError:
                udp_port = -1
            await self.video_listener.start(udp_host, udp_port)
            if udp_video.error:
                logging.getLogger('uvicorn.error').error(udp_video.error)
            from app.services.app_video_udp import app_video_udp

            def trace_app_video(value, peer, udp_port):
                business_monitor.record(json.dumps(value).encode(), peer, protocol='udp', port=udp_port,
                    client_kind='app', identity_verified='user_id' in value,
                    **{key: value[key] for key in ('device_code', 'user_id') if key in value},
                    path='/api/v1/device/video/stream', method=value['event'].upper(),
                    note='App UDP视频会话/完整帧摘要，不记录token或JPEG负载')

            self.app_video_listener = app_video_udp
            app_video_udp.on_event = trace_app_video
            await app_video_udp.start(host, port)
            if app_video_udp.error:
                logging.getLogger('uvicorn.error').error(app_video_udp.error)
        except (OSError, ValueError, RuntimeError, TimeoutError):
            self.error = '业务接入口启动失败，请检查8082端口占用及配置'
            logging.getLogger('uvicorn.error').error(self.error)
            if self.intervention_task:
                self.intervention_task.cancel()
                await asyncio.gather(self.intervention_task, return_exceptions=True)
                self.intervention_task = None
            if self.task:
                self.task.cancel()
                await asyncio.gather(self.task, return_exceptions=True)
            if sock:
                sock.close()
            self.server = self.task = None

    async def intervention_watchdog(self):
        from app.services.intervention import watchdog_once
        while True:
            try:
                await asyncio.to_thread(watchdog_once)
            except asyncio.CancelledError:
                raise
            except Exception:
                logging.getLogger('uvicorn.error').error('人工点动许可检查失败；设备仍按本地脉冲计时停车')
            await asyncio.sleep(.1)

    async def stop(self):
        if self.intervention_task:
            self.intervention_task.cancel()
            await asyncio.gather(self.intervention_task, return_exceptions=True)
            self.intervention_task = None
        business_monitor.running = False
        if self.app_video_listener:
            await self.app_video_listener.stop()
            self.app_video_listener = None
        if self.video_listener:
            await self.video_listener.stop()
            self.video_listener = None
        if self.server:
            self.server.should_exit = True
        if self.task:
            await self.task
        self.server = self.task = None


runtime = GatewayRuntime()
