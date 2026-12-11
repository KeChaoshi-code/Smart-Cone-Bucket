"""Direct-JSON firmware bridge. Device rows serialize queue, sequence and uploads."""
import base64
from collections import deque
from datetime import datetime, timedelta, timezone
import hashlib
import json
import threading
import time
from uuid import uuid4

from geoalchemy2 import WKTElement
from sqlalchemy import select
from app.core.errors import APIError
from app.models import Device, DeviceBinding, DevicePosition, GatewayDevice, GatewayCommand, GatewayMedia, GatewayUpload, CooperationPlan
from app.schemas.gateway import ImageChunk, Location
from app.services.audit import record, set_actor
from app.services.devices import status_row
from app.services.serializers import public_status
from app.services.notifications import notify_bound
from app.services.udp_video import UdpVideoReceiver
from app.realtime.hub import hub

SERVER_SESSION = uuid4().hex
MOTION = {'forward', 'backward', 'left', 'right'}
TERMINAL = {'completed', 'rejected', 'stopped', 'expired', 'cancelled'}


def utc():
    return datetime.now(timezone.utc)


def fault(code, message=None, status=400, detail=None):
    raise APIError(status, code, message or code, detail=detail)


def compact(value):
    return json.dumps(value, ensure_ascii=True, separators=(',', ':'), allow_nan=False).encode()


class FrameStore:
    def __init__(self):
        self.lock = threading.Lock()
        self.frames = {}
        self.times = {}
        self.generations = {}

    def publish(self, device_id, image_id, content, digest, metadata, source_age_ms=0, *, generation=None):
        now = utc()
        with self.lock:
            if generation is not None and generation != self.generations.get(device_id):
                return False
            previous = self.frames.get(device_id)
            sequence = previous['sequence'] + 1 if previous else 1
            self.frames[device_id] = dict(image_id=image_id, jpeg=content, sha256=digest, metadata=metadata,
                                         bytes=len(content), at=now, sequence=sequence, source_age_ms=source_age_ms)
            self.times.setdefault(device_id, deque(maxlen=20)).append(now)
            return True

    def get(self, device_id, *, fresh=False):
        with self.lock:
            frame = self.frames.get(device_id)
            if (fresh and frame and frame['metadata'].get('transport') == 'udp'
                    and (utc() - frame['at']).total_seconds() * 1000 + frame['source_age_ms'] > 2000):
                return None
            return frame

    def clear(self, device_id):
        with self.lock:
            self.frames.pop(device_id, None)
            self.times.pop(device_id, None)
            self.generations[device_id] = uuid4().hex

    def generation(self, device_id):
        with self.lock:
            return self.generations.setdefault(device_id, uuid4().hex)

    def info(self, device_id, enabled, now, transport='http'):
        with self.lock:
            frame = self.frames.get(device_id)
            times = self.times.get(device_id, [])
            span = (times[-1] - times[0]).total_seconds() if len(times) > 1 else 0
            transport = frame['metadata'].get('transport', transport) if frame else transport
            fps = round((len(times) - 1) / span, 3) if enabled and span > 0 and (now - times[-1]).total_seconds() < (2 if transport == 'udp' else 10) else 0
            return dict(enabled=enabled, transport=transport, frames=frame['sequence'] if frame else 0, fps=fps,
                        frame_age_ms=max(0, int((now - frame['at']).total_seconds() * 1000)) + frame['source_age_ms'] if frame else None)


frames = FrameStore()
udp_video = UdpVideoReceiver(frames)


def sync_udp_video(device, state):
    """Derive UDP authority from committed HTTP state, never from a datagram."""
    remaining = 8 - (utc() - state.last_seen_at).total_seconds() if state.last_seen_at else 0
    eligible = bool(device.enabled and device.device_type == 'master_cone'
                    and state.server_session == SERVER_SESSION
                    and state.status.get('_cloud_session_ready') is True
                    and state.status.get('video_capable') is True
                    and state.status.get('camera_online') is True)
    udp_video.sync(device.device_code, device.id, state.boot_id or '',
                   bool(eligible and state.video_enabled), remaining,
                   http_at=state.last_seen_at.timestamp() if state.last_seen_at else 0)


def video_info(device, state, now):
    transport = 'udp' if state and state.status.get('video_transport') == 'udp' else 'http'
    result = frames.info(device.id, bool(state and state.video_enabled and state.server_session == SERVER_SESSION), now, transport)
    result.update(udp_video.info(device.device_code))
    from app.services.app_video_udp import app_video_udp
    result['app_udp'] = app_video_udp.info(device.device_code)
    return result


def device_by_code(db, code, *, lock=False):
    query = select(Device).where(Device.device_code == code)
    device = db.scalar(query.with_for_update() if lock else query)
    if device is None:
        fault('unknown_device', '设备尚未登记', 404)
    if not device.enabled:
        fault('device_disabled', '设备已停用', 403)
    return device


def gateway_state(db, device):
    state = db.get(GatewayDevice, device.id)
    if state is None:
        state = GatewayDevice(device_id=device.id, server_session=SERVER_SESSION, retired_boots=[],
                              status={}, control_clients={}, request_seq=0, command_seq=0, video_enabled=False)
        db.add(state)
        db.flush()
    return state


def owned_device(db, user, code, *, global_access=False, lock=False):
    # Lock the user before the device, matching binding replacement/unbinding.
    if lock:
        from app.models import User
        db.scalar(select(User).where(User.id == user.id).with_for_update())
    device = device_by_code(db, code, lock=lock)
    if not global_access:
        binding = db.scalar(select(DeviceBinding).where(DeviceBinding.user_id == user.id,
                             DeviceBinding.device_id == device.id, DeviceBinding.binding_status == 'active'))
        if binding is None:
            fault('device_not_bound', '该设备未绑定到当前用户', 403)
    return device


def command_rows(db, device_id, *, active=False):
    query = select(GatewayCommand).where(GatewayCommand.device_id == device_id)
    if active:
        query = query.where(GatewayCommand.status.in_(['queued', 'accepted']))
    else:
        query = query.limit(30)
    return list(db.scalars(query.order_by(GatewayCommand.created_at.desc(), GatewayCommand.seq.desc())))


def receipt(row, status, reason='', now=None):
    if any(item['status'] == status for item in row.receipts):
        return
    # Terminal states never regress when a repeated accepted arrives late.
    if row.status in TERMINAL:
        return
    row.receipts = [*row.receipts, dict(status=status, reason=reason[:256], at=(now or utc()).isoformat())]
    row.status = status


def cancel_active(db, device, reason, *, exclude_lighting=False):
    for row in command_rows(db, device.id, active=True):
        if not exclude_lighting or row.action != 'light_test':
            receipt(row, 'cancelled', reason)


def cancel_future_plans(db, device_id, *, preserve_manual=False):
    rows = db.scalars(select(GatewayCommand).where(GatewayCommand.device_id == device_id,
        GatewayCommand.payload.has_key('_app'),
        GatewayCommand.payload['_app']['cancelled'].as_boolean().is_not(True)))
    for row in rows:
        context = row.payload.get('_app')
        if preserve_manual and context and context.get('manual_task'):
            row.payload = {**row.payload, '_app': {**context, 'next_motion': None, 'next_steps': None, 'next_sent': 'cancelled'}}
        elif context and (context.get('remaining_segments') or context.get('next_steps') or context.get('next_motion') or context.get('manual_task')):
            row.payload = {**row.payload, '_app': {**context, 'cancelled': True}}


def cancel_binding_control(db, device_id):
    """Caller holds the Device row; changes commit with binding/enable changes."""
    state = db.get(GatewayDevice, device_id)
    if not isinstance(state, GatewayDevice):
        return
    device = db.get(Device, device_id)
    from app.services import cooperation
    plan = cooperation.active(db, device_id)
    if plan:
        fault('cooperation_in_progress', '设备存在未结束的接力任务，请先中止或完成核验再解绑或停用', 409)
    cancel_active(db, device, 'binding_or_device_changed')
    state.hold = None
    state.video_enabled = False
    # Immediately invalidate media on binding/enable changes; rollback may require
    # a fresh preview, but must never expose another owner's cached/UDP frames.
    frames.clear(device_id)
    cancel_future_plans(db, device_id)
    if state.boot_id and state.server_session == SERVER_SESSION:
        create_command(db, device, state, None, 'disarm', {'pwm': 70, 'duration_ms': 500})


def create_command(db, device, state, user_id, action, payload, *, command_id=None, lifetime=6):
    from app.services.cooperation import payload as target_payload
    payload = target_payload(db, device, state, action, payload)
    if state.command_seq >= 4294967295:
        fault('command_sequence_exhausted', '指令序号已耗尽，请重启设备并重新规划任务', 409)
    state.command_seq += 1
    row = GatewayCommand(id=command_id or uuid4().hex, device_id=device.id, user_id=user_id,
                         boot_id=state.boot_id, seq=state.command_seq, action=action, payload=payload,
                         status='queued', receipts=[], created_at=utc(), expires_at=utc() + timedelta(seconds=lifetime))
    db.add(row)
    db.flush()
    record(db, 'device_command_queued', 'device', device.id,
           details={'command_id': row.id, 'action': action, 'command_seq': row.seq})
    return row


def expire(db, device, state):
    now = utc()
    for row in command_rows(db, device.id, active=True):
        if row.payload.get('_embedded_parent') or row.payload.get('_suspended'):
            continue
        workflow = row.action == 'arm' and row.payload.get('_app', {}).get('next_steps') and not row.payload.get('_app', {}).get('next_sent')
        if (row.status == 'queued' or workflow) and row.expires_at <= now:
            receipt(row, 'expired', 'delivery_timeout', now)
    if state.hold and hold_remaining(state.hold) <= 0:
        row = db.get(GatewayCommand, state.hold['command_id'])
        if row:
            receipt(row, 'stopped', 'hold_timeout', now)
        state.hold = None
        for pending in command_rows(db, device.id, active=True):
            if pending.action != 'light_test':
                receipt(pending, 'cancelled', 'hold_timeout', now)
        create_command(db, device, state, None, 'stop', {'pwm': 70, 'duration_ms': 500})


def hold_remaining(hold):
    # A backwards wall-clock adjustment must never renew a motion lease.
    wall = hold['deadline'] - utc().timestamp()
    monotonic = hold.get('monotonic_deadline', time.monotonic() + wall) - time.monotonic()
    return min(wall, monotonic)


def online(state, now=None):
    return bool(state and state.last_seen_at and 0 <= ((now or utc()) - state.last_seen_at).total_seconds() < 8)


def require_online(state):
    if state.server_session != SERVER_SESSION or not online(state) or not state.boot_id:
        fault('device_offline', '设备尚未接入或超过 8 秒未通信')
    if state.status.get('_cloud_session_ready') is not True:
        fault('session_handshake_pending', '请等待设备完成云端会话确认')


def queue_command(db, user, code, data, *, global_access=False, context=None):
    device = owned_device(db, user, code, global_access=global_access, lock=True)
    state = gateway_state(db, device)
    from app.services import cooperation
    plan = cooperation.active(db, device.id)
    if plan and data.action in {'stop', 'disarm'}:
        validate_control_client(state, user, data)
        stopped = cooperation.cancel(db, plan, device, state)
        state.control_clients = {**state.control_clients, data.client_id: {'seq': data.request_seq, 'user_id': user.id}}
        delivery = stopped['stop_request']
        result = dict(device_code=device.device_code, device_type=device.device_type, action='disarm',
                      command_id=delivery['command_id'], status='queued' if delivery['command_id'] else 'cancelled',
                      task_cancelled=True, cooperation=stopped, stop_request=delivery)
        db.commit()
        hub.publish('gateway_command_updated', {'device_id': device.id, **result})
        notify_bound(db, 'gateway_command_updated', result, device_id=device.id)
        return result
    require_online(state)
    expire(db, device, state)
    if data.action == 'distance_deploy':
        from app.services.distance_cooperation import queue
        return queue(db,user,device,state,data)
    plan=cooperation.active(db,device.id)
    if plan and plan.data.get('executionMode')=='distance' and data.action in {'pause','resume','jog'}:
        from app.services.intervention import queue
        return queue(db,user,device,state,plan,data)
    from app.services.distance_cooperation import device_active
    distance_active = device_active(state)
    if distance_active and data.action not in {'stop','disarm','ping'}:
        fault('distance_cooperation_in_progress','距离协同运行中，仅支持整组停车和链路测试',409)
    if distance_active and data.action in {'stop','disarm'}:
        data = data.model_copy(update={'target_device_code':code})
    if data.action not in {'stop', 'disarm', 'ping'}:
        target_code = data.target_device_code or code
        if target_code != code:
            cooperation.target_status(db, device, state, target_code, require=True)
        target = device_by_code(db, target_code, lock=True)
        if cooperation.occupied_elsewhere(db, [target.id]):
            fault('device_occupied', '设备已被既有锥桶作业占用', 409)
        for other_plan in db.scalars(select(CooperationPlan).where(CooperationPlan.state.not_in(cooperation.DONE))):
            if other_plan.gateway_id != device.id and any(n['target_device_code'] == target_code for n in other_plan.data['nodes']):
                fault('device_occupied', '目标已被其他主桶接力计划占用', 409)
    plan = cooperation.active(db, device.id)
    if plan and data.action != 'ping':
        fault('cooperation_in_progress', '设备已被协同布设占用，请使用接力任务控制', 409)
    if (data.target_device_code and data.target_device_code != code) or data.action in cooperation.TASK_ACTIONS:
        return queue_target_command(db, user, device, state, data)
    if data.action == 'stop' and state.status.get('_cloud_app_estop_locked'):
        data = data.model_copy(update={'action': 'disarm'})
    values = data.model_dump(exclude_none=True)
    client = data.client_id
    validate_control_client(state, user, data)
    active = command_rows(db, device.id, active=True)
    deploying = any(row.action == 'deploy' or row.payload.get('_app', {}).get('next_steps') and not row.payload.get('_app', {}).get('next_sent') and not row.payload.get('_app', {}).get('cancelled') for row in active) or state.status.get('deployment_state') in {'deploying', 'paused'}
    if deploying and data.action not in {'stop', 'disarm'}:
        fault('deployment_in_progress', '路线待执行或正在执行，仅可停车或禁用')
    if data.action in MOTION or data.action == 'deploy':
        if state.status.get('_cloud_app_estop_locked'):
            fault('estop_locked', '设备安全停止锁定中，请先启用解锁', 409)
        if state.status.get('armed') is not True:
            fault('device_not_armed', '请先启用设备')
        if state.status.get('snapshot_busy'):
            fault('snapshot_upload_in_progress', '快照上传中，禁止运动')
    if data.action == 'deploy' and (state.status.get('deployment_capable') is not True or state.status.get('moving') or state.hold):
        fault('deployment_not_ready', '设备不支持路线、仍在运动或按住遥控未结束')
    if data.action == 'snapshot' and (state.status.get('armed') or state.status.get('moving') or state.status.get('snapshot_busy') or state.hold):
        fault('disarm_before_snapshot', '请先停车并禁用控制，再拍照')
    if data.action == 'arm' and (state.status.get('snapshot_busy') or state.status.get('device_state') == 'local_locked'):
        fault('device_not_ready', '快照忙或设备本地锁定')
    if data.action == 'reset_encoders' and state.status.get('moving'):
        fault('stop_before_reset', '请先停车再清零编码器')

    if data.mode == 'hold' and data.phase != 'end':
        if state.status.get('hold_capable') is not True:
            fault('hold_not_supported', '设备固件不支持按住控制')
        if data.phase == 'start':
            if state.hold:
                fault('hold_already_active', '请先结束已有按住控制')
            cancel_active(db, device, 'hold_started', exclude_lighting=True)
            row = create_command(db, device, state, user.id, data.action,
                                 {'pwm': data.pwm, 'duration_ms': 1500, 'hold': True}, lifetime=1.5)
            state.hold = dict(client_id=client, user_id=user.id, hold_id=data.hold_id, command_id=row.id,
                              action=data.action, pwm=data.pwm, deadline=utc().timestamp() + 1.5,
                              monotonic_deadline=time.monotonic() + 1.5)
        else:
            hold = state.hold
            if not hold or (hold['client_id'], hold['hold_id'], hold['action']) != (client, data.hold_id, data.action):
                fault('hold_expired_or_released', '按住控制已结束或超时')
            state.hold = {**hold, 'pwm': data.pwm, 'deadline': utc().timestamp() + 1.5, 'monotonic_deadline': time.monotonic() + 1.5}
            row = db.get(GatewayCommand, hold['command_id'])
            row.expires_at = utc() + timedelta(seconds=1.5)
        result = dict(command_id=row.id, action=row.action, status='holding', lease_ms=1500)
    else:
        if data.mode == 'hold' and state.hold and (state.hold['client_id'], state.hold['hold_id']) != (client, data.hold_id):
            fault('different_hold_active', '其他按住控制仍在进行')
        state.hold = None
        if data.action in {'stop', 'disarm'}:
            cancel_future_plans(db, device.id, preserve_manual=bool(context and context.get('app_action') == 'manual_stop'))
        cancel_active(db, device, 'superseded', exclude_lighting=True)
        row = create_command(db, device, state, user.id, data.action,
                             {key: value for key, value in values.items() if key in {'pwm', 'duration_ms', 'steps', 'target_device_code', 'task_phase', 'planned_spacing_cm'}})
        result = dict(command_id=row.id, action=row.action, status='queued', at=row.created_at.isoformat())
    if context:
        row.payload = {**row.payload, '_app': context}
    if data.action == 'disarm':
        state.status = {**state.status, '_cloud_app_estop_locked': True, '_cloud_app_unlock_command': None}
    elif data.action == 'arm' and state.status.get('_cloud_app_estop_locked'):
        state.status = {**state.status, '_cloud_app_unlock_command': row.id}
    state.control_clients = {**state.control_clients, client: {'seq': data.request_seq, 'user_id': user.id}}
    db.commit()
    hub.publish('gateway_command_updated', {'device_id': device.id, **result})
    notify_bound(db, 'gateway_command_updated', result, device_id=device.id)
    return {'device_code': device.device_code, 'device_type': device.device_type, **result}


def validate_control_client(state, user, data):
    previous = state.control_clients.get(data.client_id)
    if previous and previous['user_id'] != user.id:
        fault('control_session_owner_mismatch', '控制端标识已属于其他用户', 403)
    if previous and data.request_seq <= previous['seq']:
        fault('stale_operator_request', '控制端请求序号已过期')
    if not previous and len(state.control_clients) >= 128:
        fault('too_many_control_sessions', '控制会话数量达到上限，请等待设备重启或使用已有会话')


def queue_target_command(db, user, device, state, data):
    from app.services import cooperation as c
    values = data.model_dump(exclude_none=True)
    raw = c.target_status(db, device, state, data.target_device_code, require=True)
    previous = state.control_clients.get(data.client_id)
    if previous and (previous['user_id'] != user.id or data.request_seq <= previous['seq']):
        fault('stale_operator_request', '控制会话归属不匹配或请求序号已过期', 409)
    if not previous and len(state.control_clients) >= 128:
        fault('too_many_control_sessions', '控制会话数量达到上限')
    if raw.get('deployment_state') in {'deploying', 'paused'} and data.action not in c.TASK_ACTIONS | {'stop', 'disarm', 'ping'}:
        fault('deployment_in_progress', '路线执行或暂停中，禁止插入普通控制', 409)
    if data.action == 'deploy' and (raw.get('armed') is not True or raw.get('moving') is not False):
        fault('deployment_not_ready', '请先启用目标设备并确认停车', 409)
    # Validate before cancelling a queued operation. Never cancel a running route
    # merely to pause it; its final replay event still belongs to the original ID.
    if data.action in {'stop', 'disarm'}:
        cancel_active(db, device, 'target_stopped', exclude_lighting=True)
        state.hold = None
        cancel_future_plans(db, device.id)
    elif any(r.status == 'queued' and r.action != 'light_test' for r in command_rows(db, device.id, active=True)):
        fault('command_pending', '已有指令等待接收，请等待回执', 409)
    row = create_command(db, device, state, user.id, data.action,
        {k: v for k, v in values.items() if k in c.WIRE_KEYS})
    state.control_clients = {**state.control_clients, data.client_id: {'seq': data.request_seq, 'user_id': user.id}}
    db.commit()
    result = dict(device_code=device.device_code, device_type=device.device_type,
        target_device_code=row.payload.get('target_device_code'), command_id=row.id,
        action=row.action, status='queued', at=row.created_at.isoformat())
    hub.publish('gateway_command_updated', {'device_id': device.id, **result})
    notify_bound(db, 'gateway_command_updated', result, device_id=device.id)
    return result


def prepare_identity(db, data, *, exchange=False):
    device = device_by_code(db, data.code, lock=True)
    if device.device_type != data.device_type or device.device_type == 'slave_cone':
        fault('device_type_mismatch', '设备类型与登记信息不一致，或缺少从车直连接入协议')
    set_actor(db, 'device', device.id)
    state = gateway_state(db, device)
    session_changed = state.server_session != SERVER_SESSION
    boot_changed = state.boot_id != data.boot_id
    if not exchange and (session_changed or boot_changed or not state.last_seen_at):
        fault('exchange_required', '请先完成状态交换')
    if data.boot_id in state.retired_boots:
        fault('retired_boot', '旧启动会话已失效')
    if exchange and (boot_changed or session_changed):
        from app.services.cooperation import stop_plan
        stop_plan(db, device, state, 'device_or_server_restarted')
        if boot_changed and state.boot_id:
            state.retired_boots = [*state.retired_boots, state.boot_id][-32:]
        cancel_active(db, device, 'device_or_server_restarted')
        cancel_future_plans(db, device.id)
        for upload in db.scalars(select(GatewayUpload).where(GatewayUpload.device_id == device.id)):
            db.delete(upload)
        state.hold = None
        state.video_enabled = False
        state.control_clients = {}
        state.server_session = SERVER_SESSION
        state.boot_id = data.boot_id
        # A server restart does not reset the sequence within the same device boot.
        if boot_changed:
            state.request_seq = 0
            state.command_seq = 0
        frames.clear(device.id)
    if data.request_seq <= state.request_seq:
        fault('replayed_request', '设备请求序号重复或乱序')
    state.request_seq = data.request_seq
    state.last_seen_at = utc()
    return device, state, not (boot_changed or session_changed)


def exchange(db, data):
    device, state, ready = prepare_identity(db, data, exchange=True)
    status = data.status.model_dump(mode='json')
    # All cloud-owned state is copied from storage, never from extension input.
    status = {key: value for key, value in status.items() if not key.startswith('_cloud_')}
    status.update({key: value for key, value in state.status.items() if key.startswith('_cloud_')})
    # Never trust a firmware extension to clear the cloud safety latch.
    status['_cloud_app_estop_locked'] = state.status.get('_cloud_app_estop_locked', False)
    status['_cloud_app_unlock_command'] = state.status.get('_cloud_app_unlock_command')
    status['_cloud_session_ready'] = ready
    compact(status)  # Reject non-finite extension values before JSONB persistence.
    if data.status.location and data.status.location.fix_age_ms > 5000:
        status['location'] = None
    state.status = status
    expire(db, device, state)
    from app.services import cooperation
    event_ack = cooperation.events(db, device, state, data.events, data.event_base) if data.events is not None else 0
    status = state.status
    if state.hold and not status['armed']:
        row = db.get(GatewayCommand, state.hold['command_id'])
        if row:
            receipt(row, 'stopped', 'device_disarmed')
        state.hold = None
    if data.event and data.events is None:
        row = db.get(GatewayCommand, data.event.command_id)
        if row is None or row.device_id != device.id or row.boot_id != state.boot_id or row.action != data.event.action:
            fault('unknown_command_receipt', '回执指令不属于该设备当前启动会话')
        receipt(row, data.event.status, data.event.reason)
        if (row.action == 'arm' and row.id == status.get('_cloud_app_unlock_command')
            and row.status in ('accepted', 'completed') and status['armed'] and status.get('device_state') != 'local_locked'):
            status = {**status, '_cloud_app_estop_locked': False, '_cloud_app_unlock_command': None}
            state.status = status
        record(db, 'device_command_receipt', 'device', device.id,
               details={'command_id': row.id, 'action': row.action, 'status': row.status})
    lighting = status.get('lighting')
    if isinstance(lighting, dict) and lighting.get('test_id'):
        row = db.get(GatewayCommand, lighting['test_id']) if isinstance(lighting['test_id'], str) and len(lighting['test_id']) == 32 else None
        phase = lighting.get('test_status')
        if row and row.device_id == device.id and row.boot_id == state.boot_id and row.action == 'light_test' and phase in {'running', 'completed', 'rejected', 'interrupted'}:
            receipt(row, {'running': 'accepted', 'interrupted': 'rejected'}.get(phase, phase), phase)
    # A task is complete only when the matching device deployment says so.
    deployment_id, deployment_state = status.get('deployment_id'), status.get('deployment_state')
    if data.events is None and isinstance(deployment_id, str) and len(deployment_id) == 32:
        row = db.get(GatewayCommand, deployment_id)
        if row and row.device_id == device.id and row.boot_id == state.boot_id and row.action == 'deploy':
            mapped = {'deployed': 'completed', 'failed': 'rejected', 'cancelled': 'stopped'}.get(deployment_state)
            if mapped:
                receipt(row, mapped, str(deployment_state))
    if ready and status.get('armed') is True and not status.get('moving'):
        for parent in command_rows(db, device.id)[:30]:
            context = parent.payload.get('_app', {})
            if parent.boot_id == state.boot_id and parent.action == 'arm' and parent.status in {'accepted', 'completed'} and parent.expires_at > utc() and context.get('next_steps') and not context.get('next_sent') and not context.get('cancelled'):
                child = create_command(db, device, state, parent.user_id, 'deploy', {
                    'pwm': parent.payload.get('pwm', 70), 'duration_ms': 500,
                    'steps': context['next_steps'], '_app': {key: value for key, value in context.items() if key != 'next_steps'}})
                parent.payload = {**parent.payload, '_app': {**context, 'next_sent': child.id}}
            elif (parent.boot_id == state.boot_id and parent.action == 'arm' and parent.status in {'accepted', 'completed'}
                  and parent.expires_at > utc() and context.get('next_motion') and not context.get('next_sent')
                  and not context.get('cancelled') and not status.get('_cloud_app_estop_locked')):
                motion = context['next_motion']
                child = create_command(db, device, state, parent.user_id, motion['action'],
                                       {key: motion[key] for key in ('pwm', 'duration_ms')})
                parent.payload = {**parent.payload, '_app': {**context, 'next_sent': child.id}}
    if ready:
        cooperation.advance(db, device, state)
    hardware = status_row(db, device)
    hardware.online_status = 'online'
    hardware.last_heartbeat_at = utc()
    work = status.get('work_status', status.get('deployment_state', 'unknown'))
    hardware.work_status = work[:32] if isinstance(work, str) and work else 'unknown'
    if status.get('device_state') in {'fault', 'local_locked'}:
        hardware.health_status = status['device_state']
    battery = status.get('battery')
    if type(battery) in (int, float) and 0 <= battery <= 100:
        hardware.battery = battery
    location = data.status.location
    if location and location.fix_age_ms <= 5000:
        if location.recorded_at > utc() + timedelta(minutes=5):
            fault('future_location', '定位时间超过允许的时钟偏差')
        if hardware.position_recorded_at is None or location.recorded_at > hardware.position_recorded_at:
            point = WKTElement(f'POINT({location.longitude} {location.latitude})', srid=4326)
            hardware.current_position, hardware.position_recorded_at = point, location.recorded_at
            hardware.position_accuracy = None  # HDOP must not be reported as metres.
            hardware.heading = hardware.speed = None
            db.add(DevicePosition(device_id=device.id, position=point, recorded_at=location.recorded_at))
    db.flush()
    from app.services.alarms import evaluate_device
    evaluate_device(db, device, hardware)
    command = lighting_command = None
    for row in command_rows(db, device.id, active=True):
        if row.status != 'queued' or row.payload.get('_embedded_parent') or row.payload.get('_suspended') or row.action in MOTION and state.hold:
            continue
        remaining = min(6000, max(0, int((row.expires_at - utc()).total_seconds() * 1000)))
        if remaining<=0:continue
        if row.action == 'light_test' and lighting_command is None:
            lighting_command = dict(command_id=row.id, boot_id=state.boot_id, action='light_test', valid_for_ms=remaining)
        elif row.action != 'light_test' and command is None:
            command = dict(command_id=row.id, seq=row.seq, boot_id=state.boot_id, action=row.action,
                           **{key: value for key, value in row.payload.items() if key in cooperation.WIRE_KEYS}, valid_for_ms=remaining)
    if state.hold and command is None:
        state.command_seq += 1
        hold = state.hold
        remaining = max(0, min(1500, int(hold_remaining(hold) * 1000)))
        row = db.get(GatewayCommand, hold['command_id'])
        row.seq = state.command_seq
        command = dict(command_id=row.id, seq=row.seq, boot_id=state.boot_id, action=hold['action'],
                       hold=True, pwm=hold['pwm'], duration_ms=remaining, valid_for_ms=remaining)
        if cooperation.capable(device, state):
            command.update(target_device_code=device.device_code, task_revision=state.status.get('task_revision', 0))
    if command is not None:
        delivered = db.get(GatewayCommand, command['command_id'])
        if delivered and not delivered.payload.get('_delivered_at'):
            delivered.payload = {**delivered.payload, '_delivered_at': utc().isoformat()}
    result = dict(v=1, server_session=SERVER_SESSION, boot_id=data.boot_id, request_seq=data.request_seq,
                  nonce=data.nonce, command=command, lighting_command=lighting_command,
                  video={'enabled': state.video_enabled, 'frame_interval_ms': 100 if status.get('video_transport') == 'udp' else 1000},
                  device_code=device.device_code, device_type=device.device_type, event_ack=event_ack)
    from app.services.bindings import device_binding_state
    result['binding'] = device_binding_state(db, device.id)
    if len(compact(result)) > 4096:
        fault('response_too_large', '设备响应超过固件读取上限')
    if data.binding_code is not None and not device.binding_code_hash:
        # The device row is locked and the entire exchange has passed validation.
        # Only provision once; unauthenticated heartbeats cannot rotate a saved code.
        from app.services.binding_secrets import configure
        configure(device, data.binding_code)
        record(db, 'binding_code_initialized', 'device', device.id, details={'source': 'device_exchange'})
    elif data.binding_code is not None and not device.binding_code_ciphertext and state.status.get('_cloud_binding_secret_checked') != device.binding_code_hash:
        from app.core.security import verify_password
        from app.services.binding_secrets import remember
        if verify_password(data.binding_code, device.binding_code_hash):
            remember(device, data.binding_code)
        state.status = {**state.status, '_cloud_binding_secret_checked': device.binding_code_hash}
    db.commit()
    db.refresh(hardware)
    sync_udp_video(device, state)
    public = public_status(db, hardware)
    hub.publish('device_status_updated', {'status': public})
    notify_bound(db, 'device_status_updated', {'status': public}, device_id=device.id)
    return result


def lighting_test(db, user, code, *, global_access=False):
    device = owned_device(db, user, code, global_access=global_access, lock=True)
    state = gateway_state(db, device)
    require_online(state)
    expire(db, device, state)
    if state.status.get('lamp_capable') is not True or state.status.get('armed') or state.status.get('moving') or state.status.get('snapshot_busy') or state.hold:
        fault('lighting_not_ready', '灯光自检需要支持灯光、已停车且禁用的在线设备')
    existing = next((row for row in command_rows(db, device.id, active=True) if row.action == 'light_test'), None)
    row = existing or create_command(db, device, state, user.id, 'light_test', {})
    db.commit()
    return dict(device_code=device.device_code, device_type=device.device_type, command_id=row.id, status=row.status)


def video_mode(db, user, code, enabled, *, global_access=False):
    device = owned_device(db, user, code, global_access=global_access, lock=True)
    state = gateway_state(db, device)
    if enabled:
        require_online(state)
        if state.status.get('video_capable') is not True or state.status.get('camera_online') is not True:
            fault('camera_unavailable', '设备未上报视频能力或相机离线')
    changed = state.video_enabled != enabled
    state.video_enabled = enabled
    record(db, 'video_started' if enabled else 'video_stopped', 'device', device.id)
    db.commit()
    if changed:
        frames.clear(device.id)
    sync_udp_video(device, state)
    return dict(device_code=device.device_code, device_type=device.device_type, enabled=enabled)


def status_snapshot(db, device):
    state = db.get(GatewayDevice, device.id)
    now = utc()
    age = max(0, (now - state.last_seen_at).total_seconds()) if state and state.last_seen_at else None
    rows = command_rows(db, device.id)[:30]
    pending = next((row for row in rows if row.status == 'queued' and row.expires_at > now and row.action != 'light_test' and not row.payload.get('_embedded_parent')), None)
    lighting = next((row for row in rows if row.status == 'queued' and row.expires_at > now and row.action == 'light_test'), None)
    media = db.scalar(select(GatewayMedia).where(GatewayMedia.device_id == device.id).order_by(GatewayMedia.created_at.desc()).limit(1))
    upload = db.get(GatewayUpload, (device.id, 'snapshot'))
    from app.services.bindings import device_binding_state
    binding = device_binding_state(db, device.id)
    reported_binding = state.status.get('binding_id') if state else None
    binding['device_acknowledged'] = bool(state and state.server_session == SERVER_SESSION
        and 'binding_id' in state.status and reported_binding == binding['binding_id']
        and (reported_binding is None or type(reported_binding) is int))
    from app.services.cooperation import latest, snapshot as cooperation_snapshot
    return dict(device_code=device.device_code, device_type=device.device_type, online=bool(online(state) and state.server_session == SERVER_SESSION),
                cooperation=cooperation_snapshot(latest(db, device.id)),
                event_ack=state.status.get('_cloud_events', {}).get('ack', 0) if state else 0,
                binding=binding, binding_code_configured=bool(device.binding_code_hash),
                age_s=round(age, 2) if age is not None else None,
                status={key: value for key, value in state.status.items() if not key.startswith('_cloud_')} if state else None,
                pending=public_command(pending) if pending else None,
                lighting_pending=public_command(lighting) if lighting else None,
                hold={key: value for key, value in state.hold.items() if key in {'action', 'hold_id'}} if state and state.hold and hold_remaining(state.hold) > 0 else None,
                snapshot=public_media(media) if media else None,
                upload={'received_bytes': len(upload.content), 'total_bytes': upload.total_bytes} if upload and (now - upload.updated_at).total_seconds() < 120 else None,
                video=video_info(device, state, now),
                history=[public_command(row) for row in rows])


def public_command(row):
    return dict(command_id=row.id, action=row.action, status=effective_command_status(row), seq=row.seq,
                at=row.created_at.isoformat(), receipts=row.receipts, **row.payload)


def effective_command_status(row):
    workflow = row.action == 'arm' and row.payload.get('_app', {}).get('next_steps') and not row.payload.get('_app', {}).get('next_sent')
    if (row.status == 'queued' or workflow and row.status in {'accepted', 'completed'}) and row.expires_at <= utc():
        return 'expired'
    return row.status


def public_media(row):
    return dict(image_id=row.id, bytes=len(row.content), sha256=row.sha256, metadata=row.image_metadata,
                received_at=row.created_at.isoformat(), url=f'/snapshot/{row.id}.jpg')


def image_chunk(db, data: ImageChunk):
    data.sha256 = data.sha256.lower()
    device, state, _ = prepare_identity(db, data)
    try:
        chunk = base64.b64decode(data.data, validate=True)
    except (ValueError, TypeError):
        fault('invalid_image_data', '图片分片不是有效 Base64')
    expected = min(data.chunk_size, data.total_bytes - data.chunk_index * data.chunk_size)
    if len(chunk) != expected:
        fault('invalid_chunk_size', '图片分片长度与布局不一致')
    if data.kind == 'snapshot':
        source = db.get(GatewayCommand, data.image_id)
        if not source or source.device_id != device.id or source.action != 'snapshot' or source.boot_id != data.boot_id:
            fault('snapshot_command_missing', '快照必须关联该设备的拍照指令')
        completed = db.get(GatewayMedia, data.image_id)
        existing = {'sha256': completed.sha256, 'bytes': len(completed.content), 'jpeg': completed.content} if completed and completed.device_id == device.id else None
    else:
        if not state.video_enabled:
            fault('video_not_enabled', '视频预览未开启')
        existing = frames.get(device.id)
        if existing and existing['image_id'] != data.image_id:
            existing = None
    if existing:
        offset = data.chunk_index * data.chunk_size
        if existing['sha256'] != data.sha256 or existing['bytes'] != data.total_bytes or existing['jpeg'][offset:offset + len(chunk)] != chunk:
            fault('duplicate_chunk_conflict', '重复图片分片与已保存内容冲突')
        db.commit()
        return chunk_ack(device, data, True)
    upload = db.get(GatewayUpload, (device.id, data.kind))
    now = utc()
    if upload and (now - upload.updated_at).total_seconds() > 120:
        db.delete(upload)
        db.flush()
        upload = None
    if data.chunk_index == 0 and (not upload or upload.image_id != data.image_id):
        if data.metadata is None or len(compact(data.metadata)) > 1024:
            fault('invalid_image_metadata', '首片需要不超过 1024 字节的 metadata')
        if data.metadata.get('location') is not None:
            try:
                Location.model_validate(data.metadata['location'])
            except ValueError:
                fault('invalid_image_location', '图片位置不符合WGS84定位约定')
        if upload:
            db.delete(upload)
            db.flush()
        upload = GatewayUpload(device_id=device.id, kind=data.kind, image_id=data.image_id, boot_id=data.boot_id,
                               total_bytes=data.total_bytes, chunk_count=data.chunk_count, chunk_size=data.chunk_size,
                               sha256=data.sha256, image_metadata=data.metadata, content=b'', updated_at=now)
        db.add(upload)
        db.flush()
    if not upload or (upload.image_id, upload.boot_id, upload.total_bytes, upload.chunk_count, upload.chunk_size, upload.sha256) != (data.image_id, data.boot_id, data.total_bytes, data.chunk_count, data.chunk_size, data.sha256):
        fault('image_upload_conflict', '图片组装不存在或布局冲突')
    offset = data.chunk_index * data.chunk_size
    if offset < len(upload.content):
        if upload.content[offset:offset + len(chunk)] != chunk:
            fault('duplicate_chunk_conflict', '重复分片内容冲突')
    elif offset == len(upload.content):
        upload.content = upload.content + chunk
    else:
        fault('out_of_order_chunk', '图片分片不能跳片')
    upload.updated_at = now
    complete = len(upload.content) == data.total_bytes
    video = None
    if complete:
        jpeg = upload.content
        if hashlib.sha256(jpeg).hexdigest() != data.sha256.lower() or not jpeg.startswith(b'\xff\xd8') or not jpeg.endswith(b'\xff\xd9'):
            fault('jpeg_checksum_or_format_error', 'JPEG 首尾或 SHA256 校验失败')
        if data.kind == 'snapshot':
            db.add(GatewayMedia(id=data.image_id, device_id=device.id, sha256=data.sha256.lower(),
                                content=jpeg, image_metadata=upload.image_metadata, created_at=utc()))
            receipt(source, 'completed', 'image_uploaded')
        else:
            video = (device.id, data.image_id, jpeg, data.sha256.lower(), upload.image_metadata, data.source_age_ms)
        db.delete(upload)
    db.commit()
    if video:
        frames.publish(*video)
    return chunk_ack(device, data, complete)


def chunk_ack(device, data, complete):
    return dict(device_code=device.device_code, device_type=device.device_type, boot_id=data.boot_id,
                request_seq=data.request_seq, nonce=data.nonce, image_id=data.image_id,
                chunk_index=data.chunk_index, complete=complete)
